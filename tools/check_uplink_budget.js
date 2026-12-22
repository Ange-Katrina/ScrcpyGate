// Wire the production presence receiver, adapter projection and workbench
// handlers together without video packets or network timers.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = process.env.SG_BUDGET_PROJECT || path.join(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, 'static', 'shared', file), 'utf8');
const page = read('mirror-page.js');
function section(source, from, to) {
  const start = source.indexOf(from);
  const end = source.indexOf(to, start + from.length);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
}
const device = 'opaque-device';

function observation(count, at, {epoch = 'first-process', fixed = false} = {}) {
  const encoder = {mode:'auto', bitrate:100000};
  if (!fixed) encoder.auto_budget = {
    effective_bps:400000, active_viewers:count, minimum_bps:100000, max_viewers_at_minimum:4,
    insufficient:count > 4
  };
  return {running:true, video:{
    profile:'balanced', video_bit_rate:3500000, max_size:160, max_fps:24, encoder,
    auto_budget_observed_us:at, auto_budget_epoch:epoch
  }};
}

function fixture() {
  const noop=()=>{}, nodes=new Map(), sockets=[], timers=new Map();
  let timer=0, cached=[];
  function element() {
    return {hidden:true, dataset:{}, title:'', textContent:'', appendChild:noop, removeAttribute:noop};
  }
  const document = Object.assign(new EventTarget(), {
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, element());
      return nodes.get(id);
    },
    createElement:element
  });
  class Socket {
    constructor(url) { this.url=url; sockets.push(this); }
    receive(msg) { this.onmessage({data:JSON.stringify(msg)}); }
  }
  const window = {
    document, addEventListener:noop, location:{protocol:'http:', host:'localhost'}, WebSocket:Socket,
    setTimeout(fn){timers.set(++timer,fn);return timer;}, clearTimeout(id){timers.delete(id);},
    ScrcpyGateApi:{configured:async()=>cached}
  };
  const context=vm.createContext({
    window,document,CustomEvent,
    selectedDevice:{id:device}, watchState:'playing', watchRequestGeneration:1, workbenchFeatures:{},
    tr:x=>x, streamLive:()=>context.watchState!=='idle',
    profileDisplayName:profile=>profile, profileLabel:size=>size+'px',
    deviceRenderSignature:'same', deviceListSignature:()=>'same',
    listPayload:data=>data, normalizeMirrorDevice:x=>x, requestedDeviceRef:'',
    deviceById:id=>context.deviceItems.find(item=>item.id===id),
    syncViewSwitch:noop, viewMode:'single'
  });
  vm.runInContext(section(read('v2-adapter.js'),'function targetVideoMbps','function streamModeToPage'),context);
  vm.runInContext(section(page,'var qualityMetaBase','function closeMoreMenu')+
    section(page,'function loadMirrorDevices','var LIVE_WATCH_STATES')+
    section(page,"document.addEventListener('scrcpygate:quality'","document.addEventListener('scrcpygate:videostats'")+
    section(page,'function workbenchFeatureEnabled','function dockButtonVisible'),context);
  vm.runInContext(read('presence.js'),context);
  assert.equal(sockets[0].url,'ws://localhost/ws/events');
  return {
    warning:document.getElementById('mirror-uplink-warning'),
    capsule:document.getElementById('mirror-quality-meta'),
    network:document.getElementById('mirror-network'),
    route:document.getElementById('mirror-video-route'),
    showStats(transport, sample, source=transport, extra={}) {
      window.ScrcpyGateV2={state:{rawV2Transport:'raw-v2',rtcActive:transport==='webrtc',...extra}};
      context.videoStats={transport:source,sample};
      context.renderQualityMeta();
    },
    presence(msg){sockets.at(-1).receive(msg);},
    reconnect(){
      sockets.at(-1).onclose({code:1006});
      const [id,fn]=timers.entries().next().value;
      timers.delete(id); fn();
    },
    viewerHello(session, handshake = true){
      document.dispatchEvent(new CustomEvent('scrcpygate:quality',{
        detail:{...context.adaptQuality(session.video), deviceId:device, budgetHandshake:handshake}
      }));
    },
    refreshFromCatalog(session) {
      cached=[{id:device, quality:context.adaptQuality(session.video)}];
      return context.loadMirrorDevices({propagate:true});
    },
    features(features) {context.workbenchFeatures=features;context.renderQualityMeta();},
    idle(){context.watchState='idle';context.renderQualityMeta();}
  };
}

test('workbench route follows live media, fallback and stop',()=>{
  const f=fixture();
  for (const [rtcRoute,label] of [['direct','直连'],['relay','双端中转'],['smooth','海外流畅']]) {
    f.showStats('webrtc',{},'webrtc',{rtcRoute});
    assert.equal(f.route.textContent,'WebRTC · '+label);
  }
  f.showStats('raw-v2',{},'raw-v2',{rtcFallback:true,rtcFallbackReason:'upstream_ice_timeout'});
  assert.equal(f.route.textContent,'WebSocket · 已回退');
  assert.match(f.route.title,/设备到网关/);
  f.showStats('raw-v2',{},'raw-v2',{rtcFallback:true,rtcFallbackReason:'turn_first_frame_timeout'});
  assert.match(f.route.title,/等待中转首帧 · 超时/);
  f.idle();
  assert.equal(f.route.hidden,true);
  assert.equal(f.route.textContent,'');
});

test('the network block only shows measured values for the active transport', () => {
  const f=fixture();
  f.showStats('raw-v2',null);
  assert.equal(f.network.hidden,true);
  f.showStats('raw-v2',{rttMs:18.7,lossPercent:2});
  assert.equal(f.network.textContent,'延迟 19 ms');
  assert.equal(f.network.hidden,false);
  f.showStats('webrtc',{rttMs:19},'raw-v2');
  assert.equal(f.network.hidden,true);
  assert.equal(f.network.textContent,'');
  f.showStats('webrtc',{rttMs:null,lossPercent:0.01});
  assert.equal(f.network.textContent,'丢包率 <0.1%');
  f.showStats('webrtc',{rttMs:0,lossPercent:0});
  assert.equal(f.network.textContent,'延迟 0 ms · 丢包率 0%');
  assert.equal(f.network.hidden,false);
  f.showStats('webrtc',{rttMs:NaN,lossPercent:-1});
  assert.equal(f.network.hidden,true);
  f.showStats('webrtc',{rttMs:37,lossPercent:1.5});
  assert.equal(f.network.textContent,'延迟 37 ms · 丢包率 1.5%');
  f.idle();
  assert.equal(f.network.hidden,true);
  assert.equal(f.network.textContent,'');
});

test('static playback reports strict capacity, and ordinary leave and ordered bare stop clear it', () => {
  const f=fixture();
  f.viewerHello(observation(4,100));
  assert.equal(f.warning.hidden,true);
  assert.match(f.capsule.title,/设备有效视频预算 · 0.4 Mbps/);
  assert.match(f.capsule.title,/最低目标下可支撑的观看端 · 4/);
  f.presence({type:'mirror_status',device_id:device,session:observation(5,110)});
  assert.equal(f.warning.hidden,false);
  assert.equal(f.warning.textContent,'上行预算不足 · 5/4');
  assert.match(f.warning.title,/最低视频目标 · 0.1 Mbps/);
  assert.match(f.warning.title,/不代表实际流量或硬限速/);
  f.presence({type:'mirror_status',device_id:'other',session:observation(4,999)});
  assert.equal(f.warning.hidden,false);
  f.presence({type:'mirror_status',device_id:device,session:observation(4,120)});
  assert.equal(f.warning.hidden,true);
  f.presence({type:'mirror_status',device_id:device,session:observation(5,130)});
  f.presence({type:'mirror_status',device_id:device,running:false,auto_budget_epoch:'first-process',auto_budget_observed_us:140});
  assert.equal(f.warning.hidden,true);
  assert.doesNotMatch(f.capsule.title,/有效视频预算/);
  f.viewerHello(observation(5,130));
  assert.equal(f.warning.hidden,true,'queued older video hello must not revive a stopped status');
});

test('presence snapshot wins over its queued updates and an already cached HTTP result', async () => {
  const f=fixture();
  const old=observation(4,210);
  f.presence({type:'hello',sessions:{[device]:observation(5,220)}});
  assert.equal(f.warning.hidden,false);
  f.presence({type:'mirror_status',device_id:device,session:old});
  assert.equal(f.warning.hidden,false,'pending event was recorded before the hello snapshot');
  await f.refreshFromCatalog(old);
  assert.equal(f.warning.hidden,false,'the HTTP refresh started after hello but returns older cached data');
  await f.refreshFromCatalog(observation(5,230,{fixed:true}));
  assert.equal(f.warning.hidden,true,'a genuinely fresh fixed snapshot clears the warning');
  f.presence({type:'mirror_status',device_id:device,session:observation(5,225)});
  assert.equal(f.warning.hidden,true);
});

test('a new gateway handshake may restart its clock, but a retired epoch cannot take over', async () => {
  const f=fixture();
  f.presence({type:'hello',sessions:{[device]:observation(5,2_000_000)}});
  assert.equal(f.warning.hidden,false);
  f.reconnect();
  const next={epoch:'new-process'};
  f.presence({type:'hello',sessions:{[device]:observation(4,50,next)}});
  assert.equal(f.warning.hidden,true,'new authenticated process can have a smaller monotonic observation');
  await f.refreshFromCatalog(observation(5,3_000_000));
  f.viewerHello(observation(5,3_000_000));
  assert.equal(f.warning.hidden,true,'old gateway cannot overwrite new status even with a larger observation');
  f.presence({type:'mirror_status',device_id:device,session:observation(5,60,next)});
  assert.equal(f.warning.hidden,false);
  f.idle();
  assert.equal(f.warning.hidden,true);
});

test('budget obeys the workbench quality and viewer count display settings', () => {
  const f=fixture();
  f.viewerHello(observation(5,200));
  f.features({status_viewers:false});
  assert.equal(f.warning.textContent,'上行预算不足');
  assert.doesNotMatch(f.warning.title,/在线观看端 · 5/);
  assert.match(f.warning.title,/最低目标下可支撑的观看端 · 4/);
  f.features({status_quality:false});
  f.presence({type:'mirror_status',device_id:device,session:observation(6,250)});
  assert.equal(f.warning.hidden,true);
  assert.equal(f.warning.title,'');
  f.features({status:false});
  assert.equal(f.warning.hidden,true);
  f.features({});
  assert.equal(f.warning.textContent,'上行预算不足 · 6/4');
});

test('video transport can clear an outdated warning when presence is unavailable', () => {
  const f=fixture();
  f.viewerHello(observation(5,100));
  assert.equal(f.warning.hidden,false);
  f.viewerHello(observation(5,101,{fixed:true}),false);
  assert.equal(f.warning.hidden,true,'a newer stream reset can clear the previous budget');
  f.viewerHello(observation(5,50,{epoch:'new-process'}));
  assert.equal(f.warning.hidden,false,'video hello can also establish a new epoch');
});
