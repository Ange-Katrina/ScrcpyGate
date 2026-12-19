const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(require.resolve('../static/shared/rtc-viewer.js'), 'utf8');

function fixture({codec = true, disabled = false} = {}) {
  let n = 0;
  const timers = new Map(), peers = [], events = [];
  const video = {videoWidth: 720, videoHeight: 1600, play: async () => {},
    requestVideoFrameCallback(fn) { this.frame = fn; return 1; },
    cancelVideoFrameCallback() { this.frame = null; }};
  class Peer {
    constructor() { peers.push(this); this.iceGatheringState = 'complete'; }
    addTransceiver() { return {setCodecPreferences() {}}; }
    async createOffer() { return {sdp: 'offer'}; }
    async setLocalDescription(o) { this.localDescription = o; this.signalingState = 'have-local-offer'; }
    async setRemoteDescription(o) { this.remote = o; }
    async getStats() { return new Map(); }
    close() { this.closed = true; }
  }
  function schedule(fn, ms) { timers.set(++n, {fn, ms}); return n; }
  function fire(ms) { for (const [id, v] of Array.from(timers)) if (v.ms === ms) { timers.delete(id); v.fn(); } }
  const root = {document: {createElement: () => video}, RTCPeerConnection: Peer,
    MediaStream: class {}, HTMLVideoElement: {prototype: video},
    sessionStorage: {getItem: () => disabled ? '0' : '1'},
    RTCRtpReceiver: {getCapabilities: () => ({codecs: codec ? [{mimeType:'video/H264', sdpFmtpLine:'packetization-mode=1'}] : []})},
    setTimeout: schedule, setInterval: schedule, clearInterval: id => timers.delete(id), clearTimeout: id => timers.delete(id)};
  vm.runInNewContext(source, {window:root});
  const api = root.ScrcpyGateRTC;
  const opts = {deviceId:'one', current: () => true, send: msg => events.push(msg.type),
    present: () => events.push('visible'), fallback: reason => events.push(reason), rate() {}};
  return {api, opts, timers, peers, events, video, fire};
}

test('preparation has no offer, takes the same peer and presents on the decoded callback', async () => {
  const {api, opts, peers, fire, events, video, timers} = fixture();
  api.prepare('one'); fire(30);
  assert.equal(peers.length,1); assert.equal(events.length,0);
  const v = api.create(opts); await v.start(); assert.equal(v.pc, peers[0]);
  v.answer('ok'); assert.equal(v.pc.remote.sdp,'ok');
  v.pc.ontrack({track:{kind:'video'}});
  assert.deepEqual(events,['rtc_offer']); video.frame();
  assert.deepEqual(events,['rtc_offer','visible','rtc_playing']);
  v.close(); v.close(); assert.equal(timers.size,0); assert.equal(video.srcObject,null);
});
test('disabled browser and stale preparation create no session', () => {
  const off = fixture({disabled:true}); off.api.prepare('one'); off.fire(30); assert.equal(off.peers.length,0);
  const {api, fire, peers} = fixture(); api.prepare('one'); fire(30); fire(15000); assert.ok(peers[0].closed);
});
test('unsupported codec and no decoded picture retain MSE', async () => {
  for (const codec of [true,false]) {
    const {api, opts, events, fire, timers} = fixture({codec});
    const v = api.create(opts); await v.start(); fire(6000);
    assert.deepEqual(events,codec ? ['rtc_offer','startup_timeout'] : ['no_h264']);
    assert.ok(v.pc.closed); assert.equal(timers.size,0);
  }
});
test('late callback cannot show a retired viewer', async () => {
  const {api, opts, events, video} = fixture(); const v = api.create(opts); await v.start();
  v.pc.ontrack({track:{kind:'video'}}); const stale = video.frame; v.close(); stale();
  assert.deepEqual(events,['rtc_offer']);
});
