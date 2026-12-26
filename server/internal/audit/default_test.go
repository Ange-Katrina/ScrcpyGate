package audit

import (
	"testing"

	"github.com/Ange-Katrina/ScrcpyGate/server/internal/storage"
)

// TestAccessDetailsDefaultOff preserves important audit events and supports explicit detail collection.
func TestAccessDetailsDefaultOff(t *testing.T) {
	s, err := storage.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	if got := s.Setting("access_log_enabled", ""); got != "false" {
		t.Fatalf("new store access detail default = %q, want false", got)
	}
	log := Start(s)
	log.Write(Event{Route: "/api/devices", Method: "GET", Status: 200})
	log.Write(Event{Action: "device_permission_update", Route: "/api/admin/devices", Method: "PUT", Status: 403})
	log.Close()
	var accessCount, auditCount int
	if err := s.QueryRow("SELECT (SELECT count(*) FROM access_records),(SELECT event_count FROM audit_integrity_state)").Scan(&accessCount, &auditCount); err != nil {
		t.Fatal(err)
	}
	if accessCount != 0 || auditCount != 1 {
		t.Fatalf("default-off counts access=%d audit=%d, want access=0 audit=1", accessCount, auditCount)
	}
	if err := s.Save(map[string]string{"access_log_enabled": "true"}); err != nil {
		t.Fatal(err)
	}
	log = Start(s)
	log.Write(Event{Route: "/api/devices", Method: "GET", Status: 200})
	log.Close()
	if err := s.QueryRow("SELECT count(*) FROM access_records").Scan(&accessCount); err != nil || accessCount != 1 {
		t.Fatalf("opt-in access count = %d, err=%v, want 1", accessCount, err)
	}
}
