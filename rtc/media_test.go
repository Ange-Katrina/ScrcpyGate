package main

import (
	"bytes"
	"encoding/binary"
	"io"
	"testing"

	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
)

var configBytes = []byte{0, 0, 0, 1, 0x67, 0x42, 0, 0x1f, 0x91, 0, 0, 0, 1, 0x68, 0xce}
var idrBytes = []byte{0, 0, 0, 1, 0x65, 0x88, 0x81}
var deltaBytes = []byte{0, 0, 0, 1, 0x41, 0x9a, 0x21}

func completeKey() []byte { return bytes.Join([][]byte{configBytes, idrBytes}, nil) }
func pkt(seq uint16, ts uint32, end bool, b ...byte) *rtp.Packet {
	return &rtp.Packet{Header: rtp.Header{SequenceNumber: seq, Timestamp: ts, Marker: end}, Payload: b}
}
func TestConfigAtomic(t *testing.T) {
	for _, invalid := range [][]byte{configBytes[:9], configBytes[9:], {0, 0, 1, 0x65}, {0, 0, 1, 0xe5, 1}} {
		var c configState
		if _, key := c.prepare(completeKey()); !key {
			t.Fatal("valid initial picture rejected")
		}
		if f, k := c.prepare(invalid); f != nil || k {
			t.Fatal("accepted partial configuration or empty slice")
		}
		if f, _ := c.prepare(idrBytes); f != nil {
			t.Fatal("used an earlier configuration")
		}
		if f, _ := c.prepare(configBytes); f != nil {
			t.Fatal("config without picture")
		}
		if f, _ := c.prepare(deltaBytes); f != nil {
			t.Fatal("delta before IDR")
		}
		if f, k := c.prepare(idrBytes); !k || !bytes.Equal(f, completeKey()) {
			t.Fatal("failed to restore pair")
		}
	}
}
func TestRealPayloaderAndWrap(t *testing.T) {
	raw := append(completeKey(), bytes.Repeat([]byte{71}, 3150)...)
	payloads := (&codecs.H264Payloader{}).Payload(1150, raw)
	if len(payloads) < 4 {
		t.Fatal("expected STAP-A and fragmented IDR")
	}
	var a assembler
	seq := uint16(65534)
	for i, b := range payloads {
		last := i == len(payloads)-1
		f := a.push(pkt(seq, 17, last, b...))
		seq++
		if !last && f != nil {
			t.Fatal("incomplete frame released")
		}
		if last && (f == nil || !f.Key || !bytes.Equal(f.Data, raw)) {
			t.Fatal("IDR round trip")
		}
	}
	if a.push(pkt(seq-1, 17, true, 0x41, 9)) != nil {
		t.Fatal("duplicate packet")
	}
	if a.push(pkt(seq, 18, true, 0x41, 9)) == nil || a.Loss != 0 {
		t.Fatal("new chain damaged")
	}
}
func TestFragmentContinuity(t *testing.T) {
	for _, bad := range []*rtp.Packet{
		pkt(2, 1, true, 0x7c, 0x41, 1), pkt(2, 1, true, 0x5c, 0x45, 1), pkt(2, 1, true, 0x7c, 0xc5, 1), pkt(2, 1, true, 0x7c, 0x85, 1), pkt(2, 1, true, 0x7c, 5, 1), pkt(3, 1, true, 0x7c, 0x45, 1), pkt(2, 2, true, 0x7c, 0x45, 1), pkt(2, 1, true, 0x7c, 0x45), pkt(2, 1, true, 0x65, 2),
	} {
		var a assembler
		a.config.prepare(completeKey())
		a.push(pkt(1, 1, false, 0x7c, 0x85, 0x88))
		if a.push(bad) != nil || a.push(pkt(bad.SequenceNumber+1, 3, true, 0x41, 2)) != nil {
			t.Errorf("bad FU-A accepted %v", bad.Payload)
		}
	}
	var a assembler
	if !a.accept([]byte{0x7c, 0x85, 1}) {
		t.Fatal("first fragment")
	}
	a.fragmentBytes = maxFrame - 5
	if a.accept([]byte{0x7c, 0x45, 2}) {
		t.Fatal("FU-A byte limit")
	}
}
func TestGapRequiresFreshConfig(t *testing.T) {
	var a assembler
	a.config.prepare(completeKey())
	if a.push(pkt(1, 1, true, 0x41, 9)) == nil {
		t.Fatal("valid delta")
	}
	if a.push(pkt(3, 2, true, 0x41, 8)) != nil || a.push(pkt(4, 3, true, 0x65, 7)) != nil {
		t.Fatal("continued after loss")
	}
	seq := uint16(5)
	var f *frame
	v := (&codecs.H264Payloader{}).Payload(1150, completeKey())
	for i, b := range v {
		f = a.push(pkt(seq, 4, i == len(v)-1, b...))
		seq++
	}
	if f == nil || !f.Key || a.Loss != 1 {
		t.Fatal("no recovery")
	}
}
func TestMalformedAggregation(t *testing.T) {
	for _, b := range [][]byte{{0x78, 0, 0}, {0x78, 0, 5, 0x65, 1}, {0x78, 0, 2, 0x65, 1, 2}, {0x78, 0, 2, 0x78, 1}} {
		if new(assembler).accept(b) {
			t.Fatal("accepted malformed STAP-A")
		}
	}
}
func TestScrcpySource(t *testing.T) {
	var buf bytes.Buffer
	add := func(flags uint64, b []byte) {
		var h [12]byte
		binary.BigEndian.PutUint64(h[:8], flags)
		binary.BigEndian.PutUint32(h[8:], uint32(len(b)))
		buf.Write(h[:])
		buf.Write(b)
	}
	add(1<<62, configBytes)
	add(1<<63, nil)
	add(1<<61, idrBytes)
	add(1<<62, configBytes)
	add(33, deltaBytes)
	add(1<<61|1000000, idrBytes)
	add(1033334, deltaBytes)
	var c configState
	f, e := readSource(&buf, &c)
	if e != nil || !f.Key || f.Timestamp != 90000 || !bytes.Equal(f.Data, completeKey()) {
		t.Fatal("resize or flag handling", e)
	}
	f, e = readSource(&buf, &c)
	if e != nil || f.Key || f.Timestamp != 93000 {
		t.Fatal("delta or PTS", e)
	}
	if _, e = readSource(&buf, &c); e != io.EOF {
		t.Fatal("expected EOF")
	}
	for _, size := range []uint32{0, maxFrame + 1, 45} {
		var h [12]byte
		binary.BigEndian.PutUint32(h[8:], size)
		if _, e = readSource(bytes.NewReader(h[:]), &c); e == nil {
			t.Fatal("invalid size")
		}
	}
}
func TestSlowViewerIsolation(t *testing.T) {
	fast, slow := &viewer{box: newMailbox()}, &viewer{box: newMailbox()}
	h := &hub{viewers: map[string]*viewer{"fast": fast, "slow": slow}, mirror: newMailbox()}
	key := &frame{Key: true, Data: completeKey()}
	d := &frame{Data: deltaBytes}
	h.publish(key)
	if len(fast.box.queue) != 0 {
		t.Fatal("media before transport ready")
	}
	if !h.activate("fast", fast) || !h.activate("slow", slow) || h.activate("slow", slow) {
		t.Fatal("activation")
	}
	if len(fast.box.queue) != 1 || <-fast.box.queue != key {
		t.Fatal("latest key missing")
	}
	h.publish(d)
	if len(fast.box.queue) != 1 || <-fast.box.queue != d {
		t.Fatal("fast viewer blocked")
	}
	if len(slow.box.queue) != 1 || <-slow.box.queue != key || !slow.box.waiting {
		t.Fatal("lost queued key")
	}
	h.publish(d)
	if len(slow.box.queue) != 0 || len(fast.box.queue) != 1 {
		t.Fatal("broken delta chain")
	}
	fast.box.needKey()
	if len(fast.box.queue) > 0 {
		t.Fatal("PLI did not gate viewer")
	}
	h.publish(key)
	if len(slow.box.queue) != 1 || len(fast.box.queue) != 1 {
		t.Fatal("IDR did not resume")
	}
}
func TestNoOldFrameReplay(t *testing.T) {
	v := &viewer{box: newMailbox()}
	h := &hub{viewers: map[string]*viewer{"v": v}, mirror: newMailbox()}
	h.publish(&frame{Key: true, Data: completeKey()})
	h.publish(&frame{Data: deltaBytes})
	h.release("v", &viewer{})
	if !h.activate("v", v) || len(v.box.queue) != 0 {
		t.Fatal("late callback or stale replay")
	}
}

func TestPublishedFrameOwnsItsBytes(t *testing.T) {
	var a assembler
	a.config.prepare(completeKey())
	p := pkt(1, 10, true, 0x41, 0x9a, 0x21)
	first := a.push(p)
	if first == nil {
		t.Fatal("missing first frame")
	}
	p.Payload[2] = 0x22
	p.SequenceNumber++
	p.Timestamp++
	second := a.push(p)
	if second == nil || !bytes.Equal(first.Data, deltaBytes) || bytes.Equal(first.Data, second.Data) {
		t.Fatal("the published frame aliases packet memory or the next frame")
	}
}
