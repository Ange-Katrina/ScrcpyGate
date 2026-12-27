package api

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
)

// TestQualityAndWorkbench rejects custom tuning and repairs a disabled saved preset.
func TestQualityAndWorkbench(t *testing.T) {
	s, db := fixture(t)
	admin, key := adminSession(t, s)
	sid, csrf := addViewer(t, s)
	const prefs = "/api/video/preferences"
	for _, p := range []string{`{"profile":"emergency"}`, `{"profile":"sharp","max_size":900}`, `{"profile":"custom"}`} {
		if w := call(s, "PUT", prefs, p, sid, csrf); w.Code != 400 {
			t.Fatal(w.Code, w.Body)
		}
	}
	if w := call(s, "PUT", prefs, `{"profile":"sharp"}`, sid, csrf); w.Code != 200 || !strings.Contains(w.Body.String(), `"max_size":1920`) {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "PUT", "/api/admin/video", `{"enabled_presets":["smooth","balanced"],"default_preset_id":"smooth","max_size_limit":1280}`, admin, key); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "GET", prefs, "", sid, ""); w.Code != 200 || !strings.Contains(w.Body.String(), `"effective_preset_id":"smooth"`) || !strings.Contains(w.Body.String(), "saved_preference_unavailable") {
		t.Fatal(w.Code, w.Body)
	}
	if err := db.Save(map[string]string{"alas_password": "a1:sample-private", "push_onepush_config": "p1:sample-private"}); err != nil {
		t.Fatal(err)
	}
	if w := call(s, "GET", "/api/admin/video", "", admin, ""); w.Code != 200 || strings.Contains(w.Body.String(), "device_public_salt") || strings.Contains(w.Body.String(), "sample-private") || strings.Contains(w.Body.String(), "alas_password") || strings.Contains(w.Body.String(), `"settings":`) {
		t.Fatal(w.Code, w.Body)
	}
	if e := db.Save(map[string]string{"workbench_alas_visible": "false"}); e != nil {
		t.Fatal(e)
	}
	w := call(s, "GET", "/api/workbench/snapshot", "", sid, "")
	var data M
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &data) != nil || data["workbench_alas_visible"] != false || data["workbench_features"] == nil || data["quality"] == nil || data["devices"] == nil {
		t.Fatal(w.Code, w.Body)
	}
}

// TestWorkbenchSettings isolates per-role changes and rejects unrecognized menu items.
func TestWorkbenchSettings(t *testing.T) {
	s, _ := fixture(t)
	admin, key := adminSession(t, s)
	sid, _ := addViewer(t, s)
	const path = "/api/admin/workbench"
	if w := call(s, "PUT", path, `{"layout":{"user":{"level1":["unknown"],"level2":[]}}}`, admin, key); w.Code != 400 {
		t.Fatal(w.Code)
	}
	if w := call(s, "PUT", path, `{"features":{"user":{"status":false}},"layout":{"user":{"level1":["watch"],"level2":["keyboard"]}}}`, admin, key); w.Code != 200 {
		t.Fatal(w.Code)
	}
	check := func(user string, enabled bool) {
		w := call(s, "GET", "/api/workbench/snapshot", "", user, "")
		var data M
		if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &data) != nil {
			t.Fatal(w.Code, w.Body)
		}
		flags := data["workbench_features"].(M)
		layout := data["workbench_layout"].(M)
		primary := layout["level1"].([]any)
		if flags["status"] != enabled || flags["nav"] != enabled || slices.Contains(primary, "nav") != enabled ||
			!slices.Contains(primary, "@alas") || !slices.Contains(primary, "rotate") || slices.Contains(layout["level2"].([]any), "nav") {
			t.Fatal("unexpected navigation", flags["nav"], layout)
		}
	}
	check(sid, false)
	check(admin, true)
	if w := call(s, "POST", path+"/reset", "{}", admin, key); w.Code != 200 {
		t.Fatal(w.Code)
	}
	check(sid, true)
	// Old layouts explicitly placed navigation in More. Preserve that choice on the primary bar.
	if w := call(s, "PUT", path, `{"layout":{"admin":{"level1":["watch"],"level2":["nav","nav"]}}}`, admin, key); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
	check(admin, true)
}

// TestQualityTimers exposes only timers used by the live viewer and control loops.
func TestQualityTimers(t *testing.T) {
	s, _ := fixture(t)
	sid, key := adminSession(t, s)
	for _, name := range []string{"unwatched_seconds", "disconnect_seconds", "auto_stop_minutes"} {
		w := call(s, "PUT", "/api/admin/video", "{\""+name+"\":30}", sid, key)
		if w.Code != 400 {
			t.Fatalf("unused timer %s accepted: %d", name, w.Code)
		}
	}
	w := call(s, "PUT", "/api/admin/video", `{"max_session_minutes":90,"control_idle_minutes":7}`, sid, key)
	var data M
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &data) != nil || data["max_session_minutes"] != float64(90) || data["control_idle_minutes"] != float64(7) || data["settings"] != nil {
		t.Fatal("unexpected timer response", w.Code)
	}
}
