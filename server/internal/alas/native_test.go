package alas

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

// TestLiveNative requires a disposable ALAS with alpha and beta pointing at unused local ADB ports.
func TestLiveNative(t *testing.T) {
	base := os.Getenv("SG_ALAS_LAB")
	if base == "" {
		t.Skip("set SG_ALAS_LAB only for an isolated test server")
	}
	c, e := NewClient(base, os.Getenv("SG_ALAS_LAB_PASSWORD"))
	if e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 40*time.Second)
	defer cancel()
	names, ok := c.Discover(ctx)
	if ok != nil || !slices.Contains(names, "alpha") || !slices.Contains(names, "beta") {
		t.Fatal("catalog", names, ok)
	}

	wrong, _ := NewClient(base, "wrong")
	if _, err := wrong.Discover(ctx); !errors.Is(err, ErrPassword) {
		t.Fatal("bad password accepted", err)
	}
	if _, err := c.open(ctx, "missing"); err == nil {
		t.Fatal("unknown name accepted")
	}
	const key = "Alas_Optimization_ScreenshotInterval"
	read := func(n string) Page {
		p, e := c.Fields(ctx, n, "Alas", true)
		if e != nil {
			t.Fatal(n, e)
		}
		return p
	}
	alpha, beta := read("alpha"), read("beta")
	if alpha.Value(key) != 0.3 || beta.Value(key) != 0.3 {
		t.Fatal("unexpected test configuration")
	}
	if _, e = c.Edit(ctx, "alpha", "Alas", true, alpha.Revision, key, 0.25, nil); e != nil {
		t.Fatal(e)
	}
	changed := read("alpha")
	if changed.Value(key) != 0.25 || read("beta").Value(key) != 0.3 {
		t.Fatal("wrong target")
	}
	if _, e = c.Edit(ctx, "alpha", "Alas", true, alpha.Revision, key, 0.23, nil); !errors.Is(e, ErrConflict) {
		t.Fatal("stale write", e)
	}
	if _, e = c.Edit(ctx, "alpha", "Alas", true, changed.Revision, key, 0.3, nil); e != nil {
		t.Fatal(e)
	}
	if read("alpha").Value(key) != 0.3 {
		t.Fatal("restore failed")
	}
	first, e := c.open(ctx, "alpha")
	if e != nil {
		t.Fatal(e)
	}
	old := first.control
	first.close()
	second, e := c.open(ctx, "alpha")
	if e != nil {
		t.Fatal(e)
	}
	defer second.close()
	if old == second.control || second.state == "running" {
		t.Fatal("fresh callback expected")
	}
	if e = second.action(ctx, "start", nil); e != nil {
		t.Fatal(e)
	}
	defer c.Control(context.Background(), "alpha", "stop", nil)
	if second.state != "running" {
		t.Fatal(second.state)
	}
	peer, e := c.open(ctx, "beta")
	if e != nil {
		t.Fatal(e)
	}
	defer peer.close()
	if peer.state == "running" {
		t.Fatal("wrong process")
	}
	// A cold process reaches ADB after the first scheduler refresh.
	second.logs = ""
	for !strings.Contains(second.logs, "65532") {
		if _, err := second.next(ctx, ""); err != nil {
			t.Fatal("live logs", err)
		}
	}
	if e = second.action(ctx, "stop", nil); e != nil || second.state == "running" {
		t.Fatal("stop", e)
	}
	if !strings.Contains(second.logs, "65532") || strings.Contains(second.logs, "65533") || strings.Contains(second.logs, "<span") {
		t.Fatal("expected only text logs for alpha", len(second.logs))
	}
	t.Log("password, catalog, readback, stale revision, reconnect, start, isolation, live logs, stop passed")
}

// TestPrivateFields keeps instance credentials and dangerous paths out of user forms.
func TestPrivateFields(t *testing.T) {
	s := session{pins: map[string]string{"Alas_Error_OnePushConfig": "pw", "Main_Scheduler_Enable": "run", "GameManager_GameManager_Account": "x"}, tasks: []Task{{"Alas", "Settings"}, {"Main", "Main"}, {"GameManager", "Tool"}}}
	if got := s.available(false); len(got) != 1 || got[0].ID != "Main" {
		t.Fatalf("unexpected tasks %v", got)
	}
	p := Page{Revision: "abc", Fields: []Field{{Name: "switch", Type: "checkbox"}, {Name: "level", Type: "select", Options: []Option{{Value: "one"}}}, {Name: "private", Disabled: true, Type: "text"}}}
	for _, k := range []string{"level", "private", "unknown", "switch"} {
		if _, e := p.change("abc", k, "forged"); !errors.Is(e, ErrInvalid) {
			t.Fatal(k, e)
		}
	}
	if v, e := p.change("abc", "switch", false); e != nil || len(v.([]bool)) != 0 {
		t.Fatal(e)
	}
	if _, e := p.change("old", "switch", true); !errors.Is(e, ErrConflict) {
		t.Fatal(e)
	}
	p.Status = "running"
	if _, e := p.change("abc", "switch", true); !errors.Is(e, ErrConflict) {
		t.Fatal(e)
	}
}

// TestScopeSwitch rejects a navigation event for a different instance and ignores unrelated buttons.
func TestScopeSwitch(t *testing.T) {
	s := session{selected: true, name: "alpha"}
	w := widget{Type: "buttons", Scope: "#pywebio-scope-overview-task_Main", Buttons: []button{{Color: "off", Value: float64(0)}}, Callback: "other"}
	if e := s.observe(w); e != nil || s.control != "" {
		t.Fatal("used task button")
	}
	w.Code = "localStorage.setItem(key, value)"
	w.Args.Key = "aside"
	w.Args.Value = "beta"
	if e := s.accept(t.Context(), frame{Command: "run_script", Spec: w}, ""); e == nil {
		t.Fatal("selection changed")
	}
}

// TestLoginForm identifies the native login exchange without treating later dialogs as authentication.
func TestLoginForm(t *testing.T) {
	const login = `{"label":"Please login below.","inputs":[{"label":"","type":"password","placeholder":"PASSWORD","name":"data","auto_focus":true}]}`
	const rename = `{"label":"password","inputs":[{"type":"text","name":"password"}]}`
	for _, tc := range []struct {
		name, spec        string
		challenged, ready bool
		want              error
	}{
		{"webui", login, true, false, ErrPassword},
		{"no challenge", login, false, false, ErrProtocol},
		{"non-login prompt", rename, true, false, ErrProtocol},
		{"empty form", `{}`, true, false, ErrProtocol},
		{"multiple inputs", `{"inputs":[{"type":"password"},{"type":"text"}]}`, true, false, ErrProtocol},
		{"instance text", rename, true, true, nil},
		{"instance password", login, true, true, nil},
		{"passwordless instance", rename, false, true, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var w widget
			if err := json.Unmarshal([]byte(tc.spec), &w); err != nil {
				t.Fatal(err)
			}
			s := session{challenged: tc.challenged, ready: tc.ready, selected: tc.ready}
			err := s.accept(t.Context(), frame{Command: "input_group", Spec: w}, "")
			if !errors.Is(err, tc.want) {
				t.Fatalf("got %v, want %v", err, tc.want)
			}
		})
	}
}
