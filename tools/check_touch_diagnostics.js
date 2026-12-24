// Full adapter entrypoints with instrumented DOM, video/control sockets and diagnostics.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const src = fs.readFileSync(process.env.SG_DIAGNOSTIC_ADAPTER || require.resolve('../static/shared/v2-adapter.js'), 'utf8');
const origin = 1700000000000;
const noop = () => {};

function fixture({admin = true, frameApi = true, request} = {}) {
  let ms = 10000, number = 0, rtc, input, drops = 4, flushRate;
  const timers = new Map(), intervals = new Set(), sockets = [];
  const surface = Object.assign(new EventTarget(), {
    insertBefore(el) { el.parentNode = this; }, removeChild(el) { el.parentNode = null; }
  });
  const document = Object.assign(new EventTarget(), {hidden:false,
    createElement: createVideo, getElementById: id => id === 'video-surface' ? surface : null, querySelector: () => null});
  function createVideo() {
    const frames = new Map();
    let presented = 100;
    const el = Object.assign(new EventTarget(), {style:{}, videoWidth:160, videoHeight:96, readyState:2,
      setAttribute:noop, removeAttribute:noop, play:async () => {}, frames,
      getVideoPlaybackQuality: () => ({droppedVideoFrames:drops}),
      fire(presentationTime = ms, n = 1, meta = {}) {
        presented += n;
        for (const [id, fn] of Array.from(frames)) { if (frames.delete(id)) fn(ms,{presentationTime,presentedFrames:presented,...meta}); }
      }
    });
    if (frameApi) {
      el.requestVideoFrameCallback = fn => { frames.set(++number,fn); return number; };
      el.cancelVideoFrameCallback = id => frames.delete(id);
    }
    return el;
  }
  class Socket {
    constructor(url) { this.url=url; this.out=[]; this.readyState=0; sockets.push(this); }
    open() { this.readyState=1; this.onopen(); }
    recv(data) { this.onmessage({data:typeof data==='string'||data instanceof ArrayBuffer ? data : JSON.stringify(data)}); }
    send(data) { if (this.failSend) throw Error('send rejected'); this.out.push(data); }
    close() { this.readyState=3; }
  }
  class Input {
    constructor(send, element) { input = this; this.send=send; this.videoElement=element; }
    setKeyboardInputMode() {}
    destroy() {}
  }
  const window = {addEventListener:noop,document,performance:{now:()=>ms,timeOrigin:origin},location:{protocol:'http:',host:'fixture.local'},
    ScrcpyGateConfig:{}, ScrcpyGateSession:{current:()=>({roleKey:admin?'admin':'user',username:'tester'})},
    ScrcpyGateApi:{request:request || (async path=>path.endsWith('/start')?{ok:true,viewer_token:'local'}:{})},
    ViewerPolicy:{limit:noop,join:noop,leave:noop,update:noop,sync:noop,control:noop},
    ScrcpyInput:Input, WebSocket:Socket, setTimeout(fn, wait){timers.set(++number,{fn,at:ms+wait});return number},
    clearTimeout(id){timers.delete(id);}, setInterval(fn){if(fn.name==='flushVideoRate') flushRate=fn;intervals.add(++number);return number},
    clearInterval(id){intervals.delete(id);},
    JMuxer:class { constructor() { this.frameDuration=33; } feed() {} destroy() {} },
    ScrcpyGateRTC:{supported:()=>true,discard:noop,create(opts) {
      rtc = {opts,start:noop,close:noop,answer:noop,latest:null,
        inboundSnapshot(){return this.latest;},
        sample({sourceEpoch = 1, id = 'current-private-ssrc-report', ssrc = 44, timestamp = ms,
                received = 100, decoded = 90, decode = 1.2} = {}) {
          this.latest = {sourceEpoch, report:{id,ssrc,timestamp:origin+timestamp,
            framesReceived:received,framesDecoded:decoded,totalDecodeTime:decode},observedAt:ms};
          if (opts.receivedStats) opts.receivedStats(this.latest);
        },
        fallback(reason){opts.fallback(reason,true);}
      };
      return rtc;
    }}
  };
  class ClockDate extends Date { static now(){return origin+ms;} }
  const context = {window,document,performance:window.performance,CustomEvent,Date:ClockDate,ArrayBuffer,Uint8Array,console};
  vm.runInNewContext(fs.readFileSync(require.resolve('../static/shared/record-cadence.js'),'utf8'),context);
  vm.runInNewContext(src,context);
  const {videoRecord, state, videoRecordRaw, mirrorRecord} = window.ScrcpyGateV2;
  const call = (name,opts) => window.ScrcpyGateApi.configured(name,opts);
  const flush = () => new Promise(done=>setImmediate(done));
  async function open({supportsRTC = true, protocol = 'raw-v2', upstream = null, fallbackReason, clientId = 'client-a', deviceId = 'A'} = {}) {
    await call('sessions.create',{body:{deviceId}});
    const v = sockets.at(-1); v.open();
    v.recv({type:'hello',video_transport:protocol,video_packet_unit:protocol==='raw-v2'?'access_unit':'nal',
      video_protocol_version:protocol==='raw-v2'?1:0,video_upstream:upstream,
      rtc_fallback_reason:fallbackReason,rtc:supportsRTC,rtc_epoch:1,session:{running:true},client_id:clientId});
    return v;
  }
  function raw(v,seq,key=false,publishedUs=0) {
    const bytes = new Uint8Array(37), data = new DataView(bytes.buffer);
    bytes.set([83,71,86,50,1,key?1:0,0,32]);
    data.setUint32(8,seq); data.setUint32(12,1); data.setUint16(24,160); data.setUint16(26,96);
    data.setUint32(20,publishedUs);
    data.setUint32(28,5); bytes.set([0,0,1,key?0x65:0x41,0x80],32);
    v.recv(bytes.buffer);
  }
  async function control() {
    const pending = call('sessions.control.acquire',{});
    const c = sockets.at(-1); c.open();
    await flush();
    c.recv({type:'control_lock',ok:true});
    await pending;
    assert.ok(state.controlOwnership && input, 'test fixture has control');
    return c;
  }
  function advance(amount) {
    const to = ms+amount;
    for (;;) {
      const next = [...timers.entries()].filter(([,v])=>v.at<=to).sort((a,b)=>a[1].at-b[1].at)[0];
      if (!next) break;
      timers.delete(next[0]); ms=next[1].at; next[1].fn();
    }
    ms=to;
  }
  function touch() { return input.send(Uint8Array.of(2,0,111,12,13,14).buffer); }
  const exportJson = () => JSON.parse(JSON.stringify(videoRecord.json()));
  const entries = () => exportJson().entries;
  return {window,document,open,control,raw,state,videoRecord,videoRecordRaw,mirrorRecord,createVideo,advance,touch,exportJson,entries,
    rtc:()=>rtc, display(){const el=createVideo(); rtc.opts.mount(el); rtc.opts.present(el); return el},
    dropped:n=>drops+=n, now:()=>ms, flushRate:()=>flushRate()};
}

function cadenceRequests(v) {
  return v.out.filter(x=>typeof x==='string').map(x=>JSON.parse(x)).filter(x=>x.type==='video_cadence');
}
function warmFrames(f,el,interval=33) {
  for(let i=0;i<9;i++) {f.advance(interval);el.fire(f.now(),1,{receiveTime:f.now()-10});}
}

test('an explicit recording pairs an observed gap with a bounded gateway probe and one stats window', async()=>{
  const f=fixture(), v=await f.open(), el=f.display();
  assert.equal(el.frames.size,0);
  assert.equal(f.videoRecord.markStutter(),false);
  assert.equal(f.videoRecord.startLocal(),true);
  warmFrames(f,el);
  f.advance(210);el.fire(f.now(),1,{receiveTime:f.now()-10,processingDuration:.006});
  const probes=cadenceRequests(v);
  assert.equal(probes.length,1);
  assert.equal(f.videoRecord.markStutter(),true);
  assert.equal(cadenceRequests(v).length,1);
  f.advance(18);
  v.recv({type:'video_cadence',token:probes[0].token+1,sample:{gatewayGapMs:999}});
  v.recv({type:'video_cadence',token:probes[0].token,sample:{gatewayGapMs:201,sourcePtsGapMs:200,
    gatewayGapAgeMs:40,gatewaySeq:54,unlisted:5,sdp:'private'}});
  f.advance(500);
  f.rtc().opts.rate(2,26,{packetsReceived:98,packetsLost:2,jitter:.03,nackCount:2},true,
    {previous:{packetsReceived:0,packetsLost:0,nackCount:0},intervalMs:1000,fresh:true,rttSeconds:.03});
  f.advance(600);
  const rows=f.entries().filter(e=>['frame_gap','stutter_mark'].includes(e.kind));
  assert.deepEqual(rows.map(e=>e.kind),['frame_gap','stutter_mark']);
  for(const e of rows){
    const d=e.data;
    assert.deepEqual([d.displayGapMs,d.nominalMs,d.processMs,d.receiveGapMs,d.gatewayGapMs,d.sourcePtsGapMs,
      d.probeRttMs,d.lossPercent,d.statsAgeMs,d.unlisted],[210,33,6,210,201,200,18,2,518,undefined]);
    assert.match(e.text,/源视频时间戳/);assert.match(e.text,/丢包/);
  }
  assert.equal(f.videoRecord.stats().maxDisplayGapMs,210);
  assert.doesNotMatch(JSON.stringify(f.exportJson()),/private|video_cadence/);
  f.videoRecord.stopLocal();assert.equal(el.frames.size,0);
});

test('Raw v2 diagnosis uses server intervals, not a wall-clock offset, and retains the last mark on stop',async()=>{
  const f=fixture(), v=await f.open({supportsRTC:false});
  f.raw(v,1,true);const el=f.state.videoEl;el.fire();
  f.videoRecord.startLocal();warmFrames(f,el);
  el.currentTime=10;el.buffered={length:2,start:i=>[0,11][i],end:i=>[10.035,13][i]};
  f.raw(v,2,false,8000000);f.advance(190);f.raw(v,3,false,8033000);el.fire();
  assert.ok(f.videoRecord.markStutter());f.videoRecord.stopLocal();f.advance(2000);
  const row=f.entries().find(e=>e.kind==='stutter_mark');
  assert.deepEqual([row.data.receiveGapMs,row.data.publishGapMs,row.data.mseAheadMs,row.data.sequence],[190,33,35,3]);
  assert.match(row.text,/下行/);
  assert.equal(f.videoRecord.stats().kinds.frame_gap,1);
  assert.equal(f.videoRecord.stats().kinds.stutter_mark,1);
});

test('sparse frames, hidden tabs, skipped callbacks and seek boundaries do not create false incidents',async()=>{
  const f=fixture(), v=await f.open(), el=f.display();
  f.videoRecord.startLocal();warmFrames(f,el,160);f.advance(510);el.fire();
  f.videoRecord.clear();warmFrames(f,el);f.advance(240);el.fire(f.now(),4);
  el.dispatchEvent(new Event('seeking'));f.advance(500);el.fire();
  f.document.hidden=true;f.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(f.videoRecord.markStutter(),false);assert.equal(el.frames.size,0);
  f.advance(4000);f.document.hidden=false;f.document.dispatchEvent(new Event('visibilitychange'));
  warmFrames(f,el);assert.equal(cadenceRequests(v).length,0);
  f.advance(160);el.fire();const req=cadenceRequests(v)[0];
  f.videoRecord.clear();v.recv({type:'video_cadence',token:req.token,sample:{gatewayGapMs:900}});
  f.advance(1500);assert.equal(f.entries().filter(e=>e.kind==='frame_gap').length,0);
  f.videoRecord.stopLocal();assert.equal(el.frames.size,0);
});

test('manual marks work during an unfinished stall and without video callbacks',async()=>{
  for(const frameApi of [true,false]){
    const f=fixture({frameApi}), v=await f.open(), el=f.display();f.videoRecord.startLocal();warmFrames(f,el);
    f.advance(320);assert.ok(f.videoRecord.markStutter());
    const req=cadenceRequests(v)[0];v.recv({type:'video_cadence',token:req.token,sample:{gatewayAgeMs:305}});
    f.videoRecord.stopLocal();const e=f.entries().find(e=>e.kind==='stutter_mark');
    assert.equal(e.data.openGapMs,frameApi?320:undefined);
    assert.equal(e.data.displayGapMs,undefined);
    assert.match(e.text,frameApi?/网关也在等帧/:/样本不足/);
  }
});

test('browser decode clues stay separate from gateway transport clues, probes are rate limited',async()=>{
  const f=fixture(), v=await f.open(), el=f.display();f.videoRecord.startLocal();warmFrames(f,el);
  f.advance(170);el.fire(f.now(),1,{processingDuration:.135});
  f.advance(160);el.fire();
  assert.equal(cadenceRequests(v).length,1);
  f.videoRecord.stopLocal();const rows=f.entries().filter(e=>e.kind==='frame_gap');
  assert.equal(rows.length,2);assert.match(rows[0].text,/浏览器解码/);assert.match(rows[1].text,/证据不足/);
  const user=fixture({admin:false});await user.open();const viewer=user.display();
  assert.equal(user.videoRecord.startLocal(),false);assert.equal(viewer.frames.size,0);
});

test('a long-lived socket without a playable frame cannot replenish retries',async()=>{
  for(const mode of ['empty','late','stable']){
    const f=fixture();
    const v=await f.open({supportsRTC:false});
    const {stableMs,retryDelays}=f.window.ScrcpyGateV2.videoReconnect;
    f.state.videoRetryCount=retryDelays.length;
    const display=()=>{f.raw(v,1,true);f.state.videoEl.fire();};
    if(mode==='stable') display();
    f.advance(stableMs+100);
    if(mode==='late') display();
    v.onclose({code:1006});
    assert.equal(f.state.watchActive,mode==='stable',mode);
    assert.equal(!!f.state.videoRetryAttempt,mode==='stable',mode);
  }
});

test('grid does not renew retries on handshake or late media alone',async()=>{
  const grid=fs.readFileSync(require.resolve('../static/shared/mirror-grid.js'),'utf8');
  const start=grid.indexOf('function openSocket(tile)');
  const end=grid.indexOf('function mount(',start);
  assert.ok(start>0&&end>start);
  for(const [firstFrameAt,readyState,remaining] of [[null,0,3],[5900,2,3],[100,0,3],[100,2,0]]){
    const tile={retryIndex:3,video:{readyState},firstFrameAt};
    let retry;
    const context={tile,global:{WebSocket:class {},ViewerPolicy:{sync:noop}},wsBase:()=>'ws://local',
      performance:{now:()=>6000},RECONNECT_STABLE_MS:5000,setState:(t,s)=>t.state=s,
      resetStreamState:noop,scheduleRetry:t=>retry=t.retryIndex};
    vm.runInNewContext(grid.slice(start,end)+';openSocket(tile)',context);
    tile.ws.onopen();
    await tile.ws.onclose({code:1006});
    assert.equal(retry,remaining);
  }
});

test('TURN signaling stays out of the raw and regular recording, even for stale epochs',async()=>{
  const f=fixture(), socket=await f.open();
  let calls=0;
  f.rtc().configure=servers=>{calls++;assert.equal(servers[0].username,'ephemeral-example');};
  for(const epoch of [0,1,2]) socket.recv({type:'rtc_turn',rtc_epoch:epoch,
    iceServers:[{username:'ephemeral-example',credential:'example-secret'}]});
  assert.equal(calls,1);
  assert.doesNotMatch(JSON.stringify([f.exportJson(),f.videoRecordRaw.entries()]),/ephemeral-example|example-secret/);
});

test('TURN phase durations use the local clock and reject stale or unrecognized reasons', async()=>{
  const f=fixture(), socket=await f.open();
  const viewer=f.rtc();
  viewer.opts.turnStage('credentials');
  f.advance(125);
  viewer.opts.turnStage('browser_relay');
  const records=f.entries().filter(x=>x.kind==='turn_stage');
  assert.equal(records.at(-1).data.elapsed_ms-records[0].data.elapsed_ms,125);
  socket.recv({type:'rtc_fallback',rtc_epoch:2,reason:'turn_gateway_relay'});
  assert.equal(f.exportJson().media_route.rtc_fallback_reason,null);
  socket.recv({type:'rtc_fallback',rtc_epoch:1,reason:'private-reason'});
  assert.equal(f.exportJson().media_route.rtc_fallback_reason,'server_fallback');
  viewer.opts.turnStage('first_frame');
  assert.equal(f.entries().filter(x=>x.kind==='turn_stage').length,2);
});

test('playback health records interval freezes, recovery and clears ICE on fallback',async()=>{
  const f=fixture();
  await f.open(); f.display();
  const rate=freezeCount=>f.rtc().opts.rate(3,25,{freezeCount, totalFreezesDuration:freezeCount*.6, framesDecoded:40, totalDecodeTime:.12, jitter:.012, jitterBufferDelay:2,
    jitterBufferEmittedCount:30,packetsReceived:100,packetsLost:0},false,
    {previous:{freezeCount:0,totalFreezesDuration:0,framesDecoded:20,totalDecodeTime:.04,jitterBufferDelay:1,jitterBufferEmittedCount:10,packetsReceived:0,packetsLost:0},
      intervalMs:1000,rttSeconds:.04,localType:'host',remoteType:'srflx'});
  rate(0);rate(1);rate(1);rate(0);
  const rows=f.exportJson().entries.filter(x=>x.kind==='video_health');
  assert.deepEqual(Array.from(rows,x=>x.level),['info','warn','info']);
  const m=rows[1].data;
  assert.deepEqual([m.issue,m.jitterMs,m.bufferMs,m.rttMs,m.ice_path],['freeze',12,50,40,'host/srflx']);
  assert.deepEqual([m.freezeMs,m.decodeMs],[600,4]);
  assert.ok(f.videoRecord.text().includes('host/srflx'));
  f.rtc().fallback('decoder_stall');
  assert.equal(f.exportJson().media_route.ice_path,undefined);
});

test('video loss uses interval counters and the selected media RTT',async()=>{
  const f=fixture();
  let sample;
  f.document.addEventListener('scrcpygate:videostats',e=>sample=e.detail.sample);
  await f.open(); f.display();
  const rate=(packetsReceived,packetsLost)=>f.rtc().opts.rate(1,30,{packetsReceived,packetsLost},false,
    {previous:{packetsReceived:500,packetsLost:30},intervalMs:1000,rttSeconds:.037});
  rate(599,31);
  assert.equal(sample.lossPercent,1);
  assert.equal(sample.rttMs,37);
  rate(599,30); assert.equal(sample.lossPercent,0);
  for(const counters of [[500,30],[499,31],[510,29],[undefined,30],[530,undefined]]){
    rate(...counters); assert.equal(sample.lossPercent,null);
  }
  f.rtc().opts.statsHealth('unavailable'); assert.equal(sample,null);
});

test('WebSocket RTT matches one echo, expires and never reports RTP loss',async()=>{
  const f=fixture();
  let sample;
  f.document.addEventListener('scrcpygate:videostats',e=>sample=e.detail.sample);
  const v=await f.open({supportsRTC:false});
  f.raw(v,1,true); f.state.videoEl.fire();
  const tick=()=>{ f.advance(1000); f.flushRate(); };
  tick();
  const ping=JSON.parse(v.out.at(-1));
  assert.equal(ping.type,'video_ping');
  assert.equal(sample.rttMs,null);
  v.recv({type:'video_pong',token:ping.token+1});
  f.advance(43);
  v.recv({type:'video_pong',token:ping.token});
  f.advance(9);
  v.recv({type:'video_pong',token:ping.token});
  tick();
  assert.equal(sample.rttMs,43); assert.equal(sample.lossPercent,null);
  tick(); tick(); tick(); assert.equal(sample.rttMs,null);
});

test('upstream ICE timeout is visible without initiating browser RTC or abandoning Raw v2',async()=>{
  const f=fixture();
  const v=await f.open({supportsRTC:false,upstream:'adb-forward',fallbackReason:'upstream_ice_timeout'});
  f.raw(v,1,true); f.state.videoEl.fire();
  assert.equal(f.state.rtcFallback,true);
  assert.equal(f.exportJson().media_route.rtc_fallback_reason,'upstream_ice_timeout');
  assert.equal(f.exportJson().transport,'raw-v2');
  assert.equal(f.rtc(),undefined);
  v.recv({type:'stream_reset',generation:2});
  assert.equal(f.state.rtcFallback,false);
  assert.equal(f.state.rtcFallbackReason,null);
  v.recv({type:'rtc_upstream_fallback',rtc_epoch:2,rtc_fallback_reason:'upstream_video'});
  assert.equal(f.state.rtcFallbackReason,'upstream_video');
  v.recv({type:'stream_reset',generation:3});
  v.recv({type:'rtc_ready',rtc:true,rtc_epoch:3}); f.display();
  assert.equal(f.state.rtcFallback,false);
  assert.equal(f.exportJson().media_route.rtc_fallback_reason,null);
  assert.equal(f.exportJson().transport,'webrtc');
});

test('normal WebSocket playback and unrecognized reasons are not RTC failures',async()=>{
  for(const fallbackReason of [undefined,'unknown']){
    const f=fixture(); await f.open({supportsRTC:false,upstream:'adb-forward',fallbackReason});
    assert.equal(f.state.rtcFallback,false);
    assert.equal(f.state.rtcFallbackReason,null);
  }
});

test('active RTC touch reports bounded same-source inbound deltas and native frame callback, not Raw zeros', async () => {
  const f=fixture(), v=await f.open(), el=f.display(), c=await f.control();
  assert.equal(f.touch(),true);
  assert.equal(c.out.filter(x=>x instanceof ArrayBuffer).length,1,'checked browser socket send');
  f.advance(180);
  el.fire(f.now()-500); // report of a compositor submission before send, not this window
  f.advance(20); el.fire(f.now()-6);
  const rtc=f.rtc();
  rtc.sample({timestamp:f.now()-250,received:90,decoded:85,decode:1.05}); // cached pre-send reading
  f.advance(400); el.fire(f.now()-5,3);
  rtc.sample({received:101,decoded:90,decode:1.2});
  f.raw(v,1,true); f.raw(v,2); // standby bytes should not count
  f.advance(1000);
  rtc.sample({received:110,decoded:97,decode:1.228});
  f.dropped(2);
  f.advance(400);
  const diag=f.entries().filter(x=>x.kind==='touch_cadence');
  assert.equal(diag.length,1);
  const x=diag[0].data;
  assert.deepEqual([x.media,x.received,x.decoded,x.fed,x.missing_sequences],['webrtc',9,7,null,null]);
  assert.deepEqual([x.decode_total_ms,x.decode_mean_ms,x.browser_dropped],[28,4,2]);
  assert.deepEqual([x.first_frame_callback_ms,x.first_compositor_frame_ms,x.display_callbacks,x.compositor_frames_lower_bound],[200,194,2,4]);
  assert.deepEqual([x.rtc_sample_start_ms,x.rtc_sample_end_ms,x.window_ms,x.send_before_record_ms],[600,1600,2000,2000]);
  assert.deepEqual([x.android_applied_ms,x.causal_response_frame_ms],[null,null]);
  assert.ok(!JSON.stringify(x).includes('current-private-ssrc-report'));
  assert.equal(el.frames.size,0,'touch subscription cleaned up');
});

test('one accepted snapshot, counter reset, or unsupported metrics remain unknown', async () => {
  for (const kind of ['single','epoch','missing']) {
    const f=fixture({frameApi:false}); await f.open(); f.display(); await f.control(); assert.equal(f.touch(),true);
    f.advance(500); f.rtc().sample({received:null,decoded:2,decode:null});
    f.advance(1000);
    if (kind==='epoch') f.rtc().sample({sourceEpoch:2,received:100,decoded:40,decode:5});
    if (kind==='missing') f.rtc().sample({received:null,decoded:4,decode:null});
    f.advance(500);
    const x=f.entries().find(x=>x.kind==='touch_cadence').data;
    assert.equal(x.display_callbacks,null);
    assert.equal(x.compositor_frames_lower_bound,null);
    assert.equal(x.first_compositor_frame_ms,null);
    assert.equal(x.received,null); assert.equal(x.decoded,kind==='missing'?2:null); assert.equal(x.decode_mean_ms,null);
  }
});

test('record policy, actual send success, and route/visibility teardown gate touch observations', async () => {
  for (const scenario of ['not-entitled','failed-send','reset','hidden','fallback']) {
    const f=fixture({admin:scenario!=='not-entitled'}), v=await f.open(), el=f.display(), c=await f.control();
    c.failSend = scenario==='failed-send';
    assert.equal(f.touch(), !c.failSend);
    f.advance(100);
    if (scenario==='reset') v.recv({type:'stream_reset',generation:2});
    if (scenario==='fallback') f.rtc().fallback('decoder_stall');
    if (scenario==='hidden') {f.document.hidden=true; f.document.dispatchEvent(new Event('visibilitychange'));}
    f.advance(2100);
    assert.equal(f.entries().filter(x=>x.kind==='touch_cadence').length,0,scenario);
    assert.equal(el.frames.size,0,scenario);
  }
});

test('JSON/text differentiate WebRTC, compatibility, upstream and control; history survives MSE fallback', async () => {
  const f=fixture(), v=await f.open({upstream:'webrtc-helper'}), el=f.display(), c=await f.control();
  const rtc = f.exportJson();
  assert.equal(rtc.transport,'webrtc');
  assert.deepEqual([rtc.media_route.compatibility_video, rtc.media_route.device_to_gateway_video,
    rtc.media_route.browser_to_gateway_control, rtc.media_route.gateway_to_device_control, rtc.media_route.local_control_lease],
    ['raw-v2','webrtc-helper','websocket','scrcpy-adb-forward', true]);
  assert.ok(f.videoRecord.text().includes('媒体（网关 → 浏览器）: webrtc'));
  f.videoRecordRaw.environment({});
  assert.equal(f.videoRecordRaw.entries().at(-1).payload.video_transport,'webrtc');
  f.rtc().fallback('decoder_stall');
  assert.equal(el.parentNode,null);
  assert.equal(f.exportJson().transport,'','waiting is not falsely labeled as playback');
  assert.equal(f.exportJson().media_route.rtc_fallback_reason,'decoder_stall');
  f.raw(v,1,true);
  f.state.videoEl.fire();
  const raw=f.exportJson();
  assert.equal(raw.transport,'raw-v2');
  assert.equal(raw.media_route.device_to_gateway_video,'webrtc-helper','browser fallback does not reroute Android');
  const history=raw.entries.filter(x=>x.kind==='media_route').map(x=>x.data);
  assert.ok(history.some(x=>x.media==='webrtc'));
  assert.ok(history.some(x=>x.event==='rtc_fallback' && x.rtc_fallback_reason==='decoder_stall'));
  assert.ok(history.some(x=>x.media==='raw-v2'));
  assert.ok(f.videoRecord.text().includes('WebRTC 回退原因: decoder_stall'));
  assert.equal(c.out.some(x=>typeof x==='string' && x.includes('rtc_fallback')),false);
  assert.equal(v.out.some(x=>typeof x==='string' && x.includes('rtc_fallback')),true);
});

test('old and reset server metadata stays unknown, while explicit ADB provenance is retained', async () => {
  for (const upstream of [null,'adb-forward','unexpected']) {
    const f=fixture(), v=await f.open({supportsRTC:false,upstream});
    f.raw(v,1,true);
    f.state.videoEl.fire();
    assert.deepEqual([f.exportJson().transport,f.exportJson().media_route.device_to_gateway_video],
      ['raw-v2',upstream==='adb-forward'?upstream:null]);
    v.recv({type:'stream_reset',generation:2});
    assert.deepEqual([f.exportJson().transport,f.exportJson().media_route.device_to_gateway_video],['',null]);
  }
});


test('initiator stores one copy before ACK, then retries the same ACK without logging private receipt data', async () => {
  const requests = [], bundleSecret = 'remote diagnostic fixture marker';
  const token = 'owner-test-credential'.padEnd(43, '-');
  const session = {session:'stopped-inbox', initiator:'tester', initiator_client_id:'client-a',
    participants:[{client_id:'sender', username:'viewer', state:'accepted'}]};
  const pending = {...session, stopped:true};
  const bundle = {session:session.session, upload_id:'receipt-a', from:{client_id:'sender',username:'viewer'},
    timeline:{entries:[{note:bundleSecret}]}};
  let f, acks = 0;
  f = fixture({request:async (path,{body}={}) => {
    if (path.endsWith('/record/start')) return {ok:true,session,resume_token:token};
    if (path.endsWith('/record/stop')) return {ok:true,session:pending,expires_in_ms:80000};
    if (path.endsWith('/record/receive')) {
      requests.push(body);
      assert.equal(body.resume_token,token);
      assert.equal(body.client_id,'client-a');
      if (!body.ack) return {ok:true,session:pending,expires_in_ms:80000,in_progress:true,bundle};
      assert.equal(body.ack,bundle.upload_id);
      assert.equal(f.mirrorRecord.state().bundles.length,1,'must retain the bundle before ACK');
      if (++acks===1) throw Error('fixture drops the first ACK response');
      return {ok:true,session:{...pending,participants:[{client_id:'sender',state:'uploaded',uploaded:true}]},
        acknowledged:body.ack,bundle:null,expires_in_ms:80000,in_progress:false};
    }
    return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
  }});
  const settle = () => new Promise(resolve=>setImmediate(resolve));
  await f.open({supportsRTC:false});
  await f.mirrorRecord.start();
  await f.mirrorRecord.stop();
  await settle(); f.advance(0);
  await settle(); f.advance(1000);
  await settle(); f.advance(2000); await settle();
  assert.deepEqual(requests.map(body=>body.ack),['','receipt-a','receipt-a']);
  assert.equal(f.mirrorRecord.state().bundles.length,1);
  assert.equal(f.mirrorRecord.state().session.participants[0].uploaded,true);
  const raw = JSON.stringify(f.videoRecordRaw.entries());
  assert.ok(!raw.includes(bundleSecret) && !raw.includes(token));
});

test('late or lost upload replies do not overwrite a matching browser confirmation', async () => {
  for (const dropResponse of [false,true]) {
    const events=[], token='a'.repeat(43);
    let reply, snapshot;
    const f=fixture({admin:false,request:async (path,{body}={}) => {
      if (path.endsWith('/record/respond')) return {ok:true,resume_token:token};
      if (path.endsWith('/record/upload')) {
        snapshot=body.timeline;
        return new Promise((resolve,reject)=>{reply={resolve,reject};});
      }
      return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
    }});
    const v=await f.open({supportsRTC:false});
    for (const type of ['record-uploaded','record-upload-confirmed','record-upload-failed']) {
      f.document.addEventListener('scrcpygate:'+type, event=>events.push([type,event.detail]));
    }
    await f.mirrorRecord.respond('sender-session',true);
    v.recv({type:'record_upload_request',session:'sender-session',client_id:'client-a'});
    const send=f.mirrorRecord.upload('sender-session');
    assert.equal(f.mirrorRecord.upload('sender-session'),send,'overlapping requests share one captured payload');
    assert.ok(Array.isArray(snapshot.entries));
    v.recv({type:'record_upload_confirmed',session:'sender-session'});
    v.recv({type:'record_upload_confirmed',session:'sender-session'});
    if (dropResponse) reply.reject(Error('fixture loses initial upload response'));
    else reply.resolve({ok:true,pending:true,delivered:false});
    assert.equal((await send).delivered,true);
    assert.deepEqual(events.map(([type])=>type),['record-upload-confirmed','record-uploaded']);
    assert.equal(events[1][1].pending,false);
    assert.equal(events[1][1].receipt_notified,true);
    assert.equal(events[1][1].session,'sender-session');
  }
});

test('terminal upload notice cuts off both diagnostics before observers or HTTP, and retries the identical snapshot', async () => {
  for (const admin of [false,true]) {
    const posts=[], waits=[], observations=[];
    const f=fixture({admin,request:async (path,{body}={}) => {
      if (path.endsWith('/record/respond')) return {ok:true,resume_token:'q'.repeat(43)};
      if (path.endsWith('/record/upload')) {
        assert.equal(f.mirrorRecord.state().armed,false,'must be disarmed before upload starts');
        posts.push(JSON.stringify(body.timeline));
        return new Promise((resolve,reject)=>waits.push({resolve,reject}));
      }
      return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
    }});
    const v=await f.open({supportsRTC:false});
    const id='freeze-fixture';
    await f.mirrorRecord.respond(id,true);
    const data={nested:{value:'before-stop'}};
    f.videoRecord.push('fixture','info','before-stop',data);
    f.videoRecordRaw.push('fixture','payload',data);
    f.document.addEventListener('scrcpygate:record-upload-request',()=>{
      observations.push(f.mirrorRecord.state().armed);
      assert.equal(f.videoRecord.push('fixture','info','observer-after-cutoff',{}),null);
      assert.equal(f.videoRecordRaw.push('fixture','observer-after-cutoff',{}),null);
      data.nested.value='mutated-by-observer';
    });
    v.recv({type:'record_upload_request',session:id,client_id:'client-a'});
    assert.equal(f.mirrorRecord.state().armed,false);
    assert.deepEqual(observations,[false]);
    assert.equal(f.videoRecord.push('fixture','info','after-started-post',{}),null);
    v.recv({type:'record_upload_request',session:id,client_id:'client-a'});
    assert.equal(waits.length,1,'same seat HTTP in flight is coalesced');
    const first=f.mirrorRecord.upload(id);
    waits.shift().reject(Error('upload timeout'));
    await assert.rejects(first,/upload timeout/);
    assert.equal(f.mirrorRecord.state().armed,false);
    assert.equal(f.videoRecordRaw.push('packet','post-timeout',{}),null);
    assert.equal(f.videoRecord.push('reset','info','post-timeout',{}),null);
    v.recv({type:'record_session',role:'participant',session:{session:id,
      participants:[{client_id:'client-a',state:'accepted'}]}});
    assert.equal(f.mirrorRecord.state().armed,false,'late roster cannot re-arm stopped capture');
    const retry=f.mirrorRecord.upload(id);
    waits.shift().resolve({ok:true,pending:true,delivered:false});
    await retry;
    assert.deepEqual(observations,[false],'the cutoff is observed only once for the seat');
    assert.equal(posts.length,2);
    assert.equal(posts[1],posts[0]);
    assert.match(posts[0],/before-stop/);
    assert.doesNotMatch(posts[0],/mutated-by-observer|after-cutoff|post-timeout/);
  }
});


test('an early stop absorbs late consent, rejects unobserved captures, and fabricates no timeline', async () => {
  let resolveConsent, uploads=0;
  const f=fixture({admin:false,request:async path => {
    if (path.endsWith('/record/respond')) return new Promise(resolve=>{resolveConsent=resolve;});
    if (path.endsWith('/record/upload')) uploads++;
    return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
  }});
  const v=await f.open({supportsRTC:false});
  const id='consent-still-pending';
  const pending=f.mirrorRecord.respond(id,true);
  await assert.rejects(f.mirrorRecord.upload(id),/record_snapshot_unavailable/);
  assert.equal(f.mirrorRecord.state().armed,false);
  v.recv({type:'record_upload_request',session:id,client_id:'client-a'});
  resolveConsent({ok:true,resume_token:'h'.repeat(43)});
  assert.equal((await pending).capture_closed,true);
  v.recv({type:'record_session',role:'participant',session:{session:id,
    participants:[{client_id:'client-a',state:'accepted'}]}});
  assert.equal(f.mirrorRecord.state().armed,false);
  assert.equal(f.videoRecord.push('after-stop','info','not collected',{}),null);
  assert.equal(uploads,0,'a stopped session with no local capture cannot synthesize an upload');
});

test('an earlier session receipt or delayed roster cannot disarm a legitimate new acceptance', async () => {
  const requests=[], waiting=[];
  const f=fixture({admin:false,request:async (path,{body}={}) => {
    if (path.endsWith('/record/respond')) return {ok:true,resume_token:'h'.repeat(43)};
    if (path.endsWith('/record/upload')) {
      requests.push(JSON.stringify(body.timeline));
      return new Promise(resolve=>waiting.push(resolve));
    }
    return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
  }});
  const v=await f.open({supportsRTC:false});
  await f.mirrorRecord.respond('first',true);
  f.videoRecord.push('fixture','info','only-in-first',{});
  v.recv({type:'record_upload_request',session:'first',client_id:'client-a'});
  const first=f.mirrorRecord.upload('first');
  await f.mirrorRecord.respond('second',true);
  f.videoRecordRaw.push('fixture','new-raw',{label:'second-session'});
  f.videoRecord.push('fixture','info','only-in-second',{});
  waiting.shift()({ok:true,pending:true,delivered:false});
  await first;
  v.recv({type:'record_session',role:'participant',session:{session:'first',
    participants:[{client_id:'client-a',state:'accepted'}]}});
  v.recv({type:'record_stopped',session:'first'});
  assert.equal(f.mirrorRecord.state().armed,true);
  assert.ok(f.videoRecord.push('fixture','info','after-old-receipt',{}));
  assert.ok(f.videoRecordRaw.push('fixture','after-old-receipt',{}));
  v.recv({type:'record_upload_request',session:'second',client_id:'client-a'});
  const second=f.mirrorRecord.upload('second');
  waiting.shift()({ok:true,pending:true,delivered:false});
  await second;
  assert.doesNotMatch(requests[0],/only-in-second|after-old-receipt/);
  assert.doesNotMatch(requests[1],/only-in-first/);
  assert.match(requests[1],/only-in-second/);
  assert.equal(f.mirrorRecord.state().armed,false);
});

test('accepted invitations archive the complete local capture only after consent succeeds', async () => {
  let confirm, submitted=0;
  const f=fixture({request:async path=>{
    if(path.endsWith('/record/respond')){
      submitted++;
      return new Promise(resolve=>{confirm=resolve;});
    }
    return {ok:true,viewer_token:'local'};
  }});
  const v=await f.open({supportsRTC:false});
  f.videoRecord.startLocal();
  f.videoRecord.push('mark','info','before-invite',{});
  f.videoRecordRaw.push('state','private-local',{});
  v.recv({type:'record_invite',session:'pair',client_id:'client-a'});
  const archived=[];
  await assert.rejects(f.mirrorRecord.respond('pair',true));
  assert.equal(submitted,0);
  const pending=f.mirrorRecord.respond('pair',true,'client-a',payload=>archived.push(payload));
  f.videoRecord.push('mark','info','during-consent',{});
  assert.equal(archived.length,0);
  assert.equal(f.exportJson().record_scope,'local');
  confirm({ok:true,session:{session:'pair',participants:[]}});
  await pending;
  assert.equal(archived.length,1);
  assert.equal(archived[0].record_scope,'local');
  assert.match(JSON.stringify(archived[0]),/before-invite/);
  assert.match(JSON.stringify(archived[0]),/during-consent/);
  assert.match(JSON.stringify(archived[0].raw),/private-local/);
  assert.equal(f.exportJson().record_scope,'participant');
  assert.equal(f.mirrorRecord.state().armed,true);
  assert.doesNotMatch(JSON.stringify(f.exportJson()),/before-invite|during-consent|private-local/);
});

test('failed, declined or expired invitations cannot replace live local data', async () => {
  for(const outcome of ['failed','declined','expired','new-local','archive-error']){
    let finish, calls=0;
    const f=fixture({request:async path=>{
      if(!path.endsWith('/record/respond')) return {ok:true,viewer_token:'local'};
      if(outcome==='failed') throw new Error('offline');
      return new Promise(resolve=>{finish=resolve;});
    }});
    const v=await f.open({supportsRTC:false});
    f.videoRecord.startLocal();
    f.videoRecord.push('mark','info','preserved',{});
    const pending=f.mirrorRecord.respond('pair',outcome!=='declined','client-a',()=>{calls++;return false;});
    if(outcome==='expired') v.recv({type:'record_stopped',session:'pair',client_id:'client-a'});
    if(outcome==='new-local'){
      f.videoRecord.stopLocal();f.videoRecord.startLocal();
      f.videoRecord.push('mark','info','preserved',{});
    }
    if(finish) finish({ok:true,session:{session:'pair',participants:[]}});
    if(outcome==='failed'||outcome==='archive-error') await assert.rejects(pending);
    else await pending;
    assert.equal(calls,outcome==='archive-error'?1:0,outcome);
    assert.equal(f.exportJson().record_scope,'local',outcome);
    assert.ok(f.videoRecord.push('mark','info','still-active',{}),outcome);
    assert.match(JSON.stringify(f.exportJson()),/preserved/,outcome);
  }
});

test('default admin diagnostics and intentional local restart work without granting local permission to a guest', async () => {
  const f=fixture(), v=await f.open({supportsRTC:false});
  assert.ok(f.videoRecord.push('fixture','info','ambient-admin',{}));
  assert.ok(f.videoRecord.startLocal());
  assert.ok(f.videoRecord.push('fixture','info','first-local',{}));
  v.recv({type:'record_stopped',session:'another-session'});
  assert.ok(f.videoRecordRaw.push('fixture','still-local',{}));
  assert.ok(f.videoRecord.stopLocal());
  assert.equal(f.videoRecord.push('fixture','info','not-recorded',{}),null);
  assert.equal(f.videoRecordRaw.push('fixture','not-recorded',{}),null);
  assert.ok(f.videoRecord.startLocal());
  assert.ok(f.videoRecord.push('fixture','info','explicit-next-local',{}));
  assert.doesNotMatch(JSON.stringify(f.exportJson()),/first-local|not-recorded|ambient-admin/);
  const guest=fixture({admin:false}); await guest.open({supportsRTC:false});
  assert.equal(guest.videoRecord.startLocal(),false);
  assert.equal(guest.videoRecord.push('fixture','info','guest',{}),null);
});


test('a verified resumed seat is retried past eight seconds without overlapping attempts', async () => {
  let f, released = false;
  const claims = [], id = 'long-overlap', token = 'h'.repeat(43);
  f = fixture({admin:false,request:async (path,{body}={}) => {
    if (path.endsWith('/record/respond')) return {ok:true,resume_token:token};
    if (path.endsWith('/record/attach') && body.resume_token) {
      claims.push({time:f.now(),body});
      return released ? {ok:true,role:'participant',session:{session:id,
        participants:[{client_id:'next',state:'accepted'}]}}
        : {ok:true,role:'resume_pending',expires_in_ms:120000,stopped:false};
    }
    return path.endsWith('/start') ? {ok:true,viewer_token:'local'} : {};
  }});
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  await f.open({supportsRTC:false}); await f.mirrorRecord.respond(id,true);
  await f.open({supportsRTC:false, clientId:'next'});
  for (let i=0;i<6;i++) await f.mirrorRecord.attach();
  for (let i=0;i<48;i++) { f.advance(250); await settle(); }
  released=true;
  for (let i=0;i<18;i++) { f.advance(250); await settle(); }
  assert.ok(claims.some(({time})=>time>22000), 'must attempt again after 12 seconds of overlap');
  assert.ok(claims.length<=10,'six redundant attaches must not start six polling loops');
  assert.deepEqual(claims.map(x=>x.time), [...new Set(claims.map(x=>x.time))]);
  assert.ok(claims.every(({body})=>body.client_id==='next' && body.resume_token===token));
  assert.equal(f.mirrorRecord.state().session.participants[0].client_id,'next');
});


test('a release arriving during the last HTTP poll triggers one authorized check after the polling cap', async () => {
  let f, released=false, lateResponse;
  const times=[], id='late-release-hint', token='h'.repeat(43);
  f=fixture({admin:false,request:async (path,{body}={})=>{
    if(path.endsWith('/record/respond')) return {ok:true,resume_token:token};
    if(path.endsWith('/record/attach') && body.resume_token){
      times.push(f.now());
      if(released) return {ok:true,role:'participant',session:{session:id,
        participants:[{client_id:'replacement',state:'accepted'}]}};
      const pending={ok:true,role:'resume_pending',expires_in_ms:120000,stopped:false};
      if(f.now()>=52500) return new Promise(resolve=>{lateResponse=()=>resolve(pending);});
      return pending;
    }
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{};
  }});
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  await f.open({supportsRTC:false}); await f.mirrorRecord.respond(id,true);
  const ws=await f.open({supportsRTC:false,clientId:'replacement'});
  f.raw(ws,1,true); f.state.videoEl.fire();
  await settle();
  for(let i=0;i<174;i++){f.advance(250);await settle();}
  assert.equal(typeof lateResponse,'function', JSON.stringify(times));
  const requestCount=times.length;
  released=true;
  ws.recv({type:'record_resume_ready',session:id,role:'participant',client_id:'replacement'});
  ws.recv({type:'record_resume_ready',session:id,role:'participant',client_id:'replacement'});
  assert.equal(times.length,requestCount,'no concurrent request while the old check is in flight');
  f.advance(5500);
  lateResponse(); await settle();
  assert.equal(times.length,requestCount+1);
  assert.ok(times.at(-1)>55000);
  assert.equal(f.mirrorRecord.state().session.participants[0].client_id,'replacement');
  f.advance(60000); await settle();
  assert.equal(times.length,requestCount+1,'directed wake-up must not start another polling loop');
});


test('roster reclamation removes only the cancelled invite and applies the new invitation', async () => {
  const session={session:'seat-notices',initiator:'tester',initiator_client_id:'client-a',
    participants:[{client_id:'abandoned',state:'invited'},{client_id:'consenting',state:'accepted'}]};
  const f=fixture({request:async path => {
    if(path.endsWith('/record/start')) return {ok:true,session,resume_token:'x'.repeat(43)};
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{};
  }});
  const v=await f.open({supportsRTC:false});
  await f.mirrorRecord.start();
  v.recv({type:'record_participant',session:'other-session',removed_client_ids:['consenting']});
  v.recv({type:'record_participant',session:session.session,removed_client_ids:['abandoned'],
    participant:{client_id:'replacement',state:'invited'}});
  assert.deepEqual(JSON.parse(JSON.stringify(f.mirrorRecord.state().session.participants)),
    [{client_id:'consenting',state:'accepted'},{client_id:'replacement',state:'invited'}]);
});

test('late receipts for an earlier same-second session are exported only with their actual local and remote recording', async () => {
  const a={session:'A-early',initiator:'tester',initiator_client_id:'client-a',device_id:'internal-key',
    participants:[{client_id:'viewer-a',state:'accepted'}],created_at:20};
  const b={...a,session:'B-later',participants:[{client_id:'viewer-b',state:'accepted'}]};
  const sessions=[a,b], acked=[];
  let releaseA, starts=0;
  const f=fixture({request:async (path,{body}={}) => {
    if(path.endsWith('/record/start')) return {ok:true,session:sessions[starts++],resume_token:'x'.repeat(43)};
    if(path.endsWith('/record/stop')) return {ok:true,
      session:{...sessions.find(x=>x.session===body.session),stopped:true},expires_in_ms:80000};
    if(path.endsWith('/record/receive')){
      const s=sessions.find(x=>x.session===body.session), upload=s.session.slice(0,1)+'-receipt';
      const result={ok:true,session:{...s,stopped:true},expires_in_ms:80000,in_progress:!body.ack,
        bundle:body.ack?null:{session:s.session,upload_id:upload,bytes:64,from:{username:'viewer'},
          timeline:{device_id:'untrusted-inner-device',transport:'old-raw',entries:[{text:'remote-'+s.session}]}}};
      if(body.ack){acked.push([body.session,body.ack]);return {...result,acknowledged:body.ack};}
      if(s===a) return new Promise(resolve=>{releaseA=()=>resolve(result);});
      return result;
    }
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{};
  }});
  const snap=selection=>JSON.parse(JSON.stringify(f.mirrorRecord.bundleJson(selection)));
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  await f.open({supportsRTC:false});
  await f.mirrorRecord.start(); f.videoRecord.push('fixture','info','local-A-early',{});
  await f.mirrorRecord.stop(); f.videoRecord.clear(); f.videoRecordRaw.clear();
  await f.mirrorRecord.start(); f.videoRecord.push('fixture','info','local-B-later',{});
  await f.mirrorRecord.stop(); f.videoRecord.clear(); f.videoRecordRaw.clear();
  await settle(); f.advance(0); await settle();
  releaseA(); await settle(); f.advance(0); await settle();
  assert.deepEqual(acked,[['B-later','B-receipt'],['A-early','A-receipt']]);
  assert.equal(snap().session,'B-later');
  assert.deepEqual(snap().remote.map(row=>[row.device_id,row.session,row.timeline.entries[0].text]),
    [['A','B-later','remote-B-later']]);
  assert.match(JSON.stringify(snap().local),/local-B-later/);
  assert.doesNotMatch(JSON.stringify(snap()),/local-A-early|remote-A-early|viewer-a/);
  const first=snap({device_id:'A',session:'A-early'});
  assert.match(JSON.stringify(first.local),/local-A-early/);
  assert.doesNotMatch(JSON.stringify(first),/local-B-later|remote-B-later|viewer-b/);
  assert.deepEqual(first.remote.map(row=>row.session),['A-early']);
  assert.match(f.mirrorRecord.bundleText(),/B-later/);
  assert.doesNotMatch(f.mirrorRecord.bundleText(),/A-early|untrusted-inner-device/);
});


test('legacy receipt fields cannot relabel scope or break text; an explicit fresh local recording stays separate', async () => {
  const id='known-origin';
  const s={session:id,device_id:'db-internal-alias',initiator:'tester',initiator_client_id:'client-a',participants:[]};
  const f=fixture({request:async path => {
    if(path.endsWith('/record/start')) return {ok:true,session:s,resume_token:'x'.repeat(43)};
    if(path.endsWith('/record/stop')) return {ok:true,session:{...s,stopped:true}}; // no HTTP receipt (legacy)
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{};
  }});
  const v=await f.open({supportsRTC:false});
  await f.mirrorRecord.start();
  f.videoRecord.push('fixture','info','old-record-local',{});
  await f.mirrorRecord.stop();
  const bad={toString:null,valueOf:null};
  const valid={type:'record_bundle',session:id,from:{username:bad,client_id:'legacy-id'},
    timeline:{device_id:'self-reported',media_route:{media:bad},entries:[null,3,{t:bad,time:'bad',text:bad,level:bad,
      data:{malformed:bad}}, {text:'valid-raw-marker',data:{x:'y'}}]}};
  v.recv({...valid,session:'unknown-scope'});
  v.recv({...valid,session:''});
  v.recv(valid); v.recv(valid);
  let exported=f.mirrorRecord.bundleJson();
  assert.equal(exported.remote.length,1);
  assert.equal(exported.remote[0].device_id,'A');
  assert.equal(exported.remote[0].session,id);
  assert.equal(exported.remote[0].timeline.device_id,'self-reported');
  assert.match(f.mirrorRecord.bundleText(),/valid-raw-marker/);
  assert.doesNotMatch(f.mirrorRecord.bundleText(),/self-reported|db-internal-alias|unknown-scope/);

  assert.ok(f.videoRecord.startLocal());
  f.videoRecord.push('fixture','info','fresh-local-only',{});
  exported=f.mirrorRecord.bundleJson();
  assert.equal(exported.session,'');
  assert.equal(exported.scope,'local');
  assert.equal(exported.remote.length,0);
  assert.ok(exported.local.entries.some(e=>e.text==='fresh-local-only'));
  assert.doesNotMatch(JSON.stringify(exported),/old-record-local|valid-raw-marker/);
  assert.ok(f.videoRecord.stopLocal());
  await f.open({supportsRTC:false,deviceId:'B'});
  assert.equal(f.mirrorRecord.bundleJson().session,'');
  assert.equal(f.mirrorRecord.bundleJson().remote.length,0);
  const old=f.mirrorRecord.bundleJson({device_id:'A',session:id});
  assert.match(JSON.stringify(old),/old-record-local|valid-raw-marker/);
  assert.doesNotMatch(JSON.stringify(old),/fresh-local-only/);
});

test('selective recording drains all pending batches in order without raw fields', async () => {
  const session={session:'sync',initiator:'tester',initiator_client_id:'client-a',
    participants:[],selective:true,remaining_seconds:600};
  const batches=[];
  const f=fixture({request:async (path,{body}={})=>{
    if(path.endsWith('/record/start')) return {ok:true,session,resume_token:'x'.repeat(43)};
    if(path.endsWith('/record/stop')) return {ok:true,session:{...session,stopped:true}};
    if(path.endsWith('/record/checkpoint')) batches.push(body);
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{ok:true};
  }});
  const v=await f.open({supportsRTC:false});
  f.raw(v,1,true);const el=f.state.videoEl;el.fire();
  await f.mirrorRecord.start(true);
  warmFrames(f,el);f.advance(220);el.fire();
  const probe=cadenceRequests(v)[0];
  v.recv({type:'video_cadence',token:probe.token,sample:{gatewayGapMs:200,gatewayGapAgeMs:22,sourcePtsGapMs:32,secret:'private'}});
  assert.ok(f.videoRecord.markStutter());
  for(let i=0;i<77;i++) f.videoRecord.push('fixture','info','private',{rttMs:i,sdp:'private'});
  await f.mirrorRecord.stop();
  await new Promise(resolve=>setImmediate(resolve));
  const samples=batches.flatMap(b=>b.entries).filter(e=>e.kind==='fixture');
  const events=batches.flatMap(b=>b.entries).filter(e=>['stutter_mark','frame_gap'].includes(e.kind));
  assert.equal(events.length,2);
  assert.equal(events[0].data.sourcePtsGapMs,32);
  assert.equal(events[1].data.displayGapMs,220);
  assert.doesNotMatch(JSON.stringify(events),/private|secret/);
  assert.deepEqual(samples.map(e=>e.data.rttMs),Array.from({length:77},(_,i)=>i));
  assert.ok(batches.every(b=>b.entries.length<=32));
  assert.equal(batches.at(-1).status,'finished');
  assert.doesNotMatch(JSON.stringify(samples),/private/);
});

test('a current visible RTC statistics interval is acknowledged at most once', async () => {
  const f = fixture(), v = await f.open(); f.display();
  const rate = () => f.rtc().opts.rate(1, 24, {packetsReceived:195,packetsLost:7,jitter:0.032,nackCount:7}, true,
    {previous:{packetsReceived:100,packetsLost:2,nackCount:4},intervalMs:1000,fresh:true,rttSeconds:0.142});
  function probe() {
    v.recv({type:'rate_probe',token:'probe'});
    return JSON.parse(v.out.at(-1)).media;
  }
  rate(); assert.deepEqual(probe(), {received:95,lost:5,rttMs:142,jitterMs:32,nack:3});
  assert.equal(probe(), null);
  rate(); f.advance(1501); assert.equal(probe(), null);
  rate(); f.document.hidden = true; assert.equal(probe(), null);
  f.document.hidden = false; assert.equal(probe(), null);
});

test('record picker uses the sidebar before playback and preserves each selected terminal', async () => {
  const session={session:'multi',initiator:'tester',initiator_client_id:'client-a',
    participants:[],selective:true,remaining_seconds:600};
  let invited;
  const f=fixture({request:async (path,{body}={})=>{
    if(path.endsWith('/record/online')) return {path};
    if(path.endsWith('/record/start')) return {ok:true,session,resume_token:'x'.repeat(43)};
    if(path.endsWith('/record/invite')) {invited=body;return {session,delivered:0,notified:2};}
    if(path.endsWith('/record/stop')) return {ok:true,session:{...session,stopped:true}};
    return path.endsWith('/start')?{ok:true,viewer_token:'local'}:{ok:true};
  }});
  assert.equal((await f.mirrorRecord.online('sidebar-id')).path,'/api/devices/sidebar-id/mirror/record/online');
  await f.open({supportsRTC:false});
  await f.mirrorRecord.start(true);
  await f.mirrorRecord.invite({session:'multi',targets:[],accounts:[],terminals:['phone','desktop']});
  assert.deepEqual(Array.from(invited.terminals),['phone','desktop']);
  await f.mirrorRecord.stop();
});
