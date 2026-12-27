package api

import (
	"net/http/httptest"
	"strings"
	"testing"
)

// TestFirstLogin only accepts an intentional same-origin setup on an empty site.
func TestFirstLogin(t *testing.T) {
	s, db := fixture(t)
	if _, err := db.Exec("DELETE FROM users"); err != nil {
		t.Fatal(err)
	}
	status := func() string { return call(s, "GET", "/api/auth/challenge?status=1", "", "", "").Body.String() }
	if !strings.Contains(status(), `"setup_required":true`) {
		t.Fatal(status())
	}
	const path = "/api/auth/login"
	const create = `{"username":"admin","password":"chosen-for-first-login","confirm_password":"chosen-for-first-login"}`
	for _, origin := range []string{"", "https://untrusted.test"} {
		r := httptest.NewRequest("POST", "http://localhost"+path, strings.NewReader(create))
		r.Header.Set("Origin", origin)
		r.Header.Set("Content-Type", "application/json")
		w := httptest.NewRecorder()
		s.ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal(origin, w.Code, w.Body)
		}
	}
	for _, bad := range []string{
		strings.Replace(create, "admin", "other", 1),
		strings.Replace(create, "chosen-for-first-login", "different", 1),
		strings.ReplaceAll(create, "chosen-for-first-login", "123"),
		`{"username":"admin","password":"chosen-for-first-login"}`,
	} {
		w := call(s, "POST", path, bad, "", "")
		if w.Code < 400 || w.Code >= 500 || !strings.Contains(status(), `"setup_required":true`) {
			t.Fatal(w.Code, w.Body)
		}
	}
	w := call(s, "POST", path, create, "", "")
	if w.Code != 200 || !strings.Contains(w.Body.String(), `"must_change_password":false`) || len(w.Result().Cookies()) != 1 {
		t.Fatal(w.Code, w.Body)
	}
	if me := call(s, "GET", "/api/me", "", w.Result().Cookies()[0].Value, ""); me.Code != 200 || !strings.Contains(me.Body.String(), `"is_admin":true`) {
		t.Fatal(me.Code, me.Body)
	}
	if !strings.Contains(status(), `"setup_required":false`) {
		t.Fatal(status())
	}
	if w = call(s, "POST", path, strings.ReplaceAll(create, "chosen-for-first-login", "another-password"), "", ""); w.Code != 409 || len(w.Result().Cookies()) != 0 {
		t.Fatal(w.Code, w.Body)
	}
	if w = call(s, "POST", path, `{"username":"admin","password":"chosen-for-first-login"}`, "", ""); w.Code != 200 {
		t.Fatal(w.Code, w.Body)
	}
}
