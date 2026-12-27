package api

import (
	"context"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/alas"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/storage"
	"net/http"
	"net/netip"
	"strconv"
	"strings"
	"time"
)

// adbEndpoint requires an explicit port and never matches loopback, wildcard or USB serials.
func adbEndpoint(raw string) (string, string) {
	raw = strings.TrimSpace(raw)
	if raw == "" || strings.EqualFold(raw, "auto") {
		return "", "no_address"
	}
	i := strings.LastIndexByte(raw, ':')
	if i <= 0 {
		return raw, "not_network_address"
	}
	port := raw[i+1:]
	n, e := strconv.ParseUint(port, 10, 16)
	host := strings.ToLower(strings.Trim(strings.TrimSpace(raw[:i]), "[]"))
	if e != nil || n == 0 || host == "" || strings.ContainsAny(host, "/ \t\r\n") {
		return raw, "not_network_address"
	}
	endpoint := host + ":" + port
	ip, _ := netip.ParseAddr(host)
	if host == "localhost" || host == "*" || strings.HasPrefix(host, "127.") || ip.IsUnspecified() || ip.IsLoopback() {
		return endpoint, "loopback"
	}
	return endpoint, ""
}

// alasMatches uses one matching rule for the suggestions and the current administrator's missing grants.
func (s *Server) alasMatches(w http.ResponseWriter, r *http.Request) {
	save := r.Method == "POST"
	u := current(r)
	out := M{"ok": false, "error": "ALAS_NOT_CONFIGURED"}
	matches, created, skipped := []M{}, []M{}, []M{}
	if save {
		out["created"], out["skipped"] = created, skipped
		u.action = "alas_auto_bind"
	} else {
		out["matches"] = matches
	}
	v, e := s.alasSettingsSnapshot()
	if e != nil || !v.enabled || v.keyFailed {
		reply(w, 200, out)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	names, err := v.client.Discover(ctx)
	if err != nil || len(names) == 0 {
		out["error"] = "ALAS_CATALOG_EMPTY"
		reply(w, 200, out)
		return
	}
	rows, e := storage.Rows(s.db, "SELECT id,name,coalesce(nullif(address,''),id) address FROM devices")
	if e != nil {
		fail(w, 503, "devices unavailable")
		return
	}
	byEndpoint := map[string][]M{}
	count := 0
	for _, d := range rows {
		if addr, reason := adbEndpoint(d["address"].(string)); reason == "" {
			byEndpoint[addr] = append(byEndpoint[addr], d)
			count++
		}
	}
	bound, e := s.assignments(u, "")
	if e != nil {
		fail(w, 503, "bindings unavailable")
		return
	}
	linked := map[string]string{}
	for _, a := range bound {
		linked[strings.ToLower(a.Name)] = a.Device
	}
	truncated := false
	for _, name := range names {
		page, err := v.client.Fields(ctx, name, "", true)
		var serial string
		for _, field := range page.Fields {
			if strings.HasSuffix(field.Name, "Emulator_Serial") {
				serial, _ = field.Value.(string)
				break
			}
		}
		addr, state := adbEndpoint(serial)
		item := M{"config_name": name, "address": addr}
		candidates := byEndpoint[addr]
		switch {
		case err != nil:
			state = "connection_error"
			truncated = true
			item["detail"] = "ALAS unavailable"
		case state != "":
		case len(candidates) == 0:
			state = "no_device"
		case len(candidates) > 1:
			state = "ambiguous"
			item["devices"] = len(candidates)
		default:
			state = "matched"
			item["device_id"] = s.db.PublicID(candidates[0]["id"].(string))
			item["device_name"] = candidates[0]["name"]
		}
		if !save {
			item["state"] = state
			matches = append(matches, item)
		} else {
			if id, exists := linked[strings.ToLower(name)]; exists {
				state = "already_bound"
				item["device_id"] = id
			} else if state == "matched" {
				d := candidates[0]
				id := d["id"].(string)
				currentAlas, err := s.alasSettingsSnapshot()
				if err != nil || currentAlas.activeClient() != v.client || !s.sessionValid(u) {
					fail(w, 409, "ALAS connection or login changed")
					return
				}
				code, errMsg := s.saveGrant(grant{User: u.Name, Device: &id, Name: name, Run: true, Edit: true, automatic: d["address"].(string)})
				if code == 200 {
					created = append(created, item)
					continue
				}
				if code == 503 {
					fail(w, 503, "bindings unavailable")
					return
				}
				state = "device_conflict"
				if errMsg == "already_bound" {
					state = "already_bound"
				}
			}
			item["reason"] = state
			skipped = append(skipped, item)
		}
		if truncated {
			break
		}
	}
	out = M{"ok": true, "configs": len(names), "devices": count}
	if save {
		out["admin"], out["created"], out["skipped"] = u.Name, created, skipped
	} else {
		out["matches"], out["truncated"] = matches, truncated
	}
	reply(w, 200, out)
}

// checkAlasHealth keeps a failed catalog from erasing the previous running baseline.
func (s *Server) checkAlasHealth(ctx context.Context, v alasSettingsSnapshot, previous map[string]string) map[string]string {
	names, err := v.activeClient().Discover(ctx)
	if err != nil {
		return previous
	}
	states := map[string]string{}
	for _, name := range names {
		if ctx.Err() != nil {
			return previous
		}
		st := v.alasStatus(ctx, name)
		state, _ := st["status"].(string)
		state = strings.ToLower(state)
		states[name] = state
		switch state {
		case "idle", "unknown", "stopped":
			if previous[name] != "running" {
				continue
			}
		case "error", "crashed", "failed", "startup_failed", "disconnected", "unreachable":
		default:
			continue
		}
		allowed := func() bool {
			active, e := s.alasSettingsSnapshot()
			if e != nil || !active.enabled || v.client != active.client || ctx.Err() != nil {
				return false
			}
			var permit bool
			e = s.db.QueryRow(`SELECT NOT EXISTS(SELECT 1 FROM user_alas_configs WHERE config_key=?) OR EXISTS(
    SELECT 1 FROM user_alas_configs b JOIN users u USING(username) WHERE b.config_key=? AND u.enabled=1
    AND (u.expires_at IS NULL OR u.expires_at>unixepoch()) AND u.must_change_password=0 AND (u.role='admin' OR (b.can_run=1 AND EXISTS(
    SELECT 1 FROM user_devices g JOIN devices d ON d.id=g.device_id WHERE g.username=u.username AND g.device_id=b.device_id AND g.can_view=1 AND d.enabled=1))))`, strings.ToLower(name), strings.ToLower(name)).Scan(&permit)
			return e == nil && permit
		}
		if allowed() && v.control(ctx, "restart", name, allowed)["ok"] == true {
			s.guardEvent("system", name, "alas_health_restart")
		}
	}
	return states
}

// monitorHealth runs independently so a slow remote cannot block expiry or exit handling.
func (s *Server) monitorHealth(ctx context.Context) {
	if !s.cfg.Bool("ALAS_HEALTH_CHECK_ENABLED", false) {
		return
	}
	delay := time.Duration(max(0, min(3600, s.cfg.Int("ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS", 60)))) * time.Second
	interval := time.Duration(max(300, min(604800, s.cfg.Int("ALAS_HEALTH_CHECK_INTERVAL_SECONDS", 86400)))) * time.Second
	timer := time.NewTimer(delay)
	defer timer.Stop()
	var last alas.Client
	var previous map[string]string
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
			v, e := s.alasSettingsSnapshot()
			if e != nil || !v.enabled || v.client != last {
				previous = nil
			}
			if e == nil && v.enabled && !v.keyFailed {
				last = v.client
				previous = s.checkAlasHealth(ctx, v, previous)
			}
			timer.Reset(interval)
		}
	}
}
