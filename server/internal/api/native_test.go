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
)

type testALAS struct {
	prompt   M
	password string
	names    []string
	state    func(string) bool
	warning  bool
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
		btn("menu", "Update", "menu", "update", "--menu-Update--")
		btn("aside", "Manage", "aside", "manage", "--aside-AddAlas--")
		send("run_script", M{"code": "document.visibilityState", "eval": true})
		recv()
		name, _ := recv()
		if name == "" {
			return
		}
		send("run_script", M{"code": "localStorage.setItem(key, value)", "args": M{"key": "aside", "value": name}})
		for _, field := range []string{"Alas_Error_OnePushConfig", "Alas_Emulator_Serial", "Main_Scheduler_Enable", "Main2_Scheduler_Enable"} {
			send("pin_onchange", M{"name": field, "callback_id": prefix + field})
		}
		for _, task := range []string{"Alas", "Main", "Main2"} {
			btn("menu", task, "menu", task, "--menu-"+task+"--")
		}
		if peer.warning {
			send("output", M{"scope": "#pywebio-scope-header_status", "content": "<span class='text-warning'>task failed</span>"})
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
			case "Alas", "Main", "Main2":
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
				field("Main2_Scheduler_Enable", "no")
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

// TestNativeFieldsLoginFailure keeps the password error on the editor, independent of streaming.
func TestNativeFieldsLoginFailure(t *testing.T) {
	s, db := fixture(t)
	admin, _ := adminSession(t, s)
	up := serveALAS(t, testALAS{names: []string{"password"}, password: "changed"})
	defer up.Close()
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); err != nil {
		t.Fatal(err)
	}
	if w := call(s, "GET", "/api/alas/config-fields?config=password", "", admin, ""); w.Code != 502 || !strings.Contains(w.Body.String(), "password_required") {
		t.Fatal(w.Code, w.Body)
	}
	if w := call(s, "GET", "/api/alas/logs?config=password", "", admin, ""); w.Code != 404 {
		t.Fatal("retired log endpoint", w.Code)
	}
}

// TestHealthChecksStopWithContext keeps the guard worker bound to server shutdown.
func TestHealthChecksStopWithContext(t *testing.T) {
	s, _ := fixture(t)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	s.monitorHealth(ctx)
	if ctx.Err() == nil {
		t.Fatal("guard worker did not observe shutdown")
	}
}

// TestALASMenuVisibility checks task discovery, role isolation and the saved read/write policy.
func TestALASMenuVisibility(t *testing.T) {
	s, db := fixture(t)
	admin, key := adminSession(t, s)
	viewer, csrf := addViewer(t, s)
	up := serveALAS(t, testALAS{names: []string{"Demo"}})
	defer up.Close()
	if err := db.Save(map[string]string{"alas_enabled": "true", "alas_base_url": up.URL}); err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec("INSERT INTO devices(id,name,address,created_at) VALUES('private','demo','10.0.0.7:5555','today')"); err != nil {
		t.Fatal(err)
	}
	id := db.PublicID("private")
	if code, err := s.saveGrant(grant{User: "viewer", Name: "Demo", Device: &id, View: true, Edit: true, Run: true}); code != 200 {
		t.Fatal(code, err)
	}
	const settings = "/api/admin/alas"
	const menu = settings + "/menu?config=Demo"
	fields := "/api/alas/config-fields?config=Demo&device_id=" + id
	check := func(method, path, data, sid, token string, status int, want string) string {
		t.Helper()
		w := call(s, method, path, data, sid, token)
		if w.Code != status || !strings.Contains(w.Body.String(), want) {
			t.Fatalf("%s %s: %d %s", method, path, w.Code, w.Body)
		}
		return w.Body.String()
	}
	check("GET", menu, "", viewer, csrf, 403, "")
	items := check("GET", menu, "", admin, key, 200, `"id":"Update"`)
	if !strings.Contains(items, `"id":"Main"`) || !strings.Contains(items, `"id":"AddAlas"`) || strings.Contains(items, "callback_id") || strings.Contains(items, "private-field") {
		t.Fatal(items)
	}
	check("PUT", settings, `{"hidden_tasks":["Main"]}`, viewer, csrf, 403, "")
	check("PUT", settings, `{"hidden_tasks":["Main"],"hidden_webui_menus":["</style>"]}`, admin, key, 400, "")
	check("GET", fields, "", viewer, csrf, 200, `"task":"Main"`)
	check("PUT", settings, `{"hidden_tasks":["Main"],"hidden_webui_menus":["Update"]}`, admin, key, 200, `"hidden_tasks":["Main"]`)
	check("GET", settings, "", admin, key, 200, `"hidden_webui_menus":["Update"]`)
	visible := check("GET", fields, "", viewer, csrf, 200, `"task":"Main2"`)
	if strings.Contains(visible, `"id":"Main"`) || strings.Contains(visible, "Main_Scheduler") {
		t.Fatal(visible)
	}
	check("GET", fields+"&task=Main", "", viewer, csrf, 403, "")
	check("PUT", fields+"&task=Main", `{"revision":"old","changes":{"Main_Scheduler_Enable":"no"}}`, viewer, csrf, 403, "")
	check("GET", fields+"&task=Main", "", admin, key, 200, "Main_Scheduler_Enable")
	check("PUT", settings, `{"hidden_tasks":["Main","Main2"]}`, admin, key, 200, `"hidden_webui_menus":["Update"]`)
	check("GET", fields, "", viewer, csrf, 403, "")
	check("PUT", settings, `{"hidden_tasks":[],"hidden_webui_menus":[]}`, admin, key, 200, `"hidden_tasks":[]`)
	check("GET", fields, "", viewer, csrf, 200, `"task":"Main"`)
	check("GET", fields+"&task=Alas", "", viewer, csrf, 400, "")
}
