"""Offline Chromium regression checks. Run python -m tools.check_watch_lifecycle with Playwright."""
import shutil
from pathlib import Path



def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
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
          window.ScrcpyGateApi = {};
        }""")
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/viewer-policy.js"))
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
        source = (Path(__file__).resolve().parents[1] / "static/shared/mirror-page.js").read_text()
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
        page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "static/shared/mirror-grid.js"))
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
        browser.close()
        print("Watch lifecycle checks passed")


if __name__ == "__main__":
    main()
