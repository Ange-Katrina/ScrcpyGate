package api

import (
	"encoding/json"
	"strings"
	"sync/atomic"
	"testing"
)

// TestNativeMatchesAndFields verifies exact address matching, manual grant preservation and field scoping.
func TestNativeMatchesAndFields(t *testing.T) {
	s, db := fixture(t)
	admin, key := adminSession(t, s)
	user, k := addViewer(t, s)
	if e := db.Provision(); e != nil {
		t.Fatal(e)
	}
	var restarts atomic.Int32
	up := serveALAS(t, testALAS{password: "test-runtime", names: []string{"Demo", "Loop"},
		action: func(name, op string) bool {
			if name == "Demo" && op == "start" {
				restarts.Add(1)
			}
			return true
		}})
	defer up.Close()
	token, e := db.Seal("a1:", "test-runtime")
	if e != nil {
		t.Fatal(e)
	}
	if e = db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL, "alas_password": token}); e != nil {
		t.Fatal(e)
	}
	if _, e = db.Exec("INSERT INTO devices(id,name,address,created_at) VALUES('raw-id','desk','HOST.test:5555','')"); e != nil {
		t.Fatal(e)
	}
	for i := 0; i < 2; i++ {
		w := call(s, "POST", "/api/admin/alas/auto-bind", "{}", admin, key)
		var result M
		if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &result) != nil || result["ok"] != true || len(result["created"].([]any)) != 1-i || !strings.Contains(w.Body.String(), "loopback") || strings.Contains(w.Body.String(), "raw-id") {
			t.Fatal(w.Code, w.Body)
		}
	}
	device := db.PublicID("raw-id")
	if code, e := s.saveGrant(grant{User: "viewer", Name: "Demo", Device: &device, View: true}); code != 200 {
		t.Fatal(code, e)
	}
	// One overview should supply the permission editor without a second device grid request.
	var overview struct {
		Devices []struct {
			ID    string `json:"device_id"`
			State string `json:"adb_state"`
		}
		Users []struct {
			Username string
			Devices  []string `json:"device_ids"`
		}
	}
	w := call(s, "GET", "/api/admin/alas", "", admin, key)
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &overview) != nil || len(overview.Devices) != 1 || overview.Devices[0].ID != device || overview.Devices[0].State == "" || strings.Contains(w.Body.String(), "raw-id") {
		t.Fatal("overview device projection", w.Code)
	}
	if len(overview.Users) != 2 || overview.Users[1].Username != "viewer" || len(overview.Users[1].Devices) != 1 || overview.Users[1].Devices[0] != device {
		t.Fatal("missing device grants", overview.Users)
	}
	path := "/api/alas/config-fields"
	query := "?device_id=" + device + "&config=Demo"
	if w := call(s, "GET", path+query, "", user, k); w.Code != 200 || strings.Contains(w.Body.String(), "private-field") || !strings.Contains(w.Body.String(), "Main_Scheduler_Enable") {
		t.Fatal(w.Code, w.Body)
	}
	data := `{"revision":"r","changes":{"task":true}}`
	if w := call(s, "PUT", path+query, data, user, k); w.Code != 403 {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "GET", path+query+"&task=Alas", "", user, k); w.Code != 400 {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "GET", path+"?device_id="+device+"&config=Loop", "", user, k); w.Code != 403 {
		t.Fatal(w.Code)
	}
	if w := call(s, "PUT", path+query+"&task=Main", data, admin, key); w.Code != 409 {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "GET", path+query+"&config=Loop", "", user, k); w.Code != 400 {
		t.Fatal(w.Code, w.Body)
	}
	if restarts.Load() != 0 {
		t.Fatal("did not start a task while assigning a binding", restarts.Load())
	}
}

// TestConfirmedALASFailureLimitsRestartReasons excludes normal and uncertain states from recovery.
func TestConfirmedALASFailureLimitsRestartReasons(t *testing.T) {
	for state, want := range map[string]bool{
		"error": true, "crashed": true, "failed": true, "startup_failed": true,
		"idle": false, "stopped": false, "disconnected": false, "unreachable": false,
		"unknown": false, "": false,
	} {
		if got := confirmedALASFailure(state); got != want {
			t.Errorf("confirmedALASFailure(%q) = %v, want %v", state, got, want)
		}
	}
}
