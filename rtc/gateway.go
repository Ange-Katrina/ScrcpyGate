package main

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
)

const defaultUDPPort = 5001

// Only the gateway binds the shared port. Apply filters before binding because
// the ICE agent's interface filter alone does not filter a mux's listeners.
func gatewayMux() (ice.UDPMux, error) {
	port := defaultUDPPort
	if raw := strings.TrimSpace(os.Getenv("SG_RTC_UDP_PORT")); raw != "" {
		n, err := strconv.ParseUint(raw, 10, 16)
		if err != nil || n == 0 || len(raw) > 5 {
			return nil, errors.New("invalid gateway UDP port")
		}
		port = int(n)
	}
	opts := []ice.UDPMuxFromPortOption{ice.UDPMuxFromPortWithNetworks(ice.NetworkTypeUDP4)}
	if ips := splitSet(os.Getenv("SG_RTC_IPS")); len(ips) > 0 {
		opts = append(opts, ice.UDPMuxFromPortWithIPFilter(func(ip net.IP) bool { return ips[ip.String()] }))
	}
	if names := splitSet(os.Getenv("SG_RTC_INTERFACES")); len(names) > 0 {
		opts = append(opts, ice.UDPMuxFromPortWithInterfaceFilter(func(name string) bool { return names[name] }))
	}
	if os.Getenv("SG_RTC_LOOPBACK") == "1" {
		opts = append(opts, ice.UDPMuxFromPortWithLoopback())
	}
	mux, err := ice.NewMultiUDPMuxFromPort(port, opts...)
	if err != nil {
		return nil, err
	}
	if len(mux.GetListenAddresses()) == 0 {
		_ = mux.Close()
		return nil, errors.New("no matching UDP interface")
	}
	return mux, nil
}

// A static DNAT mapping is another way to reach the SAME socket. Publish the
// mapping alongside the native candidates, never apply a port rewrite to the
// LAN candidate or ask Pion to open a second socket for a synthetic srflx.
func advertise(ctx context.Context, sdp string, m message, mux ice.UDPMux) string {
	if m.LAN == "" && m.Public == "" {
		return sdp
	}
	local := mux.GetListenAddresses()
	if len(local) == 0 {
		return sdp
	}
	port := local[0].(*net.UDPAddr).Port
	seen := make(map[netip.AddrPort]bool)
	for _, addr := range local {
		endpoint := addr.(*net.UDPAddr).AddrPort()
		seen[netip.AddrPortFrom(endpoint.Addr().Unmap(), endpoint.Port())] = true
	}
	var extra strings.Builder
	add := func(ip netip.Addr, p int) {
		if !ip.Is4() || !ip.IsGlobalUnicast() || p < 1 || p > 65535 {
			return
		}
		pair := netip.AddrPortFrom(ip, uint16(p))
		if seen[pair] {
			return
		}
		seen[pair] = true
		c, err := ice.NewCandidateServerReflexive(&ice.CandidateServerReflexiveConfig{
			Network: "udp", Address: ip.String(), Port: p, Component: ice.ComponentRTP, RelAddr: "0.0.0.0", RelPort: 9,
		})
		if err == nil {
			extra.WriteString("a=candidate:" + c.Marshal() + "\r\n")
		}
	}
	if ip, err := netip.ParseAddr(m.LAN); err == nil {
		add(ip, port)
	}
	if m.Public != "" {
		if ip, err := netip.ParseAddr(m.Public); err == nil {
			add(ip, m.PublicPort)
		} else {
			// Resolve DDNS for each new viewer. A DNS failure leaves LAN ICE usable.
			lookup, cancel := context.WithTimeout(ctx, time.Second)
			defer cancel()
			ips, err := net.DefaultResolver.LookupNetIP(lookup, "ip4", m.Public)
			if err == nil {
				for _, ip := range ips {
					if ip.Is4() && ip.IsGlobalUnicast() {
						add(ip, m.PublicPort)
						break
					}
				}
			}
		}
	}
	if extra.Len() == 0 {
		return sdp
	}
	// Pion completes ICE gathering before description() returns. Add mapped
	// candidates only to the media section that contains our UDP candidates.
	marker := "a=end-of-candidates\r\n"
	pos := strings.Index(sdp, marker)
	if pos < 0 || !strings.Contains(sdp[:pos], "a=candidate:") {
		return sdp
	}
	return sdp[:pos] + extra.String() + sdp[pos:]
}

type capture struct {
	cancel   context.CancelFunc
	commands chan message
}

// One stdin/stdout pair per ASGI process. The stream ID and request ID are
// generated in Python. The individual mirror sockets remain token protected.
func runGateway(ctx context.Context) error {
	mux, err := gatewayMux()
	if err != nil {
		return err
	}
	defer mux.Close()
	ctx, stop := context.WithCancel(ctx)
	input := messages(ctx)
	emit(message{Type: "listening", Port: mux.GetListenAddresses()[0].(*net.UDPAddr).Port})
	streams := make(map[string]*capture)
	finished := make(chan string)
	var wg sync.WaitGroup
	defer func() { stop(); wg.Wait() }()
	for {
		select {
		case <-ctx.Done():
			return nil
		case id := <-finished:
			delete(streams, id)
		case cmd, ok := <-input:
			if !ok {
				return nil
			}
			if cmd.Stream == "" {
				continue
			}
			c := streams[cmd.Stream]
			switch cmd.Type {
			case "start":
				if c != nil || cmd.ID == "" || len(cmd.Token) < 32 {
					emit(message{Type: "error", ID: cmd.ID, Error: "invalid stream"})
					continue
				}
				child, cancel := context.WithCancel(ctx)
				c = &capture{cancel: cancel, commands: make(chan message, 32)} // signaling only, never media
				streams[cmd.Stream] = c
				wg.Add(1)
				go func(start message, session *capture) {
					defer wg.Done()
					err := runBridge(child, session.cancel, mux, start, session.commands)
					session.cancel()
					if err != nil {
						emit(message{Type: "error", ID: start.ID, Error: "stream ended"})
					}
					select {
					case finished <- start.Stream:
					case <-ctx.Done():
					}
				}(cmd, c)
			case "stop":
				if c != nil {
					c.cancel()
				}
			default:
				if c != nil {
					select {
					case c.commands <- cmd:
						continue
					default:
						c.cancel()
					}
				}
				if cmd.ID != "" {
					emit(message{Type: "error", ID: cmd.ID, Error: "stream unavailable"})
				}
			}
		}
	}
}
