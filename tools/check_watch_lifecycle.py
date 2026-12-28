"""Offline Chromium regression checks. Run python -m tools.check_watch_lifecycle with Playwright."""
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit


def check_grid_layout(browser):
    """Exercise the real grid CSS and controller without a device or HTTP server."""
    page = browser.new_page(has_touch=True, viewport={"width": 320, "height": 568})
    static = Path(__file__).resolve().parents[1] / "static"
    page.route("**/*", lambda route: route.abort())
    page.set_content('<!doctype html><main class="app is-grid"><div class="workspace"></div></main>')
    page.evaluate("""html => {
      const doc = new DOMParser().parseFromString(html, 'text/html');
      for (const id of ['view-switch','mg-auto-layout','mg-start-all','mg-stop-all','mg-refresh',
                        'mg-control-mode','mg-control-all','mg-sync-control','mg-control-status']) {
        if (!doc.querySelector('.topnav #' + id)) throw Error('not in header: ' + id);
      }
      if (doc.querySelector('[data-view=single]') || !doc.querySelector('#sidebar #mg-add-device'))
        throw Error('unexpected device navigation');
      if (!doc.querySelector('.topnav #status-pill') || !doc.querySelector('#workspace #ctrl-dock'))
        throw Error('single-device status belongs in the header, controls under the screen');
      if (!doc.querySelector('#sidebar #mg-alas-list')) throw Error('missing sidebar status');
      const section = doc.getElementById('mirror-grid');
      section.hidden = false;
      document.querySelector('.workspace').appendChild(section);
    }""", (static / 'pages/mirror.html').read_text(encoding='utf-8'))
    page.add_style_tag(path=str(static / "css/mirror-page.css"))
    for script in ("page-runtime.js", "viewer-policy.js", "mirror-grid-control.js", "mirror-grid.js"):
        page.add_script_tag(path=str(static / "shared" / script))
    grid = page.evaluate_handle("""() => {
      const grid = ScrcpyGateMirrorGrid.create({orientation:'device'}), host = document.querySelector('.mg-grid');
      grid.mount(host);
      grid.render(Array.from({length:6}, (_,i) => ({id:String(i+1),online:true})));
      for (const button of host.querySelectorAll('[data-action=control]')) button.hidden = false;
      for (const video of host.querySelectorAll('video')) {
        Object.defineProperties(video, {videoWidth:{writable:true}, videoHeight:{writable:true}});
      }
      return grid;
    }""")
    # The same phone landscape must not inherit a previous portrait or desktop row count.
    for width, height, columns, minimum in [
        (320, 568, 1, 248), (390, 844, 2, 248), (844, 390, 3, 140),
        # The taller desktop workspace now fits two rows of three larger portrait frames.
        (390, 844, 2, 248), (1440, 960, 3, 108), (844, 390, 3, 140),
    ]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("""async ([cols, minimum]) => {
          const work = document.querySelector('.workspace'), host = document.querySelector('.mg-grid');
          const check = (ok, name) => { if (!ok) throw Error(innerWidth + 'px: ' + name); };
          const frame = () => new Promise(requestAnimationFrame);
          const landscape = innerWidth === 844;
          for (const video of host.querySelectorAll('video')) {
            [video.videoWidth, video.videoHeight] = landscape ? [1920,1080] : [1080,1920];
            video.dispatchEvent(new Event('loadedmetadata'));
          }
          work.scrollTop = 0;
          await frame(); await frame(); await frame();
          const tiles = [...host.children], boxes = tiles.map(t => t.getBoundingClientRect());
          const actual = new Set(boxes.map(b=>b.left)).size;
          check(tiles.length===6 && actual===cols, `expected ${cols} columns, got ${actual}`);
          check(boxes.every(b => Math.abs(b.width-boxes[0].width)<1 && Math.abs(b.height-boxes[0].height)<1), 'unequal tiles');
          check(work.scrollWidth<=work.clientWidth && host.scrollWidth<=host.clientWidth, 'horizontal overflow');
          check(tiles.every(t=>t.querySelector('.mg-stage').clientHeight>=minimum), 'preview too short');
          for (const tile of tiles) {
            const stage = tile.querySelector('.mg-stage').getBoundingClientRect(), video = tile.querySelector('video');
            check(Math.abs(stage.width - stage.height * video.videoWidth / video.videoHeight) < 1, 'incorrect stage aspect');
            check(getComputedStyle(video).objectFit === 'contain', 'cropped stream');
          }
          if (minimum > 108) {
            check(host.scrollHeight<=host.clientHeight+1 && work.scrollHeight>work.clientHeight, 'nested vertical scroll');
            for (const btn of host.querySelectorAll('.mg-btn:not([hidden])')) {
              const box = btn.getBoundingClientRect(), tile = btn.closest('.mg-tile').getBoundingClientRect();
              check(box.width>=44 && box.height>=44 && box.left>=tile.left && box.right<=tile.right, 'touch target');
            }
            work.scrollTop = work.scrollHeight;
            const last = tiles.at(-1).querySelector('.mg-actions').getBoundingClientRect();
            check(last.bottom<=innerHeight && last.top>=work.getBoundingClientRect().top, 'unreachable controls');
          } else check(work.scrollHeight<=work.clientHeight+1, 'stale mobile height');
        }""", [columns, minimum])
    # Mixed streams must keep their own decoded proportions, including when portrait is forced.
    page.set_viewport_size({"width": 1440, "height": 960})
    page.evaluate("""async grid => {
      const host = document.querySelector('.mg-grid'), videos = [...host.querySelectorAll('video')];
      const sizes = [[960,640],[640,960],[2400,1080],[1080,2400],[1280,720],[800,800]];
      videos.forEach((video, i) => {
        [video.videoWidth, video.videoHeight] = sizes[i];
        video.dispatchEvent(new Event('resize'));
      });
      for (const mode of ['device','portrait','device']) {
        grid.setOrientation(mode);
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (host.scrollWidth > host.clientWidth + 1 || host.scrollHeight > host.clientHeight + 1)
          throw Error('mixed streams must fit the desktop workspace');
        videos.forEach((video, i) => {
          const stage = video.closest('.mg-stage').getBoundingClientRect(), box = video.getBoundingClientRect();
          const [w,h] = sizes[i], rotated = mode === 'portrait' && w > h;
          if (stage.height < 44 || Math.abs(stage.width - stage.height * (rotated ? h/w : w/h)) >= 1 ||
              Math.abs(box.width - stage.width) >= 1 || Math.abs(box.height - stage.height) >= 1 ||
              video.closest('.mg-tile').classList.contains('is-rotated') !== rotated)
            throw Error(`${mode}: incorrect frame geometry for ${w}x${h}`);
        });
      }
    }""", grid)
    # Resize the linked pane without changing the viewport or replacing its players.
    page.set_viewport_size({"width": 1800, "height": 960})
    page.add_style_tag(path=str(static / "css/mirror-linked.css"))
    page.evaluate("""async grid => {
      const host = document.querySelector('.mg-grid');
      document.querySelector('.app').classList.add('is-linked');
      host.style.flex = '0 0 800px';
      grid.render(['a','b','c','d'].map(id => ({id,online:true})));
      const players = [...host.querySelectorAll('video')];
      for (const v of players) {
        Object.defineProperties(v, {videoWidth:{value:1280}, videoHeight:{value:720}});
        v.dispatchEvent(new Event('loadedmetadata'));
      }
      for (const [width, columns] of [[260,1],[grid.linkedWidth(1600,800),2],[900,2],[260,1]]) {
        host.style.width = width + 'px';
        for (let n=0;n<3;n++) await new Promise(requestAnimationFrame);
        const rects = [...host.children].map(t => t.getBoundingClientRect());
        if (new Set(rects.map(r=>r.left)).size !== columns || new Set(rects.map(r=>r.top)).size !== 4/columns)
          throw Error(`linked pane ${width}: expected ${columns} columns`);
        if (host.scrollWidth > host.clientWidth+1 || host.scrollHeight > host.clientHeight+1 ||
            !players.every((v,i) => v === host.children[i].querySelector('video')))
          throw Error('linked reflow overflowed or recreated a player');
      }
    }""", grid)
    page.close()


def check_instance_navigation(browser):
    """Click through the real workbench coordinator, including the shared panel manager."""
    page = browser.new_page()
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "server/internal/web/pages.json").read_text(encoding="utf-8"))
    config = json.dumps({"endpoints": manifest["endpoints"]})
    scripts = "".join(manifest["scripts"]["mirror.html"])
    html = (root / "static/pages/mirror.html").read_text(encoding="utf-8")
    html = html.replace("</head>", f"<script>window.ScrcpyGateConfig={config}</script>{scripts}</head>")
    admin = {"username": "operator", "role": "admin"}
    responses = {
        "/api/me": {"user": admin},
        "/api/notifications": {"items": [], "unread": 0},
        "/api/workbench/snapshot": {"user": admin, "alas_enabled": True, "devices": []},
        "/api/admin/overview/alas": {"enabled": True, "config_statuses": [{"config": "Example"}]},
        "/api/alas/config-fields": {"task": "Main", "tasks": [{"id": "Main", "label": "Main"}],
                                    "fields": [{"name": "Field", "type": "text", "value": "sample"}], "can_edit": True},
    }

    def respond(route):
        """Serve the actual page assets and a local device-free ALAS catalog."""
        path = urlsplit(route.request.url).path
        if path == "/mirror":
            return route.fulfill(body=html, content_type="text/html")
        asset = (root / path.lstrip("/")).resolve()
        if asset.is_relative_to(root / "static") and asset.is_file():
            return route.fulfill(path=asset)
        return route.fulfill(json={"ok": True, **responses.get(path, {})})

    errors = []
    page.on("pageerror", errors.append)
    page.route("**/*", respond)
    page.route_web_socket("**/*", lambda socket: None)
    page.goto("http://localhost/mirror")
    page.locator(".mg-alas-item").click(timeout=5000)
    assert not errors, errors
    field = page.locator("#alas-inline-native input")
    field.fill("draft", timeout=3000)
    page.locator("#view-linked").click()
    assert page.locator(".app.is-linked").count() and field.input_value() == "draft"
    assert not errors, errors
    page.close()


def check_linked_workbench(browser):
    """Resize the linked view with a live native editor and reorder the sidebar offline."""
    static = Path(__file__).resolve().parents[1] / "static"
    page = browser.new_page(has_touch=True, viewport={"width": 1440, "height": 960})
    # A non-opaque origin exercises localStorage rather than the in-memory fallback.
    page.route("**/*", lambda route: route.fulfill(body="<!doctype html>", content_type="text/html"))
    page.goto("http://localhost/mirror")
    for style in ("mirror-page.css", "alas-native.css", "mirror-order.css", "mirror-linked.css"):
        page.add_style_tag(path=str(static / "css" / style))
    page.evaluate("""html => {
      const app = new DOMParser().parseFromString(html, 'text/html').querySelector('.app');
      document.body.append(app);
      app.classList.add('is-grid', 'is-linked');
      document.getElementById('mirror-grid').hidden = document.getElementById('alas-inline').hidden = false;
      window.ScrcpyGateI18n = {t:String};
      window.ScrcpyGateApi = {request:async (path, {query}) => ({
        task:'Main', tasks:[{id:'Main',label:'Main'}], can_edit:true,
        fields:[{name:'Main_Test',type:'text',value:query.config}]
      })};
    }""", (static / "pages/mirror.html").read_text(encoding="utf-8"))
    for script in ("mirror-order.js", "mirror-instances.js", "alas-native.js", "mirror-linked-layout.js"):
        page.add_script_tag(path=str(static / "shared" / script))
    page.evaluate("""() => {
      ScrcpyGateLinkedLayout.create({app:document.querySelector('.app'),
        workspace:document.getElementById('workspace'), handle:document.getElementById('linked-resize')});
      let user;
      const instances = ScrcpyGateMirrorInstances.create({tr:String, username:() => user,
        open:ScrcpyGateAlas.openInline, removed:ScrcpyGateAlas.closeInline});
      window.showAccount = (name, device) => {
        user = name;
        instances.sync(device);
        instances.assigned(device, ['A', 'B']);
      };
      showAccount('one', 'd1');
    }""")

    # Real pointer capture, including when the finger moves beyond the grip.
    cdp = page.context.new_cdp_session(page)

    def drag(handle, dx=0, dy=0):
        handle.tap(trial=True)  # Wait for a stable, unobstructed target before using viewport coordinates.
        box = handle.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x + dx, "y": y + dy}]})
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    grips = page.locator("#mg-alas-list .mirror-order-handle")
    names = page.locator("#mg-alas-list .mg-alas-name")
    drag(grips.first, dy=grips.last.bounding_box()["y"] - grips.first.bounding_box()["y"])
    assert names.all_text_contents() == ["B", "A"], "grip drag did not reorder the sidebar"
    for account, device, expected in [
        ("two", "d1", ["A", "B"]), ("one", "d2", ["A", "B"]), ("one", "d1", ["B", "A"]),
    ]:
        page.evaluate("args => showAccount(...args)", [account, device])
        assert names.all_text_contents() == expected, (account, device)

    page.locator("#mg-alas-list .mg-alas-item").first.click()
    field = page.locator("#alas-inline-native input")
    assert field.input_value() == "B" and not page.locator("#alas-inline iframe").count()
    assert page.locator("#alas-inline-title").is_hidden() and page.locator("#alas-inline-native .alas-native-bar").is_visible()
    field.fill("unsaved")
    divider = page.locator("#linked-resize")
    pane = page.locator("#mirror-pane")
    width = pane.bounding_box()["width"]
    drag(divider, dx=80)
    assert pane.bounding_box()["width"] > width, "split drag did not resize the viewer"
    divider.dblclick()
    assert pane.bounding_box()["width"] == width, "double click did not restore automatic sizing"

    page.set_viewport_size({"width": 390, "height": 844})
    page.locator('#linked-resize[aria-orientation="horizontal"]').wait_for()
    viewer, editor = pane.bounding_box(), page.locator("#alas-inline").bounding_box()
    assert viewer["y"] + viewer["height"] <= editor["y"] and editor["x"] + editor["width"] <= 390
    drag(divider, dy=60)
    assert pane.bounding_box()["height"] > viewer["height"], "stacked divider ignored vertical touch"
    assert field.input_value() == "unsaved", "resizing discarded the pending edit"
    page.close()


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
        check_grid_layout(browser)
        check_linked_workbench(browser)
        check_instance_navigation(browser)
        page = browser.new_page()
        page.route("http://localhost/**", lambda route: route.fulfill(body="<html></html>", content_type="text/html"))
        page.goto("http://localhost/mirror")
        page.evaluate("""() => {
          window.ScrcpyGateConfig = {};
          window.sockets = [];
          window.WebSocket = class {
            constructor(url) { this.url = url; sockets.push(this); }
            close() { this.closed = true; }
          };
        }""")
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/api.js"))
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/session.js"))
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/raw-v2.js"))
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/viewer-policy.js"))
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/mirror-transport.js"))
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/v2-adapter.js"))
        page.evaluate("""async () => {
          function check(value, name) { if (!value) throw Error(name); }
          const call = (name, deviceId) => ScrcpyGateApi.configured('sessions.' + name, {body:{deviceId}});
          const start = id => call('create', id);
          const stop = id => call('stop', id);
          const reply = {ok:true, viewer_token:'test', viewer_stop:{viewer_hidden_stop_enabled:true, viewer_hidden_stop_minutes:8}, sessions:{
            A:{running:true, control_lock:{username:'other'}}, B:{running:true}
          }};
          const released = [], requests = [];
          let onStart = () => ({ok:false, error:'start failed'});
          let onStop = () => ({ok:true});
          ScrcpyGateApi.request = async (path, opts) => {
            requests.push(path);
            if (path.endsWith('/start')) {
              check(opts.query.compact === true, 'compact start');
              return onStart();
            }
            if (path.endsWith('/stop-self')) {
              released.push([path, opts.body.viewer_token]);
              return onStop();
            }
            return {};
          };
          const failure = await start('B').then(() => null, e => e.message);
          check(requests.length === 1, 'no preferences round trip');
          check(failure === 'start failed' && !sockets.length, 'start failure');

          let finish;
          onStart = () => new Promise(resolve => { finish = resolve; });
          const pending = start('B');
          await new Promise(resolve => setTimeout(resolve, 0));
          await stop('B');
          finish(reply);
          check((await pending).stale && !sockets.length, 'cancel pending start');
          check(released.length === 1 && released[0][1] === 'test', 'release reservation');

          onStart = () => reply;
          const b = await start('B');
          check(ScrcpyGateV2.state.viewerStopSettings.viewer_hidden_stop_minutes === 8, 'viewer policy');
          check(b.session.controller === 'free' && b.session.running, 'select session by device');
          onStop = () => new Promise(resolve => { finish = resolve; });
          const stopping = stop('B');
          await start('B');
          finish({ok:true});
          await stopping;
          check(sockets[0].closed && !sockets[1].closed, 'late stop');
          onStop = () => ({ok:true});

          for (const success of [false, true]) {
            await start('A');
            let signal;
            const retry = new Promise(resolve => { signal = resolve; });
            onStart = () => new Promise((resolve, reject) => {
              finish = () => success ? resolve({...reply, viewer_token:'old'}) : reject({detail:{status:403}});
              signal();
            });
            sockets.at(-1).onclose({code:1006});
            await Promise.race([retry, new Promise((_,reject) => setTimeout(() => reject(Error('no retry')), 3000))]);
            ScrcpyGateV2.suspendWatchForSwitch();
            onStart = () => reply;
            await start('B');
            const active = sockets.at(-1);
            finish();
            await new Promise(resolve => setTimeout(resolve, 0));
            check(active === sockets.at(-1) && !active.closed, 'stale reconnect');
            if (success) check(released.at(-1).join() === '/api/devices/A/mirror/stop-self,old', 'release old retry');
          }
        }""")
        page.evaluate("""async () => {
          let received;
          ScrcpyGateApi.request = async (path, opts) => { received = opts.body; return {ok:true}; };
          await ScrcpyGateApi.configured('sessions.viewer.start', {
            body:{deviceId:'A', thumbnail:true, thumbnailFps:5}
          });
          if (received.profile !== 'grid' || received.max_fps !== 5 || Object.keys(received).length !== 2)
            throw Error('grid must submit only the preview preset and rate');
        }""")
        # Exercise the page coordinator with delayed HTTP responses, without a live Android device.
        source = (Path(__file__).resolve().parents[1] / "static/shared/mirror-page.js").read_text(encoding="utf-8")
        # Explicitly hidden navigation stays hidden. Migrate only existing secondary navigation.
        dock = source[source.index("var DOCK_MENU_IDS="):source.index("function dockFeatureEnabled(")]
        page.evaluate("""() => {
        """ + dock + """
          if (!dockMenuLayout().level1.includes('nav')) throw Error('default navigation missing');
          dockLayout = {level1:['watch','rotate'],level2:[]};
          if (dockMenuLayout().level1.includes('nav')) throw Error('hidden navigation restored');
          dockLayout.level2.push('nav');
          const menu = dockMenuLayout();
          if (!menu.level1.includes('nav') || menu.level2.includes('nav')) throw Error('legacy navigation');
        }""")
        coordinator = source[source.index("var fullscreenRequest="):source.index("function applyFullscreenState(")]
        page.evaluate("""async () => {
          let watchRequestGeneration=1, selectedDevice={id:'B'}, fullscreenActive=true, watchState='idle';
          const calls=[], notices=[];
          const showToast = text => notices.push(text);
          const rateText = String;
          const originalApi = ScrcpyGateApi.configured;
          ScrcpyGateApi.isConfigured = () => true;
          ScrcpyGateApi.configured = (_, opts) => new Promise(done => calls.push({done, ...opts.body}));
        """ + coordinator + """
          await setFullscreenQuality(true);
          if (calls.length) throw Error('no fullscreen request before playback');
          watchState='playing';
          const enter=setFullscreenQuality(true);
          fullscreenActive=false;
          setFullscreenQuality(false,true);
          calls[0].done({fullscreen_profile:'sharp'});
          await enter;
          if (calls.length!==2 || calls[1].fullscreen || notices.length) throw Error('restore after rapid exit');
          calls[1].done({});
          await new Promise(resolve => setTimeout(resolve, 0));
          fullscreenActive=true;
          const stale=setFullscreenQuality(true);
          watchRequestGeneration++;
          selectedDevice={id:'A'};
          ScrcpyGateV2.state.deviceId='A';
          const current=setFullscreenQuality(true);
          calls[2].done({fullscreen_profile:'sharp'});
          await stale;
          if (notices.length || calls[3].deviceId!=='A') throw Error('stale fullscreen response');
          calls[3].done({fullscreen_profile:'sharp'});
          await current;
          if (notices.length!==1) throw Error('missing fullscreen response');
          ScrcpyGateApi.configured = originalApi;
        }""")
        # A single viewer can receive multiple foreground events while waiting for
        # access diagnosis, a backoff timer, or the start response. Exercise all
        # three phases without waiting through the production retry delays.
        page.evaluate("""async () => {
          const check = (ok, why) => { if (!ok) throw Error(why); };
          const state = ScrcpyGateV2.state;
          const realTimer = window.setTimeout, realClear = window.clearTimeout;
          const realRandom = Math.random, realRequest = ScrcpyGateApi.request;
          const retryMs = ScrcpyGateV2.videoReconnect.retryDelays;
          const timers = new Set();
          let hidden=false, diagnose, finish, started=0;
          const settle = () => new Promise(r => realTimer(r, 0));
          const show = () => {
            hidden=true; document.dispatchEvent(new Event('visibilitychange'));
            hidden=false; document.dispatchEvent(new Event('visibilitychange'));
          };
          ScrcpyGateV2.suspendWatchForSwitch();
          try {
            Object.defineProperty(document,'hidden',{configurable:true,get:()=>hidden});
            Math.random = () => 0.5;
            window.setTimeout = (fn, ms, ...args) => {
              if (!retryMs.includes(ms)) return realTimer(fn, ms, ...args);
              const timer={fn,ms}; timers.add(timer); return timer;
            };
            window.clearTimeout = id => { if (!timers.delete(id)) realClear(id); };
            window.ScrcpyGateAccess = {check: () => new Promise(r => { diagnose=r; })};
            const reply = {ok:true, viewer_token:'first', sessions:{F:{running:true}}};
            ScrcpyGateApi.request = async path => {
              if (!path.endsWith('/start')) return {ok:true};
              started++;
              return started===1 ? reply : new Promise(r => { finish=r; });
            };
            await ScrcpyGateApi.configured('sessions.create',{body:{deviceId:'F'}});
            const count = sockets.length;
            sockets.at(-1).onclose({code:1006});
            for(let i=0;i<7;i++) show();
            check(state.watchActive && timers.size===0 && started===1, 'foreground cannot consume retries or bypass access check');
            diagnose({blocked:false}); await settle();
            const timer = timers.values().next().value;
            show(); show();
            check(timers.size===1 && timers.has(timer) && timer.ms===1000, 'foreground keeps the original retry deadline');
            timers.delete(timer); timer.fn(); await settle();
            for(let i=0;i<7;i++) show();
            check(state.watchActive && started===2 && !timers.size, 'foreground cannot create parallel reservations');
            finish({...reply, viewer_token:'fresh'}); await settle();
            check(sockets.length===count+1 && sockets.at(-1).url.includes('viewer_token=fresh'), 'retry still opens a fresh socket');
            sockets.at(-1).onclose({code:1006});
            await settle();
            show();
            diagnose({blocked:true}); await settle();
            check(!state.watchActive && !timers.size && started===2, 'denied access cannot be retried from foreground');
          } finally {
            ScrcpyGateV2.suspendWatchForSwitch();
            delete document.hidden;
            delete window.ScrcpyGateAccess;
            Math.random=realRandom; ScrcpyGateApi.request=realRequest;
            window.setTimeout=realTimer; window.clearTimeout=realClear;
          }
        }""")
        for script in ("page-runtime.js", "input.js", "mirror-grid-control.js", "mirror-grid.js"):
            page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared" / script))
        # Drive a real tile button and its HTTP/WS adapter. Only the server, decoder,
        # and long backoff delays are simulated; verify decoded input as well as UI state.
        page.evaluate("""async () => {
          const assert = (ok, why) => { if (!ok) throw Error(why); };
          const realTimer = window.setTimeout.bind(window), realRequest = ScrcpyGateApi.request;
          const delays = [], starts = [], stopped = [], reservations = new Set(), fed = [], acks = [];
          const oldPlayer = window.JMuxer;
          const host = document.createElement('div');
          document.body.append(host);
          let pending, delayStart = false;
          const grid = ScrcpyGateMirrorGrid.create();
          const settle = () => new Promise(r => realTimer(r, 0));
          const wait = async f => {
            for (let i=0; i<100; i++) { if (f()) return; await new Promise(r => realTimer(r, 10)); }
            throw Error('grid transition timed out');
          };
          ScrcpyGateV2.suspendWatchForSwitch();
          try {
            window.setTimeout = (fn, ms, ...args) => {
              if ([1500, 3000, 6000].includes(ms)) { delays.push(ms); ms = 0; }
              return realTimer(fn, ms, ...args);
            };
            window.JMuxer = class {
              constructor(opts) { this.opts = opts; this.frameDuration = 33; }
              feed(x) { fed.push(x.video[3]); }
              destroy() {}
            };
            ScrcpyGateApi.request = async (path, opts) => {
              if (path.endsWith('/stop-self')) { stopped.push(opts.body); return {ok:true}; }
              assert(path.endsWith('/start'), 'unexpected request: ' + path);
              starts.push(opts.body);
              const token = 'tile-' + starts.length;
              reservations.add(token);
              if (delayStart) await new Promise(r => { pending = r; });
              return {ok:true, viewer_token:token};
            };
            const hello = ws => {
              const url = new URL(ws.url), token = url.searchParams.get('viewer_token');
              assert(url.searchParams.get('view') === 'grid' && reservations.delete(token),
                'reconnect must consume a fresh grid reservation');
              ws.readyState = 1;
              ws.send = raw => { const msg = JSON.parse(raw); if (msg.type === 'rate_ack') acks.push([token, msg]); };
              ws.onopen();
              ws.onmessage({data:JSON.stringify({type:'hello', client_id:'c-'+token, video_transport:'raw-v2'})});
            };
            const probe = (ws, token) => ws.onmessage({data:JSON.stringify({type:'rate_probe', token})});
            const packet = (ws, seq, key) => {
              const bytes=new Uint8Array(36), view=new DataView(bytes.buffer);
              bytes.set([83,71,86,50,1, key ? 1 : 0, 0,32]);
              view.setUint32(8,seq); view.setUint32(12,1); view.setUint32(28,4);
              bytes.set([0,0,1,key ? 0x65 : 0x41],32);
              ws.onmessage({data:bytes.buffer});
            };
            const close = ws => { ws.readyState=3; return ws.onclose({code:1006}); };
            grid.mount(host); grid.render([{id:'G',name:'G',online:true,permission:true}]);
            grid.setThumbnailFps(5);
            await grid.setActive(true);
            const begin = sockets.length;
            host.querySelector('[data-action="start"]').click();
            await wait(() => sockets.length === begin+1);
            let ws=sockets.at(-1); hello(ws); packet(ws,30,true); packet(ws,31,false);
            probe(ws,'first'); probe(ws,'');
            ws.readyState=0; probe(ws,'not-open'); ws.readyState=1;
            const retired = ws;
            await close(ws);
            await wait(() => sockets.length === begin+2);
            ws=sockets.at(-1); hello(ws); packet(ws,1,false); packet(ws,2,true); packet(ws,3,false);
            retired.readyState=1; probe(retired,'stale'); probe(ws,'second');
            assert(JSON.stringify(acks) === JSON.stringify([
              ['tile-1',{type:'rate_ack',token:'first'}],
              ['tile-2',{type:'rate_ack',token:'second'}]
            ]), 'only the current open grid socket acknowledges its probe');
            assert(fed.join() === '101,65,101,65', 'new decoder must wait for restarted IDR');
            assert(host.querySelector('[data-state="playing"]'), 'reconnected grid must return to playing');
            assert(starts.every(x => x.profile==='grid' && x.max_fps===5), 'keep grid quality across reconnect');
            // Brief successes at WS-open (or even one picture) cannot restart the retry budget.
            for (let i=0; i<2; i++) {
              const before=sockets.length;
              await close(ws); await wait(() => sockets.length === before+1);
              ws=sockets.at(-1); hello(ws);
            }
            await close(ws);
            assert(delays.join() === '1500,3000,6000' && !grid.isLive('G'), 'three bounded attempts');
            // Stop while the next start reservation is pending. No stale socket or reservation survives.
            host.querySelector('[data-action="start"]').click();
            await wait(() => starts.length===5); await settle();
            ws=sockets.at(-1); hello(ws); delayStart=true;
            await close(ws);
            await wait(() => !!pending);
            const before=sockets.length;
            host.querySelector('[data-action="stop"]').click();
            pending(); await wait(() => stopped.some(s => s.viewer_token==='tile-6'));
            assert(!grid.isLive('G') && sockets.length===before, 'stopped tile cannot be resurrected');
          } finally {
            grid.destroy(); host.remove(); ScrcpyGateApi.request=realRequest;
            window.JMuxer=oldPlayer; window.setTimeout=realTimer;
          }
        }""")
        # Keep real grid, lease and ScrcpyInput handlers; fake only capture and the network.
        page.evaluate("""async () => {
          const check = (ok, why) => { if (!ok) throw Error(why); };
          const settle = () => new Promise(r => setTimeout(r, 0));
          const realRequest = ScrcpyGateApi.request, oldPlayer = window.JMuxer;
          const host = document.createElement('div'), controlMode = document.createElement('button');
          const syncControl = document.createElement('button'), grid = ScrcpyGateMirrorGrid.create();
          document.body.append(controlMode, syncControl, host);
          const devices = ['A','B','C'].map(id => ({id, name:id, online:true, permission:true, canControl:true}));
          const tile = id => host.querySelector(`[data-device-id="${id}"]`);
          const button = id => tile(id).querySelector('[data-action="control"]');
          const pressed = el => el.getAttribute('aria-pressed') === 'true';
          const receive = (ws, msg) => ws.onmessage({data:JSON.stringify(msg)});
          const commands = [], requests = [], videos = {}, controls = {};
          async function open(id, kind) {
            const before = sockets.length;
            tile(id).querySelector(`[data-action="${kind==='video'?'start':'control'}"]`).click();
            await settle();
            const ws = sockets.at(-1);
            check(sockets.length===before+1 && new URL(ws.url).pathname===`/ws/devices/${id}/${kind}`, 'open '+id+' '+kind);
            ws.readyState=1; ws.bufferedAmount=0; ws.frames=[];
            ws.send = data => typeof data==='string' ? commands.push(JSON.parse(data)) : ws.frames.push(new DataView(data));
            ws.onopen();
            receive(ws, {type:'hello', device_id:id, client_id:kind+id, video_transport:'legacy-annexb'});
            return ws;
          }
          const tap = (video, types=['mousedown','mouseup']) => {
            const rect = video.getBoundingClientRect();
            for (const type of types) video.dispatchEvent(new MouseEvent(type, {
              bubbles:true, cancelable:true, button:0, buttons:type==='mousedown'?1:0,
              clientX:rect.left+40, clientY:rect.top+240
            }));
          };
          try {
            window.JMuxer = class { feed() {} destroy() {} };
            ScrcpyGateApi.request = async path => { requests.push(path); return {ok:true, viewer_token:path}; };
            grid.mount(host, {controlMode, syncControl});
            grid.render([]); check(!host.querySelector('.mg-tile'), 'no empty grid slots');
            grid.render(devices.slice(0,1)); check(host.querySelectorAll('.mg-tile').length===1, 'one device, one tile');
            grid.render(devices); await grid.setActive(true);
            const deferred = grid.startDevice('A', Promise.resolve());
            await grid.stopAll(); await deferred;
            check(!requests.length, 'stop-all cancels a delayed linked handoff');
            for (const {id} of devices) {
              const ws = videos[id] = await open(id, 'video'), video = tile(id).querySelector('video');
              ws.onmessage({data:new Uint8Array([0,0,1,0x65]).buffer});
              const width = id==='B' ? 640 : 320;
              Object.defineProperties(video, {readyState:{value:2}, videoWidth:{value:width,writable:true},
                videoHeight:{value:width*2,writable:true}});
              video.style.cssText='display:block;width:160px;height:320px;object-fit:contain';
              video.dispatchEvent(new Event('loadedmetadata'));
              video.dispatchEvent(new Event('loadeddata'));
            }
            controlMode.click();
            const source = tile('A').querySelector('video');
            for (const {id} of devices) {
              const ws = controls[id] = await open(id, 'control');
              check(!pressed(button(id)), 'handshake is not a lease');
              if (id==='A') { tap(source); check(!ws.frames.length, 'no input before grant'); }
              const owner = id==='C' ? 'busy' : 'admin';
              receive(ws, {type:'control_lock', ok:id!=='C', owner, lock:{username:owner}});
              await settle();
              check(pressed(button(id))===(id!=='C'), 'lease result '+id);
            }
            const {A,B,C} = controls;
            host.classList.add('is-linked');
            tap(source);
            check(A.frames.length===2 && !B.frames.length && !C.frames.length, 'single input stays local');
            syncControl.click(); check(pressed(syncControl), 'enable sync');
            tap(source);
            check(A.frames.length===4 && B.frames.length===2 && !C.frames.length, 'sync only granted devices');
            grid.render(devices.slice(0,2));
            check(!tile('C') && !A.closed && !B.closed && pressed(syncControl), 'removing a third tile preserves synced viewers');
            grid.render(devices);
            host.classList.remove('is-linked');
            // Let the resize observer finish ending gestures from the previous layout.
            const layoutFrame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            await layoutFrame();
            B.frames.forEach((target, i) => {
              const origin = A.frames[2+i];
              check(origin.getInt32(10)===80 && origin.getInt32(14)===479, 'tap at 25%, 75% of source');
              check(target.getUint8(0)===2 && target.getUint8(1)===i && target.getUint16(18)===640 && target.getUint16(20)===1280,
                'target touch order and dimensions');
              for (const [pos,size] of [[10,18],[14,20]]) check(target.getInt32(pos)===Math.round(
                origin.getInt32(pos)/(origin.getUint16(size)-1)*(target.getUint16(size)-1)), 'scaled touch position');
            });
            const other = tile('B').querySelector('video');
            tap(other, ['mousedown']);
            syncControl.click();
            check([A,B].every(ws=>ws.frames.slice(-2).map(f=>f.getUint8(1)).join()==='0,1'), 'turning sync off releases both touches');
            tap(other);
            check(A.frames.length===6 && B.frames.length===6, 'independent after switching source');
            syncControl.click();

            // Touch B so the later mouse checks on A are independent of compatibility mouse suppression.
            const finger = (identifier, x, y) => {
              const rect = other.getBoundingClientRect();
              return new Touch({identifier, target:other, clientX:rect.left+x, clientY:rect.top+y});
            };
            const touch = (type, changedTouches, touches=changedTouches) => other.dispatchEvent(new TouchEvent(type, {
              bubbles:true, cancelable:true, changedTouches, touches, targetTouches:touches
            }));
            let frame = B.frames.length;
            const expectTouch = (action, id, x, y, width=640, height=1280) => {
              for (const [name, ws, w, h] of [['B',B,width,height], ['A',A,320,640]]) {
                const f = ws.frames[frame];
                check(f && f.getUint8(0)===2 && f.getUint8(1)===action && f.getUint32(2)===0 && f.getUint32(6)===id &&
                  f.getUint16(22)===(action===1 ? 0 : 65535) && f.getUint16(18)===w && f.getUint16(20)===h &&
                  f.getInt32(10)===Math.round(x/(width-1)*(w-1)) && f.getInt32(14)===Math.round(y/(height-1)*(h-1)),
                  `${name} frame ${frame}: expected action ${action} for finger ${id} at source (${x},${y})`);
              }
              frame++;
            };
            const first = finger(7,40,240), second = finger(19,120,80);
            touch('touchstart', [first]);
            touch('touchstart', [second], [first,second]);
            expectTouch(0,7,160,959); expectTouch(0,19,479,320);
            const moved = finger(19,100,120);
            touch('touchmove', [finger(7,80,160),moved]); await settle();
            expectTouch(2,7,320,640); expectTouch(2,19,399,480);
            touch('touchcancel', [finger(7,0,0)], [moved]);
            expectTouch(1,7,320,640); // Cancel carries no usable coordinates and must leave finger 19 down.
            const remaining = finger(19,40,80);
            touch('touchmove', [remaining]); await settle();
            expectTouch(2,19,160,320);
            touch('touchend', [remaining], []);
            expectTouch(1,19,160,320);
            tap(other);
            check([A,B].every(ws=>ws.frames.length===frame), 'no compatibility mouse tap after touch');

            // The browser can move a tile without changing the dimensions of its video stream.
            host.style.cssText='height:360px;overflow-y:auto';
            const arrow = action => {
              document.activeElement.dispatchEvent(new KeyboardEvent(action ? 'keyup' : 'keydown', {
                key:'ArrowDown', code:'ArrowDown', bubbles:true, cancelable:true
              }));
              for (const ws of [A,B]) {
                const key = ws.frames[frame];
                check(key && key.getUint8(0)===0 && key.getUint8(1)===action && key.getInt32(2)===20,
                  'held key must follow the source until physical keyup');
              }
              frame++;
            };
            const changes = [[window,'resize'], [window,'orientationchange'],
              [visualViewport,'resize'], [visualViewport,'scroll'], [host,'scroll']];
            for (const [target, type] of changes) {
              touch('touchstart', [first,second]);
              expectTouch(0,7,160,959); expectTouch(0,19,479,320);
              const focus = document.activeElement;
              arrow(0);
              controlMode.dispatchEvent(new Event('scroll'));
              check([A,B].every(ws=>ws.frames.length===frame), 'unrelated scroll must not cancel a gesture');
              if (target === host) {
                host.scrollTop = 100;
                await new Promise(requestAnimationFrame);
                check(host.scrollTop===100, 'workspace actually scrolled');
              } else target.dispatchEvent(new Event(type));
              expectTouch(1,7,160,959); expectTouch(1,19,479,320);
              target.dispatchEvent(new Event(type));
              touch('touchmove', [moved]); touch('touchend', [first,moved], []); await settle();
              check([A,B].every(ws=>!ws.closed && ws.frames.length===frame) && !C.frames.length,
                type+' must release each finger exactly once on granted devices');
              check(document.activeElement===focus && pressed(button('A')) && pressed(button('B')) && pressed(syncControl),
                type+' must keep focus, leases and sync');
              arrow(1);
            }

            // A CSS-only resize does not fire window.resize or a video metadata event.
            await layoutFrame();
            touch('touchstart', [finger(22,40,160)]);
            expectTouch(0,22,160,640);
            other.style.width = '144px';
            await layoutFrame();
            expectTouch(1,22,160,640);
            touch('touchend', [finger(22,40,160)], []);
            other.style.width = '160px';
            await layoutFrame();
            check([A,B].every(ws=>!ws.closed && ws.frames.length===frame) && pressed(syncControl),
                  'CSS-only resize must end a touch once and retain synchronized control');
            touch('touchstart', [finger(23,40,160)]);
            expectTouch(0,23,160,640);
            other.videoWidth=1280; other.videoHeight=640;
            other.dispatchEvent(new Event('resize'));
            check(tile('B').classList.contains('is-rotated'), 'landscape frame rotates in portrait grid');
            expectTouch(1,23,160,640); // Release with the old geometry before remapping the next finger.
            touch('touchend', [finger(23,40,160)], []);
            touch('touchstart', [finger(31,40,160)]);
            expectTouch(0,31,640,479,1280,640);
            try {
              Object.defineProperty(document,'hidden',{configurable:true,value:true});
              document.dispatchEvent(new Event('visibilitychange'));
              expectTouch(1,31,640,479,1280,640);
            } finally {
              delete document.hidden;
              document.dispatchEvent(new Event('visibilitychange'));
            }
            touch('touchmove', [finger(31,80,160)]);
            touch('touchend', [finger(31,80,160)], []); await settle();
            check([A,B].every(ws=>ws.frames.length===frame) && !C.frames.length, 'no stale or unowned touches');

            tap(source, ['mousedown']);
            grid.render(devices.map(d=>d.id==='B'?{...d,canControl:false}:d));
            check(B.closed && !videos.B.closed && !pressed(button('B')) && !pressed(syncControl) && syncControl.disabled,
              'losing control permission exits sync but retains the preview');
            check([A,B].every(ws=>ws.frames.at(-1).getUint8(1)===1), 'permission change closes the old gesture');
            tap(source);
            check(A.frames.length===frame+4 && B.frames.length===frame+2 && !C.frames.length, 'no input after revocation');
            videos.A.readyState=3; await videos.A.onclose({code:1006});
            check(A.closed && !pressed(button('A')), 'video disconnect releases control');
            await grid.setActive(false);
            check(C.closed && videos.B.closed && videos.C.closed, 'leave grid closes remaining channels');
            const acquire = commands.filter(m => m.type==='acquire_control');
            check(acquire.length===3 && acquire.every(m => m.only_if_free && !m.force) &&
              !commands.some(m => ['release_control','takeover_control'].includes(m.type)) &&
              !requests.some(path => path.includes('/control/')), 'never force, take over or release another lease');
          } finally {
            grid.destroy(); host.remove(); controlMode.remove(); syncControl.remove();
            ScrcpyGateApi.request=realRequest; window.JMuxer=oldPlayer;
          }
        }""")
        page.evaluate("""async () => {
          ScrcpyGateV2.suspendWatchForSwitch();
          const check = (ok, name) => { if (!ok) throw Error(name); };
          const settings = {viewer_hidden_stop_enabled:true, viewer_hidden_stop_minutes:5,
            viewer_blur_stop_enabled:true, viewer_blur_stop_minutes:5, viewer_idle_minutes:30,
            viewer_grid_idle_enabled:true, viewer_warning_seconds:60};
          const state = ScrcpyGateV2.state, messages = [], warnings = [];
          const start = () => ScrcpyGateApi.configured('sessions.create',{body:{deviceId:'A'}});
          ScrcpyGateApi.request = async path => path.endsWith('/start') ?
            {ok:true, viewer_token:'t', viewer_stop:settings, sessions:{A:{running:true}}} : {ok:true};
          Object.assign(WebSocket.prototype, {readyState:1,send(text){ messages.push(JSON.parse(text)); }});
          let now = Date.now(), hidden = false;
          Date.now = () => now;
          Object.defineProperties(document,{hidden:{get:()=>hidden},visibilityState:{get:()=>hidden?'hidden':'visible'}});
          document.addEventListener('scrcpygate:viewer-countdown', e=>warnings.push(e.detail));
          const show = visible => { hidden=!visible; document.dispatchEvent(new Event('visibilitychange')); };
          const step = seconds => {now+=seconds*1000; ViewerPolicy.sync();};
          window.dispatchEvent(new Event('focus'));
          await start();
          const clock = state.videoSocket;
          let cleared = false;
          document.addEventListener('scrcpygate:viewer-stop-cancelled', e=>{ if(e.detail.mode==='limit') cleared=true; });
          ViewerPolicy.limit('single', 20);
          step(5);
          check(warnings.at(-1).mode==='limit','session warning');
          clock.onmessage({data:JSON.stringify({type:'viewer_limit', limit_seconds:600})});
          check(cleared && state.watchActive, 'control renewal clears old warning');
          step(16);
          check(state.watchActive, 'passed old deadline');
          ViewerPolicy.limit('single', 0);
          window.dispatchEvent(new Event('blur'));
          step(265);
          check(warnings.at(-1).text.includes('35 秒'), 'actual remaining seconds');
          show(false);
          now+=35000;
          show(true);
          check(!state.watchActive && sockets.at(-1).closed, 'continuous blur across tab switch');
          window.dispatchEvent(new Event('focus'));
          await start();
          show(false);
          step(275);
          show(true);
          window.dispatchEvent(new Event('focus'));
          step(1480);
          check(state.watchActive && warnings.at(-1).mode==='idle','idle survives focus');
          ViewerPolicy.resume();
          step(60);
          check(state.watchActive,'continue watching');
          step(1740);
          check(!state.watchActive && messages.at(-1).mode==='idle','idle terminal');
          await start();
          show(false);
          const request = ScrcpyGateApi.request;
          const beforeRetry = sockets.length;
          let released = false;
          ScrcpyGateApi.request = async (path, opts) => {
            if (path.endsWith('/start')) {
              now+=301000; // Timer suspended while the reconnect request is pending.
              return {ok:true, viewer_token:'late', viewer_stop:settings, sessions:{A:{running:true}}};
            }
            if (opts.body.viewer_token==='late') released=true;
            return {ok:true};
          };
          sockets.at(-1).onclose({code:1006});
          for(let i=0;i<60 && !released;i++) await new Promise(r=>setTimeout(r,50));
          check(released && !state.watchActive && sockets.length===beforeRetry,'late reconnect after timeout');
          ScrcpyGateApi.request=request;
          show(true);
          const grid=ScrcpyGateMirrorGrid.create();
          grid.mount(document.body);
          grid.render(['A','B'].map(id=>({id,name:id,online:true,permission:true})));
          grid.setActive(true);
          settings.viewer_grid_idle_enabled=false;
          check(grid.startAll()===2,'grid start');
          await new Promise(r=>setTimeout(r,350));
          step(1900);
          check(grid.isLive('A') && grid.isLive('B'),'grid idle exception');
          show(false);
          now+=301000;
          show(true);
          check(!grid.isLive('A') && !grid.isLive('B'),'grid stops after frozen timer');
          grid.destroy();
          Object.assign(settings, {viewer_focus_enabled:true, viewer_focus_grace_seconds:30,
              viewer_focus_timeout_seconds:60, viewer_focus_reset_seconds:10});
          const focus = () => window.dispatchEvent(new Event('focus'));
          const blur = () => window.dispatchEvent(new Event('blur'));
          focus();
          await start();
          ViewerPolicy.limit('single', 30);
          warnings.length=0;
          step(7200);
          check(state.watchActive && !warnings.length, 'focused viewer has no viewing deadline');
          blur(); step(20); focus(); step(4); blur(); step(9);
          check(!warnings.length,'grace survives short switches');
          step(1);
          check(warnings.at(-1).text.includes('60 秒'),'countdown starts after cumulative grace');
          step(45); focus(); step(9); blur(); step(1);
          check(warnings.at(-1).text.includes('14 秒'),'brief focus pauses countdown');
          focus(); step(10); blur(); step(30);
          check(warnings.at(-1).text.includes('60 秒'),'stable focus resets grace and countdown');
          show(false); step(59);
          check(state.watchActive,'still viewing before deadline');
          step(1);
          check(!state.watchActive,'background deadline enforced');
          show(true); focus();
        }""")
        # Use the real page handlers and adapter with a competing owner arriving during handshake.
        controls = source[source.index("function applyControlResult("):source.index("acquireBtn.addEventListener('click'")]
        controls += source[source.index("function acquireOnlyIfFree("):source.index("function savedFullscreenAutoControl(")]
        controls += source[source.index("function watchingNow("):source.index("/* 全屏收起时把手")]
        page.evaluate("""async () => {
          let selectedDevice={id:'A'}, watchState='playing', watchRequestGeneration=1;
          let currentSession={id:'A'}, controlBusy=false, controlState='other', controlOwner='alice';
          let fullscreenActive=true, fullscreenAutoControl=true, watchAutoControl=true, dockHidden=false;
          let fullscreenControlAttempt=-1, watchAutoControlAttemptGeneration=-1;
          const workbenchFeatureEnabled=()=>true, selfHoldsControl=()=>false, renderControl=()=>{};
          const revealFullscreenDockForControl=()=>{}, showToast=()=>{}, apiErrorText=String;
          const messages=[], requests=[];
          window.ScrcpyGateSession={current:()=>({username:'bob',roleKey:'admin'})};
          ScrcpyGateApi.request=async path=>{
            requests.push(path);
            return {ok:true,viewer_token:'t',sessions:{A:{running:true}}};
          };
          await ScrcpyGateApi.configured('sessions.create',{body:{deviceId:'A'}});
          const before=sockets.length;
          const settle=()=>new Promise(resolve=>setTimeout(resolve,0));
        """ + controls + """
          autoAcquireControlOnWatch();
          autoAcquireControlOnFullscreen();
          controlState='free';
          autoAcquireControlOnWatch();
          autoAcquireControlOnFullscreen();
          await settle();
          if(sockets.length!==before) throw Error('occupied view must not acquire or retry on playback');
          watchRequestGeneration++;
          autoAcquireControlOnWatch();
          autoAcquireControlOnFullscreen();
          await settle();
          const ws=sockets.at(-1);
          if(sockets.length!==before+1 || !ws.url.endsWith('/control')) throw Error('one control channel');
          ws.readyState=1;
          ws.send=raw=>messages.push(JSON.parse(raw));
          ws.onopen();
          await settle();
          if(messages.length!==1 || messages[0].type!=='acquire_control' || messages[0].force!==false ||
             messages[0].only_if_free!==true) throw Error('automatic request must be non-preemptive');
          ws.onmessage({data:JSON.stringify({type:'control_lock',ok:false,owner:'bob'})});
          await settle();
          if(controlState!=='other'||requests.length!==1||messages.length!==1||!ScrcpyGateV2.state.watchActive)
            throw Error('occupied tab must remain view-only without releasing or retrying');
          ScrcpyGateV2.suspendWatchForSwitch();
        }""")
        # Both ALAS entry points render the same task editor after a successful read.
        page.set_content('<div id="alasNative"></div>')
        page.evaluate("""() => {
          window.ScrcpyGateI18n = {t: String};
          ScrcpyGateApi.request = async () => ({
            task:'Main', tasks:[{id:'Main',label:'Main'}], can_edit:true,
            fields:[{name:'Main_Test',type:'text',value:'sample'}]
          });
        }""")
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/alas-native.js"))
        page.evaluate("ScrcpyGateAlas.open('Demo','device')")
        assert page.locator("#alasNative select").input_value() == "Main", page.locator("#alasNative").inner_text()
        assert page.locator("#alasNative input").input_value() == "sample"
        browser.close()
        print("Watch lifecycle checks passed")


if __name__ == "__main__":
    main()
