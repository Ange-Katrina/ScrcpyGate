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
