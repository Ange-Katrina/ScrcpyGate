package api

import (
	"context"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/audit"
	"net/http"
	"time"
)

// exitGuard stores the per-user preference for a final check on disconnect.
func (s *Server) exitGuard(w http.ResponseWriter, r *http.Request) {
	u := current(r)
	if !u.Active() {
		fail(w, 403, "account expired")
		return
	}
	var enabled bool
	if r.Method == "PUT" {
		var p M
		if !body(w, r, &p) {
			return
		}
		switch p["enabled"] {
		case true, "true", "1":
			enabled = true
		case false, "false", "0":
		default:
			fail(w, 400, "invalid exit guard flag")
			return
		}
		if _, e := s.db.Exec(`INSERT INTO user_alas_preferences(username,restart_on_exit,updated_at) VALUES(?,?,unixepoch())
 ON CONFLICT(username) DO UPDATE SET restart_on_exit=excluded.restart_on_exit,updated_at=excluded.updated_at`, u.Name, enabled); e != nil {
			fail(w, 503, "preferences unavailable")
			return
		}
		u.action = "alas_settings"
	} else if s.db.QueryRow("SELECT EXISTS(SELECT 1 FROM user_alas_preferences WHERE username=? AND restart_on_exit=1)", u.Name).Scan(&enabled) != nil {
		fail(w, 503, "preferences unavailable")
		return
	}
	reply(w, 200, M{"ok": true, "enabled": enabled, "grace_seconds": 60})
}

// offline checks page presence while the caller holds the hub lock.
func (h *hub) offline(user string) bool {
	for p := range h.pages {
		if !p.webUI && p.device == "" && p.user == user {
			return false
		}
	}
	return true
}

// dueExits consumes one pending check per last-page disconnect.
func (h *hub) dueExits(now time.Time) []string {
	h.mu.Lock()
	defer h.mu.Unlock()
	var users []string
	for name, last := range h.lastExit {
		if now.Sub(last) >= 10*time.Minute {
			delete(h.lastExit, name)
		}
	}
	for name, due := range h.exits {
		if due.After(now) {
			continue
		}
		delete(h.exits, name)
		if _, recent := h.lastExit[name]; !recent && h.offline(name) {
			users = append(users, name)
			h.lastExit[name] = now
		}
	}
	return users
}

// runExits discards stale restart requests when a page reconnects or permissions change.
func (s *Server) runExits(ctx context.Context, now time.Time) {
	for _, user := range s.live.dueExits(now) {
		if ctx.Err() != nil {
			return
		}
		v, e := s.alasSettingsSnapshot()
		if e != nil || !v.enabled || v.keyFailed {
			continue
		}
		names, e := s.userConfigNames(user)
		if e != nil {
			continue
		}
		for _, name := range names {
			var initialDevice string
			if s.db.QueryRow("SELECT coalesce(device_id,'') FROM user_alas_configs WHERE username=? AND config_name=?", user, name).Scan(&initialDevice) != nil {
				continue
			}
			permitted := func() bool {
				current, e := s.alasSettingsSnapshot()
				if e != nil || !current.enabled || current.client != v.client || ctx.Err() != nil {
					return false
				}
				var ok bool
				e = s.db.QueryRow(`SELECT EXISTS(SELECT 1 FROM user_alas_preferences g JOIN users u USING(username) JOIN user_alas_configs b USING(username)
 WHERE u.username=? AND b.config_name=? AND coalesce(b.device_id,'')=? AND g.restart_on_exit=1 AND u.must_change_password=0
 AND u.enabled=1 AND (u.expires_at IS NULL OR u.expires_at>unixepoch()) AND (u.role='admin' OR (b.can_run=1 AND b.device_id IS NOT NULL)))`, user, name, initialDevice).Scan(&ok)
				if e != nil || !ok || initialDevice != "" && !s.canDevice(user, initialDevice, false) {
					return false
				}
				s.live.mu.Lock()
				defer s.live.mu.Unlock()
				return !s.live.closing && s.live.offline(user) && s.live.exits[user].IsZero()
			}
			if !permitted() || !s.alasGuardEnabled(v, name) {
				continue
			}
			state, _ := v.alasStatus(ctx, name)["status"].(string)
			if confirmedALASFailure(state) {
				s.recoverALASGuard(ctx, v, name, state, permitted)
			}
		}
	}
}

// guardEvent records completed automation without exposing WebUI credentials or config contents.
func (s *Server) guardEvent(user, name, action string) {
	if s.events != nil {
		s.events.Write(audit.Event{User: user, Action: action, Target: name, Status: 200, Method: "SYSTEM"})
	}
}

// MonitorALAS runs ALAS guard checks independently of ADB, streaming and push workers.
func (s *Server) MonitorALAS(ctx context.Context) {
	for {
		if s.db.Setting("alas_enabled", "false") != "true" {
			timer := time.NewTimer(time.Minute)
			select {
			case <-ctx.Done():
				timer.Stop()
				return
			case <-timer.C:
				continue
			}
		}
		workerCtx, cancel := context.WithCancel(ctx)
		done := make(chan struct{})
		go func() { defer close(done); s.monitorHealth(workerCtx) }()
		exits := time.NewTicker(time.Second)
		check := time.NewTicker(10 * time.Second)
		active := true
		for active {
			select {
			case <-ctx.Done():
				active = false
			case now := <-exits.C:
				s.runExits(workerCtx, now)
			case <-check.C:
				active = s.db.Setting("alas_enabled", "false") == "true"
			}
		}
		check.Stop()
		exits.Stop()
		cancel()
		<-done
		if ctx.Err() != nil {
			return
		}
	}
}
