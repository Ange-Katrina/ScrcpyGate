package api

import (
	"strings"
	"testing"
)

// adminSession signs into a fresh database without accessing the live instance.
func adminSession(t *testing.T, s *Server) (string, string) {
	t.Helper()
	sid, _, e := s.guard.Login(s.cfg, "admin", "demo-login-password", "ip", "", "", "", false)
	if e != nil {
		t.Fatal(e)
	}
	u, e := s.guard.Session(sid)
	if e != nil {
		t.Fatal(e)
	}
	return sid, u.CSRF
}

// TestPushAdmin ensures masked credentials and queued private fields never reach diagnostics.
func TestPushAdmin(t *testing.T) {
	s, db := fixture(t)
	if e := db.Provision(); e != nil {
		t.Fatal(e)
	}
	sid, csrf := adminSession(t, s)
	const base = "/api/admin/push"
	for _, tc := range []struct {
		method, path, data string
		code               int
		contains           string
	}{
		{"GET", "", "", 200, `"configured":false`},
		{"POST", "/test", `{"qq":"12345"}`, 409, ""},
		{"POST", "/test", `{"qq":"invalid"}`, 409, ""},
		{"PUT", "", `{"url":"file:///x"}`, 400, ""},
		{"PUT", "", `{"enabled":true,"url":"https://localhost/hidden-key","token":"hidden-key","headers":{"Authorization":"hidden-key"},"template":{"test":"hidden-key"}}`, 200, `"headers_set":true`},
		{"PUT", "", `{"enabled":false}`, 200, `"token_set":true`},
		{"GET", "", "", 200, `"endpoint_host":"localhost"`},
		{"GET", "/deliveries", "", 200, `"items":[]`},
	} {
		w := call(s, tc.method, base+tc.path, tc.data, sid, csrf)
		if w.Code != tc.code || !strings.Contains(w.Body.String(), tc.contains) || strings.Contains(w.Body.String(), "hidden-key") {
			t.Fatal(tc.path, w.Code, w.Body)
		}
	}
	providers := strings.Fields("bark custom gocqhttp dingtalk discord pushplus pushdeer qmsg serverchan serverchanturbo smtp telegram wechatworkapp wechatworkbot lark gotify ntfy wpush")
	for _, provider := range providers {
		params := "{}"
		if provider == "smtp" {
			params = `{"ssl":true}`
		}
		data := `{"provider":"` + provider + `","url":"https://example.com/hide-this","params":` + params + `}`
		w := call(s, "PUT", base, data, sid, csrf)
		if w.Code != 200 || strings.Contains(w.Body.String(), "hide-this") {
			t.Fatalf("provider %s: %d %s", provider, w.Code, w.Body)
		}
	}
	w := call(s, "PUT", base, `{"provider":"ntfy","params":{"url":"https://example.com/hide-this","token":"hide-this","topic":"demo"}}`, sid, csrf)
	if w.Code != 200 || strings.Contains(w.Body.String(), "hide-this") {
		t.Fatal(w.Code, w.Body)
	}
	// Changing a service host must not silently reuse the old host's credentials.
	w = call(s, "PUT", base, `{"provider":"ntfy","params":{"url":"https://other.example/","topic":"demo"}}`, sid, csrf)
	if w.Code != 200 || strings.Contains(w.Body.String(), `"token":true`) {
		t.Fatal("credential crossed endpoints", w.Code)
	}
	if _, e := db.Exec("INSERT INTO push_deliveries(event_key,username,event,data_json,created_at) VALUES ('hidden-key','admin','device_offline','{}',1)"); e != nil {
		t.Fatal(e)
	}
	w = call(s, "GET", base+"/deliveries", "", sid, "")
	if w.Code != 200 || !strings.Contains(w.Body.String(), "device_offline") || strings.Contains(w.Body.String(), "hidden-key") {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "PUT", base, "{}", sid, ""); w.Code != 400 {
		t.Fatal(w.Code)
	}
	if _, e := db.Exec("UPDATE users SET role='user'"); e != nil {
		t.Fatal(e)
	}
	if w := call(s, "GET", base, "", sid, ""); w.Code != 403 {
		t.Fatal(w.Code)
	}
}
