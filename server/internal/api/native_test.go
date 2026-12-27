package api

import (
	"fmt"
	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

type testALAS struct {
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
		if peer.password != "" {
			send("run_script", M{"code": "localStorage.getItem(key)", "eval": true, "args": M{"key": "password"}})
			if _, v := recv(); v != peer.password {
				send("input_group", M{})
				return
			}
		}
		if peer.visit != nil {
			peer.visit()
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
