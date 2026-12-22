/* 页面在线标记（工作台「退出浏览器后自动检测 ALAS」的判定依据）。
 *
 * 每个已登录页面保持一条 /ws/events 连接：浏览器关闭或刷新时连接断开，
 * 服务端在宽限期（默认 60 秒）后执行一次性检测；宽限期内重新连上（刷新、
 * 页面跳转）会取消本次检测。会话失效（4401/4403）时不再重连。
 */
(function (global) {
  'use strict';
  if (!global || typeof global.WebSocket !== 'function') return;
  if (global.ScrcpyGatePresence) return;

  var PING_INTERVAL_MS = 45000;
  var RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 15000];
  var socket = null;
  var retryIndex = 0;
  var pingTimer = null;
  var reconnectTimer = null;
  var stopped = false;

  function wsUrl() {
    var location = global.location || {};
    return (location.protocol === 'https:' ? 'wss://' : 'ws://') + (location.host || '') + '/ws/events';
  }

  function clearPing() {
    if (pingTimer) {
      global.clearTimeout(pingTimer);
      pingTimer = null;
    }
  }

  function schedulePing() {
    clearPing();
    pingTimer = global.setTimeout(function () {
      pingTimer = null;
      if (socket && socket.readyState === 1) {
        try { socket.send('ping'); } catch (error) {}
      }
      schedulePing();
    }, PING_INTERVAL_MS);
  }

  function scheduleReconnect() {
    if (stopped || reconnectTimer) return;
    if (retryIndex >= RECONNECT_DELAYS.length) {
      stopped = true;
      if (global.ScrcpyGateAccess) global.ScrcpyGateAccess.notify({});
      return;
    }
    var delay = RECONNECT_DELAYS[Math.min(retryIndex, RECONNECT_DELAYS.length - 1)];
    retryIndex += 1;
    reconnectTimer = global.setTimeout(function () {
      reconnectTimer = null;
      connect();
    }, delay);
  }

  function sessionBudget(session, message) {
    var video = session && session.video;
    var encoder = video && video.encoder;
    var observation = video || message;
    return {
      budget: message.running !== false && session && session.running && encoder ? encoder.auto_budget || null : null,
      observedUs: observation.auto_budget_observed_us,
      epoch: observation.auto_budget_epoch
    };
  }

  function publishBudget(detail) {
    global.document.dispatchEvent(new CustomEvent('scrcpygate:mirror-budget', { detail: detail }));
  }

  function connect() {
    if (stopped || socket) return;
    var next;
    try {
      next = new global.WebSocket(wsUrl());
    } catch (error) {
      scheduleReconnect();
      return;
    }
    socket = next;
    next.onopen = function () {
      if (socket !== next) return;
      retryIndex = 0;
      schedulePing();
    };
    next.onmessage = function (event) {
      if (socket !== next) return;
      var message;
      try { message = JSON.parse(event.data); } catch (error) { return; }
      if (message && message.type === 'record_request' && message.device_id) {
        var d=global.document, old=d.getElementById('sg-record-request');
        if(old) old.remove();
        var box=d.createElement('aside'), link=d.createElement('a'), dismiss=d.createElement('button');
        box.id=box.className='sg-record-request';
        box.setAttribute('role','status');
        box.textContent='管理员 '+String(message.initiator)+' 邀请你参加投屏测试。请打开单画面观看，再确认是否参与。';
        link.href='/mirror?device='+encodeURIComponent(message.device_id);
        link.target='_blank';link.rel='noopener';link.textContent='打开设备';
        dismiss.type='button';dismiss.textContent='关闭';
        link.onclick=dismiss.onclick=function(){box.remove();};
        box.append(link,dismiss);d.body.append(box);
        global.setTimeout(function(){box.remove();},Math.min(900000,Math.max(0,message.expires_at*1000-Date.now())));
      } else if (message && message.type === 'control_lock') {
        global.document.dispatchEvent(new CustomEvent('scrcpygate:control-lock-changed', { detail: message }));
      } else if (message && message.type === 'mirror_status' && message.device_id) {
        // Reuse the authorized presence socket so static video and queued
        // probes cannot delay a viewer join/leave update.
        publishBudget(Object.assign({ deviceId: message.device_id }, sessionBudget(message.session, message)));
      } else if (message && message.type === 'hello' && message.sessions) {
        var budgets = Object.create(null);
        Object.keys(message.sessions).forEach(function (id) { budgets[id] = sessionBudget(message.sessions[id], message); });
        publishBudget(Object.assign({ budgets: budgets, handshake: true }, sessionBudget(null, message)));
      }
    };
    next.onerror = function () {
      if (socket !== next) return;
      try { next.close(); } catch (error) {}
    };
    next.onclose = function (event) {
      if (socket !== next) return;
      socket = null;
      clearPing();
      var code = Number(event && event.code);
      if (code === 4401 || code === 4403) {
        stopped = true;
        if (global.ScrcpyGateAccess) global.ScrcpyGateAccess.check();
        return;
      }
      if (global.ScrcpyGateAccess) {
        global.ScrcpyGateAccess.check().then(function (result) {
          if (result.blocked) { stopped = true; return; }
          scheduleReconnect();
        });
      } else scheduleReconnect();
    };
  }

  function shutdown() {
    stopped = true;
    clearPing();
    if (reconnectTimer) {
      global.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (socket) {
      var current = socket;
      socket = null;
      try { current.close(); } catch (error) {}
    }
  }

  global.addEventListener('pagehide', shutdown);
  global.addEventListener('beforeunload', shutdown);
  connect();

  global.ScrcpyGatePresence = { connect: connect, close: shutdown };
})(typeof window !== 'undefined' ? window : this);
