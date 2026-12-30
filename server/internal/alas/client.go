package alas

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"
)

const DefaultURL = "http://127.0.0.1:22267"
const allowedNetworks = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1/128,fc00::/7,fe80::/10"

var errTarget = errors.New("invalid ALAS target")

type Client struct {
	Base     string
	password string
}
type Payload = map[string]any

// NewClient binds a WebUI password to one exact origin. A bare host means port 22267.
func NewClient(raw, password string) (Client, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" || strings.ContainsAny(raw, "?#\\") || len(password) > 512 || strings.IndexFunc(password, unicode.IsControl) >= 0 {
		return Client{}, errTarget
	}
	explicit := strings.Contains(raw, "://")
	if !explicit {
		raw = "http://" + raw
	}
	u, e := url.Parse(raw)
	if e != nil || u.Hostname() == "" || u.User != nil || u.Path != "" && u.Path != "/" || strings.Contains(u.Hostname(), "%") {
		return Client{}, errTarget
	}
	switch u.Scheme {
	case "ws":
		u.Scheme = "http"
	case "wss":
		u.Scheme = "https"
	case "http", "https":
	default:
		return Client{}, errTarget
	}
	port := u.Port()
	if port == "" {
		port = "22267"
		if explicit && u.Scheme == "https" {
			port = "443"
		} else if explicit && strings.Contains(u.Hostname(), ".") && net.ParseIP(u.Hostname()) == nil {
			port = "80"
		}
	}
	if n, err := strconv.ParseUint(port, 10, 16); err != nil || n == 0 {
		return Client{}, errTarget
	}
	return Client{u.Scheme + "://" + net.JoinHostPort(strings.ToLower(u.Hostname()), port), password}, nil
}

// allowed validates every resolved address before opening a pinned connection.
func allowed(host string, ips []netip.Addr) bool {
	if len(ips) == 0 {
		return false
	}
	host = strings.TrimSuffix(strings.ToLower(host), ".")
	for _, s := range strings.Split(os.Getenv("ALAS_ALLOWED_HOSTS"), ",") {
		s = strings.Trim(strings.ToLower(strings.TrimSpace(s)), "[].")
		if host == s || strings.HasPrefix(s, "*.") && strings.HasSuffix(host, s[1:]) {
			return true
		}
	}
	raw := strings.TrimSpace(os.Getenv("ALAS_ALLOWED_CIDRS"))
	if raw == "" {
		raw = allowedNetworks
	}
	var networks []netip.Prefix
	for _, s := range strings.Split(raw, ",") {
		if strings.TrimSpace(s) == "" {
			continue
		}
		p, e := netip.ParsePrefix(strings.TrimSpace(s))
		if e != nil {
			return false
		}
		networks = append(networks, p)
	}
	for _, ip := range ips {
		if !slices.ContainsFunc(networks, func(p netip.Prefix) bool { return p.Contains(ip.Unmap()) }) {
			return false
		}
	}
	return true
}

// Transport pins the WebSocket handshake to the same validated address, retaining the TLS hostname.
func (c Client) Transport(ctx context.Context) (*http.Transport, error) {
	u, e := url.Parse(c.Base)
	if e != nil || u.Hostname() == "" {
		return nil, errTarget
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	ips, e := net.DefaultResolver.LookupNetIP(ctx, "ip", u.Hostname())
	if e != nil {
		return nil, e
	}
	if !allowed(u.Hostname(), ips) {
		return nil, errTarget
	}
	return &http.Transport{DisableKeepAlives: true, DisableCompression: true, ResponseHeaderTimeout: 8 * time.Second, DialContext: pinnedDialer(u.Host, u.Port(), ips)}, nil
}

// pinnedDialer tries only validated DNS answers, then binds all subsequent requests to the first reachable IP.
func pinnedDialer(host, port string, ips []netip.Addr) func(context.Context, string, string) (net.Conn, error) {
	var mu sync.Mutex
	return func(ctx context.Context, network, address string) (net.Conn, error) {
		if host != address {
			return nil, errTarget
		}
		mu.Lock()
		defer mu.Unlock()
		ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
		defer cancel()
		deadline, _ := ctx.Deadline()
		var err error
		for i, ip := range ips {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			dialer := net.Dialer{Timeout: time.Until(deadline) / time.Duration(len(ips)-i)}
			var conn net.Conn
			conn, err = dialer.DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
			if err == nil {
				ips = ips[i : i+1]
				return conn, nil
			}
		}
		return nil, err
	}
}

// Name accepts ALAS filenames without allowing a path or a template.
func Name(raw string) string {
	n := strings.TrimSuffix(strings.TrimSpace(raw), ".json")
	if n == "." || n == ".." || strings.HasPrefix(n, "template") || strings.ContainsAny(n, "/\\:*?\"<>|") || strings.IndexFunc(n, unicode.IsControl) >= 0 || utf8.RuneCountInString(n) > 120 {
		return ""
	}
	return n
}

// HasPassword reports credential presence without exposing its value.
func (c Client) HasPassword() bool { return c.password != "" }
