/* One viewer is bound to one authenticated WebSocket. Keep MSE live until
 * Chrome presents an actual frame from the new receiver. No timed media FIFO. */
(function (root) {
  'use strict';
  function supported() {
    try {
      return root.sessionStorage.getItem('sg.webrtc') !== '0' && !!root.RTCPeerConnection &&
        !!root.RTCRtpReceiver && !!root.RTCRtpReceiver.getCapabilities &&
        !!root.HTMLVideoElement.prototype.requestVideoFrameCallback;
    } catch (_) { return false; }
  }
  // Chrome's first peer can synchronously start the media stack. Overlap it
  // with the HTTP start request. No ICE, media or SDP before the authorized hello.
  var spare = null;
  function discard() {
    if (!spare) return;
    root.clearTimeout(spare.timer);
    if (spare.pc) spare.pc.close();
    spare = null;
  }
  function prepare(id) {
    discard();
    if (!supported()) return;
    var slot = spare = {id: id, pc: null};
    slot.timer = root.setTimeout(function () {
      if (spare !== slot) return;
      try { slot.pc = new root.RTCPeerConnection({iceServers: []}); }
      catch (_) { spare = null; return; }
      slot.timer = root.setTimeout(function () { if (spare === slot) discard(); }, 15000);
    }, 30);
  }
  function take(id) {
    var pc = null;
    if (spare && spare.id === id) {
      pc = spare.pc;
      spare.pc = null;
    }
    discard();
    return pc || new root.RTCPeerConnection({iceServers: []});
  }
  function create(opts) {
    var pc = take(opts.deviceId);
    var probe = root.document.createElement('video');
    probe.muted = true;
    probe.playsInline = true;
    var closed = false, active = false, disconnected = 0, callback = null, statsTimer = 0;
    var videoTrack = null;
    var previous = null, stallAt = 0, statsPending = false, finishIce = null;
    var timer = root.setTimeout(function () { fallback('startup_timeout'); }, 6000);
    function valid() { return !closed && opts.current(); }
    function close() {
      if (closed) return;
      closed = true;
      root.clearTimeout(timer);
      root.clearTimeout(disconnected);
      root.clearInterval(statsTimer);
      if (finishIce) finishIce();
      if (callback !== null && probe.cancelVideoFrameCallback) probe.cancelVideoFrameCallback(callback);
      pc.onconnectionstatechange = pc.ontrack = null;
      if (videoTrack) videoTrack.onended = null;
      pc.close();
      probe.srcObject = null;
      if (probe.parentNode) probe.parentNode.removeChild(probe);
    }
    function fallback(reason) {
      if (!valid()) return;
      close();
      opts.fallback(reason, active);
    }
    async function sample() {
      if (statsPending || !valid()) return;
      statsPending = true;
      try {
        var stats = await pc.getStats();
        if (!valid()) return;
        stats.forEach(function (r) {
          if (r.type !== 'inbound-rtp' || r.kind !== 'video') return;
          if (previous && r.ssrc === previous.ssrc && r.timestamp > previous.timestamp) {
            var bytes = r.bytesReceived - previous.bytesReceived;
            var frames = r.framesDecoded - previous.framesDecoded;
            var elapsed = r.timestamp - previous.timestamp;
            var lost = Math.max(0, r.packetsLost - previous.packetsLost);
            var received = Math.max(0, r.packetsReceived - previous.packetsReceived);
            opts.rate(Math.max(0, bytes) * 8 / (elapsed * 1000), Math.max(0, frames) * 1000 / elapsed, r,
              lost >= 3 && lost > (lost + received) * 0.025);
            // A static screen alone is not a decoder failure.
            if (bytes > 0 && frames === 0 && !root.document.hidden) {
              if (!stallAt) stallAt = previous.timestamp;
              if (r.timestamp - stallAt >= 3000) fallback('decoder_stall');
            } else stallAt = 0;
          }
          previous = r;
        });
      } catch (_) {} finally { statsPending = false; }
    }
    pc.onconnectionstatechange = function () {
      if (!valid()) return;
      root.clearTimeout(disconnected);
      if (pc.connectionState === 'failed' || pc.connectionState === 'closed') fallback('connection_failed');
      else if (pc.connectionState === 'disconnected') {
        disconnected = root.setTimeout(function () { fallback('disconnected'); }, 1800);
      }
    };
    pc.ontrack = function (event) {
      if (!valid() || active || event.track.kind !== 'video' || probe.srcObject) return;
      videoTrack = event.track;
      videoTrack.onended = function () { fallback('track_ended'); };
      probe.srcObject = new root.MediaStream([event.track]);
      callback = probe.requestVideoFrameCallback(function () {
        callback = null;
        if (!valid()) return;
        if (!probe.videoWidth || !probe.videoHeight) return fallback('empty_frame');
        root.clearTimeout(timer);
        active = true;
        try {
          opts.present(probe);
          opts.send({type: 'rtc_playing'});
          statsTimer = root.setInterval(sample, 1000);
          sample();
        } catch (_) { fallback('attach_failed'); }
      });
      probe.play().catch(function () { fallback('play_failed'); });
    };
    async function start() {
      try {
        var tr = pc.addTransceiver('video', {direction: 'recvonly'});
        var codecs = root.RTCRtpReceiver.getCapabilities('video').codecs.filter(function (c) {
          return c.mimeType.toLowerCase() === 'video/h264' && /packetization-mode=1/.test(c.sdpFmtpLine || '');
        });
        if (!codecs.length || !tr.setCodecPreferences) return fallback('no_h264');
        tr.setCodecPreferences(codecs);
        var offer = await pc.createOffer();
        if (!valid()) return;
        await pc.setLocalDescription(offer);
        if (!valid()) return;
        if (pc.iceGatheringState !== 'complete') await new Promise(function (resolve) {
          finishIce = function () { pc.onicegatheringstatechange = null; finishIce = null; resolve(); };
          pc.onicegatheringstatechange = function () { if (pc.iceGatheringState === 'complete') finishIce(); };
        });
        if (valid()) opts.send({type: 'rtc_offer', sdp: pc.localDescription.sdp});
      } catch (_) { fallback('offer_failed'); }
    }
    return { pc: pc, start: start, close: close, fallback: fallback,
      answer: function (sdp) {
        if (!valid() || pc.signalingState !== 'have-local-offer') return;
        pc.setRemoteDescription({type: 'answer', sdp: sdp}).catch(function () { fallback('answer_failed'); });
      } };
  }
  root.ScrcpyGateRTC = {supported: supported, prepare: prepare, discard: discard, create: create};
})(typeof window === 'undefined' ? globalThis : window);
