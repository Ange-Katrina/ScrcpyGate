package main

import (
	"bytes"
	"testing"

	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
)

// A typical ordered, fragmented, single-slice delta. Prebuild RTP payloads
// so the benchmark isolates gateway assembly, not UDP, the codec, or Pion IO.
func BenchmarkGatewayOrderedDelta24KiB(b *testing.B) {
	raw := append(bytes.Clone(deltaBytes), bytes.Repeat([]byte{0x37}, 24*1024-len(deltaBytes))...)
	parts := (&codecs.H264Payloader{}).Payload(rtpPayloadMTU, raw)
	var a assembler
	a.config.prepare(completeKey())
	var seq uint16
	packets := make([]rtp.Packet, len(parts))
	for i, data := range parts {
		packets[i] = rtp.Packet{Header: rtp.Header{Version: 2, Marker: i == len(parts)-1}, Payload: data}
	}
	b.ReportAllocs()
	b.SetBytes(int64(len(raw)))
	b.ResetTimer()
	for n := 0; n < b.N; n++ {
		var f *frame
		for i := range packets {
			p := &packets[i]
			p.SequenceNumber = seq
			seq++
			p.Timestamp = uint32(n) * 3000
			f = a.push(p)
		}
		if f == nil || len(f.Data) != len(raw) {
			b.Fatal("bad frame")
		}
	}
}
