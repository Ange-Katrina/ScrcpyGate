package api

import (
	"math"
	"time"
)

type watchActivity struct {
	started, input, hidden, blur, returned, renewed time.Time
	paused                                          time.Duration
}

// interval converts the typed values produced by viewerPolicy.
func interval(p M, key string, unit time.Duration) time.Duration {
	n, _ := p[key].(int)
	return time.Duration(n) * unit
}

// update uses local monotonic time. Reported ages can only bring a deadline forward.
func (a *watchActivity) update(m mediaMessage, now time.Time, p M) {
	since := func(ms int64) time.Time { return now.Add(-time.Duration(max(0, min(ms, 86400000))) * time.Millisecond) }
	if m.Active {
		a.input = now
	}
	if t := since(m.IdleMs); t.Before(a.input) {
		a.input = t
	}
	if !m.Hidden {
		a.hidden = time.Time{}
	} else if a.hidden.IsZero() {
		a.hidden = since(m.HiddenMs)
	}
	if !m.Hidden && !m.Blur {
		if !a.blur.IsZero() {
			a.paused += max(0, now.Sub(a.blur))
			a.returned = now
			a.blur = time.Time{}
		}
		return
	}
	if a.blur.IsZero() {
		a.blur = since(m.BlurMs)
		if !a.returned.IsZero() && a.blur.Sub(a.returned) >= interval(p, "viewer_focus_reset_seconds", time.Second) {
			a.paused = 0
		}
		a.returned = time.Time{}
	}
	if p["viewer_focus_enabled"] == true {
		a.paused = max(a.paused, a.blur.Sub(since(m.AwayMs)))
	}
}

// deadline applies the optional absolute limit only in legacy idle mode.
func (a *watchActivity) deadline(p M) time.Time {
	span := interval(p, "max_session_minutes", time.Minute)
	if span <= 0 || p["viewer_focus_enabled"] == true {
		return time.Time{}
	}
	if p["viewer_control_renew_enabled"] == true && !a.renewed.IsZero() {
		return a.renewed.Add(span)
	}
	return a.started.Add(span)
}

// remaining returns zero only when the session has no duration limit.
func (a *watchActivity) remaining(p M, now time.Time) int {
	if d := a.deadline(p); !d.IsZero() {
		return max(1, int(math.Ceil(d.Sub(now).Seconds())))
	}
	return 0
}

// expired keeps focus mode and legacy hidden, blur and idle timers mutually exclusive.
func (a *watchActivity) expired(p M, grid bool, now time.Time) string {
	if p["viewer_focus_enabled"] == true {
		timeout := interval(p, "viewer_focus_grace_seconds", time.Second) + interval(p, "viewer_focus_timeout_seconds", time.Second)
		if !a.blur.IsZero() && now.Sub(a.blur)+a.paused >= timeout {
			if !a.hidden.IsZero() {
				return "viewer_hidden"
			}
			return "viewer_blur"
		}
		return ""
	}
	if d := a.deadline(p); !d.IsZero() && !now.Before(d) {
		return "session_limit"
	}
	var earliest time.Time
	reason := ""
	check := func(mode string, start time.Time, delay time.Duration) {
		end := start.Add(delay)
		if !start.IsZero() && !now.Before(end) && (earliest.IsZero() || end.Before(earliest)) {
			earliest = end
			reason = "viewer_" + mode
		}
	}
	if p["viewer_hidden_stop_enabled"] == true {
		check("hidden", a.hidden, interval(p, "viewer_hidden_stop_minutes", time.Minute))
	}
	if p["viewer_blur_stop_enabled"] == true {
		check("blur", a.blur, interval(p, "viewer_blur_stop_minutes", time.Minute))
	}
	if d := interval(p, "viewer_idle_minutes", time.Minute); d > 0 && (!grid || p["viewer_grid_idle_enabled"] == true) {
		check("idle", a.input, d)
	}
	return reason
}
