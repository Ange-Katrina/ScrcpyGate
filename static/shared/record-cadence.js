// Observe consecutive compositor submissions during an explicit recording only.
// No image data, extra RTC stats polling or changes to the media clock.
(function (root) {
  'use strict';
  var measurements = ('displayGapMs nominalMs receiveGapMs publishGapMs processMs mseAheadMs callbackLagMs ' +
    'gatewayFrames gatewayAgeMs gatewayGapMs gatewayGapAgeMs gatewayWorkMs gatewaySeq sourcePtsGapMs ' +
    'probeRttMs windowMs ageMs statsAgeMs openGapMs').split(' ');
  var gatewayKeys = measurements.filter(function (key) { return /^(gateway|sourcePts)/.test(key); });
  var sampleKeys = ('seconds receivedFps decodedFps presentedFps browserDropped rtcDropped rttMs lossPercent ' +
    'rtpPacketsLost jitterMs bufferMs freezes decodeMs pli nack').split(' ');
  function ms(n) { return Number.isFinite(n) && n >= 0 ? Math.round(n * 10) / 10 : null; }
  function pick(data, source, fields) {
    fields.forEach(function (key) {
      if (Number.isFinite(source[key]) && source[key] >= 0) data[key] = ms(source[key]);
    });
  }
  function explain(d) {
    var gap = d.displayGapMs, base = d.nominalMs;
    if (d.openGapMs >= 100) {
      if (d.gatewayAgeMs >= d.openGapMs * 0.7 && d.probeRttMs <= 500)
        return '标记时网关也在等帧，可能画面静止或上游停顿';
      return '标记时仍在等待下一次画面回调，静止画面也会出现这种情况';
    }
    if (!Number.isFinite(gap) || !(base > 0)) return '连续呈现样本不足，原因待定';
    if (base > 90 || gap >= 3000) return '画面更新稀疏，可能静止或暂停';
    if (gap < Math.max(100, base * 2.5)) return '未捕获明显呈现空档，仍可能有短时抖动';
    // Compare intervals only. The gateway mirror is a parallel observation
    // of WebRTC input, not a timestamp on the viewer’s outgoing RTP packets.
    var threshold = Math.max(80, gap * 0.55);
    var ingress = d.gatewayGapMs >= threshold && d.probeRttMs <= 500 &&
      Math.abs(d.gatewayGapAgeMs - d.ageMs) <= 450 + d.probeRttMs;
    var problems = [];
    if (ingress) {
      if (d.sourcePtsGapMs >= threshold) problems.push('源视频时间戳也有空档，可能静止、采集间隔变长或缺帧');
      else if (d.sourcePtsGapMs > 0 && d.sourcePtsGapMs < threshold * 0.7)
        problems.push('源时间戳连续，查编码输出、上行传输或网关收帧');
      else problems.push('网关收帧也有空档，设备和上行尚无法区分');
    }
    if (d.media === 'raw-v2' && d.gatewayWorkMs >= threshold && d.probeRttMs <= 500)
      problems.push('网关处理或调度耗时偏高');
    if (d.receiveGapMs >= threshold && d.publishGapMs > 0 && d.publishGapMs < threshold * 0.7)
      problems.push('网关发布连续，查下行传输或浏览器收包调度');
    if (d.lossPercent > 0 || d.rtpPacketsLost > 0 || d.nack > 0) problems.push('附近采样有丢包或重传请求');
    if (d.processMs >= threshold || (d.receivedFps >= 10 && d.decodedFps === 0))
      problems.push('浏览器解码或等待解码耗时偏高');
    else if (d.browserDropped > 0 || d.rtcDropped > 0) problems.push('观看端有丢帧');
    if (!problems.length && d.receiveGapMs > 0 && d.receiveGapMs < threshold * 0.7 && d.media === 'webrtc')
      problems.push('相邻帧收包间隔较短，查接收缓冲和浏览器呈现');
    return problems.length ? problems.join(' · ') : '证据不足，暂不能定位环节';
  }
  function start(opts) {
    var el = opts.element, ws = opts.socket, now = function () { return performance.now(); };
    var since = now(), handle = null, pending = new Set(), closed = false, lastRequest = -Infinity;
    var lastMark = -Infinity;
    var prev = null, intervals = [], lastPacket = null, packets = [], frames = [], latest = null;
    function current() { return !closed && !document.hidden && opts.current(); }
    function packet(p) {
      var at = now();
      if (lastPacket && !p.discontinuity && lastPacket.generation === p.configGeneration &&
          p.sequence === lastPacket.sequence + 1 && p.publishedMs > lastPacket.published) {
        packets.push({at:at, gap:at-lastPacket.at, publish:p.publishedMs-lastPacket.published, seq:p.sequence});
        if (packets.length > 384) packets.shift();
      } else packets.length = 0;
      lastPacket = {at:at, generation:p.configGeneration, published:p.publishedMs, sequence:p.sequence};
    }
    function finish(event) {
      if (!pending.delete(event)) return;
      root.clearTimeout(event.timer);
      var d = event.data;
      var title = event.manual ? '手动标记' : '呈现空档';
      if (Number.isFinite(d.displayGapMs)) title += ' · ' + d.displayGapMs + ' ms';
      if (Number.isFinite(d.openGapMs)) title += ' · 距上帧回调 ' + d.openGapMs + ' ms';
      opts.emit(event.manual ? 'stutter_mark' : 'frame_gap', event.manual || d.browserDropped > 0 || d.rtcDropped > 0 ||
        d.rtpPacketsLost > 0 || d.lossPercent > 0 || d.processMs >= 90 ? 'warn' : 'info',
        title + ' · ' + explain(d), Object.assign({}, d), event.stamp);
    }
    function attachStats(event, report) {
      if (!report) return;
      // Attach one complete stats interval covering this frame, never merge
      // counters from two samples or substitute the click's network stats.
      var delta = report.at - event.target;
      if (delta < 0 || delta > report.sample.seconds * 1000 || event.data.statsAgeMs != null) return;
      pick(event.data, report.sample, sampleKeys);
      event.data.statsAgeMs = ms(delta);
    }
    function stats(s) {
      if (!s || !current() || !(s.seconds > 0 && s.seconds <= 2.5)) { latest = null; return; }
      var at = now();
      if (at - s.seconds * 1000 < since - 2) return;
      latest = {at:at, sample:s};
      pending.forEach(function (event) { attachStats(event,latest); });
    }
    function collect(at, frame, openGap) {
      var d = opts.route();
      d.windowMs = Math.min(3000, Math.floor(at - since));
      if (openGap) d.openGapMs = ms(openGap);
      if (frame) {
        d.ageMs = ms(at-frame.at);
        pick(d, frame, ['displayGapMs','nominalMs','processMs','receiveGapMs','callbackLagMs']);
        if (d.media === 'raw-v2') {
          var near = null;
          packets.forEach(function (p) {
            if (p.at <= frame.at + 20 && p.at >= frame.at - 500 && (!near || p.gap > near.gap)) near = p;
          });
          if (near) { d.receiveGapMs = ms(near.gap); d.publishGapMs = ms(near.publish); d.sequence = near.seq; }
        }
      }
      if (d.media !== 'webrtc') {
        try {
          var ranges = el.buffered, t = el.currentTime;
          for (var i = 0; i < ranges.length; i++) {
            if (ranges.start(i) <= t && t <= ranges.end(i)) d.mseAheadMs = ms((ranges.end(i)-t)*1000);
          }
        } catch (_) {}
      }
      return d;
    }
    function record(manual, frame, openGap) {
      var at = now();
      // A click commonly follows the automatic event before its reply. Share
      // just that frame's measurements, never cancel or duplicate its probe.
      var shared = frame && frame.evidence;
      var d = shared || collect(at,frame,openGap);
      var event = {at:at, target:frame ? frame.at : at, stamp:Date.now(), manual:manual, data:d};
      if (frame && !manual) frame.evidence = d;
      attachStats(event,latest);
      pending.add(event);
      event.timer = root.setTimeout(function () { finish(event); }, 1100);
      if (!shared && at-lastRequest >= 1000 && d.windowMs >= 100 && ws.readyState === 1 && !ws.bufferedAmount) {
        lastRequest = at;
        event.token = ws.sgCadenceToken = (ws.sgCadenceToken || 0) % 2147483647 + 1;
        try { ws.send(JSON.stringify({type:'video_cadence', token:event.token, windowMs:d.windowMs})); } catch (_) {}
      }
    }
    function reply(m) {
      if (!current() || !m.sample || !m.token) return;
      pending.forEach(function (event) {
        if (event.token !== m.token) return;
        event.token = null;
        var elapsed = now()-event.at;
        if (elapsed > 1000) return;
        event.data.probeRttMs = ms(elapsed);
        pick(event.data, m.sample, gatewayKeys);
      });
    }
    function median() {
      var sorted = intervals.slice().sort(function (a,b) {return a-b;});
      return sorted[Math.floor(sorted.length/2)];
    }
    function mark() {
      if (!current()) return false;
      var at = now(), worst = null;
      if (at-lastMark < 500) return true;
      lastMark = at;
      frames.forEach(function (f) { if (at-f.at <= 3000 && (!worst || f.displayGapMs >= worst.displayGapMs)) worst=f; });
      var waiting = prev && !el.paused && !el.seeking ? at-prev.at : 0;
      if (waiting >= Math.max(100, (median() || 0)*2.5) && (!worst || waiting > worst.displayGapMs))
        record(true,null,waiting);
      else record(true,worst);
      return true;
    }
    function reset() { prev = null; intervals.length = frames.length = packets.length = 0; lastPacket = latest = null; }
    function observe(stamp, meta) {
      handle = null;
      if (!current()) return;
      arm();
      var at = meta.presentationTime, n = meta.presentedFrames, old = prev;
      if (!Number.isFinite(at) || at < since || at > now() || !Number.isInteger(n) || el.paused || el.seeking) {
        reset();
        return;
      }
      prev = {at:at, n:n, received:meta.receiveTime};
      // A skipped callback can span multiple submissions. Never count that as a single long frame.
      if (!old || n !== old.n+1 || at <= old.at) return;
      var gap = at-old.at;
      var sample = {at:at, displayGapMs:gap, callbackLagMs:ms(stamp-at), processMs:ms(meta.processingDuration*1000)};
      if (Number.isFinite(old.received) && old.received >= since && Number.isFinite(meta.receiveTime))
        sample.receiveGapMs = ms(meta.receiveTime-old.received);
      frames.push(sample);
      if (frames.length > 384) frames.shift();
      if (intervals.length >= 6) {
        var nominal = sample.nominalMs = median();
        if (nominal <= 90 && gap >= Math.max(100,nominal*2.5) && gap < 3000) record(false,sample);
      }
      if (gap >= 1000) intervals.length = 0;
      else { intervals.push(gap); if (intervals.length > 15) intervals.shift(); }
    }
    function arm() {
      if (typeof el.requestVideoFrameCallback !== 'function') return;
      try { handle = el.requestVideoFrameCallback(observe); } catch (_) { handle = null; }
    }
    el.addEventListener('seeking',reset);
    el.addEventListener('pause',reset);
    arm();
    return {packet:packet, stats:stats, reply:reply, mark:mark, stop:function (discard) {
      closed = true;
      el.removeEventListener('seeking',reset);
      el.removeEventListener('pause',reset);
      if (handle !== null && el.cancelVideoFrameCallback) {
        try { el.cancelVideoFrameCallback(handle); } catch (_) {}
      }
      pending.forEach(function (event) {
        if (discard) root.clearTimeout(event.timer);
        else finish(event);
      });
      pending.clear();
    }};
  }
  root.ScrcpyGateCadence = {start:start, explain:explain, measurements:measurements};
})(window);
