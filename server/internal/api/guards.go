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
		check := time.NewTicker(10 * time.Second)
		active := true
		for active {
			select {
			case <-ctx.Done():
				active = false
			case <-check.C:
				active = s.db.Setting("alas_enabled", "false") == "true"
			}
		}
		check.Stop()
		cancel()
		<-done
		if ctx.Err() != nil {
			return
		}
	}
}
