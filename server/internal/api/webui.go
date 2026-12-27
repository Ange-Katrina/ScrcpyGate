package api

import (
	"context"
	"io"
	"net/http"
	"strings"
	"time"

	"github.com/Ange-Katrina/ScrcpyGate/server/internal/alas"
	"github.com/Ange-Katrina/ScrcpyGate/server/internal/storage"
	"github.com/coder/websocket"
)

const webUIPath = "/api/admin/alas/webui/"

// An opaque origin cannot carry a SameSite cookie. A one-use ticket stays out of URLs and referrers.
type webUITicket struct {
	hash, ip, app string
	client        alas.Client
}

// webUI serves ALAS in its own sandbox without granting upstream scripts access to gateway APIs.
func (s *Server) webUI(w http.ResponseWriter, r *http.Request) {
	app := "index"
	switch r.URL.RawQuery {
	case "", "app=index":
	case "app=manage":
		app = "manage"
	default:
		fail(w, 400, "invalid ALAS application")
		return
	}
	v, err := s.alasSettingsSnapshot()
	if err != nil || v.activeClient().Base == "" {
		fail(w, 503, "ALAS unavailable")
		return
	}
	page, err := v.client.WebPage(r.Context(), app)
	if err != nil || !strings.Contains(page, "<head>") {
		fail(w, 502, "ALAS WebUI unavailable")
		return
	}
	u := current(r)
	if !s.sessionValid(u) {
		fail(w, 403, "admin required")
		return
	}
	ticket := storage.Token(32)
	s.webUITickets.Store(ticket, webUITicket{u.Hash, u.ip, app, v.client})
	time.AfterFunc(time.Minute, func() { s.webUITickets.Delete(ticket) })
	// PyWebIO uses localStorage and eval. Scope both to this document, including native preferences.
	shim := `<script>(() => {
    const values = new Map();
    Object.defineProperty(window,"localStorage",{value:{
        getItem:key => values.get(key) ?? null,
        setItem:(key,value) => values.set(key,String(value)),
        removeItem:key => values.delete(key),
        clear:() => values.clear()
    }});
    const url = new URL("socket",location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    window.WebSocket = class extends WebSocket {
        constructor() { super(url,["sg-alas","` + ticket + `"]); }
    };
})();</script>`
	// Only hide menu buttons in the administrator's proxied page. Leave callbacks and sessions intact.
	if app == "index" && len(v.hiddenWebUI) > 0 {
		var css strings.Builder
		for _, id := range v.hiddenWebUI {
			if id == "AddAlas" {
				// The management icon shares a row with the button. Never hide the instance list.
				css.WriteString(`#pywebio-scope-aside>div:not([id]):has([style*="--aside-AddAlas--"]){display:none!important}`)
			} else if menuID.MatchString(id) {
				// PyWebIO rewrites a hidden wrapper's style and drops its menu ID during rendering.
				css.WriteString(`#pywebio-scope-menu div[style*="--menu-` + id + `--"]>button{display:none!important}`)
			}
		}
		shim += "<style>" + css.String() + "</style>"
	}
	u.action = "alas_webui"
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("Cross-Origin-Opener-Policy", "same-origin")
	w.Header().Set("Content-Security-Policy", "sandbox allow-scripts allow-downloads allow-forms allow-modals; default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' data:; style-src 'unsafe-inline' data:; img-src data: blob:; font-src data:; connect-src ws://"+r.Host+webUIPath+"socket wss://"+r.Host+webUIPath+"socket; frame-ancestors 'none'; base-uri 'self'; form-action 'none'")
	io.WriteString(w, strings.Replace(page, "<head>", "<head>"+shim, 1))
}

// webUISocket consumes the capability instead of accepting ambient cookies from a null origin.
func (s *Server) webUISocket(w http.ResponseWriter, r *http.Request) {
	proto, key, ok := strings.Cut(r.Header.Get("Sec-WebSocket-Protocol"), ",")
	if r.Header.Get("Origin") != "null" || !ok || proto != "sg-alas" {
		fail(w, 403, "invalid WebUI session")
		return
	}
	raw, ok := s.webUITickets.LoadAndDelete(strings.TrimSpace(key))
	u := current(r)
	if !ok {
		fail(w, 403, "expired WebUI session")
		return
	}
	ticket := raw.(webUITicket)
	session, err := s.guard.SessionHash(ticket.hash)
	if err != nil || u.ip != ticket.ip || session.Role != "admin" || !session.Active() || session.MustChange {
		fail(w, 403, "admin required")
		return
	}
	u.Session = session
	u.action = "alas_webui"
	allowed := func() bool {
		v, e := s.alasSettingsSnapshot()
		return e == nil && v.activeClient() == ticket.client && s.sessionValid(u)
	}
	p := &page{user: u.Name, hash: u.Hash, ip: u.ip, webUI: true, revoked: make(chan struct{})}
	if !s.live.register(p) {
		fail(w, 503, "shutting down")
		return
	}
	defer s.live.unregister(p)
	if !allowed() {
		fail(w, 403, "ALAS access changed")
		return
	}
	// The sandbox has a null Origin, already checked along with the session-bound ticket.
	conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true, Subprotocols: []string{"sg-alas"}})
	if err != nil {
		return
	}
	defer conn.CloseNow()
	conn.SetReadLimit(8 << 20)
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	go func() {
		defer cancel()
		ticker := time.NewTicker(3 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-p.revoked:
				return
			case <-ticker.C:
				if !allowed() {
					return
				}
			}
		}
	}()
	_ = ticket.client.Relay(ctx, ticket.app, conn, func(name string, running bool) {
		v, err := s.alasSettingsSnapshot()
		if err != nil || v.activeClient() != ticket.client || !s.sessionValid(u) {
			return
		}
		s.invalidateAlasStatus(v, name)
		if running {
			s.armALASGuard(v, name, u.Name)
		} else {
			s.clearALASGuard(v, name)
		}
	})
}
