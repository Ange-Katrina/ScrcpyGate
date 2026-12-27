package alas

import (
	"context"
	"encoding/json"
	"errors"
	"html"
	"io"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

var (
	ErrPassword = errors.New("ALAS WebUI password required or incorrect")
	ErrConflict = errors.New("ALAS configuration changed or running")
	ErrDenied   = errors.New("ALAS permission revoked")
	ErrInvalid  = errors.New("invalid ALAS selection")
	ErrProtocol = errors.New("unexpected ALAS response")
	taskStyle   = regexp.MustCompile(`--menu-([A-Za-z0-9_]+)--`)
	logTags     = regexp.MustCompile(`</?[^>]+>`)
)

// A callback is valid only for one connection and one rendering of a button.
type button struct {
	Label    string
	Value    any
	Color    string
	Disabled bool
}
type widget struct {
	Type, Scope, Style, Name, Code, Content, Container string
	Callback                                           string `json:"callback_id"`
	SetScope                                           string `json:"set_scope"`
	Eval                                               bool
	Args                                               struct{ Key, Value, Text string }
	Buttons                                            []button
	Contents                                           []widget
	Data                                               struct{ Contents []widget }
	Input                                              *Field
	Inputs                                             []struct{ Type string }
}
type frame struct {
	Command string
	Task    string `json:"task_id"`
	Spec    widget
}
type session struct {
	conn                                     *websocket.Conn
	cancel                                   context.CancelFunc
	frames                                   chan frame
	readErr                                  error // Published by closing frames after the reader exits.
	names                                    []string
	instances, menu, pins                    map[string]string
	tasks                                    []Task
	name, state, control, task, logs         string
	selected, ready, challenged, initialized bool
}

// close also unblocks the reader when a request or a log subscriber goes away.
func (s *session) close() { s.cancel(); s.conn.CloseNow() }

// pump leaves the socket usable after a quiet period at the end of a task form.
func (s *session) pump(ctx context.Context) {
	defer close(s.frames)
	for {
		var f frame
		if err := wsjson.Read(ctx, s.conn, &f); err != nil {
			s.readErr = err
			var syntax *json.SyntaxError
			var typ *json.UnmarshalTypeError
			if errors.As(err, &syntax) || errors.As(err, &typ) {
				s.readErr = ErrProtocol
			}
			return
		}
		select {
		case s.frames <- f:
		case <-ctx.Done():
			s.readErr = ctx.Err()
			return
		}
	}
}

// event only emits local PyWebIO replies or callbacks discovered on this socket.
func (s *session) event(ctx context.Context, kind, id string, value any) error {
	if id == "" {
		return ErrInvalid
	}
	return wsjson.Write(ctx, s.conn, Payload{"event": kind, "task_id": id, "data": value})
}

// observe accepts only the instance list, the selected task menu and the scheduler switch.
func (s *session) observe(w widget) error {
	if w.Type == "buttons" && len(w.Buttons) == 1 && !w.Buttons[0].Disabled && w.Buttons[0].Value == float64(0) && w.Callback != "" {
		b := w.Buttons[0]
		switch {
		case !s.ready && strings.HasPrefix(w.Scope, "#pywebio-scope-alas-instance-") && b.Color == "aside":
			if Name(b.Label) == b.Label && b.Label != "" {
				if _, ok := s.instances[b.Label]; ok {
					return ErrProtocol
				}
				s.instances[b.Label] = w.Callback
				s.names = append(s.names, b.Label)
			}
		case w.Scope == "#pywebio-scope-aside" && strings.Contains(w.Style, "--aside-AddAlas--"):
			s.ready = true
		case s.selected && w.Scope == "#pywebio-scope-menu":
			if parts := taskStyle.FindStringSubmatch(w.Style); parts != nil && parts[1] != "Overview" {
				s.menu[parts[1]] = w.Callback
				s.tasks = append(s.tasks, Task{parts[1], b.Label})
			}
		case s.selected && w.Scope == "#pywebio-scope-scheduler_btn":
			switch b.Color {
			case "off":
				s.state = "running"
			case "on":
				if s.state != "error" {
					s.state = "idle"
				}
			default:
				return ErrProtocol
			}
			s.control = w.Callback
		}
	}
	if s.selected && w.Scope == "#pywebio-scope-header_status" && strings.Contains(w.Content, "text-warning") && s.state != "running" {
		s.state = "error"
	}
	for _, child := range w.Contents {
		if err := s.observe(child); err != nil {
			return err
		}
	}
	for _, child := range w.Data.Contents {
		if err := s.observe(child); err != nil {
			return err
		}
	}
	return nil
}

// accept emulates specific browser values without evaluating JavaScript or forwarding HTML.
func (s *session) accept(ctx context.Context, f frame, password string) error {
	w := f.Spec
	switch f.Command {
	case "input_group":
		// ALAS only prompts for login after reading the cached password and before rendering its sidebar.
		if s.ready {
			return nil
		}
		if s.challenged && len(w.Inputs) == 1 && w.Inputs[0].Type == "password" {
			return ErrPassword
		}
		return ErrProtocol
	case "close_session":
		return io.EOF
	case "run_script":
		if w.Eval {
			var value any
			switch strings.TrimSpace(w.Code) {
			case "localStorage.getItem(key)":
				if w.Args.Key == "password" {
					if s.challenged || s.ready {
						return ErrProtocol
					}
					s.challenged = true
					value = password
				}
			case "document.visibilityState":
				// ALAS asks this only after registering its watchers. A visible home page
				// can schedule overview updates while the instance is still loading.
				s.initialized = s.ready
				value = "hidden"
				if s.selected {
					value = "visible"
				}
			}
			return s.event(ctx, "js_yield", f.Task, value)
		}
		if w.Code == "localStorage.setItem(key, value)" && w.Args.Key == "aside" {
			if w.Args.Value == s.name && s.name != "" {
				s.selected = true
			} else if s.selected {
				return ErrProtocol
			}
		}
		if s.selected {
			switch strings.TrimSpace(w.Code) {
			case `$("#pywebio-scope-log>div").empty();`:
				s.logs = ""
			case `$("#pywebio-scope-log>div").append(text);`:
				s.logs += html.UnescapeString(logTags.ReplaceAllString(w.Args.Text, ""))
				if len(s.logs) > 256<<10 {
					s.logs = s.logs[len(s.logs)-(256<<10):]
				}
			}
		}
	case "output":
		return s.observe(w)
	case "output_ctl":
		if s.selected && w.Container == "#pywebio-scope-running_tasks" {
			s.task = strings.TrimPrefix(w.SetScope, "pywebio-scope-overview-task_")
		}
	case "pin_onchange":
		if s.selected && w.Name != "" {
			s.pins[w.Name] = w.Callback
		}
	}
	return nil
}

// next bounds incomplete handshakes and handles a closed connection as a failure.
func (s *session) next(ctx context.Context, password string) (frame, error) {
	select {
	case <-ctx.Done():
		return frame{}, ctx.Err()
	case f, ok := <-s.frames:
		if !ok {
			return frame{}, s.readErr
		}
		return f, s.accept(ctx, f, password)
	}
}

// open starts from the catalog on every connection. Never fall back to a different configuration.
func (c Client) open(ctx context.Context, name string) (*session, error) {
	if c.Base == "" || Name(name) != name {
		return nil, ErrInvalid
	}
	tr, err := c.Transport(ctx)
	if err != nil {
		return nil, err
	}
	client := &http.Client{Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	limit, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	conn, _, err := websocket.Dial(limit, "ws"+c.Base[4:]+"/?app=index&session=NEW", &websocket.DialOptions{HTTPClient: client, HTTPHeader: http.Header{"Origin": {c.Base}}})
	if err != nil {
		return nil, err
	}
	conn.SetReadLimit(8 << 20)
	life, stop := context.WithCancel(ctx)
	s := &session{conn: conn, cancel: stop, frames: make(chan frame, 32), instances: map[string]string{}, menu: map[string]string{}, pins: map[string]string{}}
	go s.pump(life)
	for !s.initialized && err == nil {
		_, err = s.next(limit, c.password)
	}
	if err == nil && name != "" {
		s.name = name
		err = s.event(limit, "callback", s.instances[name], 0)
		for s.control == "" && err == nil {
			_, err = s.next(limit, "")
		}
	}
	if err != nil {
		s.close()
		return nil, err
	}
	return s, nil
}

// Discover returns only names advertised in the native instance sidebar.
func (c Client) Discover(ctx context.Context) ([]string, error) {
	s, e := c.open(ctx, "")
	if e != nil {
		return nil, e
	}
	defer s.close()
	return s.names, nil
}

// action waits for the scheduler to publish the opposite switch, never replaying an uncertain write.
func (s *session) action(ctx context.Context, op string, allowed func() bool) error {
	if op == "restart" {
		if e := s.action(ctx, "stop", allowed); e != nil {
			return e
		}
		op = "start"
	}
	if !slices.Contains([]string{"start", "stop"}, op) {
		return ErrInvalid
	}
	if allowed != nil && !allowed() {
		return ErrDenied
	}
	running := op == "start"
	if (s.state == "running") == running {
		return nil
	}
	if e := s.event(ctx, "callback", s.control, 0); e != nil {
		return e
	}
	for (s.state == "running") != running {
		if _, e := s.next(ctx, ""); e != nil {
			return e
		}
	}
	return nil
}

// A native scheduler and its configuration share one writer, even during OnePush sync.
var writers sync.Map

// beginChange binds a write to this endpoint and instance until readback completes.
func (c Client) beginChange(name string) (func(), bool) {
	key := [2]string{c.Base, strings.ToLower(name)}
	_, busy := writers.LoadOrStore(key, struct{}{})
	return func() { writers.Delete(key) }, !busy
}

// Control uses a fresh session so a failed callback cannot affect a later request.
func (c Client) Control(ctx context.Context, name, op string, allowed func() bool) error {
	release, ok := c.beginChange(name)
	if !ok {
		return ErrConflict
	}
	defer release()
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	s, e := c.open(ctx, name)
	if e != nil {
		return e
	}
	defer s.close()
	return s.action(ctx, op, allowed)
}

// Status reads the state of the instance's scheduler, independent of the UI language.
func (c Client) Status(ctx context.Context, name string) (string, string, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	s, e := c.open(ctx, name)
	if e != nil {
		return "", "", e
	}
	defer s.close()
	// Running tasks are rendered after the scheduler switch.
	if s.state == "running" {
		for s.task == "" {
			f, err := s.next(ctx, "")
			if err != nil {
				return "", "", err
			}
			if f.Spec.SetScope == "pywebio-scope-pending_tasks" || s.state != "running" {
				break
			}
		}
	}
	return s.state, s.task, nil
}

// Logs streams plain text only. The caller checks the current grant before delivery.
func (c Client) Logs(ctx context.Context, name string, emit func(string) error) error {
	s, e := c.open(ctx, name)
	if e != nil {
		return e
	}
	defer s.close()
	for {
		if s.logs != "" {
			if e = emit(s.logs); e != nil {
				return e
			}
			s.logs = ""
		}
		if _, e = s.next(ctx, ""); e != nil {
			return e
		}
	}
}
