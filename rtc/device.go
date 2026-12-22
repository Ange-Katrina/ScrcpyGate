package main

import (
	"context"
	"errors"
	"io"
	"net"
	"regexp"
	"time"

	"github.com/pion/webrtc/v4"
)

func runDevice(ctx context.Context, cancel context.CancelFunc, scid string) error {
	if !regexp.MustCompile("^[0-7][0-9a-f]{7}$").MatchString(scid) {
		return errors.New("invalid scrcpy instance")
	}
	input := messages(ctx)
	var offer message
	select {
	case offer = <-input:
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(10 * time.Second):
		return errors.New("missing device offer")
	}
	if offer.Type != "offer" || len(offer.SDP) > 128*1024 {
		return errors.New("invalid device offer")
	}
	pc, err := peer(true, nil)
	if err != nil {
		return err
	}
	defer pc.Close()
	track, err := webrtc.NewTrackLocalStaticRTP((&configState{}).capability(), "video", "scrcpygate-device")
	if err != nil {
		return err
	}
	sender, err := pc.AddTrack(track)
	if err != nil {
		return err
	}
	go func() {
		for {
			if _, _, e := sender.ReadRTCP(); e != nil {
				return
			}
		}
	}()
	ready := make(chan struct{}, 1)
	pc.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		if s == webrtc.PeerConnectionStateConnected {
			select {
			case ready <- struct{}{}:
			default:
			}
		}
		if s == webrtc.PeerConnectionStateFailed {
			cancel()
		}
	})
	if err = pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer.SDP}); err != nil {
		return err
	}
	sdp, err := description(ctx, pc, false)
	if err != nil {
		return err
	}
	emit(message{Type: "answer", SDP: sdp})
	go func() {
		select {
		case <-input:
			cancel()
		case <-ctx.Done():
		}
	}()
	select {
	case <-ready:
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(15 * time.Second):
		return errors.New("device ICE connection timed out")
	}
	emit(message{Type: "ice"})
	var conn net.Conn
	deadline := time.Now().Add(12 * time.Second)
	for time.Now().Before(deadline) && ctx.Err() == nil {
		conn, err = (&net.Dialer{Timeout: time.Second}).DialContext(ctx, "unix", "\x00scrcpy_"+scid)
		if err == nil {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if conn == nil {
		return errors.New("scrcpy socket unavailable")
	}
	defer conn.Close()
	go func() { <-ctx.Done(); _ = conn.Close() }()
	_ = conn.SetReadDeadline(time.Now().Add(8 * time.Second))
	var dummy [1]byte
	if _, err = io.ReadFull(conn, dummy[:]); err != nil {
		return err
	}
	if dummy[0] != 0 {
		return errors.New("invalid scrcpy handshake")
	}
	_ = conn.SetReadDeadline(time.Time{})
	emit(message{Type: "connected"})
	var c configState
	var writer packetWriter
	var gaps gapMeter
	for {
		f, e := readSource(conn, &c)
		if e != nil {
			return e
		}
		var now time.Time
		if offer.Trace {
			now = time.Now()
		}
		if err = writer.write(track, f, 2*time.Millisecond); err != nil {
			return err
		}
		if offer.Trace {
			gaps.observe("source", f.Timestamp, now, time.Since(now), 0)
		}
	}
}
