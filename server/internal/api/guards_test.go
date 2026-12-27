package api

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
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

// TestDeferredGuards checks grace cancellation and keeps ordinary idle tasks untouched.
func TestDeferredGuards(t *testing.T) {
	s, db := fixture(t)
	if e := db.Provision(); e != nil {
		t.Fatal(e)
	}
	sid, key := addViewer(t, s)
	sql := func(q string) {
		t.Helper()
		if _, e := db.Exec(q); e != nil {
			t.Fatal(e)
		}
	}
	sql(`INSERT INTO devices(id,name,address,created_at) VALUES ('d','Demo','device','today');
 INSERT INTO user_devices(username,device_id,can_view,can_control) VALUES('viewer','d',1,0);
 INSERT INTO user_alas_configs(username,config_name,config_key,device_id,can_run,updated_at) VALUES ('viewer','Demo','demo','d',1,0);`)
	var restarts atomic.Int32
	up := serveALAS(t, testALAS{password: "demo-value", names: []string{"Demo"},
		state: func(string) bool { return false }, action: func(name, op string) bool {
			if op == "start" {
				restarts.Add(1)
			}
			return true
		}})
	defer up.Close()
	token, e := db.Seal("a1:", "demo-value")
	if e != nil {
		t.Fatal(e)
	}
	if e = db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL, "alas_password": token}); e != nil {
		t.Fatal(e)
	}
	if w := call(s, "PUT", "/api/alas/exit-guard", `{"enabled":true}`, sid, key); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	ctx := context.Background()
	p := &page{user: "viewer", revoked: make(chan struct{})}
	now := time.Now()
	s.live.register(p)
	s.live.unregister(p)
	s.runExits(ctx, now.Add(time.Second))
	s.live.register(p)
	s.runExits(ctx, now.Add(2*time.Minute))
	if restarts.Load() != 0 {
		t.Fatal("reconnect ignored")
	}
	s.live.unregister(p)
	s.runExits(ctx, now.Add(3*time.Minute))
	s.live.register(p)
	s.live.unregister(p)
	s.runExits(ctx, now.Add(4*time.Minute))
	if restarts.Load() != 0 {
		t.Fatal("ordinary idle task restarted", restarts.Load())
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
