// Copyright 2026 Brandon McAnsh
// SPDX-License-Identifier: Apache-2.0
// Adapted from github.com/bmcreations/loupe v0.16.0 internal/scrcpy/protocol.go.
// ScrcpyGate adds 5.1 sessions, optional metadata, bounded reads and microsecond PTS.

// Package scrcpy reads the framed H.264 stream after the tunnel handshake.
package scrcpy

import (
	"encoding/binary"
	"errors"
	"io"
	"math"
)

const (
	flagSession uint64 = 1 << 63
	flagConfig  uint64 = 1 << 62
	flagKey     uint64 = 1 << 61
	maxFrame           = 16 << 20
)

var ErrInvalidStream = errors.New("invalid scrcpy packet")

// Reader keeps one header buffer per stream, including across resolution changes.
type Reader struct {
	src           io.Reader
	header        [12]byte
	Width, Height uint16
}

// Open reads the optional device and codec fields. The 5.1 dimensions arrive in-band.
func Open(src io.Reader, metadata bool) (*Reader, error) {
	r := &Reader{src: src}
	if !metadata {
		return r, nil
	}
	if _, err := io.CopyN(io.Discard, src, 64); err != nil {
		return nil, err
	}
	if _, err := io.ReadFull(src, r.header[:4]); err != nil {
		return nil, err
	}
	if string(r.header[:4]) != "h264" {
		return nil, ErrInvalidStream
	}
	return r, nil
}

// dimensions checks the range of SGV2's two unsigned 16-bit dimensions.
func (r *Reader) dimensions() bool {
	width := binary.BigEndian.Uint32(r.header[4:])
	height := binary.BigEndian.Uint32(r.header[8:])
	if width == 0 || height == 0 || width > math.MaxUint16 || height > math.MaxUint16 {
		return false
	}
	r.Width, r.Height = uint16(width), uint16(height)
	return true
}

type Packet struct {
	Data       []byte
	PTS        uint64
	Config     bool
	NewSession bool
}

// ReadPacket keeps flag bits out of PTS. Android's key flag alone cannot prove decodability.
func (r *Reader) ReadPacket() (Packet, error) {
	var p Packet
	for {
		if _, err := io.ReadFull(r.src, r.header[:]); err != nil {
			return Packet{}, err
		}
		raw := binary.BigEndian.Uint64(r.header[:])
		if raw&flagSession != 0 {
			if !r.dimensions() {
				return Packet{}, ErrInvalidStream
			}
			p.NewSession = true
			continue
		}
		size := binary.BigEndian.Uint32(r.header[8:])
		if size == 0 || size > maxFrame {
			return Packet{}, ErrInvalidStream
		}
		p.PTS = raw & (flagKey - 1)
		p.Config = raw&flagConfig != 0
		p.Data = make([]byte, size)
		if _, err := io.ReadFull(r.src, p.Data); err != nil {
			return Packet{}, err
		}
		return p, nil
	}
}
