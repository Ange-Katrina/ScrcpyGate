package alas

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

// WebUI requests never inherit gateway cookies, forwarded headers or redirects.
func (c Client) httpClient(ctx context.Context) (*http.Client, error) {
	tr, err := c.Transport(ctx)
	if err != nil {
		return nil, err
	}
	return &http.Client{Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, nil
}

// resource reads one bounded local PyWebIO file from the validated ALAS origin.
func resource(ctx context.Context, client *http.Client, addr string, limit int64) (string, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, addr, nil)
	if err != nil {
		return "", err
	}
	resp, err := client.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", ErrProtocol
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil || int64(len(data)) > limit {
		return "", ErrProtocol
	}
	return string(data), nil
}

var assetPath = regexp.MustCompile(`(?:src|href)=["']/?(pywebio_static/[a-zA-Z0-9_/-]+(?:\.[a-zA-Z0-9_-]+)*\.(js|css))["']`)

// WebPage embeds the local resources because an opaque sandbox cannot send the admin cookie.
func (c Client) WebPage(ctx context.Context, app string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	client, err := c.httpClient(ctx)
	if err != nil {
		return "", err
	}
	// All page assets share one short-lived, address-pinned transport.
	client.Transport.(*http.Transport).DisableKeepAlives = false
	defer client.CloseIdleConnections()
	page, err := resource(ctx, client, c.Base+"/?app="+app, 1<<20)
	if err != nil {
		return "", err
	}
	assets := assetPath.FindAllStringSubmatch(page, 41)
	if len(assets) == 0 || len(assets) > 40 {
		return "", ErrProtocol
	}
	replacements := make([]string, 0, 2*len(assets))
	remaining := int64(6 << 20)
	for _, a := range assets {
		data, err := resource(ctx, client, c.Base+"/"+a[1], remaining)
		if err != nil {
			return "", err
		}
		remaining -= int64(len(data))
		mime := "text/javascript"
		if a[2] == "css" {
			mime = "text/css"
		}
		attr, _, _ := strings.Cut(a[0], "=")
		replacements = append(replacements, a[0], attr+`="data:`+mime+";base64,"+base64.StdEncoding.EncodeToString([]byte(data))+`"`)
	}
	return strings.NewReplacer(replacements...).Replace(page), nil
}

// dial opens a new PyWebIO session, never an existing upstream session ID.
func (c Client) dial(ctx context.Context, app string) (*websocket.Conn, error) {
	client, err := c.httpClient(ctx)
	if err != nil {
		return nil, err
	}
	conn, _, err := websocket.Dial(ctx, "ws"+c.Base[4:]+"/?app="+app+"&session=NEW", &websocket.DialOptions{HTTPClient: client, HTTPHeader: http.Header{"Origin": {c.Base}}})
	if err == nil {
		conn.SetReadLimit(8 << 20)
	}
	return conn, err
}

type webUIInstance struct {
	name    string
	running bool
}

// update watches the native scheduler without interpreting the log stream or task buttons.
func (i *webUIInstance) update(data []byte) (string, bool) {
	if !bytes.Contains(data, []byte("localStorage.setItem")) && !bytes.Contains(data, []byte("scope-scheduler_btn")) && !bytes.Contains(data, []byte("scope-header_status")) {
		return "", false
	}
	var f frame
	if json.Unmarshal(data, &f) != nil {
		return "", false
	}
	w := f.Spec
	if f.Command == "run_script" && w.Code == "localStorage.setItem(key, value)" && w.Args.Key == "aside" {
		*i = webUIInstance{name: Name(w.Args.Value)}
	}
	if f.Command != "output" || i.name == "" {
		return "", false
	}
	if !i.running && w.Scope == "#pywebio-scope-scheduler_btn" && w.Type == "buttons" && w.Callback != "" && len(w.Buttons) == 1 && !w.Buttons[0].Disabled && w.Buttons[0].Color == "off" && w.Buttons[0].Value == float64(0) {
		i.running = true
		return i.name, true
	}
	// A switch returning to Start also occurs on a crash. Only the inactive header confirms a normal stop.
	if i.running && w.Scope == "#pywebio-scope-header_status" && len(w.Data.Contents) > 0 && strings.Contains(w.Data.Contents[0].Content, "text-secondary") {
		i.running = false
		return i.name, false
	}
	return "", false
}

// Relay copies native text and upload frames. Answer the first password lookup server-side.
func (c Client) Relay(ctx context.Context, app string, browser *websocket.Conn, changed func(string, bool)) error {
	dial, done := context.WithTimeout(ctx, 8*time.Second)
	upstream, err := c.dial(dial, app)
	done()
	if err != nil {
		return err
	}
	defer upstream.CloseNow()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		defer cancel()
		for {
			kind, data, err := browser.Read(ctx)
			if err != nil || upstream.Write(ctx, kind, data) != nil {
				return
			}
		}
	}()
	var instance webUIInstance
	login := c.password != ""
	for {
		kind, data, err := upstream.Read(ctx)
		if err != nil {
			return err
		}
		if login && kind == websocket.MessageText {
			var msg frame
			if json.Unmarshal(data, &msg) == nil {
				if msg.Command == "run_script" && msg.Spec.Eval && msg.Spec.Code == "localStorage.getItem(key)" && msg.Spec.Args.Key == "password" {
					login = false
					if err := wsjson.Write(ctx, upstream, Payload{"event": "js_yield", "task_id": msg.Task, "data": c.password}); err != nil {
						return err
					}
					continue
				}
				if msg.Command == "input_group" || msg.Spec.Scope == "#pywebio-scope-aside" {
					login = false
				}
			}
		}
		if app == "index" && kind == websocket.MessageText {
			if name, running := instance.update(data); name != "" {
				changed(name, running)
			}
		}
		if err := browser.Write(ctx, kind, data); err != nil {
			return err
		}
	}
}
