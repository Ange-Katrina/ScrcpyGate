/* 宫格控制：每格独立申请连接租约，只有明确授权的格子才绑定输入、参与同步。 */
(function (global) {
  'use strict';

  var UNAVAILABLE = '控制通道不可用，请重新获取控制权';
  var MOVE_BUFFER_LIMIT = 16384;

  // ScrcpyInput 已消除源画面的旋转、黑边和裁切。这里只换算设备像素，
  // 保留触点编号、压力、滚轮增量等其余字段，不改写源包。
  function remap(data, input) {
    var view = new DataView(data);
    var type = view.getUint8(0);
    if (type !== 2 && type !== 3) return data;
    var offset = type === 2 ? 10 : 1;
    var width = view.getUint16(offset + 8);
    var height = view.getUint16(offset + 10);
    if (width === input.width && height === input.height) return data;
    function scale(value, from, to) {
      var fraction = Math.max(0, Math.min(1, value / Math.max(1, from - 1)));
      return Math.round(fraction * (to - 1));
    }
    var copy = new DataView(data.slice(0));
    copy.setInt32(offset, scale(view.getInt32(offset), width, input.width));
    copy.setInt32(offset + 4, scale(view.getInt32(offset + 4), height, input.height));
    copy.setUint16(offset + 8, input.width);
    copy.setUint16(offset + 10, input.height);
    return copy.buffer;
  }

  function create(options) {
    var tr = options.tr || String;
    var onNotice = options.onNotice || function () {};
    var onChange = options.onChange || function () {};
    var sessions = new Map();
    var sync = false;
    var source = null;
    var destroyed = false;

    function notice(tile, message) {
      onNotice((tile.device && tile.device.name || tile.deviceId) + ' · ' + tr(message));
    }
    function current(session) {
      return sessions.get(session.tile) === session;
    }
    function owned(tile) {
      var session = sessions.get(tile);
      return !!(session && session.input && !session.revoked && session.ws.readyState === 1);
    }
    function pending(tile) {
      var session = sessions.get(tile);
      return !!(session && !session.input);
    }

    // 先让旧源通过旧组发 UP（包括按键），再换源、增减成员或改变坐标系。
    function endInput(session) {
      if (!session || !session.input) return;
      session.input.releasePointer();
      session.input.closeKeyboard();
      if (session === source) source = null;
    }
    function setSync(enabled) {
      if (sync === !!enabled) return;
      sessions.forEach(endInput);
      sync = !!enabled;
    }
    // 浏览器转屏或工作区滚动时，视频流尺寸可能没变，但旧触点不能继续沿用新坐标。
    // 立即按最后的设备坐标抬起，不关闭输入法、切换同步源或释放控制权。
    function releasePointers(event) {
      var scroller = event && event.type === 'scroll' && event.target instanceof Element ? event.target : null;
      sessions.forEach(function (session) {
        if (!session.input || (scroller && !scroller.contains(session.tile.video))) return;
        session.input.releasePointer();
      });
    }
    // 侧栏、分屏和缩放只改变 CSS 布局；即使视频尺寸不变，画面也可能整体平移。
    // 忽略 observe 的首次通知，避免刚获得控制权就中断第一下触摸。
    var measured = new WeakSet();
    var layout = global.ResizeObserver && new global.ResizeObserver(function (entries) {
      var changed = false;
      entries.forEach(function (entry) {
        if (measured.has(entry.target)) changed = true;
        else measured.add(entry.target);
      });
      if (changed) releasePointers();
    });
    function watchViewport(enabled) {
      var listen = enabled ? 'addEventListener' : 'removeEventListener';
      global[listen]('resize', releasePointers);
      global[listen]('orientationchange', releasePointers);
      document[listen]('scroll', releasePointers, true);
      if (global.visualViewport) {
        global.visualViewport[listen]('resize', releasePointers);
        global.visualViewport[listen]('scroll', releasePointers);
      }
    }
    function syncGeometry(tile) {
      var session = sessions.get(tile);
      if (!session || !session.input) return;
      var input = session.input;
      var width = tile.video.videoWidth;
      var height = tile.video.videoHeight;
      if (!width || !height) { release(tile); return; }
      var rotation = tile.element.classList.contains('is-rotated') ? 90 : 0;
      if (width !== input.width || height !== input.height || rotation !== input.viewportRotation) {
        endInput(sync ? source : session);
        input.resizeScreen(width, height);
        input.setViewportRotation(rotation);
      }
    }

    function release(tile) {
      var session = sessions.get(tile);
      if (!session) return;
      if (session.input) {
        endInput(sync ? source : session);
        if (layout) {
          layout.unobserve(tile.video);
          measured.delete(tile.video);
        }
        session.input.destroy();
        if (session.tabIndex === null) tile.video.removeAttribute('tabindex');
        else tile.video.setAttribute('tabindex', session.tabIndex);
        tile.video.style.touchAction = session.touchAction;
      }
      sessions.delete(tile);
      if (!sessions.size && layout) {
        layout.disconnect();
        measured = new WeakSet();
      }
      global.clearTimeout(session.timeout);
      global.clearTimeout(session.retry);
      global.clearInterval(session.heartbeat);
      session.moves.clear();
      var ws = session.ws;
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
      // 管理员显式 release_control 可能释放后来者的锁；断开仅回收本连接的锁。
      try { ws.close(); } catch (e) {}
      onChange();
    }
    function releaseAll() {
      setSync(false);
      sessions.forEach(function (session) { release(session.tile); });
    }
    function lost(session, message) {
      if (!current(session)) return;
      session.revoked = true;
      release(session.tile);
      notice(session.tile, message);
    }

    function send(session, data) {
      if (session.ws.readyState === 1) {
        try { session.ws.send(data); return true; } catch (e) {}
      }
      // 避免在 ScrcpyInput 正遍历触点、分发 DOWN 时重入销毁。
      session.revoked = true;
      Promise.resolve().then(function () { lost(session, UNAVAILABLE); });
      return false;
    }
    function flushMoves(session) {
      if (!session.moves.size) return;
      if (!owned(session.tile) || !options.canControl(session.tile)) {
        session.moves.clear();
        return;
      }
      if (session.ws.bufferedAmount > MOVE_BUFFER_LIMIT) {
        if (!session.retry) session.retry = global.setTimeout(function () {
          session.retry = null;
          flushMoves(session);
        }, 8);
        return;
      }
      for (var data of session.moves.values()) {
        if (!send(session, data)) break;
      }
      session.moves.clear();
    }
    function deliver(session, data, up) {
      if (session.revoked || session.ws.readyState !== 1) return false;
      if (!up && !options.canControl(session.tile)) return false;
      var view = new DataView(data);
      if (view.getUint8(0) === 2) {
        var pointer = view.getUint32(2) + ':' + view.getUint32(6);
        // 网络拥塞时各目标、各触点只保留最新 MOVE，绝不在 UP 后补发。
        if (view.getUint8(1) === 2) {
          session.moves.set(pointer, data);
          flushMoves(session);
          return !session.revoked;
        }
        session.moves.delete(pointer);
      }
      return send(session, data);
    }
    function route(session, data) {
      if (!current(session) || !session.input) return false;
      var view = new DataView(data);
      var type = view.getUint8(0);
      var up = (type === 0 || type === 2 || type === 4) && view.getUint8(1) === 1;
      if (!sync) return deliver(session, data, up);
      if (source !== session) {
        if (up || !owned(session.tile) || !options.canControl(session.tile)) return false;
        endInput(source);
        source = session;
      }
      // 即使源连接已被收回，仍需让其余获授权的目标收到最后的抬起。
      var sent = deliver(session, data, up);
      if (!sent && !up) return false;
      sessions.forEach(function (target) {
        if (target !== session && target.input) deliver(target, remap(data, target.input), up);
      });
      return sent;
    }

    function keepalive(session) {
      if (!current(session) || !session.input || session.timeout) return;
      if (!options.canControl(session.tile)) { release(session.tile); return; }
      session.timeout = global.setTimeout(function () { lost(session, UNAVAILABLE); }, 8000);
      send(session, JSON.stringify({ type: 'control_keepalive' }));
    }
    function verifyLock(event) {
      // 公开通知没有连接 ID，同一账号也必须向自己的控制通道复核。
      var id = event.detail && event.detail.device_id;
      sessions.forEach(function (session) {
        if (String(session.tile.deviceId) === String(id)) keepalive(session);
      });
    }
    function granted(session) {
      var tile = session.tile;
      global.clearTimeout(session.timeout);
      session.timeout = null;
      if (!options.canControl(tile)) { release(tile); return; }
      if (session.input) return;
      if (sync) endInput(source);
      var video = tile.video;
      session.tabIndex = video.getAttribute('tabindex');
      session.touchAction = video.style.touchAction;
      try {
        var Input = global.ScrcpyInput || (typeof ScrcpyInput !== 'undefined' ? ScrcpyInput : null);
        session.input = new Input(function (data) { return route(session, data); },
          video, video.videoWidth, video.videoHeight, false, null, function (message) { notice(tile, message); });
        video.tabIndex = 0;
        video.style.touchAction = 'none';
        syncGeometry(tile);
      } catch (e) {
        lost(session, '控制输入不可用');
        return;
      }
      if (!current(session)) return;
      if (layout) {
        layout.observe(video);
        if (tile.element.parentElement) layout.observe(tile.element.parentElement);
      }
      session.heartbeat = global.setInterval(function () { keepalive(session); }, 30000);
      onChange();
    }
    function toggle(tile) {
      if (sessions.has(tile)) { release(tile); return; }
      if (destroyed || !options.canControl(tile)) return;
      var ws;
      try {
        ws = new global.WebSocket(options.wsBase() + '/ws/devices/' + encodeURIComponent(tile.deviceId) + '/control');
      } catch (e) { notice(tile, UNAVAILABLE); return; }
      var session = { tile: tile, ws: ws, moves: new Map(), input: null, requested: false, revoked: false };
      sessions.set(tile, session);
      session.timeout = global.setTimeout(function () { lost(session, '获取控制权超时，请重试'); }, 8000);
      ws.onopen = function () {
        if (!current(session)) return;
        if (!options.canControl(tile)) { release(tile); return; }
        session.requested = true;
        send(session, JSON.stringify({ type: 'acquire_control', force: false, only_if_free: true }));
      };
      ws.onmessage = function (event) {
        if (!current(session) || session.revoked || ws.readyState !== 1) return;
        var msg;
        try { msg = JSON.parse(event.data); } catch (e) { return; }
        if (!msg) return;
        if (msg.type === 'control_lock' && session.requested) {
          if (msg.ok === true) granted(session);
          else if (msg.ok === false) lost(session, msg.owner || msg.lock ? '控制权已被占用，仍可观看' : UNAVAILABLE);
        } else if (msg.type === 'control_released') {
          var idle = msg.reason === 'control_idle' || msg.reason === 'idle';
          lost(session, idle ? '长时间未控制设备，已释放控制权' : '已释放控制');
        } else if (msg.type === 'control_error' || msg.type === 'error') {
          lost(session, '控制指令未发送，请检查控制连接');
        }
      };
      ws.onerror = ws.onclose = function () { lost(session, UNAVAILABLE); };
      onChange();
    }
    function destroy() {
      destroyed = true;
      watchViewport(false);
      document.removeEventListener('scrcpygate:control-lock-changed', verifyLock);
      releaseAll();
    }
    watchViewport(true);
    document.addEventListener('scrcpygate:control-lock-changed', verifyLock);
    return Object.freeze({
      toggle: toggle, release: release, releaseAll: releaseAll, owned: owned, pending: pending,
      setSync: setSync, syncGeometry: syncGeometry, destroy: destroy
    });
  }

  global.ScrcpyGateGridControl = Object.freeze({ create: create });
}(window));
