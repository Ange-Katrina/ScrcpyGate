/* 管理员「宫格」视图：一次显示全部设备，按需为每台设备建立观看流。
 *
 * 设计要点：
 * - 每个格子独立一条 `/ws/devices/{id}/video` 连接 + 独立 JMuxer/MSE 播放器，
 *   与单画面适配器（v2-adapter.js）互不干扰；进入宫格前页面会先结束单画面观看。
 * - 每台已登记的可见设备一个窗口。按实际画面比例排布，手动缩放仍可用。
 * - 开始截图或在联动模式选择设备才起流，并受 maxLive 限制。仅明确选中的窗口申请独立控制权。
 */
(function (global) {
  'use strict';

  var RawV2 = global.ScrcpyGateRawV2 || null;
  var DEFAULT_MAX_LIVE = 12;
  var RECONNECT_DELAYS = [1500, 3000, 6000];
  var RECONNECT_STABLE_MS = 5000;
  var MIN_TILE_WIDTH = 158; // 留出三枚操作键及间距。

  function create(options) {
    options = options || {};
    var tr = options.tr || function (value) { return String(value == null ? '' : value); };
    var escHtml = options.escHtml || function (value) {
      return String(value == null ? '' : value).replace(/[&<>"']/g, function (character) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character];
      });
    };
    var refreshIcons = options.refreshIcons || function () {};
    var onOpenDevice = options.onOpenDevice || function () {};
    var onNotice = options.onNotice || function () {};
    // 卡片实际宽度变化时回调（页面用它提示「滑块受可用宽度限制」）。
    var onTileWidth = options.onTileWidth || null;
    var maxLive = Number(options.maxLive) > 0 ? Math.floor(Number(options.maxLive)) : DEFAULT_MAX_LIVE;
    var thumbnailFps = 1;
    // 统一竖屏只旋转横画面，不改变设备比例。
    var orientation = options.orientation === 'device' ? 'device' : 'portrait';

    var host = null;
    var active = false;
    var tiles = Object.create(null);
    var order = [];
    var controls = null;
    var controlMode = false;
    var syncControl = false;
    var control = global.ScrcpyGateGridControl.create({
      wsBase: wsBase, tr: tr, onNotice: onNotice, onChange: renderControls, canControl: canControl
    });
    var refreshAlas = options.refreshAlas || function () { return true; };
    var refreshPromise = null;
    var lastTileWidth = 0;          // 最近一次实际生效的卡片宽度
    var lastTileRequestedWidth = 0; // 滑块请求的宽度
    var batchToken = 0;             // 批量操作令牌（一键全部投屏/停止/刷新）

    /* ---------------- 基础工具 ---------------- */

    function apiCall(name, body) {
      var api = global.ScrcpyGateApi;
      if (!api || typeof api.configured !== 'function') return Promise.reject(new Error('api unavailable'));
      return api.configured(name, { body: body || {} });
    }
    function wsBase() {
      var location = global.location || {};
      return (location.protocol === 'https:' ? 'wss://' : 'ws://') + (location.host || '');
    }
    function liveCount() {
      return order.filter(function (id) {
        var tile = tiles[id];
        return !!tile && (tile.state === 'starting' || tile.state === 'connecting' || tile.state === 'playing');
      }).length;
    }
    function isLive(tile) {
      return !!tile && (tile.state === 'starting' || tile.state === 'connecting' || tile.state === 'playing');
    }
    function tileList() {
      return order.map(function (id) { return tiles[id]; }).filter(function (tile) { return !!tile; });
    }
    function startableTiles() {
      return tileList().filter(function (tile) {
        return !isLive(tile) && tile.device && tile.device.online === true && tile.device.permission !== false;
      });
    }
    function restartableTiles() {
      return tileList().filter(function (tile) { return isLive(tile) || tile.state === 'error'; });
    }
    function syncToolbar() {
      if (!controls) return;
      var live = liveCount();
      if (controls.startAll) controls.startAll.disabled = !active || live >= maxLive || !startableTiles().length;
      if (controls.stopAll) controls.stopAll.disabled = !active || (live === 0 && !refreshPromise);
      if (controls.refreshAll) controls.refreshAll.disabled = !active || !restartableTiles().length;
      if (controls.empty) controls.empty.hidden = order.length > 0;
      renderControls();
    }
    function noticeText(template, values) {
      var text = tr(template);
      return String(text).replace(/\{(\d+)\}/g, function (match, index) {
        var value = values[Number(index)];
        return value === undefined || value === null ? match : String(value);
      });
    }
    function statusText(device) {
      if (!device) return '—';
      if (device.online !== true && device.connectionLabel) return tr(device.connectionLabel);
      if (device.online === false) return tr('离线');
      if (device.online == null) return tr('未检查');
      var parts = [tr('在线')];
      if (Number(device.viewers) > 0) parts.push(Number(device.viewers) + tr(' 人观看'));
      if (device.controller) parts.push(tr('控制：') + String(device.controller));
      return parts.join(' · ');
    }

    /* ---------------- 渲染 ---------------- */

    function tileMarkup(device) {
      var name = escHtml(device.name || device.id);
      var offline = device.online === false;
      var noPermission = device.permission === false;
      var startLabel = escHtml(tr('开始截图'));
      var stopLabel = escHtml(tr('停止截图'));
      var openLabel = escHtml(tr('打开'));
      var controlLabel = escHtml(tr('控制'));
      return '' +
        '<article class="mg-tile" data-device-id="' + escHtml(device.id) + '" data-state="idle">' +
          '<header class="mg-head">' +
            '<span class="mg-dot ' + (offline ? 'off' : (device.online === true ? 'on' : 'unknown')) + '" aria-hidden="true"></span>' +
            '<span class="mg-name" title="' + name + '">' + name + '</span>' +
            '<span class="mg-meta"></span>' +
          '</header>' +
          '<div class="mg-stage" role="button" tabindex="0" aria-label="' + escHtml(noticeText('打开设备 {0} 的单视图', [device.name || device.id])) + '">' +
            '<video class="mg-video" muted playsinline></video>' +
            '<div class="mg-placeholder"><i data-lucide="monitor-off" aria-hidden="true"></i><span class="mg-placeholder-text"></span></div>' +
            '<div class="mg-overlay" hidden><span class="mg-spinner" aria-hidden="true"></span><span class="mg-overlay-text"></span></div>' +
          '</div>' +
          '<footer class="mg-actions">' +
            '<span class="mg-actions-main">' +
              '<button class="mg-btn mg-btn-primary" type="button" data-action="start" title="' + startLabel + '" aria-label="' + startLabel + '"' + (device.online !== true || noPermission ? ' disabled' : '') + '><i data-lucide="play" aria-hidden="true"></i><span class="mg-btn-text">' + startLabel + '</span></button>' +
              '<button class="mg-btn mg-btn-stop" type="button" data-action="stop" title="' + stopLabel + '" aria-label="' + stopLabel + '" hidden><i data-lucide="square" aria-hidden="true"></i><span class="mg-btn-text">' + stopLabel + '</span></button>' +
            '</span>' +
            '<span class="mg-actions-end">' +
              '<button class="mg-btn" type="button" data-action="open" title="' + openLabel + '" aria-label="' + openLabel + '"><i data-lucide="monitor-up" aria-hidden="true"></i><span class="mg-btn-text">' + openLabel + '</span></button>' +
              '<button class="mg-btn" type="button" data-action="control" title="' + controlLabel + '" aria-label="' + controlLabel + '" hidden><i data-lucide="mouse-pointer-click" aria-hidden="true"></i><span class="mg-btn-text">' + controlLabel + '</span></button>' +
            '</span>' +
          '</footer>' +
        '</article>';
    }

    /* 只有当前观看连接已解码的画面才能申请控制。单纯收到视频包并不等于可操作。 */
    function canControl(tile) {
      return active && controlMode && tiles[tile.deviceId] === tile && tile.device.online === true &&
        tile.device.permission !== false && tile.device.canControl !== false && tile.state === 'playing' &&
        tile.ws && tile.ws.readyState === 1 && tile.clientId && tile.firstFrameAt !== null &&
        tile.video.readyState >= 2 && tile.video.videoWidth > 0 && tile.video.videoHeight > 0;
    }

    function unselected(tile) {
      return canControl(tile) && !control.owned(tile) && !control.pending(tile);
    }

    function setSync(enabled) {
      control.setSync(enabled);
      syncControl = enabled;
    }

    function controlLabel(button, text) {
      var label = button.querySelector('span');
      if (label && label.textContent !== text) label.textContent = text;
      button.title = text;
      button.setAttribute('aria-label', text);
    }

    function renderControls() {
      if (!controls) return;
      var list = tileList();
      var count = list.filter(control.owned).length;
      var pending = list.some(control.pending);
      if (syncControl && count < 2) setSync(false);
      if (controls.controlMode) {
        controls.controlMode.disabled = !active || !order.length;
        controls.controlMode.setAttribute('aria-pressed', String(controlMode));
        controlLabel(controls.controlMode, tr(controlMode ? '退出控制' : '控制模式'));
      }
      if (controls.controlBar) controls.controlBar.hidden = !controlMode;
      if (controls.controlAll) {
        var available = list.some(unselected);
        controls.controlAll.disabled = !available && !count && !pending;
        controlLabel(controls.controlAll, tr(available || (!count && !pending) ? '选择可控窗口' : '全部释放'));
      }
      if (controls.syncControl) {
        controls.syncControl.disabled = !controlMode || count < 2 || (pending && !syncControl);
        controls.syncControl.setAttribute('aria-pressed', String(syncControl));
      }
      if (controls.controlStatus) {
        controls.controlStatus.textContent = syncControl ? noticeText('正在同步 {0} 台 · 操作任一选中窗口', [count]) :
          pending ? tr('正在申请控制权…') : count ? noticeText('已控制 {0} 台 · 各自操作', [count]) :
          list.some(unselected) ? tr('点击窗口下方的「控制」选择设备') : tr('请先开始截图，等待可控画面就绪');
      }
      list.forEach(function (tile) {
        var owned = control.owned(tile), waiting = control.pending(tile);
        var button = tile.buttons.control;
        button.hidden = !controlMode || tile.state !== 'playing';
        button.disabled = !owned && !waiting && !canControl(tile);
        button.setAttribute('aria-pressed', String(owned));
        controlLabel(button, tr(owned ? '释放控制' : waiting ? '取消申请' : tile.device.canControl === false ? '仅观看' : '控制'));
        tile.element.classList.toggle('is-controlled', owned);
        tile.element.classList.toggle('is-synced', owned && syncControl);
        tile.meta.textContent = owned ? tr(syncControl ? '同步中' : '控制中') : statusText(tile.device);
        tile.stage.tabIndex = controlMode ? -1 : 0;
        tile.stage.setAttribute('role', controlMode ? 'group' : 'button');
        tile.stage.setAttribute('aria-label', controlMode ? String(tile.device.name || tile.deviceId) :
          noticeText('打开设备 {0} 的单视图', [tile.device.name || tile.deviceId]));
      });
    }

    function setControlMode(enabled) {
      if (!enabled) {
        setSync(false);
        control.releaseAll();
      }
      controlMode = enabled;
      renderControls();
    }

    function toggleMode() { setControlMode(!controlMode); }
    function toggleSync() {
      setSync(!syncControl);
      renderControls();
    }
    function toggleAll() {
      var available = tileList().filter(unselected);
      if (available.length) available.forEach(control.toggle);
      else control.releaseAll();
    }

    function ensureTile(device) {
      var tile = tiles[device.id];
      if (tile) return tile;
      if (!host) return null;
      var wrapper = document.createElement('div');
      wrapper.innerHTML = tileMarkup(device);
      var element = wrapper.firstChild;
      host.appendChild(element);
      tile = {
        deviceId: device.id,
        device: device,
        element: element,
        stage: element.querySelector('.mg-stage'),
        video: element.querySelector('.mg-video'),
        meta: element.querySelector('.mg-meta'),
        placeholder: element.querySelector('.mg-placeholder'),
        placeholderText: element.querySelector('.mg-placeholder-text'),
        overlay: element.querySelector('.mg-overlay'),
        overlayText: element.querySelector('.mg-overlay-text'),
        buttons: {
          start: element.querySelector('[data-action="start"]'),
          stop: element.querySelector('[data-action="stop"]'),
          open: element.querySelector('[data-action="open"]'),
          control: element.querySelector('[data-action="control"]')
        },
        state: 'idle',
        error: '',
        ws: null,
        jmuxer: null,
        viewerToken: '',
        clientId: '',
        transport: '',
        sequence: 0,
        sequenceSeen: false,
        lastFedSequence: 0,
        lastFedSequenceSeen: false,
        awaitingKeyframe: false,
        keyframeRequestAt: 0,
        sourceAspect: 0,
        configGeneration: 0,
        configGenerationSeen: false,
        keyframeSeen: false,
        retryIndex: 0,
        retryTimer: null,
        firstFrameAt: null
      };
      tile.buttons.start.addEventListener('click', function () { startTile(tile); });
      tile.buttons.stop.addEventListener('click', function () { stopTile(tile); });
      tile.buttons.open.addEventListener('click', function () { onOpenDevice(tile.deviceId); });
      tile.buttons.control.addEventListener('click', function () { control.toggle(tile); });
      tile.stage.addEventListener('click', function () { if (!controlMode) onOpenDevice(tile.deviceId); });
      tile.stage.addEventListener('keydown', function (event) {
        if (controlMode || (event.key !== 'Enter' && event.key !== ' ')) return;
        event.preventDefault();
        if (!event.repeat) onOpenDevice(tile.deviceId);
      });
      tiles[device.id] = tile;
      // 屏幕区按真实画面比例自适应：竖屏手机不再被塞进 16:9 的黑框里。
      tile.video.addEventListener('loadedmetadata', function () { syncStageAspect(tile, true); });
      tile.video.addEventListener('loadeddata', function () {
        if (tile.ws && tile.jmuxer && tile.video.readyState >= 2) {
          tile.firstFrameAt = performance.now();
          syncStageAspect(tile, true);
          renderControls();
        }
      });
      tile.video.addEventListener('resize', function () { syncStageAspect(tile, true); });
      applyStageAspect(tile);
      return tile;
    }

    function syncStageAspect(tile, decoded) {
      var video = tile && tile.video;
      if (decoded && video.videoWidth > 0 && video.videoHeight > 0) {
        tile.packetWidth = video.videoWidth;
        tile.packetHeight = video.videoHeight;
      }
      var width = tile.packetWidth || Number(video && video.videoWidth) || 0;
      var height = tile.packetHeight || Number(video && video.videoHeight) || 0;
      if (!width || !height || !tile.element) return;
      var ratio = width / height;
      if (!isFinite(ratio) || ratio <= 0) return;
      tile.sourceAspect = ratio;
      applyStageAspect(tile);
      if (tile.transitionFrame) {
        var landscape = width >= height;
        var turn = tile.transitionFrame.landscape !== landscape ? (landscape ? -90 : 90) : 0;
        tile.transitionFrame.moveTo(video, turn);
      }
    }

    function applyStageAspect(tile) {
      var source = tile.sourceAspect;
      var rotated = orientation === 'portrait' && source > 1;
      var aspect = source ? (rotated ? 1 / source : source) : (orientation === 'portrait' ? 9 / 16 : 16 / 9);
      tile.element.classList.toggle('is-rotated', rotated);
      // 同比例换分辨率仍需更新输入坐标，但无需重排窗口。
      control.syncGeometry(tile);
      if (tile.stageAspect === aspect) return;
      tile.stageAspect = aspect;
      tile.element.style.setProperty('--mg-stage-aspect', String(aspect));
      scheduleWidthSync();
    }

    function tileWidthInfo() {
      return { effective: lastTileWidth, requested: lastTileRequestedWidth };
    }

    // 桌面有固定的可用高度；手机由整个工作区滚动，不能用上一轮卡片撑出的高度反推行数。
    var hostObserver = global.ResizeObserver ? new global.ResizeObserver(scheduleWidthSync) : null;
    var widthSyncRaf = 0;
    function scheduleWidthSync() {
      if (widthSyncRaf) return;
      widthSyncRaf = global.requestAnimationFrame(function () {
        widthSyncRaf = 0;
        syncTileWidths();
      });
    }

    // 同一行的画面等高，每列取本列最宽画面的比例。总画面面积 = 高² × 所有比例之和，
    // 因此逐个比较可行列数的最大画面高度即可。窄列优先给操作键留足宽度。
    function fitGrid(list, width, height, gap, maxColumns) {
      var first = list[0];
      var chrome = first.element.getBoundingClientRect().height - first.stage.getBoundingClientRect().height;
      var inset = 10; // 每侧 4px 内边距 + 1px 边框。
      var minWidth = Math.min(MIN_TILE_WIDTH, width) - inset;
      var minHeight = list.reduce(function (h, tile) { return Math.max(h, 44 / tile.stageAspect); }, 44);
      var best = null;
      for (var n = 1; n <= maxColumns; n++) {
        var rows = Math.ceil(list.length / n);
        var h = (height - gap * (rows - 1)) / rows - chrome;
        if (h < minHeight || (best && h <= best.height)) continue;
        var ratios = new Array(n).fill(0);
        list.forEach(function (tile, i) { ratios[i % n] = Math.max(ratios[i % n], tile.stageAspect); });
        var remaining = width - gap * (n - 1) - inset * n;
        var sum = ratios.reduce(function (a, b) { return a + b; }, 0);
        var sorted = ratios.slice().sort(function (a, b) { return a - b; });
        for (var k = 0; k < n - 1 && sorted[k] * remaining / sum < minWidth; k++) {
          remaining -= minWidth;
          sum -= sorted[k];
        }
        h = Math.min(h, remaining / sum);
        if (h < minHeight || (best && h <= best.height)) continue;
        best = { height: h, widths: ratios.map(function (r) { return Math.max(minWidth, h * r) + inset; }) };
      }
      return best;
    }

    function columnLimit(count, width, gap) {
      return Math.min(count, Math.max(1, Math.floor((width + gap) / (MIN_TILE_WIDTH + gap))));
    }

    // Size the default split from the same fit as the grid, not the last painted
    // column count. A manual divider position always takes precedence.
    function linkedWidth(width, height) {
      var list = tileList();
      if (!host || !list.length) return width * 0.32;
      var limit = width * (list.length === 1 ? 0.43 : list.length === 2 ? 0.31 : 0.48);
      var gap = parseFloat(global.getComputedStyle(host).columnGap) || 0;
      var fit = fitGrid(list, limit, height, gap, columnLimit(list.length, limit, gap));
      if (!fit) return limit;
      return Math.ceil(fit.widths.reduce(function (sum, w) { return sum + w; }, gap * (fit.widths.length - 1)));
    }

    function syncTileWidths() {
      if (!host || !host.clientWidth) return;
      var width = host.clientWidth;
      lastTileRequestedWidth = parseFloat(host.style.getPropertyValue('--mg-tile-min')) || 300;
      lastTileWidth = Math.min(lastTileRequestedWidth, width);
      var list = tileList();
      var fit = null;
      if (host.classList.contains('is-auto') && list.length) {
        var style = global.getComputedStyle(host);
        var gap = parseFloat(style.columnGap) || 0;
        var maxColumns = columnLimit(list.length, width, gap);
        if (style.overflowY !== 'visible') {
          fit = fitGrid(list, width, host.clientHeight, gap, maxColumns);
        }
        // 手机（或桌面高度不足）按宽度均分，行数向上取整，避免六个窗口排成五加一。
        var columns = fit ? fit.widths.length : Math.ceil(list.length / Math.ceil(list.length / maxColumns));
        host.style.setProperty('--mg-columns', String(columns));
        lastTileWidth = Math.round(fit ? fit.widths[0] : (width - gap * (columns - 1)) / columns);
      } else {
        host.style.removeProperty('--mg-columns');
      }
      host.style.setProperty('--mg-auto-tracks', fit ? fit.widths.join('px ') + 'px' : '');
      host.style.setProperty('--mg-auto-height', fit ? fit.height + 'px' : '');
      if (onTileWidth) onTileWidth(tileWidthInfo());
    }

    function setState(tile, state, message) {
      tile.state = state;
      if (!isLive(tile)) global.ViewerPolicy.leave(tile);
      if (message !== undefined) tile.error = message || '';
      var element = tile.element;
      element.setAttribute('data-state', state);
      var playing = state === 'playing';
      var busy = state === 'starting' || state === 'connecting';
      var noPermission = tile.device.permission === false;
      element.classList.toggle('is-playing', playing);
      element.classList.toggle('is-busy', busy);
      tile.placeholder.hidden = playing || busy;
      tile.overlay.hidden = !busy && !tile.error;
      tile.buttons.start.hidden = isLive(tile) || state === 'starting';
      tile.buttons.stop.hidden = !isLive(tile) && state !== 'starting';
      tile.buttons.start.disabled = tile.device.online !== true || noPermission || busy;
      tile.buttons.stop.disabled = false;
      var placeholderText = tile.device.online !== true ? statusText(tile.device) : (noPermission ? tr('仅观看') : tr('未截图'));
      if (tile.error) placeholderText = tile.error;
      tile.placeholderText.textContent = placeholderText;
      tile.overlayText.textContent = tile.error || (state === 'starting' ? tr('正在开始截图…') : tr('正在连接…'));
      var spinner = tile.overlay.querySelector('.mg-spinner');
      if (spinner) spinner.hidden = !busy;
      if (global.lucide) refreshIcons();
      syncToolbar();
    }

    /* ---------------- 播放器 ---------------- */

    function destroyPlayer(tile, keepSnapshot) {
      control.release(tile);
      if (!keepSnapshot && tile.transitionFrame) {
        tile.transitionFrame.dispose();
        tile.transitionFrame = null;
      }
      if (tile.jmuxer) {
        if (RawV2 && RawV2.cancelStartup) RawV2.cancelStartup(tile.jmuxer);
        try { tile.jmuxer.destroy(); } catch (error) {}
        tile.jmuxer = null;
      }
      tile.firstFrameAt = null;
      tile.buttons.control.disabled = true;
    }

    function ensurePlayer(tile) {
      if (tile.jmuxer) return true;
      var JMuxer = global.JMuxer;
      if (!JMuxer || !tile.video) return false;
      var quality = tile.device && tile.device.quality || {};
      var configuredFps = Number((quality.encoder && quality.encoder.max_fps) || quality.max_fps || quality.fps);
      var fps = isFinite(configuredFps) && configuredFps > 0 ? Math.max(1, Math.min(60, Math.round(configuredFps))) : 24;
      try {
        var player = tile.jmuxer = new JMuxer({
          node: tile.video,
          mode: 'video',
          flushingTime: 0,
          clearBuffer: true,
          maxDelay: Math.max(500, Math.ceil(1000 / fps) + 100),
          fps: fps,
          readFpsFromTrack: true,
          debug: false,
          onReady: function () {
            if (tile.jmuxer !== player) return;
            try {
              if (RawV2.flushStartup && !RawV2.flushStartup(player, tile.video)) requestKeyframe(tile);
            } catch (error) {
              destroyPlayer(tile);
              tile.keyframeSeen = false;
              requestKeyframe(tile);
              return;
            }
            if (tile.video && typeof tile.video.play === 'function') {
              try { var playResult = tile.video.play(); if (playResult && playResult.catch) playResult.catch(function () {}); } catch (error) {}
            }
          },
          onError: function () {
            if (tile.jmuxer !== player || !isLive(tile)) return;
            destroyPlayer(tile);
            tile.keyframeSeen = false;
          }
        });
        player.useServerCadence = true;
      } catch (error) {
        tile.jmuxer = null;
        return false;
      }
      return true;
    }

    /* ---------------- 数据包处理 ---------------- */

    function resetStreamState(tile, keepSnapshot) {
      tile.sequence = 0;
      tile.sequenceSeen = false;
      tile.lastFedSequence = 0;
      tile.lastFedSequenceSeen = false;
      tile.awaitingKeyframe = false;
      tile.keyframeRequestAt = 0;
      tile.configGeneration = 0;
      tile.configGenerationSeen = false;
      tile.keyframeSeen = false;
      tile.packetWidth = tile.packetHeight = 0;
      destroyPlayer(tile, keepSnapshot);
    }

    function acceptPacket(tile, packet) {
      var sequence = Number(packet.sequence) >>> 0;
      var configGeneration = Number(packet.configGeneration) >>> 0;
      var newer = RawV2 ? RawV2.sequenceIsNewer : function (next, current) {
        var distance = (Number(next) - Number(current)) >>> 0;
        return distance !== 0 && distance < 0x80000000;
      };
      if (tile.sequenceSeen && !newer(sequence, tile.sequence)) return false;
      if (tile.configGenerationSeen && configGeneration !== tile.configGeneration && !newer(configGeneration, tile.configGeneration)) return false;
      var generationChanged = tile.configGenerationSeen && configGeneration !== tile.configGeneration;
      tile.sequence = sequence;
      tile.sequenceSeen = true;
      tile.configGeneration = configGeneration;
      tile.configGenerationSeen = true;
      if (packet.discontinuity || generationChanged) {
        // 只在配置真正换代（分辨率/编码参数变化）时重建播放器。
        // 服务端会把 SPS/PPS 前置到每个关键帧，因此 containsConfig 每帧都为真；
        // 若据此重建播放器，就会在每个关键帧黑屏一次（画面持续闪）。
        var transition = global.ScrcpyGateVideoTransition;
        var snapshot = transition && transition.capture(tile.video);
        if (snapshot) {
          if (tile.transitionFrame) tile.transitionFrame.dispose();
          tile.transitionFrame = snapshot;
        }
        resetStreamState(tile, true);
        tile.sequence = sequence;
        tile.sequenceSeen = true;
        tile.configGeneration = configGeneration;
        tile.configGenerationSeen = true;
        if (!ensurePlayer(tile)) return false;
      }
      if (packet.width > 0 && packet.height > 0 &&
          (generationChanged || packet.discontinuity || !tile.packetWidth)) {
        tile.packetWidth = packet.width;
        tile.packetHeight = packet.height;
        syncStageAspect(tile);
      }
      if ((packet.discontinuity || generationChanged) && tile.transitionFrame) {
        // Raw streams have no size metadata; wait for decoded dimensions
        // rather than interpreting 0 x 0 as a landscape transition.
        if (packet.width > 0 && packet.height > 0) {
          var landscape = packet.width >= packet.height;
          var turn = tile.transitionFrame.landscape !== landscape ? (landscape ? -90 : 90) : 0;
          tile.transitionFrame.moveTo(tile.video, turn);
        }
        tile.transitionFrame.revealWhenReady(tile.video);
      }
      return true;
    }

    // 保留上一帧并按观看端限频，避免宫格遇到断帧后一直等待自然关键帧。
    function requestKeyframe(tile) {
      tile.awaitingKeyframe = true;
      var now = Date.now();
      if (!tile.ws || tile.ws.readyState !== 1 || now - tile.keyframeRequestAt < 1000) return;
      tile.keyframeRequestAt = now;
      tile.ws.send(JSON.stringify({ type: 'player_reset' }));
    }

    function feedPacket(tile, data) {
      // 停止/错误后仍可能有在途帧到达，此时不要再重建播放器。
      if (tile.state === 'idle' || tile.state === 'error') return;
      var bytes = new Uint8Array(data);
      if (tile.transport === 'legacy-annexb') {
        if (!ensurePlayer(tile)) return;
        tile.keyframeSeen = true;
        markFrame(tile);
        try { tile.jmuxer.feed({ video: bytes, duration: 0 }); } catch (error) {}
        return;
      }
      if (!RawV2) return;
      var packet;
      try { packet = RawV2.parse(bytes); } catch (error) { return; }
      if (!acceptPacket(tile, packet)) return;
      if (!packet.keyframe) {
        var expectedSequence = ((tile.lastFedSequence + 1) >>> 0) || 1;
        if (!tile.keyframeSeen || tile.awaitingKeyframe || (tile.lastFedSequenceSeen && packet.sequence !== expectedSequence)) {
          requestKeyframe(tile);
          return;
        }
      }
      if (!ensurePlayer(tile)) return;
      try {
        RawV2.feedAccessUnit(tile.jmuxer, tile.video, packet);
      } catch (error) {
        destroyPlayer(tile);
        tile.keyframeSeen = false;
        requestKeyframe(tile);
        return;
      }
      tile.keyframeSeen = true;
      tile.awaitingKeyframe = false;
      tile.lastFedSequence = packet.sequence;
      tile.lastFedSequenceSeen = true;
      markFrame(tile);
    }

    function markFrame(tile) {
      if (tile.state !== 'playing') setState(tile, 'playing');
    }

    /* ---------------- 连接生命周期 ---------------- */

    function clearRetry(tile) {
      if (tile.retryTimer) {
        global.clearTimeout(tile.retryTimer);
        tile.retryTimer = null;
      }
    }

    function stopTile(tile, keepError) {
      control.release(tile);
      tile.requestEpoch = (tile.requestEpoch || 0) + 1;
      clearRetry(tile);
      var token = tile.viewerToken;
      var clientId = tile.clientId;
      var socket = tile.ws;
      tile.ws = null;
      destroyPlayer(tile);
      tile.viewerToken = '';
      tile.clientId = '';
      tile.transport = '';
      tile.retryIndex = 0;
      resetStreamState(tile);
      if (keepError !== true) setState(tile, 'idle', '');
      if (token) {
        // 先释放观看名额，再关闭本地连接。
        return apiCall('sessions.viewer.stop', {
          deviceId: tile.deviceId,
          clientId: clientId,
          viewerToken: token
        }).catch(function () {}).then(function () {
          if (socket) { try { socket.close(); } catch (error) {} }
        });
      }
      if (socket) { try { socket.close(); } catch (error) {} }
      return Promise.resolve();
    }

    function startTile(tile) {
      if (!tile || isLive(tile)) return;
      if (tile.device.online !== true) { onNotice(statusText(tile.device)); return; }
      if (tile.device.permission === false) { onNotice(tr('没有该设备的观看权限')); return; }
      if (liveCount() >= maxLive) { onNotice(tr('最多同时预览 ') + maxLive + tr(' 路，请先停止其他格子')); return; }
      tile.retryIndex = 0;
      setState(tile, 'starting', '');
      return reserveAndOpen(tile, false);
    }

    function startDevice(id, afterRelease) {
      var tile = tiles[id];
      if (!active || !tile) return;
      if (!afterRelease) return startTile(tile);
      // User removal, stop-all and a new reservation supersede a pending handoff.
      var epoch = tile.requestEpoch;
      return afterRelease.then(function () {
        if (active && tiles[id] === tile && tile.requestEpoch === epoch) return startTile(tile);
      });
    }

    function reserveAndOpen(tile, retry) {
      var epoch = tile.requestEpoch = (tile.requestEpoch || 0) + 1;
      return apiCall('sessions.viewer.start', { deviceId: tile.deviceId, thumbnail: true, thumbnailFps: thumbnailFps }).then(function (payload) {
        var data = payload && payload.data && typeof payload.data === 'object' ? payload.data : (payload || {});
        if (!active || tiles[tile.deviceId] !== tile || tile.requestEpoch !== epoch || !isLive(tile)) {
          if (data.viewer_token) return apiCall('sessions.viewer.stop', { deviceId: tile.deviceId, viewerToken: data.viewer_token }).catch(function () {});
          return;
        }
        if (data.ok === false) throw new Error(tr('服务端未启动投屏'));
        tile.viewerToken = String(data.viewer_token || '');
        if (retry) {
          // Keep the original watch's idle/visibility deadlines across a network drop.
          if (data.viewer_stop) global.ViewerPolicy.update(data.viewer_stop);
          global.ViewerPolicy.sync();
        } else {
          global.ViewerPolicy.join(tile, function () { return tile.ws; }, stopForPolicy, data.viewer_stop);
        }
        if (tile.requestEpoch !== epoch) return;
        openSocket(tile);
        return tile.state !== 'error';
      }).catch(function (error) {
        if (tile.requestEpoch !== epoch || !active) return;
        var status = error && error.detail && error.detail.status;
        if (retry && status !== 401 && status !== 403 && status !== 404) {
          scheduleRetry(tile);
          return false;
        }
        setState(tile, 'error', (error && error.message) ? error.message : tr('开始截图失败'));
        return false;
      });
    }

    function scheduleRetry(tile) {
      if (tile.retryIndex >= RECONNECT_DELAYS.length) {
        setState(tile, 'error', tr('视频连接已断开'));
        return;
      }
      var epoch = tile.requestEpoch;
      var delay = RECONNECT_DELAYS[tile.retryIndex++];
      setState(tile, 'connecting');
      clearRetry(tile);
      tile.retryTimer = global.setTimeout(function () {
        tile.retryTimer = null;
        if (tile.requestEpoch !== epoch || tile.state !== 'connecting') return;
        // Like the single viewer, acquire a new, one-use reservation per connection.
        reserveAndOpen(tile, true);
      }, delay);
    }

    function openSocket(tile) {
      setState(tile, 'connecting');
      var parts = [];
      if (tile.viewerToken) parts.push('viewer_token=' + encodeURIComponent(tile.viewerToken));
      // view=grid 用于区分宫格观看端与单设备观看端。
      parts.push('view=grid');
      if (global.ScrcpyGateV2 && typeof global.ScrcpyGateV2.browserDeviceId === 'function') {
        parts.push('browser_id=' + encodeURIComponent(global.ScrcpyGateV2.browserDeviceId()));
      }
      var url = wsBase() + '/ws/devices/' + encodeURIComponent(tile.deviceId) + '/video?' + parts.join('&');
      var socket;
      try { socket = new global.WebSocket(url); } catch (error) {
        setState(tile, 'error', tr('无法建立视频连接'));
        return;
      }
      var epoch = tile.requestEpoch;
      socket.binaryType = 'arraybuffer';
      tile.ws = socket;
      socket.onopen = function () {
        if (tile.ws !== socket) return;
        global.ViewerPolicy.sync();
      };
      socket.onmessage = function (event) {
        if (tile.ws !== socket) return;
        if (typeof event.data === 'string') {
          var message;
          try { message = JSON.parse(event.data); } catch (error) { return; }
          if (message.type === 'rate_probe') {
            if (socket.readyState === 1 && typeof message.token === 'string' && message.token) {
              try { socket.send(JSON.stringify({type: 'rate_ack', token: message.token})); } catch (error) {}
            }
            return;
          }
          if (message.type === 'hello') {
            if (message.policy) global.ViewerPolicy.update(message.policy);
            if (tile.ws !== socket) return;
            global.ViewerPolicy.limit(tile, message.limit_seconds);
            tile.transport = String(message.video_transport || '');
            if (message.session) tile.device.quality = message.session.video || tile.device.quality;
            if (message.client_id) tile.clientId = String(message.client_id);
          } else if (message.type === 'viewer_policy') {
            global.ViewerPolicy.limit(tile, message.limit_seconds);
            global.ViewerPolicy.update(message.policy);
          } else if (message.type === 'stream_reset') {
            if (message.video) tile.device.quality = message.video;
            resetStreamState(tile);
            setState(tile, 'connecting');
          }
          return;
        }
        feedPacket(tile, event.data);
      };
      socket.onerror = function () {
        if (tile.ws !== socket) return;
        try { socket.close(); } catch (error) {}
      };
      socket.onclose = async function (event) {
        if (tile.ws !== socket) return;
        tile.ws = null;
        if (tile.state === 'idle') return;
        if (tile.firstFrameAt !== null && tile.video.readyState >= 2 &&
            performance.now() - tile.firstFrameAt >= RECONNECT_STABLE_MS) tile.retryIndex = 0;
        if (tile.viewerToken && !tile.clientId) {
          // A close before hello may leave an unconsumed start reservation.
          apiCall('sessions.viewer.stop', { deviceId: tile.deviceId, viewerToken: tile.viewerToken }).catch(function () {});
        }
        tile.viewerToken = tile.clientId = tile.transport = '';
        resetStreamState(tile);
        var code = event && Number(event.code);
        if (code === 4410 && event.reason === 'session_limit') {
          setState(tile, 'error', tr('已达到连续投屏时限'));
          return;
        }
        if (code === 4412 && /^viewer_(idle|hidden|blur)$/.test(event.reason)) {
          stopForPolicy(event.reason.slice(7));
          return;
        }
        if (global.ScrcpyGateAccess && (code === 1006 || code === 4403)) {
          var accessResult = await global.ScrcpyGateAccess.check();
          if (tile.requestEpoch !== epoch || tile.ws || tile.state === 'idle') return;
          if (accessResult.blocked) {
            setState(tile, 'error', tr('访问已被拒绝，请检查访问权限'));
            return;
          }
        }
        if (code === 4401 || code === 4403 || code === 4410 || code === 4411 || code === 4412) {
          setState(tile, 'error', tr('观看已结束，请重新开始投屏'));
          return;
        }
        scheduleRetry(tile);
      };
    }

    /* ---------------- 对外接口 ---------------- */

    function mount(element, nextControls) {
      host = element || null;
      controls = nextControls || {};
      if (host) host.innerHTML = '';
      tiles = Object.create(null);
      order = [];
      if (controls.controlMode) controls.controlMode.addEventListener('click', toggleMode);
      if (controls.syncControl) controls.syncControl.addEventListener('click', toggleSync);
      if (controls.controlAll) controls.controlAll.addEventListener('click', toggleAll);
      if (hostObserver) hostObserver.observe(host);
      else global.addEventListener('resize', scheduleWidthSync);
      syncToolbar();
      scheduleWidthSync();
    }

    function render(devices) {
      if (!host) return;
      var next = Array.isArray(devices) ? devices : [];
      var seen = Object.create(null), ids = [];
      next.forEach(function (device) {
        if (!device || !device.id || device.permission === false || seen[device.id]) return;
        seen[device.id] = true;
        ids.push(device.id);
        var tile = ensureTile(device);
        if (!tile) return;
        if (device.online !== true || device.canControl === false) control.release(tile);
        tile.device = device;
        var name = tile.element.querySelector('.mg-name');
        name.textContent = name.title = device.name || device.id;
        var dot = tile.element.querySelector('.mg-dot');
        if (dot) dot.className = 'mg-dot ' + (device.online === true ? 'on' : device.online === false ? 'off' : 'unknown');
        if (isLive(tile) && device.online !== true) stopTile(tile);
        if (!isLive(tile)) setState(tile, tile.state === 'error' ? 'error' : 'idle', tile.state === 'error' ? tile.error : '');
      });
      order.forEach(function (id) {
        if (seen[id]) return;
        var tile = tiles[id];
        if (tile) { stopTile(tile); if (tile.element && tile.element.parentNode) tile.element.parentNode.removeChild(tile.element); }
        delete tiles[id];
      });
      order = ids;
      // 只在实际顺序变化时移动节点：把 <video> 在 DOM 里搬来搬去会打断解码/播放。
      order.forEach(function (id, index) {
        var tile = tiles[id];
        if (!tile || !tile.element) return;
        var current = host.children[index];
        if (current !== tile.element) host.insertBefore(tile.element, current || null);
      });
      if (!order.length && controlMode) setControlMode(false);
      scheduleWidthSync();
      if (global.lucide) refreshIcons();
      syncToolbar();
    }

    function setActive(value) {
      var next = value === true;
      if (active === next) return Promise.resolve();
      active = next;
      if (!active) return stopAll();
      syncToolbar();
      return Promise.resolve();
    }

    function stopForPolicy(mode) {
      stopAll();
      onNotice(tr(global.ViewerPolicy.labels[mode]) + ' · ' + tr('宫格观看已停止'));
    }

    function stopAll() {
      batchToken += 1;
      setControlMode(false);
      var pending = [];
      order.forEach(function (id) {
        var tile = tiles[id];
        if (tile) pending.push(stopTile(tile));
      });
      syncToolbar();
      // 返回 Promise 让「打开单画面」能等所有观看端真正结束，避免缩略档位残留。
      return Promise.all(pending).catch(function () {});
    }

    /* 一键全部投屏：按列表顺序为在线且有权限的格子起流，受 maxLive 限制。 */
    function startAll() {
      if (!active) return 0;
      var room = maxLive - liveCount();
      if (room <= 0) {
        onNotice(tr('最多同时预览 ') + maxLive + tr(' 路，请先停止其他格子'));
        return 0;
      }
      var candidates = startableTiles();
      if (!candidates.length) {
        onNotice(tr('没有可投屏的设备'));
        return 0;
      }
      var chosen = candidates.slice(0, room);
      var token = ++batchToken;
      chosen.forEach(function (tile, index) {
        global.setTimeout(function () {
          if (!active || token !== batchToken || tiles[tile.deviceId] !== tile || isLive(tile)) return;
          startTile(tile);
        }, index * 150);
      });
      var skipped = tileList().filter(function (tile) {
        return !isLive(tile) && !(tile.device && tile.device.online === true && tile.device.permission !== false);
      }).length;
      if (candidates.length > chosen.length) {
        onNotice(noticeText('已开始 {0} 台投屏，最多同时预览 {1} 路', [chosen.length, maxLive]));
      } else if (skipped > 0) {
        onNotice(noticeText('已开始 {0} 台投屏，{1} 台设备离线或不可用', [chosen.length, skipped]));
      }
      syncToolbar();
      return chosen.length;
    }

    // Snapshot viewer intent before fetching; per-tile epochs preserve intervening stops.
    function refreshDevices(loadDevices) {
      if (refreshPromise) return refreshPromise;
      if (!active) return Promise.resolve({ cancelled: true });
      setControlMode(false);
      var token = ++batchToken;
      var targets = restartableTiles().map(function (tile) { return { tile: tile, epoch: tile.requestEpoch || 0 }; });
      function cancelled() { return !active || token !== batchToken; }
      refreshPromise = Promise.all([Promise.resolve().then(loadDevices || function () {}), refreshAlas(true)]).then(async function (results) {
        var failed = results[1] === false;
        for (var index = 0; index < targets.length; index += 1) {
          if (cancelled()) return { cancelled: true };
          var target = targets[index], tile = target.tile;
          if (tiles[tile.deviceId] !== tile || (tile.requestEpoch || 0) !== target.epoch || tile.device.online !== true || tile.device.permission === false) continue;
          var stopped = stopTile(tile), epoch = tile.requestEpoch;
          await stopped;
          if (cancelled()) return { cancelled: true };
          if (tile.requestEpoch !== epoch || tiles[tile.deviceId] !== tile) continue;
          if (await startTile(tile) === false) failed = true;
        }
        return { cancelled: cancelled(), failed: failed };
      }).finally(function () {
        refreshPromise = null;
        syncToolbar();
      });
      syncToolbar();
      return refreshPromise;
    }

    function refreshAll() {
      return refreshDevices();
    }

    function destroy() {
      document.removeEventListener('scrcpygate:auth-invalid', destroy);
      global.removeEventListener('pagehide', stopAll);
      if (hostObserver) hostObserver.disconnect();
      else global.removeEventListener('resize', scheduleWidthSync);
      if (widthSyncRaf) global.cancelAnimationFrame(widthSyncRaf);
      if (controls && controls.controlMode) controls.controlMode.removeEventListener('click', toggleMode);
      if (controls && controls.syncControl) controls.syncControl.removeEventListener('click', toggleSync);
      if (controls && controls.controlAll) controls.controlAll.removeEventListener('click', toggleAll);
      stopAll();
      control.destroy();
      if (host) host.innerHTML = '';
      tiles = Object.create(null);
      order = [];
      host = null;
      controls = null;
      active = false;
    }

    function setMaxLive(value) {
      var next = Number(value);
      if (!isFinite(next) || next < 1) return maxLive;
      maxLive = Math.floor(next);
      if (api) api.maxLive = maxLive;
      syncToolbar();
      return maxLive;
    }

    function setThumbnailFps(value) {
      var next = Number(value);
      if (!isFinite(next)) return thumbnailFps;
      thumbnailFps = Math.max(1, Math.min(30, Math.round(next)));
      return thumbnailFps;
    }

    function setOrientation(value) {
      orientation = value === 'device' ? 'device' : 'portrait';
      tileList().forEach(applyStageAspect);
      return orientation;
    }

    var api = {
      mount: mount,
      render: render,
      setActive: setActive,
      startDevice: startDevice,
      stopAll: stopAll,
      startAll: startAll,
      refreshAll: refreshAll,
      refreshDevices: refreshDevices,
      setMaxLive: setMaxLive,
      setThumbnailFps: setThumbnailFps,
      setOrientation: setOrientation,
      syncTileWidths: syncTileWidths,
      linkedWidth: linkedWidth,
      tileWidth: tileWidthInfo,
      destroy: destroy,
      liveCount: liveCount,
      isLive: function (deviceId) { return isLive(tiles[deviceId]); },
      maxLive: maxLive
    };
    document.addEventListener('scrcpygate:auth-invalid', destroy);
    global.addEventListener('pagehide', stopAll);
    return api;
  }

  global.ScrcpyGateMirrorGrid = { create: create, DEFAULT_MAX_LIVE: DEFAULT_MAX_LIVE };
})(typeof window !== 'undefined' ? window : this);
