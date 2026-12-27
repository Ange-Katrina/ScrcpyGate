package api

import (
	"context"
	"fmt"
	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

type testALAS struct {
	prompt   M
	password string
	names    []string
	state    func(string) bool
	action   func(string, string) bool
	read     func(string) string
	write    func(string, string)
	visit    func()
}

// serveALAS models the subset of PyWebIO emitted by a real instance, including per-session button IDs.
func serveALAS(t *testing.T, peer testALAS) *httptest.Server {
	t.Helper()
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" || r.URL.Query().Get("session") != "NEW" {
			http.NotFound(w, r)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer conn.CloseNow()
		ctx := r.Context()
		prefix := r.RemoteAddr + "/"
		send := func(command string, spec M) {
			_ = wsjson.Write(ctx, conn, M{"command": command, "task_id": "_alas_thread_update_config-test", "spec": spec})
		}
		recv := func() (string, any) {
			var event struct {
				Task string `json:"task_id"`
				Data any
			}
			if wsjson.Read(ctx, conn, &event) != nil {
				return "", nil
			}
			return strings.TrimPrefix(event.Task, prefix), event.Data
		}
		btn := func(scope, label, color, cb, style string) {
			send("output", M{"type": "buttons", "scope": "#pywebio-scope-" + scope, "style": style, "callback_id": prefix + cb, "buttons": []M{{"label": label, "color": color, "value": 0}}})
		}
		if peer.visit != nil {
			peer.visit()
		}
		if peer.password != "" {
			send("run_script", M{"code": "localStorage.getItem(key)", "eval": true, "args": M{"key": "password"}})
			if _, v := recv(); v != peer.password {
				send("input_group", M{"label": "Please login below.", "inputs": []M{{"type": "password", "name": "data", "placeholder": "PASSWORD"}}})
				return
			}
		}
		if peer.prompt != nil {
			send("input_group", peer.prompt)
			return
		}
		for i, name := range peer.names {
			btn(fmt.Sprint("alas-instance-", i), name, "aside", name, "")
		}
		btn("aside", "Manage", "aside", "manage", "--aside-AddAlas--")
		send("run_script", M{"code": "document.visibilityState", "eval": true})
		recv()
		name, _ := recv()
		if name == "" {
			return
		}
		send("run_script", M{"code": "localStorage.setItem(key, value)", "args": M{"key": "aside", "value": name}})
		for _, field := range []string{"Alas_Error_OnePushConfig", "Alas_Emulator_Serial", "Main_Scheduler_Enable"} {
			send("pin_onchange", M{"name": field, "callback_id": prefix + field})
		}
		for _, task := range []string{"Alas", "Main"} {
			btn("menu", task, "menu", task, "--menu-"+task+"--")
		}
		running := peer.state != nil && peer.state(name)
		for {
			if running {
				btn("scheduler_btn", "停止", "off", "stop", "")
			} else {
				btn("scheduler_btn", "启动", "on", "start", "")
			}
			send("output_ctl", M{"container": "#pywebio-scope-running_tasks", "set_scope": "pywebio-scope-overview-task_sample"})
			send("run_script", M{"code": `$("#pywebio-scope-log>div").append(text);`, "args": M{"text": "<span>" + name + " only</span>"}})
			action, _ := recv()
			switch action {
			case "start", "stop":
				if peer.action == nil || !peer.action(name, action) {
					return
				}
				running = action == "start"
			case "Alas", "Main":
				field := func(k, v string) {
					send("output", M{"scope": "#pywebio-scope-group_setting", "contents": []M{{"type": "pin", "input": M{"name": k, "value": v, "type": "textarea"}}}})
				}
				addr := "host.test:5555"
				if name == "Loop" {
					addr = "127.0.0.1:5555"
				}
				field("Alas_Emulator_Serial", addr)
				raw := "private-field"
				if peer.read != nil {
					raw = peer.read(name)
				}
				field("Alas_Error_OnePushConfig", raw)
				field("Main_Scheduler_Enable", "yes")
				btn("navigator", "Settings", "navigator", "nav", "")
				key, v := recv()
				if key == "Alas_Error_OnePushConfig" && peer.write != nil {
					peer.write(name, v.(string))
					send("toast", M{})
				}
				return
			default:
				return
			}
		}
	}))
}

// TestALASLoginFailure distinguishes a rejected upstream credential from a revoked user or a network outage.
func TestALASLoginFailure(t *testing.T) {
	s, db := fixture(t)
	admin, _ := adminSession(t, s)
	up := serveALAS(t, testALAS{names: []string{"password"}, password: "changed"})
	defer up.Close()
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); err != nil {
		t.Fatal(err)
	}
	server := httptest.NewServer(s)
	defer server.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	opts := &websocket.DialOptions{HTTPHeader: http.Header{"Cookie": {"wsid=" + admin}, "Origin": {server.URL}}}
	c, _, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(server.URL, "http")+"/api/alas/logs?config=password", opts)
	if err != nil {
		t.Fatal(err)
	}
	defer c.CloseNow()
	_, _, err = c.Read(ctx)
	if websocket.CloseStatus(err) != 4502 {
		t.Fatal("expected a non-retryable ALAS login failure", err)
	}
}

// TestLogRevocation checks live delivery, IP revocation, and removal of a device binding.
func TestLogRevocation(t *testing.T) {
	s, db := fixture(t)
	admin, csrf := adminSession(t, s)
	user, _ := addViewer(t, s)
	up := serveALAS(t, testALAS{names: []string{"Demo", "Other"}})
	defer up.Close()
	if e := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); e != nil {
		t.Fatal(e)
	}
	if _, e := db.Exec("INSERT INTO devices(id,name,address,created_at) VALUES ('desk','Desk tablet','10.0.0.9:5555','')"); e != nil {
		t.Fatal(e)
	}
	const binding = `{"username":"viewer","config_name":"Demo","device_id":"desk","grant_view":true`
	grant := func(fields string) {
		t.Helper()
		w := call(s, "PUT", "/api/admin/alas/permissions", binding+fields+"}", admin, csrf)
		if w.Code != 200 {
			t.Fatal(w.Code, w.Body)
		}
	}
	grant("")
	server := httptest.NewServer(s)
	defer server.Close()
	ctx, cancel := context.WithTimeout(t.Context(), 7*time.Second)
	defer cancel()
	path := "/api/alas/logs?config=Demo&device_id=" + db.PublicID("desk")
	opts := &websocket.DialOptions{HTTPHeader: http.Header{"Cookie": {"wsid=" + user}, "Origin": {server.URL}}}
	for _, byIP := range []bool{true, false} {
		c, _, e := websocket.Dial(ctx, "ws"+strings.TrimPrefix(server.URL, "http")+path, opts)
		if e != nil {
			t.Fatal(e)
		}
		defer c.CloseNow()
		kind, msg, e := c.Read(ctx)
		if e != nil || kind != websocket.MessageText || string(msg) != "Demo only" {
			t.Fatal(kind, string(msg), e)
		}
		if byIP {
			if s.live.revokeIP("127.0.0.1") != 1 {
				t.Fatal("log subscription missed the IP ban")
			}
		} else {
			grant(`,"enabled":false`)
		}
		if _, _, e = c.Read(ctx); websocket.CloseStatus(e) != websocket.StatusPolicyViolation {
			t.Fatal("revocation", e)
		}
	}
	if w := call(s, "GET", path, "", user, ""); w.Code != 403 {
		t.Fatal("access after unbind", w.Code)
	}
}

// TestHealthRequiresOptIn prevents an unattended start when a fresh install sees an unavailable scheduler.
func TestHealthRequiresOptIn(t *testing.T) {
	t.Setenv("ALAS_HEALTH_CHECK_ENABLED", "")
	s, _ := fixture(t)
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	s.monitorHealth(ctx)
	if ctx.Err() != nil {
		t.Fatal("automatic restarts should default to off")
	}
}
