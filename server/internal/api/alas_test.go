package api

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

// TestNativeSetup verifies password isolation, redaction and passwordless private deployments.
func TestNativeSetup(t *testing.T) {
	s, db := fixture(t)
	if e := db.Provision(); e != nil {
		t.Fatal(e)
	}
	admin, csrf := adminSession(t, s)
	up := serveALAS(t, testALAS{password: "private 中文", names: []string{"Demo", "../bad", "template-hidden"}})
	defer up.Close()
	other := serveALAS(t, testALAS{password: "private 中文", names: []string{"Other"}})
	defer other.Close()
	anon := serveALAS(t, testALAS{names: []string{"Demo"}})
	defer anon.Close()
	form := serveALAS(t, testALAS{prompt: M{"inputs": []M{{"type": "text", "name": "password"}}}})
	defer form.Close()
	offline := serveALAS(t, testALAS{})
	offline.Close()
	for _, tc := range []struct {
		method, path, data string
		code               int
		want               string
	}{
		{"GET", "", "", 200, `"password_set":false`},
		{"POST", "/check", fmt.Sprintf(`{"base_url":%q}`, up.URL), 200, "password_required"},
		{"POST", "/check", fmt.Sprintf(`{"base_url":%q,"password":"wrong"}`, up.URL), 200, "password_invalid"},
		{"POST", "/check", fmt.Sprintf(`{"base_url":%q}`, form.URL), 200, "protocol_error"},
		{"POST", "/check", fmt.Sprintf(`{"base_url":%q}`, offline.URL), 200, "unreachable"},
		{"PUT", "", fmt.Sprintf(`{"enabled":true,"base_url":%q,"password":"wrong"}`, up.URL), 400, "password_invalid"},
		{"PUT", "", fmt.Sprintf(`{"enabled":true,"base_url":%q,"password":"private 中文"}`, up.URL), 200, `"password_set":true`},
		{"GET", "", "", 200, `"connection_state":"connected"`},
		{"GET", "/configs", "", 200, `"remote_configs":["Demo"]`},
		{"POST", "/check", fmt.Sprintf(`{"base_url":%q}`, other.URL), 200, "password_required"},
		{"PUT", "", fmt.Sprintf(`{"base_url":%q}`, other.URL), 400, ""},
		{"POST", "/check", "{}", 200, `"state":"connected"`},
		{"PUT", "", fmt.Sprintf(`{"base_url":%q,"clear_password":true}`, anon.URL), 200, `"password_set":false`},
		{"GET", "/configs", "", 200, `"remote_configs":["Demo"]`},
	} {
		w := call(s, tc.method, "/api/admin/alas"+tc.path, tc.data, admin, csrf)
		if w.Code != tc.code || !strings.Contains(w.Body.String(), tc.want) || strings.Contains(w.Body.String(), "private") {
			t.Fatal(tc.path, w.Code, w.Body)
		}
		if strings.Contains(db.Setting("alas_password", ""), "private") {
			t.Fatal("password stored in plaintext")
		}
	}
	for suffix, want := range map[string]string{"": "Demo", "?config=missing": "missing"} {
		w := call(s, "GET", "/api/admin/alas"+suffix, "", admin, csrf)
		var result struct {
			Status struct{ Config, Status string }
		}
		if json.Unmarshal(w.Body.Bytes(), &result) != nil || result.Status.Config != want || (result.Status.Status == "idle") != (want == "Demo") {
			t.Fatal("invalid overview selection", w.Body)
		}
	}
	for _, path := range []string{"/alas/embed/", "/alas/embed/proxy/", "/alas/gateway", "/api/admin/alas/runtime-package", "/api/admin/alas/features"} {
		if w := call(s, "GET", path, "", admin, csrf); w.Code != 404 {
			t.Fatal(path, w.Code)
		}
	}
}

// TestConcurrentALASChanges rejects overlapping commands for the same native configuration.
func TestConcurrentALASChanges(t *testing.T) {
	s, db := fixture(t)
	admin, csrf := adminSession(t, s)
	up := serveALAS(t, testALAS{names: []string{"Demo", "Beta"}})
	defer up.Close()
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); err != nil {
		t.Fatal(err)
	}
	v, _ := s.alasSettingsSnapshot()
	err := v.client.Control(t.Context(), "Demo", "stop", func() bool {
		w := call(s, "PUT", "/api/alas/config-fields?config=Demo&task=Alas", `{"changes":{"bad":"no"},"revision":"outdated"}`, admin, csrf)
		if w.Code != 409 {
			t.Errorf("concurrent edit %d", w.Code)
		}
		if err := v.client.Control(t.Context(), "Demo", "stop", nil); err == nil {
			t.Error("second control was accepted")
		}
		if err := v.client.Control(t.Context(), "Beta", "stop", nil); err != nil {
			t.Error(err)
		}
		return true
	})
	if err != nil {
		t.Fatal(err)
	}
}
