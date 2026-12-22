"""Chromium on the real authenticated workbench, native H.264/MSE, simulated RTP stats."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from tools.ci_native import SERVE, ready

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tools" / "fixtures"

seed = """
import os
from app import storage
storage.init_db()
storage.upsert_user('local-viewer', os.environ['SG_QA_PASSWORD'], 'user')
storage.set_setting('video_bandwidth_preset','10mbps')
storage.set_setting('video_bandwidth_profile','h264:10mbps')
storage.set_setting('video_preset_balanced_video_bit_rate','3500000')
dev=storage.create_device('Fixture Android','sg-test-a',True)
storage.set_permission('local-viewer',dev,True,False)
print(storage.public_device_id(dev))
"""

MEDIA = """() => {
    const v=ScrcpyGateV2.state.videoEl;
    return v && !v.srcObject && v.currentSrc.startsWith('blob:') && v.videoWidth===160 && v.videoHeight===96 &&
      !!v.getVideoPlaybackQuality && v.getVideoPlaybackQuality().totalVideoFrames>=2;
}"""


def clip(folder):
    raw, mp4 = folder / "clip.h264", folder / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x96:rate=10:duration=5",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-bf",
            "0",
            "-x264-params",
            "aud=1:repeat-headers=1:scenecut=0",
            "-g",
            "10",
            "-f",
            "h264",
            str(raw),
        ],
        check=True,
        timeout=25,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-r",
            "10",
            "-i",
            str(raw),
            "-c:v",
            "copy",
            "-movflags",
            "+faststart",
            str(mp4),
        ],
        check=True,
        timeout=20,
    )
    return mp4


def verify(page, base, password, dev, media, options):
    from playwright.sync_api import expect

    messages, sockets, errors = [], [], []
    page.add_init_script(path=FIXTURES / "capsule-peer.js")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/__capsule_clip.mp4", lambda route: route.fulfill(path=str(media), content_type="video/mp4"))
    if options.viewer:
        page.route(
            "**/static/shared/rtc-viewer.js*",
            lambda route: route.fulfill(path=str(options.viewer.resolve()), content_type="text/javascript"),
        )

    def route_video(ws):
        upstream = ws.connect_to_server()
        sockets.append(ws)

        def from_page(data):
            if isinstance(data, str):
                try:
                    msg = json.loads(data)
                except ValueError:
                    msg = {}
                if msg.get("type") in ("rtc_offer", "rtc_playing", "rtc_fallback"):
                    messages.append(msg["type"])
                    if msg["type"] == "rtc_offer":
                        ws.send(json.dumps({"type": "rtc_answer", "rtc_epoch": msg["rtc_epoch"], "sdp": "fixture"}))
                    return
            upstream.send(data)

        ws.on_message(from_page)

    page.route_web_socket(re.compile(r"/ws/devices/[^/]+/video(?:\?|$)"), route_video)
    page.goto(base + "/login")
    page.locator("#username").fill("local-viewer")
    page.locator("#password").fill(password)
    page.locator("#login-submit").click()
    page.wait_for_url("**/mirror**")
    page.goto(base + "/mirror?device=" + dev)

    def read():
        return page.evaluate("window.__capsule.read()")

    def data():
        return page.evaluate("window.__capsule.events.filter(d=>d.sample).at(-1)")

    expect(page.locator("#start-watch")).to_be_enabled()
    if options.expect == "fixed":
        page.wait_for_function("() => document.getElementById('mirror-fps').hidden", timeout=5000)
    idle = read()
    assert not idle["route"] and not idle["title"], idle
    if options.expect == "fixed":
        assert not idle["fps"], idle
    page.locator("#start-watch").click()
    page.wait_for_function(MEDIA)
    page.wait_for_function(
        """() => {
      const q=window.__capsule.read();return q.route==='WebSocket'&&q.fps&&q.fps!=='— fps';
    }""",
        timeout=12000,
    )
    if options.expect == "fixed":
        page.wait_for_function(
            """() => window.__capsule.events.some(x => x.transport==='raw-v2' &&
            x.sample?.presentedFps > 0)""",
            timeout=12000,
        )
    raw, raw_sample = read(), data()
    assert "3.5 Mbps / " in raw["meta"] and not raw["meta"].endswith("/ —"), raw
    assert "160×96" in raw["title"], raw
    assert len(sockets) == 1
    sockets[0].send(json.dumps({"type": "rtc_ready", "rtc": True, "rtc_epoch": 1}))
    page.wait_for_function(
        """() => window.__capsule.sample && window.__capsule.calls>0 &&
      window.__capsule.read().route==='WebRTC · 直连'""",
        timeout=12000,
    )
    pending = read()
    assert pending["fps"] == "— fps" and pending["meta"].endswith("/ —"), pending
    page.evaluate("window.__capsule.poll()")
    stage = read()
    if options.expect == "v9":
        assert stage["fps"] == "— fps" and stage["meta"].endswith("/ —"), stage
        assert page.evaluate("ScrcpyGateV2.state.videoFps===24 && ScrcpyGateV2.state.videoRateMbps===2.4")
    else:
        assert stage["fps"] == "24 fps" and stage["meta"].endswith("/ 2.4 Mbps"), stage
    # Wait for genuine Chromium displayed frame progress, independently of 24 FPS from RTP.
    page.wait_for_timeout(1250)
    page.evaluate("window.__capsule.poll()")
    rtc, rtc_sample = read(), data()
    if options.expect == "fixed":
        assert (
            rtc_sample["transport"] == "webrtc" and rtc_sample["width"] == 160 and rtc_sample["height"] == 96
        ), rtc_sample
        assert abs(rtc_sample["targetMbps"] - 3.5) < 0.005
        s = rtc_sample["sample"]
        assert abs(s["receivedMbps"] - 2.4) < 0.005 and s["receivedFps"] == 28 and s["decodedFps"] == 24, s
        assert 1 <= s["presentedFps"] < 20, s
        assert s["rttMs"] == 37 and s["rtcDropped"] == 2 and s["rtpPacketsLost"] == 1, s
        assert isinstance(s["browserDropped"], int) and s["browserDropped"] >= 0, s
        assert "实测解码帧率" in rtc["fpsTitle"] and "160×96" in rtc["title"] and "接收均值" not in rtc["title"], rtc
        for part in ("28.0 fps", "24.0 fps", "37 ms", "WebRTC 丢帧 · 2"):
            assert part in rtc["title"], rtc
        # ICE selected-pair field can be absent. Do not borrow another pair or show a fake 0.
        page.evaluate("async () => {const q=window.__capsule;q.noRtt=true;await q.poll();}")
        assert data()["sample"]["rttMs"] is None and "RTT) · —" in read()["title"], read()
        page.evaluate("async () => {const q=window.__capsule;q.idle=true;q.source.pause();await q.poll();}")
        zero = read()
        assert zero["fps"] == "0 fps" and zero["meta"].endswith("/ 0.0 Mbps"), zero
        page.evaluate("async () => {const q=window.__capsule;q.empty=true;await q.poll();await q.poll();}")
        unavailable = read()
        assert unavailable["fps"] == "— fps" and unavailable["meta"].endswith("/ —"), unavailable
        assert "视频统计不可用" in unavailable["title"], unavailable
    else:
        zero = unavailable = None
    sockets[0].send(json.dumps({"type": "rtc_fallback", "rtc_epoch": 1}))
    page.wait_for_function(MEDIA, timeout=16000)
    page.wait_for_function(
        """() => {
      const q=window.__capsule.read();return q.route.includes('已回退')&&q.fps&&q.fps!=='— fps';
    }""",
        timeout=12000,
    )
    fallback = read()
    assert len(sockets) == 1 and messages == ["rtc_offer", "rtc_playing", "rtc_fallback"], messages
    assert not fallback["meta"].endswith("/ 2.4 Mbps") and fallback["fps"] != "24 fps", fallback
    if options.expect == "fixed":
        assert data()["transport"] == "raw-v2" and "接收均值" in fallback["title"], fallback
        assert "37 ms" not in fallback["title"] and "WebRTC 丢帧" not in fallback["title"], fallback
        handoffs = page.evaluate("window.__capsule.events.filter(e=>e.transition).map(e=>e.transition)")
        assert any(e["route"] and "已回退" in e["route"] and e["meta"].endswith("/ —") for e in handoffs), handoffs
    page.locator("#cb-watch").click()
    page.wait_for_function("() => !window.__capsule.read().route && !window.__capsule.read().fps")
    stopped = read()
    assert not stopped["title"] and "/ 2.4" not in stopped["meta"], stopped
    assert not errors, errors
    return {
        "idle": idle,
        "firstRaw": raw,
        "firstRawSample": raw_sample,
        "rtcPending": pending,
        "rtc": rtc,
        "rtcSample": rtc_sample,
        "silentAfterDecode": zero,
        "unknownStats": unavailable,
        "fallback": fallback,
        "stopped": stopped,
        "pageErrors": errors,
    }


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--expect", choices=("v9", "fixed"), default="fixed")
    parser.add_argument("--viewer", type=Path, help="Override only rtc-viewer.js when testing a separate patch")
    options = parser.parse_args()
    repo = options.repo.resolve()
    if not (repo / "app" / "main.py").is_file():
        parser.error("--repo must be a ScrcpyGate checkout")
    with tempfile.TemporaryDirectory(prefix="scrcpygate-capsule-") as temp:
        folder = Path(temp)
        media = clip(folder)
        password = secrets.token_urlsafe(32)
        app_python = os.environ.get("SG_QA_APP_PYTHON", sys.executable)
        chromium = os.environ.get("SG_QA_CHROMIUM") or shutil.which("chromium")
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "TZ") if k in os.environ}
        env.update(
            HOME=temp,
            TMPDIR=temp,
            WEB_SCRCPY_DATA_DIR=str(folder / "data"),
            ADB_PATH=str(FIXTURES / "capsule-adb"),
            ADB_AUTOCONNECT="false",
            GEO_MODE="off",
            GEO_UPDATE_ENABLED="false",
            ALAS_HEALTH_CHECK_ENABLED="false",
            SESSION_COOKIE_SECURE="false",
            INITIAL_ADMIN_PASSWORD=secrets.token_urlsafe(32),
            SG_QA_PASSWORD=password,
            SG_SMOKE_FIXTURES=temp,
            SCRCPY_SERVER_VERSION="3.1",
            SCRCPY_CODEC_PROBE="false",
            SG_RTC_TARGET="",
            NO_PROXY="127.0.0.1,localhost",
            PYTHONDONTWRITEBYTECODE="1",
        )
        dev = (
            subprocess.check_output([app_python, "-c", seed], cwd=repo, env=env, text=True, timeout=20)
            .strip()
            .splitlines()[-1]
        )
        portfile = folder / "port"
        with (folder / "server.log").open("wb") as log:
            process = subprocess.Popen(
                [app_python, "-c", SERVE, str(portfile)], cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT
            )
        try:
            _, base = ready(process, portfile)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=chromium, args=["--disable-gpu", "--autoplay-policy=no-user-gesture-required"]
                )
                page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
                result = verify(page, base, password, dev, media, options)
                print(
                    json.dumps({"chromium": browser.version, "variant": options.expect, **result}, ensure_ascii=False)
                )
                browser.close()
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
