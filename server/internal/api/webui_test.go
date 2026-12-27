package api

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// TestWebUI exercises the same isolated page and one-use socket as a browser.
func TestWebUI(t *testing.T) {
	s, db := fixture(t)
	admin, _ := adminSession(t, s)
	user, _ := addViewer(t, s)
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Cookie")+r.Header.Get("Authorization")+r.Header.Get("Sec-WebSocket-Protocol") != "" {
			t.Error("gateway credential leaked")
		}
		w.Header().Set("Set-Cookie", "bad=value")
		switch r.URL.RequestURI() {
		case "/?app=manage", "/?app=index":
			io.WriteString(w, `<html><head><script src="pywebio_static/js/base.js"></script></head><body>ALAS</body></html>`)
		case "/pywebio_static/js/base.js":
			io.WriteString(w, "test")
		case "/?app=manage&session=NEW":
			c, err := websocket.Accept(w, r, nil)
			if err != nil {
				t.Error(err)
				return
			}
			defer c.CloseNow()
			typ, message, err := c.Read(r.Context())
			if err == nil {
				_ = c.Write(r.Context(), typ, message)
				_, _, _ = c.Read(r.Context())
			}
		default:
			t.Errorf("unexpected path %s", r.URL.RequestURI())
			http.NotFound(w, r)
		}
	}))
	defer up.Close()
	if e := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); e != nil {
		t.Fatal(e)
	}
	const path = "/api/admin/alas/webui/"
	for _, tt := range []struct {
		cookie, query string
		status        int
	}{{"", "", 401}, {user, "", 403}, {admin, "?app=bad", 400}, {admin, "?pywebio_api=https://example.org", 400}} {
		if w := call(s, "GET", path+tt.query, "", tt.cookie, ""); w.Code != tt.status {
			t.Fatalf("page %s: %d", tt.query, w.Code)
		}
	}
	// A cross-site navigation renders only the inert retry document, even without a cookie.
	nav := httptest.NewRequest("GET", "http://localhost"+path+"?app=manage", nil)
	nav.Header.Set("Sec-Fetch-Site", "cross-site")
	nav.Header.Set("Sec-Fetch-Mode", "navigate")
	retry := httptest.NewRecorder()
	s.ServeHTTP(retry, nav)
	if retry.Code != 200 || !strings.Contains(retry.Body.String(), `http-equiv="refresh"`) || strings.Contains(retry.Body.String(), "sg-alas") {
		t.Fatal("unsafe navigation", retry.Code)
	}
	if err := db.Save(map[string]string{"alas_hidden_webui_menus": "Main Update AddAlas"}); err != nil {
		t.Fatal(err)
	}
	rendered := call(s, "GET", path, "", admin, "").Body.String()
	if !strings.Contains(rendered, "--menu-Main--") || strings.Contains(rendered, "--menu-Main2--") ||
		!strings.Contains(rendered, `--menu-Update--"]>button{display:none!important}`) || !strings.Contains(rendered, "--aside-AddAlas--") {
		t.Fatal("missing or imprecise WebUI menu selectors")
	}
	server := httptest.NewServer(s)
	defer server.Close()
	req, _ := http.NewRequest("GET", server.URL+path+"?app=manage", nil)
	req.AddCookie(&http.Cookie{Name: "wsid", Value: admin})
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(resp.Body)
	html := string(data)
	csp := resp.Header.Get("Content-Security-Policy")
	if resp.StatusCode != 200 || resp.Header.Get("Set-Cookie") != "" || !strings.Contains(csp, "sandbox allow-scripts") || strings.Contains(csp, "allow-same-origin") || !strings.Contains(html, "base64,dGVzdA==") || strings.Contains(html, admin) || strings.Contains(html, "--menu-Main--") {
		t.Fatal("WebUI isolation", resp.StatusCode, csp)
	}
	ticket := regexp.MustCompile(`"sg-alas","([a-zA-Z0-9_-]+)"`).FindStringSubmatch(html)
	if ticket == nil {
		t.Fatal("missing socket ticket")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	addr := "ws" + strings.TrimPrefix(server.URL, "http") + path + "socket"
	opts := &websocket.DialOptions{Subprotocols: []string{"sg-alas", ticket[1]}, HTTPHeader: http.Header{"Origin": {"null"}}}
	c, _, err := websocket.Dial(ctx, addr, opts)
	if err != nil {
		t.Fatal(err)
	}
	defer c.CloseNow()
	if err = c.Write(ctx, websocket.MessageBinary, []byte("upload")); err != nil {
		t.Fatal(err)
	}
	if kind, msg, err := c.Read(ctx); err != nil || kind != websocket.MessageBinary || string(msg) != "upload" {
		t.Fatal("binary", err)
	}
	if reused, _, err := websocket.Dial(ctx, addr, opts); err == nil {
		reused.CloseNow()
		t.Fatal("ticket was reusable")
	}
	if s.live.revokeIP("127.0.0.1") != 1 {
		t.Fatal("WebUI not revoked")
	}
	if _, _, err := c.Read(ctx); err == nil || ctx.Err() != nil {
		t.Fatal("expected prompt disconnect", err)
	}
}
