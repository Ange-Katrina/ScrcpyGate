package main

import (
	"bytes"
	"testing"
	"time"

	"github.com/pion/rtp"
)

func leadingFUFixture() []byte {
	return append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{0x39}, 3000)...)
}

func TestAdjacentReorderAtPictureStart(t *testing.T) {
	var a assembler
	// The first 2-packet IDR ends at 65534. The first two FU-As of
	// the following picture are 65535 and 0.
	seq := uint16(65533)
	delivered := 0
	for i := range 90 {
		raw := leadingFUFixture()
		key := i%30 == 0
		if key {
			raw = completeKey()
		}
		ts := uint32(i * 3000)
		ps := packetizeTestAU(&seq, ts, raw)
		if i%30 == 1 {
			if len(ps) != 3 || ps[0].Payload[1]&0x80 == 0 || ps[1].Payload[1]&0xc0 != 0 {
				t.Fatal("expected first and middle fragments of one FU-A")
			}
			// Arrival order 2, 2 (duplicate), 1, 3. Nothing was lost.
			ps = []*rtp.Packet{ps[1], ps[1], ps[0], ps[2]}
		}
		for j, p := range ps {
			if f := a.push(p); f != nil {
				if j != len(ps)-1 || f.Timestamp != ts || f.Key != key || !bytes.Equal(f.Data, raw) {
					t.Fatalf("picture %d is incomplete or stale", i)
				}
				delivered++
			}
		}
	}
	if delivered != 90 || a.Loss != 0 {
		t.Fatalf("delivered %d/90 pictures; holes=%d", delivered, a.Loss)
	}
}

func TestLeadingReorderCannotSplicePictures(t *testing.T) {
	for _, scenario := range []string{"missing", "expired", "wrong timestamp"} {
		t.Run(scenario, func(t *testing.T) {
			var a assembler
			seq := uint16(5)
			for _, p := range packetizeTestAU(&seq, 1, completeKey()) {
				a.push(p)
			}
			ps := packetizeTestAU(&seq, 2, leadingFUFixture())
			if f := a.push(ps[1]); f != nil || a.ahead == nil {
				t.Fatal("expected to hold one continuation, not release it")
			}
			switch scenario {
			case "expired":
				a.aheadAt = time.Now().Add(-time.Second)
			case "wrong timestamp":
				ps[0].Timestamp++
			}
			if scenario != "missing" && a.push(ps[0]) != nil {
				t.Fatal("stale leading fragment completed a picture")
			}
			if a.push(ps[2]) != nil || (scenario != "missing" && a.Loss != 1) {
				t.Fatalf("true gap allowed a partial picture or wasn't recorded; holes=%d", a.Loss)
			}
			for _, p := range packetizeTestAU(&seq, 3, deltaBytes) {
				if a.push(p) != nil {
					t.Fatal("dependent picture crossed a lost reference")
				}
			}
			fresh := packetizeTestAU(&seq, 4, completeKey())
			if a.push(fresh[0]) != nil || len(a.ahead) != 0 || a.Loss == 0 {
				t.Fatal("fresh keyframe was delayed")
			}
			if f := a.push(fresh[1]); f == nil || !f.Key || !bytes.Equal(f.Data, completeKey()) {
				t.Fatal("new SPS/PPS + IDR did not recover")
			}
		})
	}
}
