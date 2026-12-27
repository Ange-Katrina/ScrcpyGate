package api

import (
	"encoding/json"
	"fmt"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/audit"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/storage"
	"github.com/go-chi/chi/v5"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"time"
)

// accessRoutes exposes IP history and traffic records only under the administrator prefix.
func (s *Server) accessRoutes(r chi.Router) {
	r.Get("/api/admin/ip-bans", s.bans)
	r.Post("/api/admin/ip-bans", s.bans)
	r.Delete("/api/admin/ip-bans/{ip}", s.bans)
	r.Get("/api/admin/ip-bans/{ip}/events", s.bans)
	r.Get("/api/admin/access/records", s.access)
	r.Post("/api/admin/access/export", s.access)
}

// pageBounds rejects invalid or unbounded offset pagination.
func pageBounds(q url.Values) (int, int, bool) {
	limit, offset := 50, 0
	var e error
	if v := q.Get("limit"); v != "" {
		limit, e = strconv.Atoi(v)
		if e != nil {
			return 0, 0, false
		}
	}
	if v := q.Get("offset"); v != "" {
		offset, e = strconv.Atoi(v)
	}
	return limit, offset, e == nil && limit > 0 && limit <= 200 && offset >= 0 && offset <= 1000000
}

// revokeIP wakes all active channels for a newly blocked address.
func (h *hub) revokeIP(ip string) int {
	h.mu.Lock()
	defer h.mu.Unlock()
	closed := 0
	for p, live := range h.pages {
		if live && p.ip == ip {
			h.pages[p] = false
			close(p.revoked)
			closed++
		}
	}
	return closed
}

// bans changes enforcement and the durable event log using the same store transaction as the CLI.
func (s *Server) bans(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	limit, offset, ok := pageBounds(q)
	if !ok {
		fail(w, 422, "invalid page")
		return
	}
	target := chi.URLParam(r, "ip")
	if target == "" && r.Method == "GET" {
		target = q.Get("ip")
	}
	var data struct {
		IP        string `json:"ip"`
		Preset    string `json:"preset"`
		Permanent bool   `json:"permanent"`
		Seconds   any    `json:"seconds"`
		Reason    string `json:"reason"`
		Confirm   bool   `json:"confirmSelfBan"`
	}
	if r.Method == "POST" {
		if !body(w, r, &data) {
			return
		}
		target = data.IP
	}
	if target != "" || r.Method != "GET" {
		addr, e := netip.ParseAddr(strings.TrimSpace(target))
		if e != nil || addr.Zone() != "" {
			w.Header().Set("X-Ban-Error", "invalid_ip")
			fail(w, 400, "invalid ip")
			return
		}
		target = addr.Unmap().String()
	}
	if strings.HasSuffix(r.URL.Path, "/events") {
		rows, e := storage.Rows(s.db, "SELECT id,ts,ip,action,actor,detail_json FROM ip_ban_events WHERE ip=? ORDER BY id DESC LIMIT ? OFFSET ?", target, limit+1, offset)
		if e != nil {
			fail(w, 503, "events unavailable")
			return
		}
		for _, row := range rows {
			var d M
			json.Unmarshal([]byte(row["detail_json"].(string)), &d)
			row["detail"] = d
			delete(row, "detail_json")
		}
		reply(w, 200, M{"items": rows[:min(limit, len(rows))], "has_more": len(rows) > limit, "offset": offset, "limit": limit})
		return
	}
	out := M{}
	u := current(r)
	if r.Method != "GET" {
		self := target == u.ip
		revoke := r.Method == "DELETE"
		if self && !revoke && !data.Confirm {
			w.Header().Set("X-Ban-Error", "self_ban_confirmation_required")
			reply(w, 409, M{"code": "self_ban_confirmation_required", "self_ban": true})
			return
		}
		preset := strings.TrimSpace(strings.ToLower(data.Preset))
		if data.Permanent && preset == "" {
			preset = "permanent"
		}
		n, _ := strconv.Atoi(fmt.Sprint(data.Seconds))
		if e := s.db.Ban(target, u.Name, clip(strings.TrimSpace(data.Reason), 200), preset, n, revoke); e != nil {
			if e.Error() == "not banned" {
				fail(w, 404, "not banned")
				return
			}
			reason := "protected_ip"
			if e.Error() == "invalid duration" {
				reason = "invalid_duration"
				if preset != "" {
					reason = "invalid_preset"
				} else if n > 31536000 {
					reason = "duration_too_long"
				} else if data.Seconds == nil {
					reason = "missing_duration"
				}
			} else if e.Error() != "protected ip" && e.Error() != "local ip" {
				fail(w, 503, "ban unavailable")
				return
			}
			w.Header().Set("X-Ban-Error", reason)
			fail(w, 400, reason)
			return
		}
		u.action = "ip_unban"
		if !revoke {
			u.action = "ip_ban"
			out["closed_connections"] = s.live.revokeIP(target)
			out["self_ban"] = self
		}
		out["ok"] = true
	}
	if target != "" {
		limit, offset = 1, 0
	}
	rows, e := storage.Rows(s.db, `SELECT *,revoked_ts IS NULL AND (permanent OR expires_ts>unixepoch()) active,
 CASE WHEN NOT permanent THEN max(0,expires_ts-unixepoch()) END remaining_seconds FROM ip_bans
 WHERE (?='' OR ip=?) AND (? OR (revoked_ts IS NULL AND (permanent OR expires_ts>unixepoch()))) ORDER BY updated_ts DESC,ip LIMIT ? OFFSET ?`, target, target, target != "" || q.Get("include_inactive") == "1", limit+1, offset)
	if e != nil {
		fail(w, 503, "bans unavailable")
		return
	}
	for _, row := range rows {
		row["active"] = row["active"] == int64(1)
		row["permanent"] = row["permanent"] == int64(1)
	}
	counts, e := storage.Rows(s.db, `SELECT count(*) total,count(*) FILTER(WHERE revoked_ts IS NULL AND (permanent OR expires_ts>unixepoch())) active,
 count(*) FILTER(WHERE revoked_ts IS NULL AND permanent) permanent,count(*) FILTER(WHERE created_ts>=unixepoch()-unixepoch()%86400) created_today,
 (SELECT count(*) FROM ip_ban_events) events,unixepoch() now FROM ip_bans`)
	if e != nil {
		fail(w, 503, "counters unavailable")
		return
	}
	out["counters"] = counts[0]
	if r.Method == "GET" {
		out["page"] = M{"offset": offset, "limit": limit, "has_more": len(rows) > limit}
		out["items"] = rows[:min(limit, len(rows))]
		out["presets"] = []M{{"id": "15m", "seconds": 900}, {"id": "1h", "seconds": 3600}, {"id": "24h", "seconds": 86400}, {"id": "7d", "seconds": 604800}, {"id": "permanent", "seconds": nil}}
		out["max_seconds"], out["snapshot_ttl_seconds"] = 31536000, 0
	} else if len(rows) > 0 {
		out["ban"] = rows[0]
	}
	reply(w, 200, out)
}

// accessKind matches the browser's distinction between polling and explicit visits.
func accessKind(path string, r *http.Request) string {
	if strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
		return "websocket"
	}
	for _, prefix := range []string{"/api/admin/logs", "/api/admin/runtime-logs", "/api/admin/access", "/api/admin/dashboard", "/api/admin/overview", "/api/notifications"} {
		if strings.HasPrefix(path, prefix) {
			return "admin_poll"
		}
	}
	if strings.HasPrefix(path, "/api/") {
		return "api"
	}
	return "page"
}

// deniedAccess retains the enforcement decision, without a URL query, payload or login credential.
func (s *Server) deniedAccess(r *http.Request, ip string, status int, decision string) {
	if s.events != nil {
		s.events.Write(audit.Event{IP: ip, Method: r.Method, Status: status, Decision: decision, Kind: accessKind(r.URL.Path, r), Agent: clip(r.UserAgent(), 256)})
	}
}

// accessWhere accepts only known query fields and bounds all detail and export windows.
func accessWhere(q url.Values, start, end int64) (string, []any) {
	where := " WHERE ts BETWEEN ? AND ?"
	args := []any{start, end}
	for _, key := range strings.Fields("source_ip identity status decision kind account request_id") {
		if v := q.Get(key); v != "" {
			where += " AND " + key + "=?"
			args = append(args, v)
		}
	}
	if q.Get("include_admin_poll") != "1" && q.Get("include_admin_poll") != "true" {
		where += " AND kind!='admin_poll'"
	}
	if q.Get("kind") == "" {
		where += " AND kind!='websocket_end'"
	}
	switch q.Get("status_class") {
	case "4xx":
		where += " AND status BETWEEN 400 AND 499"
	case "5xx":
		where += " AND status>=500"
	}
	if v := q.Get("q"); v != "" {
		where += " AND (instr(path_sample,?)>0 OR instr(route_template,?)>0)"
		args = append(args, clip(v, 128), clip(v, 128))
	}
	if v := q.Get("ban_state"); v == "active" || v == "clear" {
		where += " AND EXISTS(SELECT 1 FROM ip_bans b WHERE b.ip=access_records.source_ip AND b.revoked_ts IS NULL AND (b.permanent OR b.expires_ts>unixepoch()))=?"
		args = append(args, v == "active")
	}
	return where, args
}

// access uses the same filters for paging and bounded exports.
func (s *Server) access(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	export := r.Method == http.MethodPost
	if export {
		var payload M
		if !body(w, r, &payload) {
			return
		}
		q = exportFilters(payload)
		current(r).action = "access_export"
	}
	limit, offset, ok := pageBounds(q)
	if !ok {
		fail(w, 422, "invalid page")
		return
	}
	s.events.Barrier(r.Context())
	end, _ := strconv.ParseInt(q.Get("to_ts"), 10, 64)
	if end <= 0 {
		end = time.Now().Unix()
	}
	start, _ := strconv.ParseInt(q.Get("from_ts"), 10, 64)
	if start > end {
		start, end = end, start
	}
	start = max(0, start, end-31*86400)
	where, args := accessWhere(q, start, end)
	if export {
		limit, offset = 10000, 0
	} else if v := q.Get("before_id"); v != "" {
		n, e := strconv.ParseInt(v, 10, 64)
		if e != nil || n < 0 {
			fail(w, 422, "invalid cursor")
			return
		}
		where += " AND id<?"
		args = append(args, n)
	}
	rows, e := storage.Rows(s.db, "SELECT * FROM access_records"+where+" ORDER BY id DESC LIMIT ? OFFSET ?", append(args, limit+1, offset)...)
	if e != nil {
		fail(w, 503, "access unavailable")
		return
	}
	more := len(rows) > limit
	if more {
		rows = rows[:limit]
	}
	if export {
		reply(w, 200, M{"records": rows, "exported_count": len(rows), "truncated": more})
		return
	}
	window := M{"from_ts": start, "to_ts": end}
	enabled := s.db.Setting("access_log_enabled", "false") != "false"
	retention, _ := strconv.Atoi(s.db.Setting("access_retention_days", "7"))
	var next any
	if more {
		next = rows[len(rows)-1]["id"]
	}
	reply(w, 200, M{"items": rows, "page": M{"has_more": more, "next_before_id": next}, "window": window, "enabled": enabled, "retention_days": retention})
}
