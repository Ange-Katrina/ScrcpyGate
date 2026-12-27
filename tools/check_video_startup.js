// Run with node --test tools/check_video_startup.js
const test = require('node:test');
const assert = require('node:assert/strict');
const JMuxer = require('../static/vendor/jmuxer.min.js');
const raw = require('../static/shared/raw-v2.js').ScrcpyGateRawV2;

const idr = { keyframe: true, payload: Uint8Array.of(0, 0, 1, 0x65, 0x88, 0x84, 1) };
const delta = { keyframe: false, payload: Uint8Array.of(0, 0, 1, 0x41, 0x9a, 0x20) };

test('bundled JMuxer emits each complete access unit without waiting for the next', () => {
  const samples = [];
  const player = Object.assign(Object.create(JMuxer.prototype), {
    frameDuration: 41, pendingUnits: {}, remainingData: new Uint8Array(), options: {},
    remuxController: { remux: data => samples.push(...data.video) }
  });
  raw.feedAccessUnit(player, { readyState: 2 }, idr);
  assert.equal(samples.length, 1);
  assert.equal(samples[0].keyFrame, true);
  assert.equal(samples[0].duration, 41);
  raw.feedAccessUnit(player, { readyState: 2 }, delta);
  assert.equal(samples.length, 2);
  assert.equal(samples[1].keyFrame, false);
});

test('only an isolated undecoded IDR is repeated, once, on its own player', async () => {
  const counts = [0, 0, 0, 0];
  const players = counts.map((_, i) => ({ feed() { counts[i]++; } }));
  const videos = counts.map(() => ({ readyState: 1 }));
  players.forEach((player, i) => raw.feedAccessUnit(player, videos[i], idr));
  raw.feedAccessUnit(players[1], videos[1], delta);
  raw.cancelStartup(players[2]);
  videos[3].readyState = 2;
  await new Promise(resolve => setTimeout(resolve, 330));
  assert.deepEqual(counts, [2, 2, 1, 1]);
});

function timedPacket(sequence, ms) {
  const bytes = Buffer.alloc(32 + delta.payload.length);
  bytes.write('SGV2');
  bytes[4] = 1;
  bytes.writeUInt16BE(32, 6);
  bytes.writeUInt32BE(sequence, 8);
  bytes.writeBigUInt64BE(1700000000000000n + BigInt(ms * 1000), 16);
  bytes.writeUInt32BE(delta.payload.length, 28);
  bytes.set(delta.payload, 32);
  return raw.parse(bytes);
}

test('static and dynamic rates preserve server time even when delivered in a burst', () => {
  for (const fps of [10, 15, 20, 24, 30, 48]) {
    let elapsed = 0;
    const player = { useServerCadence: true, frameDuration: 33, feed(input) { elapsed += input.duration; } };
    for (let i = 0; i <= fps; i++) {
      raw.feedAccessUnit(player, null, timedPacket(i, Math.round(i * 1000 / fps)));
    }
    assert.equal(elapsed, 1033);
  }
});

test('idle, sequence gaps, clock reversal and stream resets restart timing per player', () => {
  const samples = [];
  const make = () => ({ useServerCadence: true, frameDuration: 33, feed(input) { samples.push(input.duration); } });
  const a = make(), b = make();
  const send = (i, ms, extra = {}) => raw.feedAccessUnit(a, null, {...timedPacket(i, ms), ...extra});
  send(1, 0);
  raw.feedAccessUnit(b, null, timedPacket(2, 50));
  send(2, 5000);
  send(3, 5050);
  send(5, 5120);
  send(6, 5100);
  send(7, 5160, { discontinuity: true });
  send(8, 5220, { configGeneration: 2 });
  assert.deepEqual(samples, [33, 33, 33, 50, 33, 33, 33, 33]);
});

const vm = require('node:vm');
const adapter = require('node:fs').readFileSync(require.resolve('../static/shared/mirror-transport.js'), 'utf8');
function section(start, end) {
  const i = adapter.indexOf(start);
  const j = adapter.indexOf(end, i);
  assert.ok(i >= 0 && j > i);
  return adapter.slice(i, j);
}

test('latency catch-up keeps a continuous stream feeding without player_reset', () => {
  let tick;
  const videoEl = { currentTime: 1, buffered: { length: 1, start: () => 0, end: () => 2 } };
  const state = { videoEl, videoLatencyLastSeekAt: 0, rawV2AwaitingKeyframe: false };
  const ctx = { state, window: { setInterval(fn) { tick = fn; } },
    currentLatencyTuning: () => ({ seekThresholdSeconds: 0.5, recoverySeconds: 0.12, seekCooldownMs: 1000 }),
    videoRecord() {}, requestFreshKeyframe() { assert.fail('unnecessary reset'); } };
  vm.runInNewContext(section('function startVideoLatencyGuard()', 'function clearStaleVideoRetireTimer') +
    'startVideoLatencyGuard();', ctx);
  tick();
  assert.equal(videoEl.currentTime, 1.88);
  assert.equal(state.rawV2AwaitingKeyframe, false);
});

test('short GOP catches sustained lag only, restores normal speed and leaves other players alone', () => {
  let tick, end = 1.3;
  const videoEl = { currentTime: 1, readyState: 4, playbackRate: 1,
    buffered: { length: 1, start: () => 0, end: () => end } };
  const state = { videoEl, videoLatencyLastSeekAt: 0, videoFrameReady: true, jmuxer: {sgShortGop:false} };
  const ctx = { state, window: { setInterval(fn) { tick = fn; } },
    currentLatencyTuning: () => ({ seekThresholdSeconds: 0.5, recoverySeconds: 0.12, seekCooldownMs: 1000 }),
    videoRecord() {} };
  vm.runInNewContext(section('function startVideoLatencyGuard()', 'function clearStaleVideoRetireTimer') +
    'startVideoLatencyGuard();', ctx);
  tick(); tick(); assert.equal(videoEl.playbackRate, 1);
  state.jmuxer.sgShortGop = true;
  tick(); assert.equal(videoEl.playbackRate, 1);
  tick(); assert.equal(videoEl.playbackRate, 1.1);
  end = 1.13; tick(); assert.equal(videoEl.playbackRate, 1.1);
  end = 1.09; tick(); assert.equal(videoEl.playbackRate, 1);
  end = 1.24; tick(); tick(); videoEl.readyState = 2; tick(); assert.equal(videoEl.playbackRate, 1);
  videoEl.readyState = 4; videoEl.playbackRate = 0.9; tick(); tick(); assert.equal(videoEl.playbackRate, 0.9);
  assert.equal(videoEl.currentTime, 1);
});

test('touch diagnostics separate missing sequences, unsubmitted packets and browser drops', () => {
  let finish, stats, drops = 4, now = 100;
  const el = Object.assign(new EventTarget(), {
    requestVideoFrameCallback() {}, getVideoPlaybackQuality: () => ({ droppedVideoFrames: drops })
  });
  const ctx = { state: { videoEl: el, watchActive: true, rawV2Transport: 'raw-v2', rawV2SequenceSeen: true,
    rawV2Sequence: 0xffffffff }, document: new EventTarget(), performance: {now: () => now},
    window: { setTimeout(fn) { finish = fn; return 1; }, clearTimeout() {} },
    mediaRouteSnapshot: () => ({media:'raw-v2'}),
    videoRecordAllowed: () => true, videoRecord(k,l,t,data) { stats = data; } };
  vm.runInNewContext(section('var touchProbe = null;', 'function ensurePlayer()') +
    'recordTouchCadence();', ctx);
  ctx.touchProbe({ sequence: 1 });
  ctx.touchProbe.fed();
  ctx.touchProbe({ sequence: 5 });
  drops += 2;
  el.dispatchEvent(new Event('seeking'));
  now += 2000;
  finish();
  el.dispatchEvent(new Event('seeking'));
  assert.deepEqual([stats.received, stats.fed, stats.missing_sequences, stats.browser_dropped, stats.seeks],
    [2, 1, 3, 2, 1]);
  assert.equal(stats.receive_gap_ms, 0);
  assert.equal(stats.decoded, null);
  assert.equal(stats.first_compositor_frame_ms, null);
  assert.equal(stats.android_applied_ms, null);
  assert.equal(ctx.touchProbe, null);
});

test('sourceopen drains only the latest IDR chain once', () => {
  const seen = [];
  const p = { mseReady:false, feed(input){seen.push(input.video[3]);} };
  const v = {readyState:2};
  for (const [i, f] of [idr, delta, idr, delta].entries()) raw.feedAccessUnit(p,v,{...f,sequence:i});
  assert.deepEqual(seen,[]);
  p.mseReady=true;
  assert.ok(raw.flushStartup(p,v));
  raw.flushStartup(p,v);
  assert.deepEqual(seen,[101,65]);
});
test('gaps, generation changes, size limits and teardown discard the chain', () => {
  for (const extra of [{sequence:3},{configGeneration:2},{payload:new Uint8Array(4194304)},null]) {
    const p={mseReady:false,feed(){assert.fail('stale frame');}};
    raw.feedAccessUnit(p,null,{...idr,sequence:1});
    if (extra) raw.feedAccessUnit(p,null,{...delta,sequence:2,...extra});
    else raw.cancelStartup(p);
    p.mseReady=true;
    assert.equal(raw.flushStartup(p,null),!extra);
  }
});

test('already open MSE drains a burst once and ignores teardown', () => {
  for (const cancel of [false, true]) {
    const buffer = Object.assign(new EventTarget(), {updating:true});
    let released = 0;
    const player = {mseReady:true, mediaSource:{readyState:'open', sourceBuffers:[buffer]},
      bufferControllers:{video:{queue:new Uint8Array(1)}}, feed(){}, releaseBuffer(){released++;}};
    for (const packet of [idr,delta,delta]) raw.feedAccessUnit(player, {readyState:1}, packet);
    if (cancel) raw.cancelStartup(player);
    buffer.dispatchEvent(new Event('updateend'));
    assert.equal(released, cancel ? 0 : 1);
  }
});

test('steady playback bounds jitter without inventing frames or replaying an idle gap', () => {
  const durations = [];
  const p = { useServerCadence: true, sgSmoothPlayback: true, frameDuration: 33,
    feed(x) { durations.push(x.duration); } };
  let ms = 0;
  const send = gap => raw.feedAccessUnit(p, null, timedPacket(durations.length, ms += gap));
  send(0);
  for (let i = 0; i < 60; i++) { send(65); send(1); }
  assert.equal(durations.length, 121);
  assert.ok(durations.every(x => x >= 16 && x < 65));
  assert.ok(Math.abs(durations.reduce((sum, x) => sum + x, 0) - 33 - ms) <= 50);
  send(5000);
  assert.equal(durations.at(-1), 33);
  for (let i = 0; i < 30; i++) send(100);
  assert.equal(durations.at(-1), 100);
  raw.cancelStartup(p);
  send(100);
  assert.equal(durations.at(-1), 33);
});

test('busy SourceBuffer flushes a pending tail once during playback and ignores teardown', () => {
  for (const mode of ['smooth', 'grid', 'cancel', 'empty']) {
    const buffer = Object.assign(new EventTarget(), {updating:true});
    let releases = 0;
    const player = {mseReady:true, sgSmoothPlayback:mode === 'smooth',
      mediaSource:{readyState:'open', sourceBuffers:[buffer]},
      bufferControllers:{video:{queue:new Uint8Array(mode === 'empty' ? 0 : 42)}},
      feed(){}, releaseBuffer(){ releases++; }};
    for (const packet of [idr, delta]) raw.feedAccessUnit(player, {readyState:4}, packet);
    if (mode === 'cancel') raw.cancelStartup(player);
    buffer.updating = false;
    buffer.dispatchEvent(new Event('updateend'));
    buffer.dispatchEvent(new Event('updateend'));
    assert.equal(releases, mode === 'smooth' || mode === 'grid' ? 1 : 0);
  }
});

test('a buffer cleanup starting inside updateend cannot strand the last queued picture', () => {
  const buffer = Object.assign(new EventTarget(), {updating:true});
  const controller = {queue:new Uint8Array(1)};
  let appends = 0;
  const player = {mseReady:true, mediaSource:{readyState:'open', sourceBuffers:[buffer]},
    bufferControllers:{video:controller}, feed(){}, releaseBuffer(){
      if (!buffer.updating) { appends++; controller.queue = new Uint8Array(); }
    }};
  raw.feedAccessUnit(player, {readyState:4}, delta);
  // JMuxer's earlier updateend listener started SourceBuffer.remove().
  buffer.dispatchEvent(new Event('updateend'));
  assert.equal(appends, 0);
  buffer.updating = false;
  buffer.dispatchEvent(new Event('updateend'));
  buffer.dispatchEvent(new Event('updateend'));
  assert.equal(appends, 1);
});

test('adaptive rate restores only its own changes and keeps headroom after waiting', () => {
  let tick, end = 1.08, now = 10000;
  const videoEl = Object.assign(new EventTarget(), {currentTime:1, readyState:4, playbackRate:1,
    buffered:{length:1, start:() => 0, end:() => end}});
  const state = {videoEl, videoFrameReady:true, videoLatencyLastSeekAt:0,
    jmuxer:{sgShortGop:true, sgSmoothPlayback:true}};
  const ctx = {state, Date:{now:() => now}, window:{setInterval(fn){tick = fn; return 1;}, clearInterval(){}},
    currentLatencyTuning:() => ({seekThresholdSeconds:0.5, recoverySeconds:0.12, seekCooldownMs:1000}),
    videoRecord(){}};
  vm.runInNewContext(section('function stopVideoLatencyGuard()', 'function clearStaleVideoRetireTimer') +
    'startVideoLatencyGuard();', ctx);
  tick(); assert.equal(videoEl.playbackRate, 1);
  tick(); assert.equal(videoEl.playbackRate, 0.94);
  end = 1.14; tick(); assert.equal(videoEl.playbackRate, 1);
  end = 1.25; tick(); tick(); assert.equal(videoEl.playbackRate, 1.08);
  videoEl.dispatchEvent(new Event('waiting')); assert.equal(videoEl.playbackRate, 1);
  end = 1.19; tick(); tick(); assert.equal(videoEl.playbackRate, 1);
  now += 3100; tick(); tick(); assert.equal(videoEl.playbackRate, 1.08);
  videoEl.dispatchEvent(new Event('seeking')); assert.equal(videoEl.playbackRate, 1);
  tick(); tick(); videoEl.playbackRate = 0.85;
  videoEl.dispatchEvent(new Event('pause')); assert.equal(videoEl.playbackRate, 0.85);
  videoEl.playbackRate = 1; end = 1.07; tick(); tick();
  assert.equal(videoEl.playbackRate, 0.94);
  ctx.stopVideoLatencyGuard(); assert.equal(videoEl.playbackRate, 1);
  assert.equal(state.releaseVideoRate, null);
  assert.equal(state.videoLatencyTimer, null);
});
