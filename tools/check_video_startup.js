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

test('15 and 20 fps preserve server time even when delivered in a burst', () => {
  for (const fps of [15, 20]) {
    let elapsed = 0;
    const player = { useServerCadence: true, frameDuration: 33, feed(input) { elapsed += input.duration; } };
    for (let i = 0; i <= fps; i++) {
      raw.feedAccessUnit(player, null, timedPacket(i, Math.round(i * 1000 / fps)));
    }
    assert.equal(elapsed, 1113);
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
  assert.deepEqual(samples, [33, 33, 33, 70, 33, 33, 33, 33]);
});

const vm = require('node:vm');
const adapter = require('node:fs').readFileSync(require.resolve('../static/shared/v2-adapter.js'), 'utf8');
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

test('touch diagnostics separate missing sequences, unsubmitted packets and browser drops', () => {
  let finish, stats, drops = 4;
  const el = Object.assign(new EventTarget(), {
    requestVideoFrameCallback() {}, getVideoPlaybackQuality: () => ({ droppedVideoFrames: drops })
  });
  const ctx = { state: { videoEl: el, watchActive: true, rawV2SequenceSeen: true, rawV2Sequence: 0xffffffff },
    document: {}, performance, window: { setTimeout(fn) { finish = fn; } },
    videoRecordAllowed: () => true, videoRecord(k,l,t,data) { stats = data; } };
  vm.runInNewContext(section('var touchProbe = null;', 'function ensurePlayer()') +
    'recordTouchCadence();', ctx);
  ctx.touchProbe({ sequence: 1 });
  ctx.touchProbe.stats.fed++;
  ctx.touchProbe({ sequence: 5 });
  drops += 2;
  el.dispatchEvent(new Event('seeking'));
  finish();
  el.dispatchEvent(new Event('seeking'));
  assert.deepEqual([stats.received, stats.fed, stats.missing_sequences, stats.browser_dropped, stats.seeks],
    [2, 1, 3, 2, 1]);
  assert.equal(ctx.touchProbe, null);
});
