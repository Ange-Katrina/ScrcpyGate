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
        }""")
        browser.close()
        print("Watch lifecycle checks passed")


if __name__ == "__main__":
    main()
