// One activity clock per workbench. Each socket still owns its own server deadline.
(function () {
  'use strict';
  var viewers = new Map(), settings = {}, timer, flush, lastSent = 0;
  var focused = !document.hasFocus || document.hasFocus();
  var pausedAway = 0, returnedAt = null;
  var hiddenSince, blurSince, lastInput, warning, originalTitle, controlUntil;
  var labels = {idle:'长时间未操作', hidden:'页面长时间处于后台', blur:'窗口长时间未激活',
    control:'长时间未控制设备', limit:'已达到连续投屏时限', manual:'已停止观看'};

  function emit(name, detail) {
    document.dispatchEvent(new CustomEvent('scrcpygate:viewer-' + name, {detail:detail}));
  }
  function send(ws, data) {
    if (ws && ws.readyState === 1) {
      try { ws.send(JSON.stringify(data)); } catch (_) { /* socket closing */ }
    }
  }
  function report(active) {
    var now = Date.now();
    viewers.forEach(function (entry) {
      send(entry.socket(), {type:'viewer_activity', active:active, idleMs:now-lastInput,
        hidden:hiddenSince != null, hiddenMs:hiddenSince == null ? 0 : now-hiddenSince,
        awayMs:blurSince == null ? 0 : pausedAway + now - blurSince,
        blur:blurSince != null, blurMs:blurSince == null ? 0 : now-blurSince});
    });
    lastSent = now;
  }
  function clearWarning() {
    if (!warning) return;
    var previous = warning;
    warning = null;
    document.title = originalTitle;
    emit('stop-cancelled', {mode:previous});
  }
  function stop(mode) {
    var group = new Set();
    viewers.forEach(function (entry) {
      if (mode !== 'manual') send(entry.socket(), {type:'viewer_end', mode:mode});
      group.add(entry.stop);
    });
    group.forEach(function (fn) { fn(mode); });
  }
  function deadlines(now) {
    var list = [];
    function add(mode, start, minutes) {
      if (start != null && minutes > 0) list.push({mode:mode, at:start + minutes*60000});
    }
    if (settings.viewer_focus_enabled) {
      if (blurSince != null) {
        var countdownAt = blurSince - pausedAway + settings.viewer_focus_grace_seconds * 1000;
        if (now >= countdownAt) list.push({mode:hiddenSince == null ? 'blur' : 'hidden',
          at:countdownAt + settings.viewer_focus_timeout_seconds * 1000});
      }
    } else {
      if (settings.viewer_hidden_stop_enabled) add('hidden', hiddenSince, settings.viewer_hidden_stop_minutes);
      if (settings.viewer_blur_stop_enabled) add('blur', blurSince, settings.viewer_blur_stop_minutes);
      if (settings.viewer_grid_idle_enabled !== false || viewers.has('single')) add('idle', lastInput, settings.viewer_idle_minutes);
    }
    var next = list.sort(function (a,b) { return a.at-b.at; })[0];
    if (next && next.at <= now) { stop(next.mode); return false; }
    // Control and viewing limits are enforced by the server, never extended locally.
    if (controlUntil > now && (!next || controlUntil < next.at)) next = {mode:'control', at:controlUntil};
    viewers.forEach(function (entry) {
      if (!settings.viewer_focus_enabled && entry.limit > now && (!next || entry.limit < next.at)) next = {mode:'limit', at:entry.limit};
    });
    var seconds = next && Math.ceil((next.at-now)/1000);
    if (!next || seconds > settings.viewer_warning_seconds || !settings.viewer_warning_seconds) {
      clearWarning();
    } else {
      if (warning !== next.mode) {
        clearWarning();
        originalTitle = document.title;
        warning = next.mode;
        emit('stop-warning', {mode:warning, deadlineAt:next.at});
      }
      var tr = window.ScrcpyGateI18n ? window.ScrcpyGateI18n.t : function (s) { return s; };
      var suffix = warning === 'control' ? '将在 {0} 秒后释放控制权' : '将在 {0} 秒后停止观看';
      var text = tr(labels[warning]) + ' · ' + tr(suffix).replace('{0}', seconds);
      document.title = text + ' · ' + originalTitle;
      emit('countdown', {mode:warning, text:text, grid:!viewers.has('single')});
    }
    return true;
  }
  function evaluate(change) {
    if (!viewers.size) return;
    var now = Date.now();
    // Frozen background timers may resume after the deadline. Check before clearing the old condition.
    if (change && !deadlines(now)) return;
    var hidden = document.hidden || document.visibilityState === 'hidden';
    hiddenSince = hidden ? (hiddenSince == null ? now : hiddenSince) : null;
    if (returnedAt != null && now - returnedAt >= settings.viewer_focus_reset_seconds * 1000) {
      pausedAway = 0;
      returnedAt = null;
    }
    if (hidden || !focused) {
      if (blurSince == null) blurSince = now;
      returnedAt = null;
    } else if (blurSince != null) {
      pausedAway += Math.max(0, now - blurSince);
      returnedAt = now;
      blurSince = null;
    }
    if (deadlines(now) && (change || now-lastSent >= 15000)) report(false);
  }
  function input(event) {
    if (!viewers.size || document.hidden || (event && (!event.isTrusted ||
        (event.target.closest && event.target.closest('#countdown-banner'))))) return;
    if (!deadlines(Date.now())) return;
    lastInput = Date.now();
    var urgent = warning === 'idle' || Date.now()-lastSent >= 1000;
    if (!flush || urgent) {
      clearTimeout(flush);
      if (urgent) { flush = null; report(true); }
      else flush = setTimeout(function () { flush = null; report(true); }, 1000);
    }
    if (warning) evaluate(false);
  }
  ['pointerdown','pointerup','keydown','wheel','input'].forEach(function (type) {
    document.addEventListener(type, input, {capture:true, passive:true});
  });
  document.addEventListener('pointermove', function (e) { if (e.buttons) input(e); }, {capture:true, passive:true});
  window.addEventListener('focus', function () { focused = true; evaluate(true); });
  window.addEventListener('blur', function () { focused = false; evaluate(true); });
  document.addEventListener('visibilitychange', function () { evaluate(true); });
  window.ViewerPolicy = {
    join:function (key, socket, stopGroup, policy) {
      if (!viewers.size) {
        lastInput = Date.now();
        timer = setInterval(function () { evaluate(false); }, 1000);
      }
      viewers.set(key, {socket:socket, stop:stopGroup});
      if (policy) settings = policy;
      evaluate(true);
    },
    leave:function (key) {
      viewers.delete(key);
      if (viewers.size) return;
      clearInterval(timer);
      clearTimeout(flush);
      pausedAway = 0;
      returnedAt = null;
      flush = hiddenSince = blurSince = controlUntil = null;
      clearWarning();
    },
    update:function (policy) { settings = policy; evaluate(false); },
    limit:function (key, seconds) {
      var entry = viewers.get(key);
      if (!entry) return;
      entry.limit = seconds > 0 ? Date.now()+seconds*1000 : null;
      if (warning === 'limit') evaluate(false);
    },
    control:function (seconds) { controlUntil = seconds > 0 ? Date.now()+seconds*1000 : null; evaluate(false); },
    sync:function () { evaluate(true); },
    resume:function () { input(); },
    stop:stop, labels:labels
  };
}());
