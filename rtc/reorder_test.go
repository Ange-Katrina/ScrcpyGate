package main

import (
	"bytes"
	"testing"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
)

// Packetize a picture just as the device does. The extra RBSP bytes force
// multiple FU-A packets without putting a decoder in this transport test.
func packetizeTestAU(seq *uint16, ts uint32, data []byte) []*rtp.Packet {
	var packets []*rtp.Packet
	parts := (&codecs.H264Payloader{}).Payload(1150, data)
	for i, p := range parts {
		packets = append(packets, pkt(*seq, ts, i == len(parts)-1, p...))
		*seq++
	}
	return packets
}

func TestAdjacentReorderWithinPicture(t *testing.T) {
	// First IDR uses two packets; the swapped FU-A pair crosses 65535->0.
	seq := uint16(65532)
	delta := append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{73}, 3000)...)
	for _, tc := range []struct {
		name string
		swap bool
		want int
	}{
		{"ordered", false, 90}, {"adjacent fragments swapped", true, 90},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var a assembler
			n := seq
			got := 0
			for i := 0; i < 90; i++ {
				raw := delta
				if i%30 == 0 {
					raw = completeKey()
				}
				ps := packetizeTestAU(&n, uint32(i*3000), raw)
				if tc.swap && i%30 == 1 {
					// Marker arrives one packet early. No packet is lost.
					ps[1], ps[2] = ps[2], ps[1]
					// A duplicate of the early packet must not displace it.
					ps = append(ps[:2:2], ps[1], ps[2])
				}
				for j, p := range ps {
					if f := a.push(p); f != nil {
						if j != len(ps)-1 || f.Timestamp != uint32(i*3000) ||
							f.Key != (i%30 == 0) || !bytes.Equal(f.Data, raw) {
							t.Fatalf("incomplete, stale, or delayed picture %d", i)
						}
						got++
					}
				}
			}
			if got != tc.want || a.Loss != 0 {
				t.Fatalf("delivered %d/%d pictures; holes=%d", got, tc.want, a.Loss)
			}
		})
	}
}

func TestMissingFragmentStillWaitsForFreshIDR(t *testing.T) {
	n := uint16(11)
	var a assembler
	push := func(ps []*rtp.Packet) (out []*frame) {
		for _, p := range ps {
			if f := a.push(p); f != nil {
				out = append(out, f)
			}
		}
		return
	}
	if len(push(packetizeTestAU(&n, 10, completeKey()))) != 1 {
		t.Fatal("initial IDR")
	}
	raw := append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{13}, 3000)...)
	ps := packetizeTestAU(&n, 11, raw)
	// Missing the middle FU-A. A duplicate of the marker cannot fix it.
	if len(push([]*rtp.Packet{ps[0], ps[2], ps[2]})) != 0 {
		t.Fatal("incomplete picture")
	}
	if len(push(packetizeTestAU(&n, 12, deltaBytes))) != 0 || a.Loss != 1 {
		t.Fatalf("true gap: losses=%d", a.Loss)
	}
	if len(push([]*rtp.Packet{ps[1]})) != 0 {
		t.Fatal("late packet")
	}
	// Fresh SPS, PPS, IDR needed; don't stall it for the discarded packet.
	recovered := push(packetizeTestAU(&n, 13, completeKey()))
	if len(recovered) != 1 || !recovered[0].Key {
		t.Fatal("no immediate IDR recovery")
	}
	if len(push(packetizeTestAU(&n, 14, deltaBytes))) != 1 {
		t.Fatal("did not resume")
	}
}

func TestReorderWindowFailClosed(t *testing.T) {
	for _, mode := range []string{"expired", "next IDR", "larger gap", "wrong timestamp", "invalid missing FU"} {
		t.Run(mode, func(t *testing.T) {
			seq := uint16(30)
			var a assembler
			for _, p := range packetizeTestAU(&seq, 1, completeKey()) {
				a.push(p)
			}
			raw := append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{0x33}, 4200)...)
			ps := packetizeTestAU(&seq, 2, raw)
			if f := a.push(ps[0]); f != nil {
				t.Fatal("partial FU")
			}
			if mode == "larger gap" {
				if f := a.push(ps[3]); f != nil || a.Loss != 0 {
					t.Fatal("two missing fragments should wait within the picture")
				}
			} else {
				if f := a.push(ps[2]); f != nil {
					t.Fatal("early packet was played")
				}
				p := ps[1]
				switch mode {
				case "expired":
					a.aheadAt = time.Now().Add(-time.Second)
				case "wrong timestamp":
					p.Timestamp++
				case "invalid missing FU":
					p.Payload = []byte{0x7c, 0xc1, 0x33}
				case "next IDR":
					p = nil
				}
				if p != nil {
					if f := a.push(p); f != nil {
						t.Fatal("invalid repair produced frame")
					}
					if f := a.push(ps[3]); f != nil {
						t.Fatal("assembled damaged frame")
					}
				}
			}
			var f *frame
			for _, p := range packetizeTestAU(&seq, 3, completeKey()) {
				f = a.push(p)
			}
			if f == nil || !f.Key || !bytes.Equal(f.Data, completeKey()) {
				t.Fatal("failed to recover on next complete IDR")
			}
		})
	}
}

func TestMultipleReorderedFragments(t *testing.T) {
	seq := uint16(65532)
	var a assembler
	for _, p := range packetizeTestAU(&seq, 1, completeKey()) {
		a.push(p)
	}
	raw := append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{55}, 5500)...)
	ps := packetizeTestAU(&seq, 2, raw)
	for i, index := range []int{4, 2, 3, 2, 0, 1} {
		f := a.push(ps[index])
		if i < 5 && f != nil {
			t.Fatal("premature output")
		}
		if i == 5 && (f == nil || !bytes.Equal(raw, f.Data) || a.Loss != 0) {
			t.Fatal("failed to repair reordered picture")
		}
	}
}
