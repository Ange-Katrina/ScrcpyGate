(() => {
  const q = window.__capsule = {tick:0, sample:null, calls:0, empty:false, idle:false, noRtt:false, events:[], sequence:0};
  const set = window.setInterval.bind(window), clear = window.clearInterval.bind(window);
  window.setInterval = (fn, ms, ...args) => {
    if (fn.name !== 'sample' || ms !== 1000) return set(fn, ms, ...args);
    q.sample = fn; return -317;
  };
  window.clearInterval = (id) => { if (id === -317) q.sample = null; else clear(id); };
  document.addEventListener('scrcpygate:videostats', ({detail}) => { q.events.push(detail); });
  document.addEventListener('scrcpygate:videoroute', () => {
    // Observe the native DOM after the application's same-task event handlers.
    queueMicrotask(() => q.events.push({transition: q.read()}));
  });
  q.read = () => {
    const get = id => document.getElementById(id);
    const fps = get('mirror-fps'), meta = get('mirror-quality-meta'), route = get('mirror-video-route');
    return {fps:fps.hidden ? null : fps.textContent, meta:meta.textContent, route:route.hidden ? null : route.textContent,
      title:meta.title, fpsTitle:fps.title};
  };
  q.poll = () => { q.tick++; return q.sample(); };
  localStorage.setItem('scrcpygate:locale','zh-CN');
  window.RTCPeerConnection = class FixturePeer {
    constructor() { this.iceGatheringState='complete'; this.connectionState='connected'; this.signalingState='stable'; }
    addTransceiver() {
      this.receiver={getStats:async () => this.getStats()};
      this.transceiver={mid:'0',receiver:this.receiver,setCodecPreferences(){}};
      return this.transceiver;
    }
    async createOffer() { return {type:'offer',sdp:'capsule-local-fixture'}; }
    async setLocalDescription(offer) { this.localDescription=offer; this.signalingState='have-local-offer'; }
    async setRemoteDescription() {
      this.signalingState='stable';
      const video=document.createElement('video');
      video.src='/__capsule_clip.mp4'; video.loop=true; video.muted=true; video.playsInline=true;
      video.style.cssText='position:absolute;left:0;top:0;width:2px;height:2px;opacity:.02;pointer-events:none';
      document.body.append(video); this.video=q.source=video;
      await video.play();
      const [track]=video.captureStream().getVideoTracks();
      this.receiver.track=track;
      this.ontrack({track,receiver:this.receiver,transceiver:this.transceiver});
    }
    async getStats() {
      q.calls++;
      if (q.empty) return new Map();
      const t=q.tick;
      if (!q.idle && this.lastTick!==t) q.sequence+=1;
      this.lastTick=t;
      const n=q.sequence;
      return new Map([
        ['in',{id:'in',type:'inbound-rtp',kind:'video',ssrc:800,mid:'0',trackIdentifier:this.receiver.track.id,
          timestamp:t*1000+3500,framesReceived:100+28*n,framesDecoded:98+24*n,bytesReceived:10000+300000*n,
          framesDropped:2+n*2,packetsReceived:10+n*100,packetsLost:42+n,transportId:'t'}],
        ['t',{id:'t',type:'transport',selectedCandidatePairId:q.noRtt?undefined:'right'}],
        ['wrong',{id:'wrong',type:'candidate-pair',state:'succeeded',currentRoundTripTime:.888}],
        ['right',{id:'right',type:'candidate-pair',state:'succeeded',currentRoundTripTime:.037}]
      ]);
    }
    close() { this.connectionState='closed'; this.video?.pause(); this.video?.remove(); }
  };
})();
