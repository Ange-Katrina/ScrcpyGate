package api

import (
	"encoding/json"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/audit"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

// TestHTTPAlerts keeps a redacted route in the audit log and actionable failures in the dashboard.
func TestHTTPAlerts(t *testing.T) {
	s, db := fixture(t)
	sid, key := adminSession(t, s)
	w := call(s, "GET", "/api/admin/geo/simulate?ip=invalid-example", "", sid, key)
	if w.Code != 400 {
		t.Fatal(w.Code)
	}
	call(s, "GET", "/api/admin/unknown", "", sid, key)
	w = call(s, "GET", "/api/admin/alerts", "", sid, key)
	var result M
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &result) != nil || len(result["items"].([]any)) != 1 || strings.Contains(w.Body.String(), "invalid-example") {
		t.Fatal("incorrect alert list")
	}
	row := result["items"].([]any)[0].(M)
	if row["action"] != "http_operation" || row["reason"] != "http_400" || row["target_id"] != "/api/admin/geo/simulate" || row["target_type"] != "route" {
		t.Fatal(row)
	}
	w = call(s, "GET", "/api/admin/dashboard/snapshot", "", sid, key)
	var dashboard M
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &dashboard) != nil {
		t.Fatal(w.Code)
	}
	alert := dashboard["alerts"].(M)["items"].([]any)[0].(M)
	if alert["alertId"] != row["event_id"] || alert["logUrl"] != row["log_url"] || alert["level"] != "warning" {
		t.Fatal("missing dashboard aliases")
	}
	var count int
	if err := db.QueryRow("SELECT count(*) FROM audit_log WHERE reason='http_404'").Scan(&count); err != nil || count != 1 {
		t.Fatal(count, err)
	}
	if !s.events.Barrier(t.Context()) || audit.Verify(t.Context(), db)["ok"] != true {
		t.Fatal("integrity")
	}
}

// TestDashboardAndAudit exercises the admin gate, log barrier, alert resolution and integrity check.
func TestDashboardAndAudit(t *testing.T) {
	s, db := fixture(t)
	sid, key := adminSession(t, s)
	user, _ := addViewer(t, s)
	for _, path := range []string{"dashboard/snapshot", "overview", "overview/alas", "logs", "alerts", "logs/facets"} {
		if w := call(s, "GET", "/api/admin/"+path, "", user, ""); w.Code != 403 {
			t.Fatal(path, w.Code)
		}
	}
	s.events.Write(audit.Event{Action: "mirror_start", User: "viewer", Method: "POST", Status: 403})
	read := func(method, path, payload string) M {
		t.Helper()
		w := call(s, method, "/api/admin/"+path, payload, sid, key)
		var result M
		if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &result) != nil || strings.Contains(w.Body.String(), "password_hash") {
			t.Fatal(path, w.Code, w.Body)
		}
		return result
	}
	doc := read("GET", "dashboard/snapshot?runtime=1", "")
	if doc["updated_at"] == nil || len(doc["users"].([]any)) != 2 || doc["alas"].(M)["enabled"] != false {
		t.Fatal(doc)
	}
	if doc["logging_health"].(M)["format"] != "json" || doc["users"].([]any)[0].(M)["must_change_password"] != float64(0) {
		t.Fatal("dashboard contract")
	}
	logs := read("GET", "logs?category=dev&actor=viewer", "")
	meta := logs["logs"].([]any)[0].(M)["metadata"].(M)
	if meta["http_method"] != "POST" || meta["http_status_code"] != float64(403) {
		t.Fatal("event context", meta)
	}
	if logs["page"].(M)["total"] != float64(1) {
		t.Fatal(logs)
	}
	id := logs["logs"].([]any)[0].(M)["event_id"].(string)
	if read("GET", "logs/"+id, "")["event"].(M)["metadata"] == nil {
		t.Fatal("metadata")
	}
	if read("POST", "alerts/"+id+"/resolve", "{}")["alert"].(M)["handled"] != true {
		t.Fatal("resolve")
	}
	if read("POST", "logs/export", `{"format":"json","actor":"viewer","category":"dev"}`)["exported_count"] != float64(1) {
		t.Fatal("export")
	}
	if out := read("POST", "logs/integrity-check", "{}"); out["ok"] != true {
		t.Fatal(out)
	}
	if _, e := db.Exec("UPDATE audit_log SET detail='edit' WHERE event_id=?", id); e != nil {
		t.Fatal(e)
	}
	if read("POST", "logs/integrity-check", "{}")["error"] != "event_hash_mismatch" {
		t.Fatal("missed changed row")
	}
}

// TestDisabledAlasIsHiddenAndCanBeEnabledDynamically checks workbench visibility and runtime gating.
func TestDisabledAlasIsHiddenAndCanBeEnabledDynamically(t *testing.T) {
	s, db := fixture(t)
	sid, _ := adminSession(t, s)
	var requests atomic.Int32
	runtime := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		if r.URL.Path == "/api/gyre/configs" {
			_, _ = w.Write([]byte(`{"configs":["demo"]}`))
			return
		}
		http.NotFound(w, r)
	}))
	defer runtime.Close()
	if err := db.Provision(); err != nil {
		t.Fatal(err)
	}
	token, err := db.Seal("v1:", "demo-token")
	if err != nil {
		t.Fatal(err)
	}
	if err := db.Save(map[string]string{"alas_base_url": runtime.URL, "alas_token": token}); err != nil {
		t.Fatal(err)
	}

	workbench := call(s, "GET", "/api/workbench/snapshot", "", sid, "")
	var snapshot M
	if workbench.Code != 200 || json.Unmarshal(workbench.Body.Bytes(), &snapshot) != nil || snapshot["alas_enabled"] != false {
		t.Fatal(workbench.Code, workbench.Body)
	}
	if got := call(s, "GET", "/api/admin/overview/alas?runtime=1", "", sid, ""); got.Code != 200 || requests.Load() != 0 {
		t.Fatal(got.Code, requests.Load(), got.Body)
	}

	if err := db.Save(map[string]string{"alas_enabled": "true"}); err != nil {
		t.Fatal(err)
	}
	workbench = call(s, "GET", "/api/workbench/snapshot", "", sid, "")
	if workbench.Code != 200 || json.Unmarshal(workbench.Body.Bytes(), &snapshot) != nil || snapshot["alas_enabled"] != true {
		t.Fatal(workbench.Code, workbench.Body)
	}
	if got := call(s, "GET", "/api/admin/overview/alas?runtime=1", "", sid, ""); got.Code != 200 || requests.Load() == 0 {
		t.Fatal(got.Code, requests.Load(), got.Body)
	}
}
