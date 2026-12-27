package storage

import (
	"strings"
	"testing"
)

// TestSQLiteCompatibilityRoundTrip verifies retained credential and session formats.
func TestSQLiteCompatibilityRoundTrip(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("ALAS_TOKEN_ENCRYPTION_KEY", strings.Repeat("1a", 32))
	db, e := Open(dir)
	if e != nil {
		t.Fatal(e)
	}
	defer db.Close()
	if _, e = db.InitAdmin("admin-reference-test"); e != nil {
		t.Fatal(e)
	}
	if e = db.Provision(); e != nil {
		t.Fatal(e)
	}
	if db.Setting("alas_password", "") != "" {
		t.Fatal("legacy token used as WebUI password")
	}
	value, e := db.Seal("p1:", "test")
	if e != nil {
		t.Fatal(e)
	}
	if e = db.Save(map[string]string{"push_onepush_config": value}); e != nil {
		t.Fatal(e)
	}
	if value, e = db.Unseal("p1:", db.Setting("push_onepush_config", "")); e != nil || value != "test" {
		t.Fatal(e)
	}
}

// TestAuditHead ensures an empty store has a valid audit chain before the first write.
func TestAuditHead(t *testing.T) {
	db, e := Open(t.TempDir())
	if e != nil {
		t.Fatal(e)
	}
	defer db.Close()
	var n int
	if e = db.QueryRow("select event_count from audit_integrity_state where singleton=1").Scan(&n); e != nil || n != 0 {
		t.Fatal(e)
	}
}
