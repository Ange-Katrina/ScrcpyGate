package storage

import (
	"testing"
)

// TestBundleFirstBoot exercises the first-login transaction and preserves later operator changes.
func TestBundleFirstBoot(t *testing.T) {
	dir := t.TempDir()
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	t.Setenv("SCRCPYGATE_FULL", "true")
	if _, err = s.InitAdmin("bundle-password"); err != nil {
		t.Fatal(err)
	}
	if s.Setting("alas_password", "") != "" {
		t.Fatal("unexpected credential")
	}
	if s.Setting("alas_enabled", "") != "true" || s.Setting("alas_base_url", "") != "http://alas:22267" {
		t.Fatal("missing native ALAS")
	}
	var n int
	err = s.QueryRow(`SELECT count(*) FROM user_alas_configs a JOIN user_devices u USING(username, device_id)
        JOIN devices d ON d.id=u.device_id WHERE username='admin' AND config_name='alas' AND config_key='alas'
        AND is_default AND can_view AND can_control AND can_edit AND can_run AND enabled AND address='redroid:5555'
        AND name='ReDroid 01' AND lower(name)<>lower(d.id)`).Scan(&n)
	if err != nil || n != 1 {
		t.Fatal(n, err)
	}
	if _, err = s.Exec("DELETE FROM devices; UPDATE settings SET value='false' WHERE key='alas_enabled'"); err != nil {
		t.Fatal(err)
	}
	if _, err = s.InitAdmin("bundle-password"); err != nil {
		t.Fatal(err)
	}
	if err = s.QueryRow("SELECT count(*) FROM devices").Scan(&n); err != nil || n != 0 || s.Setting("alas_enabled", "") != "false" {
		t.Fatal("reset operator changes")
	}
}

// TestExistingAdminSkipsBundle keeps an existing standalone database intact.
func TestExistingAdminSkipsBundle(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	t.Setenv("SCRCPYGATE_FULL", "")
	if _, err = s.InitAdmin("standalone-password"); err != nil {
		t.Fatal(err)
	}
	t.Setenv("SCRCPYGATE_FULL", "true")
	if _, err = s.InitAdmin("bundle-password"); err != nil || s.Setting("alas_enabled", "") != "false" || s.Setting("alas_password", "") != "" {
		t.Fatal("existing settings changed", err)
	}
}

// TestSetupRace uses two database handles, as when two processes submit together.
func TestSetupRace(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("SCRCPYGATE_FULL", "true")
	results := make(chan bool, 2)
	for _, pwd := range []string{"first-password", "second-password"} {
		db, err := Open(dir)
		if err != nil {
			t.Fatal(err)
		}
		defer db.Close()
		go func() {
			ok, err := db.InitAdmin(pwd)
			if err != nil {
				t.Error(err)
			}
			results <- ok
		}()
	}
	if <-results == <-results {
		t.Fatal("expected one administrator")
	}
}

// TestSetupRollback keeps a failed bundle from consuming the first login.
func TestSetupRollback(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	t.Setenv("SCRCPYGATE_FULL", "true")
	if _, err = s.Exec("DROP TABLE user_alas_configs"); err != nil {
		t.Fatal(err)
	}
	if ok, err := s.InitAdmin("bundle-password"); ok || err == nil {
		t.Fatal("bundle failure ignored")
	}
	if empty, err := s.SetupRequired(); err != nil || !empty {
		t.Fatal("partially initialized administrator", err)
	}
	if _, err = s.Exec("INSERT INTO users(username,password_hash,role,created_at) VALUES('existing','unused','user','today')"); err != nil {
		t.Fatal(err)
	}
	if ok, err := s.InitAdmin("another-password"); ok || err != nil {
		t.Fatal("existing non-admin account allowed setup", err)
	}
}
