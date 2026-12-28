package api

import (
	"context"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/audit"
	"time"
)

// guardEvent records completed automation without exposing WebUI credentials or config contents.
func (s *Server) guardEvent(user, name, action string) {
	if s.events != nil {
		s.events.Write(audit.Event{User: user, Action: action, Target: name, Status: 200, Method: "SYSTEM"})
	}
}

// MonitorALAS checks persisted instance guards while ALAS is enabled.
func (s *Server) MonitorALAS(ctx context.Context) {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			v, err := s.alasSettingsSnapshot()
			if err == nil && v.enabled && !v.keyFailed {
				s.checkALASGuards(ctx, v)
			}
		}
	}
}
