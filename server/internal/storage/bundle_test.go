package storage

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

// TestBundleFirstBoot exercises the same transaction for generated and supplied passwords.
func TestBundleFirstBoot(t *testing.T) {
	dir := t.TempDir()
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	path := filepath.Join(dir, "link", "config.json")
	t.Setenv("SCRCPYGATE_BUNDLE_CONFIG", path)
	if err = s.Provision(); err != nil {
		t.Fatal(err)
	}
	if _, err = s.InitAdmin("", true); err == nil {
		t.Fatal("missing shared volume should roll back admin creation")
	}
	if err = os.Mkdir(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if _, err = s.InitAdmin("", true); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var config map[string]string
	if err = json.Unmarshal(data, &config); err != nil {
		t.Fatal(err)
	}
	sealed := s.Setting("alas_token", "")
	token, err := s.Unseal("v1:", sealed)
	if err != nil || len(token) < 32 || token != config["api_token"] || token == sealed {
		t.Fatal("invalid companion token")
	}
	if s.Setting("alas_enabled", "") != "true" || s.Setting("alas_base_url", "") != "http://alas:22267" {
		t.Fatal("missing companion")
	}
	var n int
	err = s.QueryRow(`SELECT count(*) FROM user_alas_configs a JOIN user_devices u USING(username, device_id)
        JOIN devices d ON d.id=u.device_id WHERE username='admin' AND config_name='alas' AND config_key='alas'
        AND is_default AND can_view AND can_control AND can_edit AND can_run AND enabled AND address='redroid:5555'`).Scan(&n)
	if err != nil || n != 1 {
		t.Fatal(n, err)
	}
	if _, err = s.Exec("DELETE FROM devices; UPDATE settings SET value='false' WHERE key='alas_enabled'"); err != nil {
		t.Fatal(err)
	}
	if _, err = s.InitAdmin("", true); err != nil {
		t.Fatal(err)
	}
	if err = s.QueryRow("SELECT count(*) FROM devices").Scan(&n); err != nil || n != 0 || s.Setting("alas_enabled", "") != "false" || s.Setting("alas_token", "") != sealed {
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
	t.Setenv("SCRCPYGATE_BUNDLE_CONFIG", "")
	if _, err = s.InitAdmin("standalone-password", false); err != nil {
		t.Fatal(err)
	}
	t.Setenv("SCRCPYGATE_BUNDLE_CONFIG", filepath.Join(s.Dir, "config.json"))
	if _, err = s.InitAdmin("", true); err != nil || s.Setting("alas_enabled", "") != "false" || s.Setting("alas_token", "") != "" {
		t.Fatal("existing settings changed", err)
	}
}
