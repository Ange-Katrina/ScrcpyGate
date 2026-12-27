package api

import (
	"errors"
	"net/http"
	"net/url"
	"slices"

	"github.com/Ange-Katrina/ScrcpyGate/server/internal/alas"
)

// nativeView scopes task fields and edits to one current grant.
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
	access := alas.TaskAccess{Admin: u.Role == "admin", Hidden: v.hiddenTasks}
	allowed := func() bool {
		active, err := s.alasSettingsSnapshot()
		latest, found := s.chooseBinding(u, id, name)
		return err == nil && active.activeClient() == v.client && (access.Admin || slices.Equal(active.hiddenTasks, access.Hidden)) && found && latest == a && s.sessionValid(u) && (id == "" || s.canDevice(u.Name, id, false))
	}
	if !ok || !u.Active() || r.Method == "PUT" && !a.Edit || !allowed() {
		fail(w, 403, "configuration denied")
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
			page, e = v.client.Edit(r.Context(), a.Name, task, access, edit.Revision, key, value, allowed)
		}
	} else {
		page, e = v.client.Fields(r.Context(), a.Name, task, access)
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
