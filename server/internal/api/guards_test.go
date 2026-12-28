package api

import (
	"encoding/json"
	"net/http/httptest"
	"sync/atomic"
	"testing"
)

// TestALASGuardPreferencePersistsOptOut checks that running status discovery cannot undo an administrator's choice.
func TestALASGuardPreferencePersistsOptOut(t *testing.T) {
	s, db := fixture(t)
	admin, csrf := adminSession(t, s)
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": "http://127.0.0.1:22267"}); err != nil {
		t.Fatal(err)
	}
	request := func(enabled bool) *httptest.ResponseRecorder {
		t.Helper()
		body, err := json.Marshal(M{"config": "Demo", "enabled": enabled})
		if err != nil {
			t.Fatal(err)
		}
		return call(s, "PUT", "/api/admin/alas/guard", string(body), admin, csrf)
	}
	if response := request(false); response.Code != 200 {
		t.Fatal(response.Code, response.Body)
	}
	v, err := s.alasSettingsSnapshot()
	if err != nil {
		t.Fatal(err)
	}
	s.armALASGuard(v, "Demo", "admin")
	if s.alasGuardEnabled(v, "Demo") {
		t.Fatal("running status discovery re-enabled a disabled guard")
	}
	if response := request(true); response.Code != 200 || !s.alasGuardEnabled(v, "Demo") {
		t.Fatal(response.Code, response.Body)
	}
}

// TestExitGuardRouteRemoved confirms callers can no longer enable exit checks.
func TestExitGuardRouteRemoved(t *testing.T) {
	s, _ := fixture(t)
	sid, csrf := adminSession(t, s)
	for _, method := range []string{"GET", "PUT"} {
		if w := call(s, method, "/api/alas/exit-guard", `{"enabled":true}`, sid, csrf); w.Code != 404 {
			t.Fatalf("%s route returned %d: %s", method, w.Code, w.Body)
		}
	}
}

// TestALASGuardRetriesOnlyOnceInsideBackoff persists bounded recovery across checks.
func TestALASGuardRetriesOnlyOnceInsideBackoff(t *testing.T) {
	s, db := fixture(t)
	var starts atomic.Int32
	up := serveALAS(t, testALAS{names: []string{"Demo"}, warning: true, action: func(_, action string) bool {
		if action == "start" {
			starts.Add(1)
		}
		return true
	}})
	defer up.Close()
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); err != nil {
		t.Fatal(err)
	}
	v, err := s.alasSettingsSnapshot()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO alas_instance_guards(config_key,config_name,client_key,owner,enabled,attempts,next_attempt_at,updated_at)
VALUES('demo','Demo',?,'admin',1,0,0,unixepoch())`, alasClientFingerprint(v)); err != nil {
		t.Fatal(err)
	}
	other := v
	other.client.Base = "http://127.0.0.1:22268"
	if s.recoverALASGuard(t.Context(), other, "Demo", "error", nil) || starts.Load() != 0 {
		t.Fatal("guard crossed ALAS endpoints", starts.Load())
	}
	if !s.recoverALASGuard(t.Context(), v, "Demo", "error", nil) || starts.Load() != 1 {
		t.Fatal("confirmed failure did not restart", starts.Load())
	}
	if s.recoverALASGuard(t.Context(), v, "Demo", "error", nil) || starts.Load() != 1 {
		t.Fatal("guard retried before backoff", starts.Load())
	}
}
