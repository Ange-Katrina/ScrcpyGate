package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"strings"
	"sync"

	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4"
)

const maxFrame = 8 << 20

type frame struct {
	Data      []byte
	Timestamp uint32
	Key       bool
}

func splitSet(value string) map[string]bool {
	out := map[string]bool{}
	for _, v := range strings.Split(value, ",") {
		if v = strings.TrimSpace(v); v != "" {
			out[v] = true
		}
	}
	return out
}

func nals(data []byte) [][]byte {
	var out [][]byte
	for _, v := range bytes.Split(data, []byte{0, 0, 1}) {
		v = bytes.TrimRight(v, "\x00")
		if len(v) > 0 {
			out = append(out, v)
		}
	}
	return out
}

type configState struct {
	sps, pps []byte
	active   bool
}

// Each session starts at an IDR. Never pair a new partial codec description
// with the old PPS/SPS, or treat a parameter-only packet as a video frame.
func (c *configState) prepare(data []byte) ([]byte, bool) {
	var sps, pps []byte
	var picture byte
	invalidate := func() ([]byte, bool) { *c = configState{}; return nil, false }
	for _, n := range nals(data) {
		if n[0]&0x80 != 0 {
			return invalidate()
		}
		kind := n[0] & 31
		switch kind {
		case 7:
			if picture != 0 || len(n) < 5 {
				return invalidate()
			}
			sps = n
		case 8:
			if picture != 0 || len(n) < 2 {
				return invalidate()
			}
			pps = n
		case 1, 5:
			if len(n) < 2 || (picture != 0 && picture != kind) {
				return invalidate()
			}
			picture = kind
		}
	}
	if (sps == nil) != (pps == nil) {
		return invalidate()
	}
	if sps != nil {
		if !bytes.Equal(c.sps, sps) || !bytes.Equal(c.pps, pps) {
			c.active = false
		}
		c.sps = append(c.sps[:0], sps...)
		c.pps = append(c.pps[:0], pps...)
	}
	if picture == 0 || len(c.sps) == 0 || len(c.pps) == 0 {
		return nil, false
	}
	if picture != 5 {
		if !c.active {
			return nil, false
		}
		return data, false
	}
	c.active = true
	if sps != nil {
		return data, true
	}
	if len(c.sps)+len(c.pps)+len(data)+8 > maxFrame {
		return invalidate()
	}
	out := make([]byte, 0, len(c.sps)+len(c.pps)+len(data)+8)
	out = append(out, 0, 0, 0, 1)
	out = append(out, c.sps...)
	out = append(out, 0, 0, 0, 1)
	out = append(out, c.pps...)
	return append(out, data...), true
}

func (c *configState) capability() webrtc.RTPCodecCapability {
	profile := "42001f"
	if len(c.sps) >= 4 {
		profile = fmt.Sprintf("%x", c.sps[1:4])
	}
	return webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000,
		SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=" + profile}
}

// Assemble only the current access unit. There is no timed reorder buffer or
// playout queue. After a hole, wait for a complete independently decodable IDR.
type assembler struct {
	data                  []byte
	dep                   codecs.H264Packet
	prev                  uint16
	timestamp             uint32
	seen, partial, broken bool
	fragment              byte
	fragmentBytes         int
	config                configState
	Loss                  uint64
}

// Pion handles Annex B conversion. Validate continuity before giving its
// depacketizer a fragment, including the bytes it holds until the final FU-A.
func (a *assembler) accept(payload []byte) bool {
	if len(payload) < 2 || payload[0]&0x80 != 0 {
		return false
	}
	kind := payload[0] & 31
	if kind == 28 {
		if len(payload) < 3 {
			return false
		}
		h := payload[1]
		start, end := h&128 != 0, h&64 != 0
		typ := h & 31
		identity := payload[0]&0x60 | typ
		if typ == 0 || typ >= 24 || h&32 != 0 || (start && end) || start == (a.fragment != 0) || (!start && identity != a.fragment) {
			return false
		}
		a.fragment = identity
		a.fragmentBytes += len(payload) - 2
		if len(a.data)+5+a.fragmentBytes > maxFrame {
			return false
		}
		if end {
			a.fragment = 0
			a.fragmentBytes = 0
		}
	} else if a.fragment != 0 || kind == 0 || kind > 24 {
		return false
	} else if kind == 24 {
		for tail := payload[1:]; len(tail) > 0; {
			if len(tail) < 3 {
				return false
			}
			n := int(binary.BigEndian.Uint16(tail))
			if n < 2 || n > len(tail)-2 || tail[2]&0x80 != 0 || tail[2]&31 == 0 || tail[2]&31 >= 24 {
				return false
			}
			tail = tail[2+n:]
		}
	}
	b, err := a.dep.Unmarshal(payload)
	if err != nil || len(a.data)+len(b) > maxFrame {
		return false
	}
	a.data = append(a.data, b...)
	return true
}

func (a *assembler) push(p *rtp.Packet) *frame {
	// Late retransmissions cannot repair an already discarded access unit.
	// Ignore them without breaking the new chain, including across wraparound.
	if a.seen && int16(p.SequenceNumber-a.prev) <= 0 {
		return nil
	}
	hole := a.seen && a.prev+1 != p.SequenceNumber
	if a.partial && a.timestamp != p.Timestamp {
		hole = true
		a.partial = false
	}
	if !a.partial {
		a.timestamp = p.Timestamp
		a.data = nil
		a.dep = codecs.H264Packet{}
		a.broken = false
		a.fragment = 0
		a.fragmentBytes = 0
	}
	if hole {
		a.Loss++
		// This sender repeats both parameter sets before every IDR. A loss
		// may have hidden a config change, so require the full pair again.
		a.config = configState{}
		a.broken = a.partial
	}
	a.seen = true
	a.partial = true
	a.prev = p.SequenceNumber
	if !a.broken && !a.accept(p.Payload) {
		a.broken = true
	}
	if !p.Marker {
		return nil
	}
	a.partial = false
	if a.broken || a.fragment != 0 || len(a.data) == 0 {
		a.config = configState{}
		a.dep = codecs.H264Packet{}
		return nil
	}
	data, key := a.config.prepare(a.data)
	if len(data) == 0 {
		return nil
	}
	return &frame{Data: data, Key: key, Timestamp: p.Timestamp}
}

// Each consumer gets at most one pending frame. Replacing a dependent frame
// invalidates its chain, so a slow viewer resumes at the next fresh IDR.
type mailbox struct {
	mu      sync.Mutex
	queue   chan *frame
	waiting bool
	Drops   uint64
}

func newMailbox() *mailbox { return &mailbox{queue: make(chan *frame, 1), waiting: true} }
func (m *mailbox) put(f *frame) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.waiting && !f.Key {
		return
	}
	select {
	case m.queue <- f:
		m.waiting = false
		return
	default:
	}
	m.Drops++
	// Keep the one decodable picture already queued. Never forward deltas
	// whose reference was dropped. A newer IDR can replace it immediately.
	if !f.Key {
		m.waiting = true
		return
	}
	select {
	case <-m.queue:
	default:
	}
	m.queue <- f
	m.waiting = false
}

func (m *mailbox) needKey() {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.waiting {
		return
	}
	m.waiting = true
	select {
	case f := <-m.queue:
		if f.Key {
			m.queue <- f
			m.waiting = false
		}
	default:
	}
}

type packetWriter struct {
	pay codecs.H264Payloader
	seq rtp.Sequencer
}

func (w *packetWriter) write(track *webrtc.TrackLocalStaticRTP, f *frame) error {
	if w.seq == nil {
		w.seq = rtp.NewRandomSequencer()
	}
	parts := w.pay.Payload(1150, f.Data)
	for i, p := range parts {
		if err := track.WriteRTP(&rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: w.seq.NextSequenceNumber(), Timestamp: f.Timestamp, Marker: i == len(parts)-1}, Payload: p}); err != nil {
			return err
		}
	}
	return nil
}

func readSource(r io.Reader, config *configState) (*frame, error) {
	for {
		var h [12]byte
		if _, err := io.ReadFull(r, h[:]); err != nil {
			return nil, err
		}
		flags := binary.BigEndian.Uint64(h[:8])
		if flags>>63 != 0 {
			*config = configState{} // session/resize header has no trailing payload
			continue
		}
		size := binary.BigEndian.Uint32(h[8:])
		if size == 0 || size > maxFrame {
			return nil, errors.New("invalid scrcpy frame size")
		}
		data := make([]byte, size)
		if _, err := io.ReadFull(r, data); err != nil {
			return nil, err
		}
		if flags&(1<<62) != 0 {
			*config = configState{}
		}
		data, key := config.prepare(data)
		if flags&(1<<62) != 0 || len(data) == 0 {
			continue
		}
		return &frame{Data: data, Key: key, Timestamp: uint32((flags & ((1 << 61) - 1)) * 9 / 100)}, nil
	}
}
