package main

import (
	"context"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
)

func testGateway(t *testing.T) ice.UDPMux {
	t.Helper()
	t.Setenv("SG_RTC_INTERFACES", "")
	t.Setenv("SG_RTC_IPS", "127.0.0.1")
	t.Setenv("SG_RTC_LOOPBACK", "1")
	t.Setenv("SG_RTC_ICE_JSON", "")
	mux, err := ice.NewMultiUDPMuxFromPort(0, ice.UDPMuxFromPortWithNetworks(ice.NetworkTypeUDP4),
		ice.UDPMuxFromPortWithLoopback(), ice.UDPMuxFromPortWithIPFilter(func(ip net.IP) bool { return ip.String() == "127.0.0.1" }))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = mux.Close() })
	if len(mux.GetListenAddresses()) != 1 {
		t.Fatal("expected a single loopback socket")
	}
	return mux
}

func TestGatewayPort(t *testing.T) {
	if defaultUDPPort != 5001 {
		t.Fatal("unexpected default")
	}
	mux := testGateway(t)
	port := strconv.Itoa(mux.GetListenAddresses()[0].(*net.UDPAddr).Port)
	for _, value := range []string{"0", "65536", "000001", "5001/udp", port} {
		t.Setenv("SG_RTC_UDP_PORT", value)
		if other, err := gatewayMux(); err == nil {
			_ = other.Close()
			t.Fatalf("expected invalid or occupied port %q to fail", value)
		}
	}
	t.Setenv("SG_RTC_IPS", "192.0.2.10")
	t.Setenv("SG_RTC_INTERFACES", "invalid-test-interface")
	if other, err := gatewayMux(); err == nil {
		_ = other.Close()
		t.Fatal("ignored interface filters")
	}
}

func TestClosedCommandsEndBridge(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	commands := make(chan message)
	close(commands)
	if err := runBridge(ctx, cancel, testGateway(t), message{Token: strings.Repeat("a", 32)}, commands); err != nil {
		t.Fatalf("closed signaling channel should end the stream before timeout: %v", err)
	}
}

func TestGatewayCandidates(t *testing.T) {
	mux := testGateway(t)
	port := mux.GetListenAddresses()[0].(*net.UDPAddr).Port
	pc, err := peer(true, mux)
	if err != nil {
		t.Fatal(err)
	}
	defer pc.Close()
	if _, err = pc.AddTransceiverFromKind(webrtc.RTPCodecTypeVideo, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
		t.Fatal(err)
	}
	sdp, err := description(t.Context(), pc, true)
	if err != nil {
		t.Fatal(err)
	}
	lan := "192.168.1.25"
	mapped := advertise(t.Context(), sdp, message{LAN: lan, Public: "203.0.113.8", PublicPort: 55001}, mux)
	for _, want := range []string{" 127.0.0.1 " + strconv.Itoa(port) + " typ host", " " + lan + " " + strconv.Itoa(port) + " typ srflx", " 203.0.113.8 55001 typ srflx"} {
		if !strings.Contains(mapped, want) || strings.Index(mapped, want) > strings.Index(mapped, "a=end-of-candidates") {
			t.Fatalf("expected candidate before end: %s", want)
		}
	}
	if !strings.Contains(mapped, "raddr 0.0.0.0 rport 9") {
		t.Fatal("missing related address")
	}
	duplicate := advertise(t.Context(), sdp, message{LAN: lan, Public: lan, PublicPort: port}, mux)
	if strings.Count(duplicate, " typ srflx") != 1 {
		t.Fatal("duplicated mapping")
	}
	for _, m := range []message{{}, {LAN: "127.0.0.1"}, {LAN: "0.0.0.0"}, {Public: "203.0.113.8", PublicPort: 65536}, {Public: "::1", PublicPort: 5001}} {
		if advertise(t.Context(), sdp, m, mux) != sdp {
			t.Fatal("added invalid mapping")
		}
	}
}

// Exercise both directions through the same real ICE socket. Closing a device
// session must not close the other peer's DTLS transport or the shared listener.
func TestGatewaySharedICE(t *testing.T) {
	mux := testGateway(t)
	ctx, cancel := context.WithTimeout(t.Context(), 12*time.Second)
	defer cancel()
	connect := func(gatewayOffers bool) (func(), func()) {
		t.Helper()
		gateway, err := peer(gatewayOffers, mux)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = gateway.Close() })
		remote, err := peer(true, nil)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = remote.Close() })
		offerer, answerer := gateway, remote
		if !gatewayOffers {
			offerer, answerer = answerer, offerer
		}
		got := make(chan string, 2)
		answerer.OnDataChannel(func(channel *webrtc.DataChannel) {
			channel.OnMessage(func(m webrtc.DataChannelMessage) { got <- string(m.Data) })
		})
		dc, err := offerer.CreateDataChannel("check", nil)
		if err != nil {
			t.Fatal(err)
		}
		ready := make(chan struct{})
		dc.OnOpen(func() { close(ready) })
		offer, err := description(ctx, offerer, true)
		if err != nil {
			t.Fatal(err)
		}
		if err = answerer.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}); err != nil {
			t.Fatal(err)
		}
		answer, err := description(ctx, answerer, false)
		if err != nil {
			t.Fatal(err)
		}
		if err = offerer.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: answer}); err != nil {
			t.Fatal(err)
		}
		select {
		case <-ready:
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
		local, err := gateway.SCTP().Transport().ICETransport().GetSelectedCandidatePair()
		if err != nil || local == nil || int(local.Local.Port) != mux.GetListenAddresses()[0].(*net.UDPAddr).Port {
			t.Fatal("unexpected selected gateway port", err)
		}
		return func() { _ = gateway.Close(); _ = remote.Close() }, func() {
			if err := dc.SendText("test"); err != nil {
				t.Fatal(err)
			}
			select {
			case v := <-got:
				if v != "test" {
					t.Fatal(v)
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
		}
	}
	stop, send := connect(true)
	stopOther, sendOther := connect(false)
	send()
	sendOther()
	stop()
	sendOther()
	stopOther()
}
