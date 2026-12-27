package api

import (
	"context"
	"errors"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/Ange-Katrina/ScrcpyGate/server/internal/alas"
	"github.com/coder/websocket"
)

// nativeView scopes both task fields and log subscriptions to one current grant.
func (s *Server) nativeView(w http.ResponseWriter, r *http.Request) {
	q, e := url.ParseQuery(r.URL.RawQuery)
	u := current(r)
	name := alas.Name(q.Get("config"))
	ref := q.Get("device_id")
	if e != nil || name == "" || ref == "" && u.Role != "admin" {
		fail(w, 400, "select a configuration")
		return
	}
	for k, values := range q {
		if len(values) != 1 || k != "config" && k != "device_id" && k != "task" {
			fail(w, 400, "invalid selection")
			return
		}
	}
	id := ""
	if ref != "" {
		id, e = s.db.ResolveDevice(ref)
		if e != nil {
			fail(w, 404, "device not found")
			return
		}
	}
	v, e := s.alasSettingsSnapshot()
	if e != nil || !v.enabled || v.keyFailed {
		fail(w, 503, "ALAS unavailable")
		return
	}
	a, ok := s.chooseBinding(u, id, name)
	allowed := func() bool {
		active, err := s.alasSettingsSnapshot()
		latest, found := s.chooseBinding(u, id, name)
		return err == nil && active.activeClient() == v.client && found && latest == a && s.sessionValid(u) && (id == "" || s.canDevice(u.Name, id, false))
	}
	if !ok || !u.Active() || r.Method == "PUT" && !a.Edit || !allowed() {
		fail(w, 403, "configuration denied")
		return
	}
	if strings.HasSuffix(r.URL.Path, "/logs") {
		s.alasLogs(w, r, v.client, id, a.Name, allowed)
		return
	}
	var page alas.Page
	task := q.Get("task")
	if r.Method == "PUT" {
		var edit struct {
			Changes  M      `json:"changes"`
			Revision string `json:"revision"`
		}
		if !body(w, r, &edit) {
			return
		}
		if len(edit.Changes) != 1 || edit.Revision == "" || task == "" {
			fail(w, 400, "edit one field")
			return
		}
		u.action = "alas_fields_update"
		for key, value := range edit.Changes {
			page, e = v.client.Edit(r.Context(), a.Name, task, u.Role == "admin", edit.Revision, key, value, allowed)
		}
	} else {
		page, e = v.client.Fields(r.Context(), a.Name, task, u.Role == "admin")
	}
	switch {
	case errors.Is(e, alas.ErrDenied) || !allowed():
		fail(w, 403, "configuration denied")
	case errors.Is(e, alas.ErrInvalid):
		fail(w, 400, "unknown or read-only field")
	case errors.Is(e, alas.ErrConflict):
		fail(w, 409, "configuration changed, rejected or running")
	case e != nil && u.Role == "admin":
		fail(w, 502, connectionState(v.client, e))
	case e != nil:
		fail(w, 502, "ALAS unavailable")
	default:
		reply(w, 200, struct {
			alas.Page
			CanEdit bool `json:"can_edit"`
		}{page, a.Edit})
	}
}

// alasLogs terminates both sockets on disconnect or revocation. Browser input cannot reach ALAS.
func (s *Server) alasLogs(w http.ResponseWriter, r *http.Request, c alas.Client, id, name string, allowed func() bool) {
	conn, err := acceptSocket(w, r)
	if err != nil {
		return
	}
	defer conn.CloseNow()
	u := current(r)
	p := &page{user: u.Name, hash: u.Hash, ip: u.ip, device: id, logStream: true, revoked: make(chan struct{})}
	if !s.live.register(p) {
		return
	}
	defer s.live.unregister(p)
	ctx, cancel := context.WithCancelCause(conn.CloseRead(r.Context()))
	defer cancel(nil)
	go func() {
		ticker := time.NewTicker(5 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-p.revoked:
				cancel(alas.ErrDenied)
				return
			case <-ctx.Done():
				return
			case <-ticker.C:
				if !allowed() {
					cancel(alas.ErrDenied)
					return
				}
			}
		}
	}()
	err = c.Logs(ctx, name, func(text string) error {
		if !allowed() {
			return alas.ErrDenied
		}
		deadline, done := context.WithTimeout(ctx, 3*time.Second)
		defer done()
		if u.Role != "admin" {
			text = logSensitive.ReplaceAllString(text, "[redacted]")
		}
		return conn.Write(deadline, websocket.MessageText, []byte(text))
	})
	if errors.Is(err, alas.ErrDenied) || errors.Is(context.Cause(ctx), alas.ErrDenied) {
		_ = conn.Close(websocket.StatusPolicyViolation, "ALAS access changed")
	} else if errors.Is(err, alas.ErrPassword) {
		// A new connection would immediately retry the same rejected WebUI credential.
		_ = conn.Close(4502, "ALAS unavailable")
	}
}
