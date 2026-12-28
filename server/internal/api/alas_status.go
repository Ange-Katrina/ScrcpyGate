package api

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"sort"
	"strings"
	"time"
)

type alasStatusEntry struct {
	value   M
	expires time.Time
	wait    chan struct{}
}

// alasClientFingerprint binds cache and guard records to one endpoint and sealed credential pair.
func alasClientFingerprint(v alasSettingsSnapshot) string {
	sum := sha256.Sum256([]byte(v.client.Base + "\x00" + v.sealed))
	return hex.EncodeToString(sum[:])
}

// cachedAlasStatus shares a short-lived result only for the same endpoint, credential and instance.
func (s *Server) cachedAlasStatus(ctx context.Context, v alasSettingsSnapshot, name string) M {
	key := alasClientFingerprint(v) + ":" + name
	for {
		s.alasStatusMu.Lock()
		if s.alasStatuses == nil {
			s.alasStatuses = map[string]*alasStatusEntry{}
		}
		entry := s.alasStatuses[key]
		if entry != nil && entry.wait != nil {
			wait := entry.wait
			s.alasStatusMu.Unlock()
			select {
			case <-ctx.Done():
				return M{"ok": false, "configured": v.enabled, "checked_at": time.Now().Unix(), "config": name, "status": "unknown", "task": ""}
			case <-wait:
			}
			continue
		}
		if entry != nil && time.Now().Before(entry.expires) {
			result := copyStatus(entry.value)
			s.alasStatusMu.Unlock()
			return result
		}
		entry = &alasStatusEntry{wait: make(chan struct{})}
		s.alasStatuses[key] = entry
		s.alasStatusMu.Unlock()

		result := v.alasStatus(ctx, name)
		ttl := 30 * time.Second
		if result["ok"] != true {
			ttl = 10 * time.Second
		} else if result["status"] == "starting" || result["status"] == "stopping" {
			ttl = 2 * time.Second
		}
		s.alasStatusMu.Lock()
		if s.alasStatuses[key] == entry {
			entry.value = copyStatus(result)
			entry.expires = time.Now().Add(ttl)
		}
		close(entry.wait)
		entry.wait = nil
		s.alasStatusMu.Unlock()
		return result
	}
}

// invalidateAlasStatus drops one instance result after a successful control action.
func (s *Server) invalidateAlasStatus(v alasSettingsSnapshot, name string) {
	s.alasStatusMu.Lock()
	delete(s.alasStatuses, alasClientFingerprint(v)+":"+name)
	s.alasStatusMu.Unlock()
}

// cachedAlasStatuses returns known statuses without opening ALAS connections.
func (s *Server) cachedAlasStatuses(v alasSettingsSnapshot) []M {
	prefix := alasClientFingerprint(v) + ":"
	s.alasStatusMu.Lock()
	defer s.alasStatusMu.Unlock()
	var statuses []M
	for key, entry := range s.alasStatuses {
		if strings.HasPrefix(key, prefix) && entry != nil && entry.value != nil && entry.wait == nil {
			statuses = append(statuses, copyStatus(entry.value))
		}
	}
	sort.Slice(statuses, func(i, j int) bool {
		return statuses[i]["config"].(string) < statuses[j]["config"].(string)
	})
	return statuses
}

// clearAlasStatuses prevents results from a disabled or unavailable connection being reused.
func (s *Server) clearAlasStatuses() {
	s.alasStatusMu.Lock()
	s.alasStatuses = nil
	s.alasStatusMu.Unlock()
}

// copyStatus gives each caller an independent response map.
func copyStatus(src M) M {
	out := M{}
	for key, value := range src {
		out[key] = value
	}
	return out
}
