// 通用请求适配器。页面按需加载投屏、账户和 ALAS 模块。
(function (window, document) {
  'use strict';

  var Api = window.ScrcpyGateApi;
  if (!Api || !window.ScrcpyGateConfig) return;

  var BUILTIN_PRESETS = ['smooth', 'balanced', 'sharp', 'low_latency'];
  var RESOLUTION_CAPS = [
    { value: 640, label: '360p', description: '640 x 360' },
    { value: 854, label: '480p', description: '854 x 480' },
    { value: 960, label: '540p', description: '960 x 540' },
    { value: 1280, label: '720p', description: '1280 x 720' },
    { value: 1600, label: '900p', description: '1600 x 900' },
    { value: 1920, label: '1080p', description: '1920 x 1080' }
  ];

  var state = {
    session: null,          // 当前投屏会话(适配后)
    deviceId: null,         // 当前设备公共 id
    videoSocketDevice: '',  // 视频通道当前绑定的设备公共 id(换设备时据此重置控制)
    viewerToken: null,
    videoSocket: null,
    rtcViewer: null,
    rtcActive: false,
    rtcFallback: false,
    rtcStats: null,
    rtcPath: null,
    rtcEpoch: null,
    rtcFallbackReason: null,
    videoUpstream: null,
    recordedRouteKey: '',
    controlSocket: null,
    controlSocketDevice: '',// 控制通道当前绑定的设备公共 id(绝不复用其它设备的控制通道)
    controlOwnership: false,
    controlKeepaliveTimer: null,
    controlCurrentUser: '',
    scrcpyInput: null,
    keyboardOn: false,
    keyboardInputMode: 'local',
    jmuxer: null,
    videoEl: null,
    videoRotation: 0,
    fullscreenMode: false,
    videoWidth: 0,
    videoHeight: 0,
    videoDimensionsAuthoritative: false,
    videoSurfaceReady: false,
    videoFrameReady: false,
    videoPlaying: false,
    deviceNameMap: {},      // 设备名 -> { publicId, internalId, address }
    deviceRefMap: {},       // 公共/内部设备 ID -> { publicId, internalId, address, name }
    adminDeviceCache: [],
    publicDevices: [],
    publicDevicesStale: false,
    publicDevicesStaleAt: 0,
    userRole: '',
    alasEnabled: false,
    workbenchAlasVisible: true,
    workbenchFeatures: null,   // 投屏管理下发的功能开关；null = 未知（全部启用）
    workbenchLayout: null,     // 投屏管理下发的底部菜单编排；null = 未知（默认排布）
    alasRelationsMap: {},   // relationId -> { username, configName }
    pendingControl: null,   // { resolve, reject, timer }
    watchActive: false,     // 观看意图:断线后据此自动重连
    videoRetryAttempt: null,
    videoRetryCount: 0,
    rawV2Sequence: 0,
    rawV2SequenceSeen: false,
    rawV2KeyframeSeen: false,
    // 关键帧门控：新解码器（刚重建/刚连接）或序列跳号之后，必须先收到关键帧才能
    // 继续喂包。把缺少参考帧的 P 帧喂进解码器会直接输出黑/绿屏（宫格
    // mirror-grid.js 有同样的门控，这里是同一语义）。
    rawV2AwaitingKeyframe: false,
    rawV2LastFedSequence: 0,
    rawV2LastFedSequenceSeen: false,
    rawV2KeyframeRequestAt: 0,
    // 投屏实时记录：事件环形缓冲 + 订阅者（管理员面板实时渲染）。
    videoRecord: [],
    videoRecordSeq: 0,
    videoRecordSubs: [],
    videoRecordFirstAt: 0,
    videoRecordLastRateAt: 0,
    videoRecordLastRateMbps: null,
    videoRecordLastSize: '',
    // 多端投屏记录（管理员发起、邀请同设备的其他观看端；只经内存中继，不落盘）。
    recordArmed: false,      // 本端是否在记录（管理员，或已同意参与的观看端）
    recordInvite: null,      // 待响应的邀请
    recordInviteClientId: '', // 收到邀请的那个观看端（宫格视图一页多端时必须按它响应）
    recordSession: null,     // 当前多端记录会话（发起端与参与端都会拿到）
    recordSessionDevice: '', // Browser-visible device from the authenticated route, not the DB key.
    recordRole: '',          // 'initiator' = 主端（可停止）/ 'participant' = 副端（只能参与或退出）
    recordBundles: [],       // 收到的其他端完整记录
    rawV2ConfigGeneration: 0,
    rawV2ConfigGenerationSeen: false,
    rawV2Transport: '',
    rawV2PacketUnit: '',
    rawV2ProtocolVersion: null,
    videoRateStartedAt: 0,
    videoRateFirstAt: 0,
    videoRateHistory: [],
    videoRateBytes: 0,      // 当前统计窗口内收到的视频字节数
    videoRateFrames: 0,     // 当前统计窗口内收到的帧数（算实测帧率）
    videoFps: 0,            // 最近一个窗口的接收帧率
    browserDeviceId: '',    // 本浏览器的稳定设备标识（localStorage）
    videoRaw: [],           // 原始数据层（ws-in / ws-out / packet / api / state / env）
    videoRawSeq: 0,
    videoRawBytes: 0,
    videoRawDropped: 0,
    videoRawFirstAt: 0,
    videoRawSubs: null,
    videoRateMbps: 0,       // 最近一次实测码率(Mbps, 一位小数)
    videoRateTimer: null,
    playerRecoveryTimer: null,
    firstFrameTimer: null,
    firstFrameRecoveryCount: 0,
    videoFrameRevealTimer: null,
    videoFrameCallbackId: null,
    staleVideoEl: null,
    videoTransition: null,
    staleVideoRetireTimer: null,
    videoOrientation: '',
    pendingControlMoves: new Map(),
    controlMoveRetryTimer: null,
    videoLatencyTimer: null,
    videoLatencyLastSeekAt: 0,
    videoLatencyRecovering: false,
    viewerStopSettings: {
      viewer_hidden_stop_enabled: true,
      viewer_hidden_stop_minutes: 5,
      viewer_blur_stop_enabled: false,
      viewer_blur_stop_minutes: 10,
      viewer_stop_settings_synced: false
    },
    viewerStopTerminal: false,
    authInvalid: false
  };

  var VIEWER_STOP_DEFAULTS = {
    viewer_hidden_stop_enabled: true,
    viewer_hidden_stop_minutes: 5,
    viewer_blur_stop_enabled: false,
    viewer_blur_stop_minutes: 10,
    viewer_stop_settings_synced: false
  };
  // Keep MSE catch-up from turning normal append jitter into a seek loop.
  // The lower threshold clears recovery hysteresis after the playhead is near
  // the live tail; the upper threshold is the only point at which a seek is
  // allowed.  Values are deliberately bounded and protocol-independent.
  //
  // 这些播放端旋钮按**预设档位**取值：默认档严格保持历史数值（回归风险为零），
  // 只有明确选了 low_latency 的会话才把 MSE 尾巴与追赶阈值一起收紧 —— 用「网络抖动时
  // 更容易出现轻微卡顿」换更低的端到端延迟。这正是「低延迟」这个名字应该代表的东西：
  // 服务端的 i-frame-interval=1 / raw 传输 / tcp_nodelay 已经全档位拉满、没有剩余空间，
  // 播放缓冲是唯一还有实际收益的旋钮。
  var DEFAULT_LATENCY_TUNING = {
    maxDelayMs: 500,
    seekThresholdSeconds: 0.5,
    recoverySeconds: 0.12,
    seekCooldownMs: 1000
  };
  var PROFILE_LATENCY_TUNING = {
    low_latency: { maxDelayMs: 250, seekThresholdSeconds: 0.25, recoverySeconds: 0.06, seekCooldownMs: 800 }
  };
  function latencyTuningFor(profile) {
    var override = PROFILE_LATENCY_TUNING[String(profile || '').trim().toLowerCase()];
    if (!override) return DEFAULT_LATENCY_TUNING;
    return {
      maxDelayMs: override.maxDelayMs,
      seekThresholdSeconds: override.seekThresholdSeconds,
      recoverySeconds: override.recoverySeconds,
      seekCooldownMs: override.seekCooldownMs
    };
  }
  // 档位可能在会话存续期间改变（换画质会重建会话），所以按需重算并缓存。
  function currentLatencyTuning() {
    var profile = state.session && state.session.video ? state.session.video.profile : '';
    var key = String(profile || '').trim().toLowerCase();
    if (state.latencyTuning && state.latencyTuningKey === key) return state.latencyTuning;
    state.latencyTuningKey = key;
    state.latencyTuning = latencyTuningFor(key);
    return state.latencyTuning;
  }
  /* ---------------- 基础工具 ---------------- */

  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function timestampDate(value) {
    if (value === null || value === undefined || value === '') return null;
    var raw = String(value).trim();
    if (/^[+-]?\d+(?:\.\d+)?$/.test(raw)) {
      var numeric = Number(raw);
      if (!isFinite(numeric)) return null;
      // API timestamps are normally epoch seconds; accept epoch milliseconds
      // as well so mixed proxy/database payloads never render year 58600.
      return new Date(Math.abs(numeric) >= 1000000000000 ? numeric : numeric * 1000);
    }
    var date = new Date(raw.replace(' ', 'T'));
    return isNaN(date.getTime()) ? null : date;
  }
  function fmtTs(ts) {
    if (ts === null || ts === undefined || ts === '') return '—';
    var d = timestampDate(ts);
    if (!d) return String(ts);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function dateStr(ts) {
    if (ts === null || ts === undefined || ts === '') return '';
    var d = timestampDate(ts);
    if (!d) return '';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }
  function toEpoch(value) {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'number' || /^[+-]?\d+(?:\.\d+)?$/.test(String(value).trim())) {
      var numeric = Number(value);
      if (!isFinite(numeric)) return null;
      return Math.floor(Math.abs(numeric) >= 1000000000000 ? numeric / 1000 : numeric);
    }
    var m = String(value).match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (m) return Math.floor(new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])).getTime() / 1000);
    var d = new Date(String(value).replace(' ', 'T'));
    return isNaN(d.getTime()) ? null : Math.floor(d.getTime() / 1000);
  }
  /* 账户到期用的是「日历日」语义：选 2026-03-10 表示保到当天结束。
     服务端判定 expires_at <= now，若按本地零点发送，当天 00:00 就失效、
     界面还写着「今天到期」。这里按本地 23:59:59 发送（其它输入仍走 toEpoch）。 */
  function expiryEpoch(value) {
    var m = String(value == null ? '' : value).trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (!m) return toEpoch(value);
    return Math.floor(new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 23, 59, 59).getTime() / 1000);
  }
  function nowTs() { return Math.floor(Date.now() / 1000); }
  /* 「剩余天数」必须按日历日算，不能拿时长去除 86400：
     到期时间按本地 23:59:59 存（见 expiryEpoch），时长里总带一个不足一天的零头，
     Math.ceil 会把 30 天读成 31 天（编辑弹窗按日历日算，于是列表比弹窗多一天）。
     取本地年月日做差，跨 DST 与「按零点存储的旧数据」都稳定。 */
  function localDayIndex(date) {
    return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86400000);
  }
  function calendarDaysUntil(value) {
    var date = timestampDate(value);
    return date ? localDayIndex(date) - localDayIndex(new Date()) : null;
  }
  function timeRangeBounds(timeRange, from, to) {
    var out = { fromTs: null, toTs: null };
    if (timeRange === '24h') out.fromTs = nowTs() - 86400;
    else if (timeRange === 'today') out.fromTs = toEpoch(dateStr(nowTs()));
    else if (timeRange === '7d') out.fromTs = nowTs() - 7 * 86400;
    else if (timeRange === '30d') out.fromTs = nowTs() - 30 * 86400;
    else if (timeRange === 'custom') {
      out.fromTs = toEpoch(from);
      out.toTs = toEpoch(to);
      if (out.fromTs != null && out.toTs != null && out.fromTs > out.toTs) throw unsupportedError('结束时间不能早于开始时间');
    }
    return out;
  }
  function withinTimeBounds(ts, bounds) {
    if (!bounds || (bounds.fromTs === null && bounds.toTs === null)) return true;
    var t = toEpoch(ts);
    if (t === null) return true;
    if (bounds.fromTs !== null && t < bounds.fromTs) return false;
    if (bounds.toTs !== null && t > bounds.toTs) return false;
    return true;
  }
  function normalizeLogLevel(level) {
    var v = String(level || 'info').toLowerCase();
    if (v === 'warning') return 'warn';
    if (v === 'critical' || v === 'fatal') return 'error';
    return v;
  }
  function hasText(hay, needle) {
    if (!needle) return true;
    return String(hay || '').toLowerCase().indexOf(String(needle).toLowerCase()) !== -1;
  }
  function updateCsrfMeta(token) {
    if (!token) return;
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) meta.setAttribute('content', token);
  }
  function wsBase() {
    var proto = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
    return proto + window.location.host;
  }
  function apiRequest(path, opts) {
    opts = opts || {};
    var startedAt = Date.now();
    var method = String(opts.method || 'GET').toUpperCase();
    var body = opts.body;
    // Credential forms must never enter optional mirroring diagnostic exports.
    var privateForm = /^\/api\/(?:auth|account|admin\/(?:users|alas|geo\/(?:credentials|downloads)))(?:\/|\?|$)/.test(path);
    var recordConsent = /\/mirror\/record\/(?:start|attach|respond|upload|receive)$/.test(path);
    var recordedBody = privateForm || recordConsent || body === undefined ? null : body;
    return Api.request(path, {
      method: method,
      query: opts.query,
      body: body,
      timeout: opts.timeout || 20000,
      force: opts.force === true,
      cache: opts.cache,
      coalesce: opts.coalesce
    }).then(function (payload) {
      media?.rawRecord('api', method + ' ' + path, {
        method: method,
        url: path,
        query: opts.query || null,
        body: recordedBody,
        ok: true,
        status: Number(payload && payload.status_code) || 200,
        ms: Date.now() - startedAt,
        // 响应原文只对投屏/记录相关接口保留（设备列表之类的整页数据太占地方）。
        response: !recordConsent && apiRawResponseWanted(path) ? truncateRaw(payload) : null
      });
      return payload;
    }).catch(function (error) {
      media?.rawRecord('api', method + ' ' + path + ' FAILED', {
        method: method,
        url: path,
        query: opts.query || null,
        body: recordedBody,
        ok: false,
        status: httpStatus(error),
        ms: Date.now() - startedAt,
        error: privateForm || recordConsent ? null : String((error && (error.message || error.detail)) || error)
      });
      throw error;
    });
  }

  function apiRawResponseWanted(path) {
    var text = String(path || '');
    return text.indexOf('/mirror/') >= 0 || text.indexOf('/record') >= 0 || text.indexOf('/ws') >= 0;
  }

  function truncateRaw(value, limit) {
    var max = limit || 4000;
    try {
      var text = typeof value === 'string' ? value : JSON.stringify(value);
      if (text == null) return null;
      return text.length > max ? (text.slice(0, max) + '…(truncated ' + text.length + ')') : text;
    } catch (e) {
      return null;
    }
  }

  function apiGet(path, query) { return apiRequest(path, { query: query }); }
  function apiPost(path, body) { return apiRequest(path, { method: 'POST', body: body }); }
  function apiPut(path, body) { return apiRequest(path, { method: 'PUT', body: body }); }
  function apiDelete(path) { return apiRequest(path, { method: 'DELETE' }); }

  function httpStatus(error) {
    return Number(error && error.detail && error.detail.status) || 0;
  }
  function requireSuccessful(payload, fallback) {
    if (!payload || payload.ok !== false) return payload;
    var detail = payload.error || payload.detail || fallback || '请求未完成';
    var err = new Error(detail);
    err.code = 'HTTP_ERROR';
    err.name = 'ScrcpyGateApiError';
    err.detail = { status: Number(payload.status_code) || 502, payload: { detail: detail } };
    throw err;
  }

  /* ---------------- 审计/日志工具 ---------------- */

  // Audit labels live in one browser owner. The adapter keeps these wrappers so
  // legacy callers and the public ScrcpyGateV2 surface do not change.
  function auditMappingOwner() {
    return window.ScrcpyGateAuditMapping || window.ScrcpyGateDashboard || {};
  }
  function auditRecord(value, field) {
    if (value && typeof value === 'object') return value;
    var record = {};
    record[field || 'action'] = value;
    return record;
  }
  function auditIsEnglish() {
    var owner = auditMappingOwner();
    if (typeof owner.isEnglish === 'function') return !!owner.isEnglish();
    return !!(window.ScrcpyGateI18n && typeof window.ScrcpyGateI18n.getLang === 'function' &&
      window.ScrcpyGateI18n.getLang() === 'en-US');
  }
  function auditPick(zh, en) { return auditIsEnglish() ? (en || zh) : zh; }
  function auditRecordAction(record) {
    var value = record && typeof record === 'object' ? record : {};
    return value.action || value.action_code || value.event || value.event_name ||
      value.actionLabel || value.action_label || '';
  }
  function auditActionKey(action) {
    var owner = auditMappingOwner();
    var record = auditRecord(action, 'action');
    if (typeof owner.actionKey === 'function') return owner.actionKey(record) || '';
    if (typeof owner.canonicalAction === 'function') return owner.canonicalAction(auditRecordAction(record)) || '';
    return String(auditRecordAction(record) || '').trim().toLowerCase()
      .replace(/[\s./:-]+/g, '_').replace(/_+/g, '_').replace(/^_|_$/g, '');
  }
  function reverseAuditActionLabel(value) {
    var owner = auditMappingOwner();
    if (typeof owner.reverseActionLabel === 'function') return owner.reverseActionLabel(value) || '';
    return '';
  }
  function auditIsAlertRecord(record) {
    var owner = auditMappingOwner();
    var value = auditRecord(record, 'action');
    if (typeof owner.isAlert === 'function') return !!owner.isAlert(value);
    if (typeof owner.isAlertRecord === 'function') return !!owner.isAlertRecord(value);
    var severity = String(value.severity || value.level || '').trim().toLowerCase();
    var outcome = String(value.result || value.outcome || value.status || '').trim().toLowerCase();
    return ['warning', 'warn', 'error', 'critical', 'high', 'fatal', 'fail', 'failed', 'failure',
      'denied', 'blocked', 'timeout', 'timed_out'].indexOf(severity || outcome) >= 0;
  }
  function auditActionLabel(action) {
    var owner = auditMappingOwner();
    var value = auditRecord(action, 'action');
    if (typeof owner.title === 'function') return owner.title(value) || auditPick('审计事件', 'Audit event');
    return auditPick('审计事件', 'Audit event');
  }
  function auditCategory(value) {
    var owner = auditMappingOwner();
    var record = auditRecord(value, 'action');
    if (typeof owner.category === 'function') return owner.category(record) || 'admin';
    return 'admin';
  }
  function auditCategoryLabel(record) {
    var owner = auditMappingOwner();
    var value = auditRecord(record, 'action');
    if (typeof owner.categoryLabel === 'function') {
      return owner.categoryLabel(value) || auditPick('管理员操作', 'Administrator actions');
    }
    return auditPick('管理员操作', 'Administrator actions');
  }
  function auditReasonLabel(record) {
    var owner = auditMappingOwner();
    var value = auditRecord(record, 'reason');
    if (typeof owner.reason === 'function') return owner.reason(value) || '';
    if (typeof owner.reasonLabel === 'function') return owner.reasonLabel(value) || '';
    return '';
  }
  function auditReadableText(value) {
    var owner = auditMappingOwner();
    if (typeof owner.readableText === 'function') return owner.readableText(value) || '';
    var text = String(value == null ? '' : value).trim();
    return /^[a-z0-9]+(?:[_.:-][a-z0-9]+)*(?:成功|失败|错误|拒绝|阻止|超时)?$/i.test(text) ? '' : text;
  }
  function auditRecordTitle(record) {
    var owner = auditMappingOwner();
    var value = auditRecord(record, 'action');
    if (typeof owner.title === 'function') return owner.title(value) || auditPick('系统操作', 'System action');
    return auditActionLabel(auditRecordAction(value));
  }
  function normOutcome(outcome, action, severity) {
    var owner = auditMappingOwner();
    var record = { action: action, outcome: outcome, result: outcome, severity: severity, level: severity };
    var mapped = '';
    if (typeof owner.displayResult === 'function') mapped = owner.displayResult(record);
    else if (typeof owner.result === 'function') mapped = owner.result(record);
    else mapped = outcome;
    var key = String(mapped == null ? '' : mapped).trim().toLowerCase();
    if (['success', 'successful', 'successfully', 'ok', 'passed', '通过', '成功'].indexOf(key) >= 0) return 'success';
    if (['failure', 'failed', 'error', 'abnormal', '异常', '不正常', '失败', '错误'].indexOf(key) >= 0) return 'fail';
    if (key === 'timed_out') return 'timeout';
    if (['denied', 'blocked', 'timeout', 'pending', 'cancelled', 'canceled', 'unknown'].indexOf(key) >= 0) return key;
    return key || 'unknown';
  }
  var RES_LABEL = {
    success: '成功', fail: '失败', failure: '失败', denied: '拒绝', blocked: '阻止',
    timeout: '超时', pending: '处理中', cancelled: '已取消', canceled: '已取消', unknown: '未知'
  };
  var SRC_LABEL = { auth: '认证', account: '账户', device: '设备', quality: '画质传输', alas: 'ALAS', system: '系统' };
  var SRC_ICON = { auth: 'key', account: 'user', device: 'smartphone', quality: 'sliders-horizontal', alas: 'bot', system: 'settings' };
  function runtimeEventLabel(value) {
    var owner = auditMappingOwner();
    if (typeof owner.runtimeEventLabel === 'function') {
      return owner.runtimeEventLabel(value) || auditPick('系统运行事件', 'Runtime event');
    }
    return auditPick('系统运行事件', 'Runtime event');
  }
  function sourceOfEntry(entry) {
    var value = entry || {};
    var hay = String((value.logger || '') + ' ' + (value.event_name || '') + ' ' + (value.message || '')).toLowerCase();
    if (hay.indexOf('alas') >= 0) return 'alas';
    if (hay.indexOf('video') >= 0 || hay.indexOf('mirror') >= 0 || hay.indexOf('h264') >= 0 || hay.indexOf('stream') >= 0) return 'quality';
    if (hay.indexOf('device') >= 0 || hay.indexOf('adb') >= 0) return 'device';
    if (hay.indexOf('auth') >= 0 || hay.indexOf('login') >= 0 || hay.indexOf('security') >= 0 || hay.indexOf('csrf') >= 0) return 'auth';
    if (hay.indexOf('user') >= 0 || hay.indexOf('account') >= 0 || hay.indexOf('audit') >= 0) return 'account';
    return 'system';
  }

  function adaptAuditRecord(rec) {
    rec = rec && typeof rec === 'object' ? rec : {};
    var action = auditRecordAction(rec);
    var timestamp = rec.ts != null ? rec.ts : (rec.timestamp != null ? rec.timestamp : (rec.created_at != null ? rec.created_at : rec.createdAt));
    var username = rec.username || rec.user_name || rec.operator || rec.actor_name || rec.actorName || '';
    var reason = rec.reason || rec.error_code || rec.failure_reason || '';
    var outcome = normOutcome(rec.outcome || rec.result || rec.status || rec.outcome_code || rec.result_code, action, rec.severity || rec.level);
    var displayRecord = Object.assign({}, rec, {
      action: action,
      outcome: outcome,
      result: outcome,
      reason: reason,
      username: username,
      isAlert: auditIsAlertRecord(rec)
    });
    var cat = auditCategory(displayRecord);
    var actionLabel = auditRecordTitle(displayRecord);
    var categoryLabel = auditCategoryLabel(displayRecord);
    var reasonLabel = auditReasonLabel(displayRecord);
    var detail = rec.detail || rec.summary || rec.message || '';
    var displayDetail = auditReadableText(detail) || reasonLabel || actionLabel;
    var message = displayDetail;
    var id = rec.id || rec.event_id || rec.eventId || '';
    var raw = '';
    try { raw = JSON.stringify(rec); } catch (e) { raw = String(id || ''); }
    return {
      id: id,
      eventId: rec.event_id || rec.eventId || id,
      time: fmtTs(timestamp),
      ts: timestamp,
      createdAt: fmtTs(timestamp),
      operator: username,
      operatorId: rec.operator_id || username,
      operatorLabel: username || '未认证用户',
      actor: username,
      actorName: username,
      actorRole: rec.actor_role || rec.actorRole || '',
      ip: rec.source_ip || rec.sourceIp || rec.ip || '',
      sourceIp: rec.source_ip || rec.sourceIp || rec.ip || '',
      category: cat,
      cat: cat,
      eventType: cat,
      categoryLabel: categoryLabel,
      catLabel: categoryLabel,
      action: action,
      actionCode: action,
      actionLabel: actionLabel,
      event: rec.event || rec.event_name || action,
      target: rec.target_id || rec.targetId || rec.target || rec.object || rec.resource || '',
      targetId: rec.target_id || rec.targetId || rec.target || '',
      targetType: rec.target_type || rec.targetType || '',
      result: outcome,
      outcome: outcome,
      resultLabel: window.ScrcpyGateDashboard && typeof window.ScrcpyGateDashboard.resultLabel === 'function'
        ? window.ScrcpyGateDashboard.resultLabel(displayRecord)
        : (RES_LABEL[outcome] || outcome),
      level: normalizeLogLevel(rec.severity || rec.level),
      severity: rec.severity || rec.level || 'info',
      reason: reason,
      reasonLabel: reasonLabel,
      detail: rec.detail || '',
      displayDetail: displayDetail,
      message: message || actionLabel,
      desc: message || actionLabel,
      sessionId: rec.request_id || rec.requestId || rec.session_id || rec.sessionId || '',
      requestId: rec.request_id || rec.requestId || '',
      userAgent: rec.user_agent || rec.userAgent || '',
      schemaVersion: rec.schema_version || rec.schemaVersion,
      metadata: rec.metadata && typeof rec.metadata === 'object' ? rec.metadata : {},
      sequenceId: rec.sequence_id || rec.sequenceId || rec.id,
      previousHash: rec.prev_hash || rec.previous_hash || rec.previousHash || '',
      eventHash: rec.event_hash || rec.eventHash || '',
      dedupeKey: rec.dedupe_key || rec.dedupeKey || '',
      raw: raw,
      isAlert: auditIsAlertRecord(displayRecord)
    };
  }

  function adaptRuntimeEntry(e) {
    var attrs = e.attributes || {};
    var source = sourceOfEntry(e);
    var message = auditReadableText(e.message || '');
    var eventLabel = runtimeEventLabel(e.event_name || e.event || '');
    var summary = message || eventLabel;
    var raw = e.raw || e.message || '';
    var deviceVal = attrs.device_id || attrs.device || attrs.deviceId || '';
    var userVal = attrs.username || attrs.user || attrs.user_id || '';
    return {
      time: fmtTs(e.timestamp),
      timestamp: e.timestamp,
      level: normalizeLogLevel(e.severity),
      severity: e.severity,
      source: source,
      sourceLabel: SRC_LABEL[source] || source,
      sourceIcon: SRC_ICON[source] || 'file-text',
      device: deviceVal ? String(deviceVal) : 'none',
      deviceId: deviceVal ? String(deviceVal) : 'none',
      deviceLabel: deviceVal ? String(deviceVal) : '无设备',
      user: userVal ? String(userVal) : 'none',
      userId: userVal ? String(userVal) : 'none',
      userLabel: userVal ? String(userVal) : '无用户',
      ip: attrs.ip || attrs.client_ip || '—',
      sessionId: attrs.session || attrs.session_id || '—',
      eventId: e.request_id || e.event_name || '—',
      summary: summary || '—',
      message: message || summary,
      eventLabel: eventLabel,
      event: e.event_name,
      raw: raw || '—'
    };
  }

  function adaptAlertRecord(rec) {
    rec = rec || {};
    var adapted = adaptAuditRecord(rec);
    adapted.handled = !!(rec.handled || rec.handled_at);
    adapted.handledAt = rec.handled_at ? fmtTs(rec.handled_at) : '';
    adapted.handledBy = rec.handled_by || '';
    adapted.pending = !adapted.handled;
    adapted.alertId = rec.event_id || rec.eventId || rec.id || '';
    adapted.alertType = rec.alert_type || rec.alertType || (adapted.isAlert ? 'service_failure' : '');
    // Do not synthesize an alert title from the triggering action. Legacy
    // records often carry "开始投屏" while the actual incident is in
    // reason/alert_type (for example "设备离线").
    adapted.title = auditRecordTitle(Object.assign({}, rec, { title: rec.title || '', action: rec.action || rec.action_code || rec.event_name || adapted.action }));
    adapted.displaySummary = auditReadableText(rec.summary || rec.detail || '') || adapted.reasonLabel || adapted.title || auditPick('请查看日志了解详情', 'See the logs for details');
    adapted.summary = adapted.displaySummary;
    adapted.logUrl = rec.log_url || rec.logUrl || (adapted.alertId ? '/logs?event_id=' + encodeURIComponent(adapted.alertId) : '/logs');
    adapted.dashboardVisible = rec.dashboard_visible !== false;
    adapted.shortSummary = adapted.summary;
    return adapted;
  }

  /* ---------------- 画质 ---------------- */

  function bpsToMbps(bps) { return Math.round((Number(bps) || 0) / 100000) / 10; }
  function profileWidth(maxSize) { return Number(maxSize) || 1280; }
  function profileHeight(maxSize) { return Math.round(profileWidth(maxSize) * 9 / 16); }
  // Tier labels describe the configured cap, not the actual encoded dimensions.
  function profileLabel(maxSize) {
    var edge = profileWidth(maxSize);
    for (var i = 0; i < RESOLUTION_CAPS.length; i++) {
      if (RESOLUTION_CAPS[i].value === edge) return RESOLUTION_CAPS[i].label;
    }
    return '长边上限 ' + edge + 'px';
  }
  // 预设帧率由服务端限制在 15..240(与画质页三个输入框的 min/max 一致),所以 0 只可能
  // 来自字段缺失或早期数据。这里只在"没有帧率"时兜底为 30,不再把 0 显示成一个帧率。
  function presetFps(value) { var fps = Number(value); return isFinite(fps) && fps > 0 ? fps : 30; }
  function profileDisplayName(profile, details) {
    var key = String(profile || '').trim();
    var labels = { grid: '宫格预览', smooth: '流畅', balanced: '均衡', sharp: '高清', low_latency: '低延迟' };
    if (details && details.label) return String(details.label);
    if (labels[key]) return labels[key];
    if (!key || key === 'custom') return '自定义';
    if (key.indexOf('custom_') === 0) {
      var spec = details || {};
      var size = Number(spec.max_size || 0);
      var fps = Number(spec.max_fps || 0);
      if (size && fps) return '自定义 ' + profileLabel(size) + ' · ' + fps + 'fps';
      return '自定义预设';
    }
    return key;
  }
  function resModeOf(maxSize) {
    var w = profileWidth(maxSize);
    return w + 'x' + Math.round(w * 9 / 16);
  }
  function targetVideoMbps(video) {
    var encoder = video && video.encoder;
    var bits = Number(encoder && encoder.bitrate != null ? encoder.bitrate : video && video.video_bit_rate);
    return Number.isFinite(bits) && bits > 0 ? bits / 1000000 : null;
  }
  function adaptQuality(video) {
    if (!video) return null;
    var targetMbps = targetVideoMbps(video);
    return {
      name: profileDisplayName(video.profile, video),
      id: video.profile || '',
      encoder: video.encoder || null,
      autoBudgetObservedUs: video.auto_budget_observed_us,
      autoBudgetEpoch: video.auto_budget_epoch,
      targetMbps: targetMbps,
      requestedMbps: Number(video.video_bit_rate) / 1000000,
      requestedSize: Number(video.max_size),
      requestedFps: Number(video.max_fps),
      meta: profileLabel(video.encoder && video.encoder.max_size || video.max_size) + ' · ' +
        (targetMbps === null ? '—' : targetMbps + ' Mbps')
    };
  }
  function streamModeToPage(mode) {
    if (mode === 'protocol') return 'protocol';
    if (mode === 'legacy') return 'legacy';
    return 'rawV2';
  }
  function pageModeToServer(mode) {
    if (mode === 'protocol') return 'protocol';
    if (mode === 'legacy') return 'legacy';
    return 'raw';
  }
  function bandwidthTierDefaults() {
    return [
      { key: '2mbps', label: '2 Mbps', description: '低带宽 · 流畅优先' },
      { key: '5mbps', label: '5 Mbps', description: '均衡 · 推荐' },
      { key: '10mbps', label: '10 Mbps', description: '高清 · 更高码率' },
      { key: '20mbps', label: '20 Mbps', description: '超清 · 最高画质' }
    ];
  }

  function presetItems(profiles, labels, customProfiles, catalog) {
    if (Array.isArray(catalog) && catalog.length) {
      var catalogSeen = {};
      return catalog.reduce(function (items, row) {
        row = row || {};
        var id = String(row.id || row.preset_id || row.presetId || '');
        if (!id || catalogSeen[id]) return items;
        catalogSeen[id] = true;
        var builtin = row.builtin === true || row.kind === 'builtin' || row.readonly === true;
        items.push({
          id: id,
          presetId: id,
          name: String(row.display_name || row.name || id),
          displayName: String(row.display_name || row.name || id),
          width: Number(row.width) || profileWidth(row.max_size),
          height: Number(row.height) || profileHeight(row.max_size),
          fps: presetFps(row.fps || row.max_fps),
          bitrate: row.bitrate_mbps != null ? Number(row.bitrate_mbps) : bpsToMbps(row.video_bit_rate),
          builtin: builtin,
          readonly: row.readonly === true,
          system: builtin,
          editable: row.editable !== false,
          fullscreenOnly: row.fullscreen_only === true,
          projectionAllowed: row.projection_allowed !== false,
          fullscreenAllowed: row.fullscreen_allowed !== false,
          enabled: row.enabled !== false,
          maxRes: 'none'
        });
        return items;
      }, []);
    }
    var items = [];
    var seen = {};
    var customFingerprints = {};
    Object.keys(profiles || {}).forEach(function (key) {
      var p = profiles[key] || {};
      var builtin = BUILTIN_PRESETS.indexOf(key) >= 0;
      var fingerprint = [p.max_size || '', p.max_fps || '', p.video_bit_rate || '', p.label || ''].join('|');
      if (!builtin && customFingerprints[fingerprint]) return;
      if (!builtin) customFingerprints[fingerprint] = true;
      var label = (labels || {})[key] || key;
      seen[key] = true;
      items.push({
        id: key,
        presetId: key,
        name: label,
        displayName: label,
        width: profileWidth(p.max_size),
        height: profileHeight(p.max_size),
        fps: presetFps(p.max_fps),
        bitrate: bpsToMbps(p.video_bit_rate),
        builtin: builtin,
        readonly: builtin,
        system: builtin,
        maxRes: 'none'
      });
    });
    Object.keys(customProfiles || {}).forEach(function (key) {
      // /api/video/preferences already includes custom profiles in `profiles`.
      // Admin responses also expose them under `custom_profiles`; only append
      // entries that were not present in the primary profile map.
      if (seen[key]) return;
      var p = customProfiles[key] || {};
      items.push({
        id: key,
        presetId: key,
        name: p.label || (labels || {})[key] || key,
        displayName: p.label || (labels || {})[key] || key,
        width: profileWidth(p.max_size),
        height: profileHeight(p.max_size),
        fps: presetFps(p.max_fps),
        bitrate: bpsToMbps(p.video_bit_rate),
        builtin: false,
        readonly: false,
        system: false,
        maxRes: 'none'
      });
    });
    return items;
  }

  function buildQualityPayload(prefs, admin) {
    var defaults = prefs.defaults || prefs.effective || {};
    var effective = prefs.effective || prefs.preferences || defaults;
    var emergencyPreset = prefs.emergency_preset || prefs.emergencyPreset || (admin && (admin.emergency_preset || admin.emergencyPreset)) || null;
    var usingEmergency = prefs.using_emergency_preset === true
      || prefs.usingEmergencyPreset === true
      || String(defaults.profile || '').toLowerCase() === 'emergency'
      || String(effective.profile || '').toLowerCase() === 'emergency';
    var profiles = prefs.profiles || {};
    var labels = prefs.profile_labels || {};
    var custom = (admin && admin.custom_profiles) || {};
    var adminSettings = (admin && admin.settings) || {};
    var viewerStop = normalizedViewerStopSettings(Object.assign({}, adminSettings, prefs));
    adoptViewerStopSettings(viewerStop);
    var defaultPreset = prefs.default_preset_id || prefs.default_preset || (admin && (admin.default_preset_id || admin.default_preset)) || '';
    var maxSize = Number(effective.max_size) || 1280;
    var fps = Number(effective.max_fps) || 30;
    var enabledModes = prefs.enabled_stream_modes || (admin && admin.enabled_stream_modes) || ['raw'];
    if (!Array.isArray(enabledModes)) {
      enabledModes = String(enabledModes || 'raw').split(',').map(function (mode) { return mode.trim(); }).filter(Boolean);
    }
    var rawV2Enabled = enabledModes.indexOf('raw') >= 0;
    var protocolEnabled = enabledModes.indexOf('protocol') >= 0;
    var legacyEnabled = enabledModes.indexOf('legacy') >= 0;
    var selected = effective.profile || '';
    // Emergency is a runtime-only fallback and must never look like a
    // selectable preset in the management editor.
    if (selected === 'custom' || selected === 'auto' || String(selected).toLowerCase() === 'emergency') selected = '';
    var sessionMinutes = parseInt(adminSettings.max_session_minutes, 10);
    if (isNaN(sessionMinutes) || sessionMinutes < 0) sessionMinutes = 0;
    // 显示单位：整小时用小时档，其余用分钟档，保证回显与保存往返一致。
    var sessionValue = sessionMinutes;
    var sessionUnit = 'min';
    if (sessionMinutes > 0 && sessionMinutes % 60 === 0) {
      sessionValue = sessionMinutes / 60;
      sessionUnit = 'h';
    }
    var config = {
      resMode: resModeOf(maxSize),
      customW: profileWidth(maxSize),
      customH: profileHeight(maxSize),
      fps: fps,
      bitrate: bpsToMbps(effective.video_bit_rate),
      rawV2: rawV2Enabled,
      protoAvail: protocolEnabled,
      legacyAvail: legacyEnabled,
      defaultMode: streamModeToPage(effective.scrcpy_stream_mode || 'raw'),
      fullscreenQuality: prefs.fullscreen_profile || '',
      defaultPreset: defaultPreset,
      unwatched_seconds: viewerStop.unwatched_seconds,
      viewer_focus_enabled: viewerStop.viewer_focus_enabled,
      viewer_focus_grace_seconds: viewerStop.viewer_focus_grace_seconds,
      viewer_focus_timeout_seconds: viewerStop.viewer_focus_timeout_seconds,
      viewer_focus_reset_seconds: viewerStop.viewer_focus_reset_seconds,
      viewer_idle_minutes: viewerStop.viewer_idle_minutes,
      control_idle_minutes: viewerStop.control_idle_minutes,
      viewer_warning_seconds: viewerStop.viewer_warning_seconds,
      viewer_grid_idle_enabled: viewerStop.viewer_grid_idle_enabled,
      viewer_control_renew_enabled: viewerStop.viewer_control_renew_enabled,
      disconnect_seconds: viewerStop.disconnect_seconds,
      sessionLimitH: String(sessionValue),
      sessionLimitUnit: sessionUnit,
      viewerHiddenStopEnabled: viewerStop.viewer_hidden_stop_enabled,
      viewerHiddenStopMin: viewerStop.viewer_hidden_stop_minutes,
      viewerBlurStopEnabled: viewerStop.viewer_blur_stop_enabled,
      viewerBlurStopMin: viewerStop.viewer_blur_stop_minutes,
      viewerStopSettingsSynced: false
    };
    var catalog = prefs.preset_catalog || (admin && admin.preset_catalog) || null;
    var items = presetItems(profiles, labels, custom, catalog);
    var configuredSelected = prefs.selected_preset_id || prefs.selectedPresetId || (admin && admin.selected_preset_id) || '';
    if (configuredSelected && items.some(function (item) { return item.id === String(configuredSelected); })) selected = String(configuredSelected);
    var selectedItem = items.filter(function (item) { return item.id === selected; })[0];
    if (selectedItem) {
      config.resMode = String(selectedItem.width) + 'x' + String(selectedItem.height);
      config.customW = selectedItem.width;
      config.customH = selectedItem.height;
      config.fps = selectedItem.fps;
      config.bitrate = selectedItem.bitrate;
    }
    return {
      limits: prefs.limits || (admin && admin.limits) || {},
      presets: { items: items },
      builtinPresets: items.filter(function (p) { return p.builtin; }),
      customPresets: items.filter(function (p) { return !p.builtin; }),
      config: config,
      settings: config,
      params: config,
      selectedPresetId: selected,
      presetId: selected,
      rawV2: rawV2Enabled,
      protoAvail: protocolEnabled,
      legacyAvail: legacyEnabled,
      defaultMode: streamModeToPage(effective.scrcpy_stream_mode || 'raw'),
      fullscreenQuality: prefs.fullscreen_profile || '',
      defaultPreset: defaultPreset,
      default_preset: defaultPreset,
      default_preset_id: defaultPreset,
      enabled_presets: Array.isArray(prefs.enabled_presets) ? prefs.enabled_presets.slice() : BUILTIN_PRESETS.slice(),
      bandwidth_preset: prefs.bandwidth_preset || '',
      bandwidth_profile: prefs.bandwidth_profile || null,
      bandwidth_profile_id: prefs.bandwidth_profile_id || '',
      max_size_limit: Number(prefs.max_size_limit || 1920),
      viewer_hidden_stop_enabled: viewerStop.viewer_hidden_stop_enabled,
      viewer_hidden_stop_minutes: viewerStop.viewer_hidden_stop_minutes,
      viewer_blur_stop_enabled: viewerStop.viewer_blur_stop_enabled,
      viewer_blur_stop_minutes: viewerStop.viewer_blur_stop_minutes,
      viewer_stop_settings_synced: viewerStop.viewer_stop_settings_synced,
      bandwidth_presets: (admin && Array.isArray(admin.bandwidth_presets)) ? admin.bandwidth_presets : bandwidthTierDefaults(),
      // 带宽档位对应的内置预设目标值(后端 BANDWIDTH_RECOMMENDATIONS),供保存前的确认框预览。
      bandwidth_recommendations: (admin && admin.bandwidth_recommendations) ? admin.bandwidth_recommendations : {},
      resolution_cap_options: (admin && Array.isArray(admin.resolution_cap_options)) ? admin.resolution_cap_options : RESOLUTION_CAPS,
      using_emergency_preset: usingEmergency,
      usingEmergencyPreset: usingEmergency,
      emergency_preset: emergencyPreset,
      emergencyPreset: emergencyPreset,
      status: { ok: true, status: 'healthy', mode: effective.scrcpy_stream_mode || 'raw', message: '' }
    };
  }

  /* ---------------- 设备/会话 ---------------- */

  // Group for filters, tri-state availability for controls, precise label for display.
  function deviceConnection(d) {
    var raw = String(d.adb_state || d.state || d.status_label || d.status || 'unknown').trim().toLowerCase();
    function result(status, label) {
      var pending = status === 'connecting' || status === 'unknown';
      return { status: status, online: pending ? null : status === 'online', connectionLabel: label };
    }
    if (d.enabled === false || raw === 'disabled') return result('disabled', '已禁用');
    if (['device', 'connected', 'online', 'ready'].includes(raw)) return result('online', '在线');
    if (['checking', 'connecting'].includes(raw)) return result('connecting', '检查中');
    if (['network_unreachable', 'unreachable', 'timeout'].includes(raw)) return result('offline', '网络不可达');
    if (['disconnected', 'offline', 'missing'].includes(raw)) return result('offline', '离线');
    if (raw === 'unauthorized') return result('check-fail', '等待设备授权');
    if (raw === 'unknown' && !d.last_checked_at && !d.last_error) return result('unknown', '未检查');
    return result('check-fail', '检测失败');
  }
  function lockUsername(sess) {
    var lock = sess && sess.control_lock;
    return lock && lock.username ? lock.username : '';
  }
  function adaptDevice(d, adminById, liveViewerMap, alasByDevice) {
    var sess = d.session || null;
    var admin = adminById ? (adminById[d.id] || adminById[d.device_id] || null) : null;
    var lockUser = lockUsername(sess);
    var latency = d.latency_ms;
    var adb = (admin && (admin.address || admin.adb)) || d.address || d.adb || '';
    var publicId = d.public_id || d.id || d.device_id;
    var alasBinding = alasByDevice && (alasByDevice[publicId] || alasByDevice[d.id] || alasByDevice[d.device_id]);
    var video = sess && sess.video ? sess.video : null;
    var quality = adaptQuality(video);
    var watchSessions = [];
    var liveViewers = liveViewerMap && (liveViewerMap[d.id] || liveViewerMap[d.device_id]) || [];
    if (liveViewers.length) {
      watchSessions = liveViewers.map(function (viewer) {
        return {
          role: viewer.has_control ? 'control' : 'watch',
          name: viewer.username || '—',
          client: viewer.client_id || '—',
          since: fmtTs(viewer.connected_at),
          latency: latency,
          drops: Number(viewer.drops || 0)
        };
      });
    }
    if (sess && !liveViewers.length) {
      var clients = Number(sess.clients) || 0;
      if (lockUser) {
        watchSessions.push({ role: 'control', name: lockUser, client: '—', since: fmtTs(sess.control_lock.acquired_at), latency: latency });
      }
      var watchers = Math.max(0, clients - (lockUser ? 1 : 0));
      for (var i = 0; i < watchers; i++) {
        watchSessions.push({ role: 'watch', name: '观看端 ' + (i + 1), client: '—', since: '—', latency: latency });
      }
    }
    var out = {
      id: d.id,
      device_id: d.device_id || d.id,
      name: d.name || d.display_name || 'Device',
      displayName: d.display_name || d.name,
      enabled: d.enabled !== false,
      ...deviceConnection(d),
      rtcAvailable: d.rtc_available === true,
      adb: adb,
      codec: (admin && admin.codec) || d.codec || null,
      address: adb,
      latency: latency,
      heartbeat: fmtTs(d.last_seen_at || d.last_checked_at),
      viewers: sess ? (Number(sess.clients) || 0) : 0,
      viewerCount: sess ? (Number(sess.clients) || 0) : 0,
      controller: lockUser || null,
      controllerName: lockUser || null,
      streaming: !!(sess && sess.running),
      mirroring: !!(sess && sess.running),
      permission: d.can_view !== false,
      noPermission: d.can_view === false,
      sessions: watchSessions,
      quality: quality,
      alasCfg: alasBinding ? alasBinding.config_name : null,
      alasConfig: alasBinding ? alasBinding.config_name : null,
      alasStatus: alasBinding ? '已关联' : '未加载',
      lastError: admin ? (admin.last_error || '') : String(d.last_error || ''),
      lastOfflineReason: null,
      // 控制权限与 ADB 细节在无 admin 映射时也带上（仪表盘的设备行要用）：
      // 只读设备与离线原因原本在快照路径上会被丢掉。
      canControl: d.can_control !== false,
      viewOnly: d.can_control === false,
      adbDetail: admin ? (admin.adb_detail || '') : String(d.adb_detail || '')
    };
    if (admin) {
      out.internalId = admin.id;
    }
    return out;
  }

  function mergeDevicePayload(payload, adminResults) {
      payload = payload || {};
      adminResults = adminResults || [];
      var hasSnakeVisibility = Object.prototype.hasOwnProperty.call(payload, 'workbench_alas_visible');
      var hasCamelVisibility = Object.prototype.hasOwnProperty.call(payload, 'workbenchAlasVisible');
      if (hasSnakeVisibility || hasCamelVisibility) {
        var rawVisibility = hasSnakeVisibility ? payload.workbench_alas_visible : payload.workbenchAlasVisible;
        var nextVisibility = settingBoolean(rawVisibility, true);
        if (nextVisibility !== state.workbenchAlasVisible) {
          state.workbenchAlasVisible = nextVisibility;
          try {
            window.dispatchEvent(new CustomEvent('scrcpygate:workbench-alas-visibility', {
              detail: { visible: state.workbenchAlasVisible }
            }));
          } catch (error) {}
        }
      }
      try {
        state.alasEnabled = payload.alas_enabled !== false;
        window.dispatchEvent(new CustomEvent('scrcpygate:workbench-alas-availability', {
          detail: { enabled: state.alasEnabled }
        }));
      } catch (error) {}
      var devices = payload.devices || [];
      var sessions = payload.sessions || {};
      var hasSnakeFeatures = Object.prototype.hasOwnProperty.call(payload, 'workbench_features');
      var hasCamelFeatures = Object.prototype.hasOwnProperty.call(payload, 'workbenchFeatures');
      var hasSnakeLayout = Object.prototype.hasOwnProperty.call(payload, 'workbench_layout');
      var hasCamelLayout = Object.prototype.hasOwnProperty.call(payload, 'workbenchLayout');
      if (hasSnakeFeatures || hasCamelFeatures || hasSnakeLayout || hasCamelLayout) {
        var nextFeatures = state.workbenchFeatures;
        if (hasSnakeFeatures || hasCamelFeatures) {
          var rawFeatures = hasSnakeFeatures ? payload.workbench_features : payload.workbenchFeatures;
          nextFeatures = workbenchFeatureFlags(rawFeatures);
        }
        var nextLayout = state.workbenchLayout;
        if (hasSnakeLayout || hasCamelLayout) {
          var rawLayout = hasSnakeLayout ? payload.workbench_layout : payload.workbenchLayout;
          nextLayout = workbenchMenuLayout(rawLayout);
        }
        if (!sameFeatureFlags(nextFeatures, state.workbenchFeatures) || !sameWorkbenchLayout(nextLayout, state.workbenchLayout)) {
          state.workbenchFeatures = nextFeatures;
          state.workbenchLayout = nextLayout;
          try {
            window.dispatchEvent(new CustomEvent('scrcpygate:workbench-features', {
              detail: { features: state.workbenchFeatures, layout: state.workbenchLayout }
            }));
          } catch (error) {}
        }
      }
      var adminList = (adminResults[0] && adminResults[0].devices) || [];
      var alasAssignments = (adminResults[2] && (adminResults[2].assignments || adminResults[2].bindings)) || [];
      var liveViewerMap = {};
      ((adminResults[1] && (adminResults[1].sessions || adminResults[1].items)) || []).forEach(function (viewer) {
        var key = String(viewer.device_id || '');
        if (!key) return;
        if (!liveViewerMap[key]) liveViewerMap[key] = [];
        liveViewerMap[key].push(viewer);
      });
      var adminById = {};
      var refMap = {};
      adminList.forEach(function (ad) {
        var internalId = ad.id || ad.device_id;
        var publicId = ad.public_id || internalId;
        adminById[internalId] = ad;
        adminById[publicId] = ad;
        var ref = {
          publicId: publicId,
          internalId: internalId,
          address: ad.address || ad.adb || '',
          name: ad.name || ad.display_name || ''
        };
        refMap[internalId] = ref;
        refMap[publicId] = ref;
      });
      var alasByDevice = {};
      alasAssignments.forEach(function (binding) {
        var key = String(binding.device_id || '');
        if (!key || alasByDevice[key]) return;
        alasByDevice[key] = binding;
      });
      state.adminDeviceCache = adminList;
      var list = devices.map(function (d) {
        var merged = Object.assign({}, d, { session: sessions[d.id] || sessions[d.device_id] || null });
        return adaptDevice(merged, adminById, liveViewerMap, alasByDevice);
      });
      var nameMap = {};
      list.forEach(function (adapted) {
        var ref = refMap[adapted.id] || refMap[adapted.device_id];
        if (!adapted.name || !ref || nameMap[adapted.name]) return;
        nameMap[adapted.name] = ref;
      });
      state.deviceNameMap = nameMap;
      state.deviceRefMap = refMap;
      state.publicDevices = list;
      state.publicDevicesStale = false;
      state.publicDevicesStaleAt = 0;
      return list;
  }

  function fetchDevicesEnriched(baseOnly, options) {
    // One snapshot is the normal path. The old three-request enrichment remains
    // a compatibility fallback only for older deployments that return 404/405.
    var current = window.ScrcpyGateSession && window.ScrcpyGateSession.current && window.ScrcpyGateSession.current();
    var knownRole = state.userRole || (current && (current.roleKey === 'admin' || current.role === '管理员' || current.isAdmin === true ? 'admin' : 'user'));
    options = options || {};
    function readDevices(path) {
      return apiRequest(path, { cache: options.cache, force: options.force });
    }
    var snapshot = readDevices('/api/workbench/snapshot').then(function (payload) {
      // The snapshot is authoritative on a cold load. Reading the session
      // cache before it resolves used to hide the admin supplement on the
      // first render and then force a second refresh to recover it.
      var snapshotUser = payload && payload.user || {};
      var snapshotRole = snapshotUser.role === 'admin' || snapshotUser.is_admin === true ? 'admin' : 'user';
      state.userRole = snapshotRole;
      var adminResults = snapshotRole === 'admin' ? [
        { devices: payload.admin_devices || [] },
        { sessions: payload.admin_sessions || [] },
        { assignments: payload.alas_assignments || [] }
      ] : [{ devices: [] }, { sessions: [] }, { assignments: [] }];
      return mergeDevicePayload(payload, adminResults);
    });
    return snapshot.catch(function (error) {
      var status = httpStatus(error);
      if (status === 429 || status === 444 || (error && (error.code === 'EDGE_CHALLENGE' || error.code === 'WAF_BLOCKED'))) {
        // A gateway rejection must not fan out into more requests. Keep the
        // last-shaped public device list and let the next bounded refresh retry.
        state.publicDevicesStale = true;
        state.publicDevicesStaleAt = Date.now();
        return Promise.resolve(state.publicDevices.slice());
      }
      if (status && status !== 404 && status !== 405) throw error;
      var emptyAdminSupplement = function () { return [{ devices: [] }, { sessions: [] }, { assignments: [] }]; };
      var loadAdminSupplement = function () {
        return Promise.all([
          readDevices('/api/admin/devices').catch(function () { return { devices: [] }; }),
          readDevices('/api/admin/sessions').catch(function () { return { sessions: [] }; }),
          readDevices('/api/admin/alas/permissions').catch(function () { return { assignments: [] }; })
        ]);
      };
      var adminSupplement = function () {
        if (baseOnly || knownRole === 'user') return Promise.resolve(emptyAdminSupplement());
        if (knownRole === 'admin') return loadAdminSupplement();
        return apiGet('/api/me').then(function (me) {
          var user = me && me.user || {};
          state.userRole = user.role === 'admin' ? 'admin' : 'user';
          return state.userRole === 'admin' ? loadAdminSupplement() : emptyAdminSupplement();
        }).catch(function () { return emptyAdminSupplement(); });
      };
      return Promise.all([readDevices('/api/devices'), adminSupplement()]).then(function (results) {
        return mergeDevicePayload(results[0], results[1]);
      });
    });
  }

  /* ---------------- 用户 ---------------- */

  function userStatusOf(u) {
    // 先按服务端 expiration_state 判定：到期账户的 is_active 也是 false，
    // 若先看 is_active，已到期会被误标成「已停用」（剩余天数胶囊也会从「已到期」变成「0 天」）。
    if (u.expiration_state === 'disabled') return 'disabled';
    if (u.expiration_state === 'expired') return 'expired';
    if (u.expiration_state === 'expiring') return 'expiring';
    if (u.is_active === false) return 'disabled';
    return 'normal';
  }

  /* ---------------- 日志 ---------------- */

  function adaptAuditList(payload) {
    // 兼容后端按时间正序返回单页的历史契约；界面与游标追加统一保持最新事件优先。
    payload = payload && typeof payload === 'object' ? payload : {};
    var serverLogs = (payload.logs || []).slice().reverse();
    if (!serverLogs.length && Array.isArray(payload.audits)) serverLogs = payload.audits.slice().reverse();
    if (!serverLogs.length && Array.isArray(payload.items)) serverLogs = payload.items.slice().reverse();
    var pageInfo = payload.page || payload.pagination || {};
    var summary = payload.summary || {};
    var filtered = serverLogs.map(adaptAuditRecord);
    var actors = {};
    filtered.forEach(function (a) {
      if (a.operator && !actors[a.operator]) actors[a.operator] = { id: a.operator, username: a.operator };
    });
    return {
      audits: filtered,
      logs: filtered,
      total: pageInfo.total,
      totalAll: summary.total != null ? summary.total : filtered.length,
      auditTotal: summary.total != null ? summary.total : filtered.length,
      abnormalCount: summary.high_risk != null ? summary.high_risk : undefined,
      summary: summary,
      byOutcome: summary.by_outcome || {},
      bySeverity: summary.by_severity || {},
      hasMore: !!pageInfo.has_more,
      nextCursor: pageInfo.next_cursor,
      facets: payload.facets || { actors: Object.keys(actors).map(function (k) { return actors[k]; }) },
      updatedAt: new Date().toLocaleString()
    };
  }

  function adaptRuntimeLogs(payload, query, offset, limit) {
    var entries = payload.entries || [];
    var meta = payload.meta || {};
    var bounds = timeRangeBounds(query.timeRange, query.from, query.to);
    var filtered = entries.slice().reverse()
      .map(adaptRuntimeEntry)
      .filter(function (e) {
        if (!withinTimeBounds(e.timestamp, bounds)) return false;
        if (query.q && !hasText(e.summary + ' ' + e.raw + ' ' + e.source, query.q)) return false;
        if (query.severity && query.severity !== 'all' && e.level !== normalizeLogLevel(query.severity)) return false;
        if (query.source && query.source !== 'all' && e.source !== query.source) return false;
        if (query.device && query.device !== 'all' && String(e.device) !== String(query.device)) return false;
        if (query.user && query.user !== 'all' && String(e.user) !== String(query.user)) return false;
        return true;
      });
    var slice = filtered.slice(offset || 0, (offset || 0) + (limit || 40));
    var devices = {};
    var users = {};
    filtered.forEach(function (e) {
      if (e.deviceId && e.deviceId !== 'none' && !devices[e.deviceId]) devices[e.deviceId] = { id: e.deviceId, name: e.deviceLabel };
      if (e.userId && e.userId !== 'none' && !users[e.userId]) users[e.userId] = { id: e.userId, username: e.userLabel };
    });
    var serverFacets = meta.facets || payload.facets || {};
    function mergeFacet(local, remote, labelKey) {
      var merged = {};
      (remote || []).forEach(function (item) {
        if (!item || item.id == null) return;
        var id = String(item.id);
        merged[id] = { id: id, count: Number(item.count) || 0 };
        merged[id][labelKey] = item[labelKey] || item.name || item.username || id;
      });
      (local || []).forEach(function (item) {
        if (!item || item.id == null) return;
        var id = String(item.id);
        if (!merged[id]) merged[id] = item;
      });
      return Object.keys(merged).map(function (key) { return merged[key]; });
    }
    return {
      logs: slice,
      matched: filtered,
      fileId: meta.file_id,
      nextEnd: meta.next_end,
      total: filtered.length,
      totalAll: meta.returned_entries != null ? meta.returned_entries : filtered.length,
      logsTotal: meta.returned_entries != null ? meta.returned_entries : filtered.length,
      hasMore: (offset || 0) + slice.length < filtered.length,
      facets: {
        devices: mergeFacet(Object.keys(devices).map(function (k) { return devices[k]; }), serverFacets.devices, 'name'),
        users: mergeFacet(Object.keys(users).map(function (k) { return users[k]; }), serverFacets.users, 'username'),
        loggers: serverFacets.loggers || [],
        events: serverFacets.events || []
      },
      updatedAt: new Date().toLocaleString()
    };
  }

  /* ---------------- ALAS ---------------- */

  function settingBoolean(value, fallback) {
    if (value === undefined || value === null) return fallback !== false;
    if (typeof value === 'string') {
      var normalized = value.trim().toLowerCase();
      if (!normalized) return false;
      return ['false', '0', 'off', 'no', 'disabled'].indexOf(normalized) < 0;
    }
    return value !== false && value !== 0;
  }

  // 投屏管理下发的工作台功能开关：只接受布尔值，未知键忽略，
  // 缺失键一律视为启用（后端同样是「缺省即启用」）。
  function workbenchFeatureFlags(raw) {
    if (!raw || typeof raw !== 'object') return {};
    var flags = {};
    Object.keys(raw).forEach(function (key) {
      var value = raw[key];
      if (typeof value === 'boolean') flags[key] = value;
      else if (typeof value === 'string' || typeof value === 'number') flags[key] = settingBoolean(value, true);
    });
    return flags;
  }

  function sameFeatureFlags(a, b) {
    var left = a || {};
    var right = b || {};
    var leftKeys = Object.keys(left);
    var rightKeys = Object.keys(right);
    if (leftKeys.length !== rightKeys.length) return false;
    for (var i = 0; i < leftKeys.length; i += 1) {
      if (left[leftKeys[i]] !== right[leftKeys[i]]) return false;
    }
    return true;
  }

  // 底部菜单编排（一级 / 二级 + 顺序）：只接受字符串数组，未知形状视为未下发。
  function workbenchMenuLayout(raw) {
    if (!raw || typeof raw !== 'object') return null;
    var toList = function (value) {
      if (!Array.isArray(value)) return [];
      return value.map(function (item) { return String(item == null ? '' : item).trim(); })
        .filter(function (item) { return !!item; });
    };
    return { level1: toList(raw.level1), level2: toList(raw.level2) };
  }

  function sameWorkbenchLayout(a, b) {
    if (!a || !b) return a === b;
    return JSON.stringify(a.level1 || []) === JSON.stringify(b.level1 || [])
      && JSON.stringify(a.level2 || []) === JSON.stringify(b.level2 || []);
  }

  function normalizedViewerStopSettings(payload) {
    var source = payload && payload.data && typeof payload.data === 'object' ? payload.data : (payload || {});
    var value = function (key, fallback) {
      return source[key] === undefined || source[key] === null ? fallback : source[key];
    };
    var boolValue = function (raw, fallback) {
      if (raw === true || raw === false) return raw;
      var text = String(raw == null ? '' : raw).trim().toLowerCase();
      if (text === 'true' || text === '1' || text === 'yes' || text === 'on') return true;
      if (text === 'false' || text === '0' || text === 'no' || text === 'off') return false;
      return fallback;
    };
    var minutesValue = function (raw, fallback) {
      var minutes = Number(raw);
      return isFinite(minutes) && Math.floor(minutes) === minutes && minutes >= 5 && minutes <= 10
        ? minutes : fallback;
    };
    var settings = {
      viewer_focus_enabled: boolValue(value('viewer_focus_enabled', false), false),
      viewer_focus_grace_seconds: Number(value('viewer_focus_grace_seconds', 30)),
      viewer_focus_timeout_seconds: Number(value('viewer_focus_timeout_seconds', 300)),
      viewer_focus_reset_seconds: Number(value('viewer_focus_reset_seconds', 10)),
      viewer_idle_minutes: Number(value('viewer_idle_minutes', 0)),
      control_idle_minutes: Number(value('control_idle_minutes', 0)),
      viewer_warning_seconds: Number(value('viewer_warning_seconds', 60)),
      viewer_grid_idle_enabled: boolValue(value('viewer_grid_idle_enabled', true), true),
      viewer_control_renew_enabled: boolValue(value('viewer_control_renew_enabled', true), true),
      disconnect_seconds: Number(value('disconnect_seconds', 15)),
      unwatched_seconds: Number(value('unwatched_seconds', 30)),
      viewer_hidden_stop_enabled: boolValue(value('viewer_hidden_stop_enabled', VIEWER_STOP_DEFAULTS.viewer_hidden_stop_enabled), true),
      viewer_hidden_stop_minutes: minutesValue(value('viewer_hidden_stop_minutes', VIEWER_STOP_DEFAULTS.viewer_hidden_stop_minutes), 5),
      viewer_blur_stop_enabled: boolValue(value('viewer_blur_stop_enabled', VIEWER_STOP_DEFAULTS.viewer_blur_stop_enabled), false),
      viewer_blur_stop_minutes: minutesValue(value('viewer_blur_stop_minutes', VIEWER_STOP_DEFAULTS.viewer_blur_stop_minutes), 5),
      viewer_stop_settings_synced: boolValue(value('viewer_stop_settings_synced', VIEWER_STOP_DEFAULTS.viewer_stop_settings_synced), false)
    };
    if (settings.viewer_stop_settings_synced) {
      settings.viewer_blur_stop_enabled = settings.viewer_hidden_stop_enabled;
      settings.viewer_blur_stop_minutes = settings.viewer_hidden_stop_minutes;
    }
    return settings;
  }

  function adoptViewerStopSettings(payload) {
    if (!payload || typeof payload !== 'object') return;
    var source = payload.viewer_hidden_stop_enabled !== undefined
      ? payload
      : (payload.preferences || payload.settings || payload.data || null);
    if (!source || source.viewer_hidden_stop_enabled === undefined) return;
    state.viewerStopSettings = normalizedViewerStopSettings(source);
    if (state.watchActive && window.ViewerPolicy) window.ViewerPolicy.update(state.viewerStopSettings);
  }

  /* 本浏览器的稳定设备标识（用户要求：同一台设备进出记录时 id 不要变）。
     连接级的 client_id 每次握手都会变，做不了「是不是同一台设备」的判断；
     这个 id 只存在本机 localStorage，登录、投屏、投屏记录都带上它。 */
  var BROWSER_ID_KEY = 'scrcpygate-device-id';

  function browserDeviceId() {
    if (state.browserDeviceId) return state.browserDeviceId;
    var value = '';
    try { value = String(window.localStorage.getItem(BROWSER_ID_KEY) || ''); } catch (e) { value = ''; }
    if (!/^b-[0-9a-z]{8,32}$/.test(value)) {
      var random = '';
      try {
        var bytes = new Uint8Array(8);
        if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
        else for (var i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
        for (var j = 0; j < bytes.length; j++) random += ('0' + bytes[j].toString(16)).slice(-2);
      } catch (e) {
        random = String(Date.now().toString(16)) + Math.random().toString(16).slice(2, 10);
      }
      value = 'b-' + random.slice(0, 16);
      try { window.localStorage.setItem(BROWSER_ID_KEY, value); } catch (e) {}
    }
    state.browserDeviceId = value;
    return value;
  }

  /* ---------------- 动态端点分发 ---------------- */

  function handlerSessionCurrent() {
    return apiGet('/api/me').then(function (payload) {
      var user = payload.user || {};
      state.userRole = user.role === 'admin' ? 'admin' : 'user';
      var adapted = Object.assign({}, user, {
        roleKey: state.userRole,
        isAdmin: user.is_admin === true || user.role === 'admin',
        roleLabel: user.role === 'admin' ? '管理员' : '普通用户',
        displayName: user.username,
        name: user.username,
        email: user.username,
        handle: user.username,
        expiresAt: dateStr(user.expires_at),
        // The API stores login times as Unix seconds. Keep the session
        // contract display-ready so the account drawer does not expose the
        // raw epoch value to users.
        lastLoginAt: user.last_login_at ? fmtTs(user.last_login_at) : null,
        lastLoginIp: user.last_login_ip || '',
        lastLoginClient: ''
      });
      updateCsrfMeta(payload.csrf_token);
      return { user: adapted, csrf_token: payload.csrf_token };
    });
  }

  function handlerDevicesList(opts) {
    var query = (opts && opts.query) || {};
    return fetchDevicesEnriched(query.permission === 'watch', opts).then(function (list) {
      if (query.permission === 'watch') {
        list = list.filter(function (d) { return d.permission !== false; });
      }
      return {
        items: list,
        devices: list,
        sessions: list.filter(function (d) { return d.streaming; }),
        stale: state.publicDevicesStale === true,
        stale_at: state.publicDevicesStaleAt || null
      };
    });
  }

  function dashboardAlasRefs(item) {
    if (window.ScrcpyGateDashboardState && typeof window.ScrcpyGateDashboardState.refs === 'function') {
      return window.ScrcpyGateDashboardState.refs(item);
    }
    var values = item ? [
      item.public_id, item.publicId, item.public_device_id, item.publicDeviceId,
      item.device_id, item.deviceId, item.id, item.internal_id, item.internalId
    ] : [];
    var refs = [];
    values.forEach(function (value) {
      var ref = String(value || '').trim();
      if (ref && refs.indexOf(ref) < 0) refs.push(ref);
    });
    return refs;
  }

  function dashboardAlasFalse(value) {
    if (window.ScrcpyGateDashboardState && typeof window.ScrcpyGateDashboardState.falseValue === 'function') {
      return window.ScrcpyGateDashboardState.falseValue(value);
    }
    return value === false || value === 0 || value === '0' || String(value || '').toLowerCase() === 'false';
  }

  function dashboardAlasEntry(item, binding, user) {
    if (window.ScrcpyGateDashboardState && typeof window.ScrcpyGateDashboardState.entry === 'function') {
      return window.ScrcpyGateDashboardState.entry(item, binding, user);
    }
    var userState = String(user && (user.expiration_state || user.status || '') || '').toLowerCase();
    var userInactive = !!user && (
      dashboardAlasFalse(user.enabled) || dashboardAlasFalse(user.is_active) || dashboardAlasFalse(user.isActive) ||
      userState === 'disabled' || userState === 'expired' || userState === 'inactive'
    );
    if (userInactive) {
      var inactiveCode = userState === 'expired' ? 'expired' : 'disabled';
      return { code: inactiveCode, label: inactiveCode === 'expired' ? '已到期' : '已停用', tone: 'none', error: false };
    }
    var raw = String(item && (item.status || item.state || item.status_label || item.statusLabel) || 'unknown').trim().toLowerCase();
    var aliases = {
      '运行中': 'running', '在线': 'connected', '已连接': 'connected',
      '已停止': 'stopped', '已停用': 'disabled', '已到期': 'expired',
      '未配置': 'unconfigured', '未检查': 'unknown', '异常': 'error',
      '不可达': 'unreachable', 'healthy': 'running', 'ok': 'running',
      'failed': 'error', 'failure': 'error'
    };
    raw = aliases[raw] || raw;
    if (raw === 'idle') raw = 'stopped';
    if (raw === 'online') raw = 'connected';
    var errorStates = ['error', 'partial_error', 'partial', 'disconnected', 'unreachable', 'timeout', 'token_missing', 'token_invalid', 'http_error', 'invalid_config'];
    var neutralStates = ['stopped', 'disabled', 'unconfigured', 'unknown', 'expired'];
    if (errorStates.indexOf(raw) >= 0 || (item && item.ok === false && neutralStates.indexOf(raw) < 0)) {
      var errorCode = raw === 'disconnected' || raw === 'unreachable' || raw === 'timeout' ? 'unreachable' : 'error';
      return { code: errorCode, label: errorCode === 'unreachable' ? '不可达' : '异常', tone: 'error', error: true };
    }
    if (raw === 'running') return { code: 'running', label: '运行中', tone: 'ok', error: false };
    if (raw === 'connected') return { code: 'connected', label: '已连接', tone: 'ok', error: false };
    if (raw === 'stopped') return { code: 'stopped', label: '已停止', tone: 'none', error: false };
    if (raw === 'disabled') return { code: 'disabled', label: '已停用', tone: 'none', error: false };
    if (raw === 'expired') return { code: 'expired', label: '已到期', tone: 'none', error: false };
    if (raw === 'unconfigured') return { code: 'unconfigured', label: '未配置', tone: 'none', error: false };
    return { code: 'unknown', label: '未检查', tone: 'none', error: false };
  }

  function dashboardAlasAggregate(entries, fallback) {
    if (window.ScrcpyGateDashboardState && typeof window.ScrcpyGateDashboardState.aggregate === 'function') {
      return window.ScrcpyGateDashboardState.aggregate(entries, fallback);
    }
    var list = (entries || []).filter(function (entry) { return !!entry; });
    if (!list.length) {
      var fallbackCode = String(fallback || 'unknown').toLowerCase();
      if (fallbackCode === 'unbound') return { code: 'unbound', label: '未关联', tone: 'none', error: false };
      return dashboardAlasEntry({ status: fallbackCode }, null, null);
    }
    var errors = list.filter(function (entry) { return entry.error === true || entry.tone === 'error'; });
    if (errors.length === list.length) {
      var allUnreachable = errors.every(function (entry) { return entry.code === 'unreachable'; });
      return { code: allUnreachable ? 'unreachable' : 'error', label: allUnreachable ? '不可达' : '异常', tone: 'error', error: true };
    }
    if (errors.length) return { code: 'partial_error', label: '部分异常', tone: 'error', error: true };
    if (list.some(function (entry) { return entry.tone === 'ok'; })) {
      return { code: 'running', label: '运行中', tone: 'ok', error: false };
    }
    if (list.every(function (entry) { return entry.code === 'expired'; })) {
      return { code: 'expired', label: '已到期', tone: 'none', error: false };
    }
    if (list.every(function (entry) { return entry.code === 'disabled'; })) {
      return { code: 'disabled', label: '已停用', tone: 'none', error: false };
    }
    if (list.every(function (entry) { return entry.code === 'unconfigured'; })) {
      return { code: 'unconfigured', label: '未配置', tone: 'none', error: false };
    }
    if (list.some(function (entry) { return entry.code === 'unknown'; })) {
      return { code: 'unknown', label: '未检查', tone: 'none', error: false };
    }
    return { code: 'stopped', label: '已停止', tone: 'none', error: false };
  }

  function handlerDashboardOverview(opts) {
    opts = opts || {};
    var query = opts.query || { runtime: '1' };
    return apiRequest('/api/admin/dashboard/snapshot', {
      query: query,
      force: opts.force === true,
      cache: opts.cache
    }).then(function (payload) {
      var sessions = payload.sessions || {};
      var devices = (payload.devices || []).map(function (device) {
        var id = device.id || device.device_id;
        var adapted = adaptDevice(Object.assign({}, device, { session: sessions[id] || device.session || null }), null);
        // The admin snapshot keeps the internal id in `id` and the opaque id in
        // `public_id`; retain both on the adapted row so ALAS bindings can be
        // matched without falling back to a global status.
        adapted.public_id = device.public_id || device.publicId || null;
        adapted.publicId = adapted.public_id;
        return adapted;
      });
      var alas = payload.alas || {};
      var usersByName = {};
      (Array.isArray(payload.users) ? payload.users : []).forEach(function (user) {
        var username = String(user && (user.username || user.user_name) || '').trim();
        if (username) usersByName[username] = user;
      });
      var statusByConfig = Object.create(null);
      var statusItems = Array.isArray(alas.config_statuses) ? alas.config_statuses : [];
      statusItems.forEach(function (item) {
        var config = String(item && (item.config || item.config_name || item.configName) || '').trim();
        if (config) statusByConfig[config] = item;
      });
      var bindingRows = Array.isArray(alas.bindings) && alas.bindings.length ? alas.bindings : alas.assignments;
      var bindings = (Array.isArray(bindingRows) ? bindingRows : []).filter(function (binding) { return !!binding; });
      var bindingByDevice = {};
      var bindingByConfig = {};
      bindings.forEach(function (binding) {
        var config = String(binding.config_name || binding.configName || '').trim();
        if (config && !bindingByConfig[config]) bindingByConfig[config] = binding;
        dashboardAlasRefs(binding).forEach(function (deviceId) {
          if (!bindingByDevice[deviceId]) bindingByDevice[deviceId] = [];
          if (bindingByDevice[deviceId].indexOf(binding) < 0) bindingByDevice[deviceId].push(binding);
        });
      });
      var configNames = [];
      var addConfig = function (value) {
        var config = typeof value === 'object' ? value && (value.config || value.config_name || value.configName || value.name) : value;
        config = String(config || '').trim();
        if (config && configNames.indexOf(config) < 0) configNames.push(config);
      };
      (Array.isArray(alas.configs) ? alas.configs : []).forEach(addConfig);
      bindings.forEach(function (binding) { addConfig(binding.config_name || binding.configName); });
      statusItems.forEach(function (item) { addConfig(item); });
      var summaryEntries = configNames.map(function (config) {
        var binding = bindingByConfig[config];
        var item = statusByConfig[config];
        var owner = binding && binding.username || item && item.username;
        return dashboardAlasEntry(item, binding, usersByName[String(owner || '').trim()]);
      });
      var summaryFallback = configNames.length ? null : (alas.status || (alas.configured ? 'unknown' : 'disabled'));
      var summaryState = dashboardAlasAggregate(summaryEntries, summaryFallback);
      // A catalog-level failure is an independent service problem. Keep it in
      // the card summary without applying it to unrelated device rows.
      if (alas.catalog_error && summaryState.tone !== 'error') {
        summaryState = summaryEntries.length
          ? { code: 'partial_error', label: '部分异常', tone: 'error', error: true }
          : dashboardAlasAggregate([], 'error');
      }
      devices = devices.map(function (device) {
        var deviceBindings = [];
        dashboardAlasRefs(device).forEach(function (deviceId) {
          (bindingByDevice[deviceId] || []).forEach(function (binding) {
            if (deviceBindings.indexOf(binding) < 0) deviceBindings.push(binding);
          });
        });
        var deviceEntries = deviceBindings.map(function (binding) {
          var config = String(binding.config_name || binding.configName || '').trim();
          var item = statusByConfig[config];
          var owner = binding.username || item && item.username;
          return dashboardAlasEntry(item, binding, usersByName[String(owner || '').trim()]);
        });
        var deviceState = dashboardAlasAggregate(deviceEntries, deviceBindings.length ? null : 'unbound');
        var next = Object.assign({}, device);
        next.alasStatus = deviceState.label;
        next.alasStatusCode = deviceState.code;
        next.alasStatusTone = deviceState.tone;
        next.alasConfig = deviceBindings.length ? (deviceBindings[0].config_name || deviceBindings[0].configName || '') : '';
        next.alasConfigs = deviceBindings.map(function (binding) { return binding.config_name || binding.configName || ''; }).filter(Boolean);
        next.alasBinding = deviceBindings.length > 0;
        return next;
      });
      alas = Object.assign({}, alas, {
        dashboard_status: summaryState.code,
        dashboard_label: summaryState.label,
        dashboard_tone: summaryState.tone
      });
      var loggingHealth = payload.logging_health || payload.loggingHealth || {};
      return {
        items: devices,
        devices: devices,
        sessions: devices.filter(function (device) { return device.streaming; }),
        activeSessions: payload.active_sessions || [],
        users: payload.users || [],
        alas: alas,
        alerts: payload.alerts || {},
        attention: Array.isArray(payload.attention) ? payload.attention : [],
        recent_activities: Array.isArray(payload.recent_activities) ? payload.recent_activities : [],
        updated_at: payload.updated_at || null,
        logging_health: loggingHealth,
        loggingHealth: loggingHealth
      };
    });
  }

  function handlerWorkbenchSnapshot(opts) {
    var query = (opts && opts.query) || {};
    return apiGet('/api/workbench/snapshot', query);
  }

  function currentUserIsAdmin() {
    var current = window.ScrcpyGateSession && window.ScrcpyGateSession.current && window.ScrcpyGateSession.current();
    if (current) {
      return current.roleKey === 'admin' || current.role === '管理员' || current.isAdmin === true;
    }
    return state.userRole === 'admin';
  }

  function handlerQualityConfig() {
    // Regular users can read the public preference endpoint.  Calling the
    // admin endpoint speculatively creates a guaranteed 403 and can look like
    // abusive traffic to an upstream WAF, eventually blocking device reads.
    var adminRequest = currentUserIsAdmin()
      ? apiGet('/api/admin/video').catch(function () { return null; })
      : Promise.resolve(null);
    return Promise.all([
      apiGet('/api/video/preferences'),
      adminRequest
    ]).then(function (results) {
      return buildQualityPayload(results[0], results[1]);
    });
  }

  function handlerAdminQualityConfig() {
    return apiGet('/api/admin/video').then(function (admin) {
      var prefs = Object.assign({}, admin || {}, {
        defaults: (admin && admin.defaults) || {},
        effective: (admin && admin.defaults) || {},
        profiles: (admin && admin.profiles) || {},
        profile_labels: (admin && admin.profile_labels) || {},
        enabled_stream_modes: (admin && admin.enabled_stream_modes) || ['raw'],
        fullscreen_profile: (admin && admin.fullscreen_profile) || '',
        enabled_presets: (admin && admin.enabled_presets) || BUILTIN_PRESETS.slice(),
        max_size_limit: (admin && admin.max_size_limit) || 1920,
        bandwidth_preset: (admin && admin.bandwidth_preset) || '',
        bandwidth_profile: (admin && admin.bandwidth_profile) || null,
        bandwidth_profile_id: (admin && admin.bandwidth_profile_id) || '',
      });
      return buildQualityPayload(prefs, admin);
    });
  }

  function parseResMode(body, fallbackMaxSize) {
    var maxSize = fallbackMaxSize;
    var resMode = body.resMode || '';
    if (resMode === 'custom' || body.customChecked) {
      var w = Number(body.customW) || 0;
      var h = Number(body.customH) || 0;
      if (w > 0 || h > 0) maxSize = Math.max(w, h);
    } else {
      var m = String(resMode).match(/(\d+)\s*[x×]\s*(\d+)/i);
      if (m) maxSize = Math.max(Number(m[1]), Number(m[2]));
    }
    if (body.maxRes && !isNaN(Number(body.maxRes))) maxSize = Number(body.maxRes);
    return maxSize;
  }

  function qualityVideoBody(body) {
    body = body || {};
    var maxSize = parseResMode(body, 1280);
    var bitrate = Number(body.bitrate);
    var fps = Number(body.fps);
    var presetId = body.presetId || body.preset_id;
    var videoBody = {
      profile: presetId ? String(presetId) : 'custom',
      max_size: maxSize
    };
    if (!isNaN(bitrate) && bitrate > 0) videoBody.video_bit_rate = Math.round(bitrate * 1000000);
    if (!isNaN(fps) && fps > 0) videoBody.max_fps = Math.round(fps);
    if (body.defaultMode) videoBody.scrcpy_stream_mode = pageModeToServer(body.defaultMode);
    return videoBody;
  }

  function adoptEffectiveQuality(config, effective) {
    if (!config || !effective || typeof effective !== 'object') return config;
    var items = config.presets && Array.isArray(config.presets.items) ? config.presets.items : [];
    var id = String(effective.profile || '');
    var item = items.filter(function (row) { return row && row.id === id; })[0] || null;
    var c = config.config || config.settings || config.params || {};
    var maxSize = Number(effective.max_size) || 1280;
    if (item) {
      c.resMode = String(item.width) + 'x' + String(item.height);
      c.customW = Number(item.width) || maxSize;
      c.customH = Number(item.height) || profileHeight(maxSize);
      c.fps = Number(item.fps) || Number(effective.max_fps) || 30;
      c.bitrate = Number(item.bitrate) || bpsToMbps(effective.video_bit_rate);
      config.selectedPresetId = item.id;
      config.presetId = item.id;
    } else {
      c.resMode = resModeOf(maxSize);
      c.customW = profileWidth(maxSize);
      c.customH = profileHeight(maxSize);
      c.fps = Number(effective.max_fps) || c.fps;
      c.bitrate = bpsToMbps(effective.video_bit_rate) || c.bitrate;
      config.selectedPresetId = '';
      config.presetId = '';
    }
    if (effective.scrcpy_stream_mode) c.defaultMode = streamModeToPage(effective.scrcpy_stream_mode);
    config.config = c;
    config.settings = c;
    config.params = c;
    config.effective = effective;
    return config;
  }

  function handlerMirrorFullscreen(opts) {
    var body = (opts && opts.body) || {};
    var params = (opts && opts.params) || {};
    var deviceId = body.deviceId || body.device_id || params.deviceId || state.deviceId;
    if (!deviceId) return Promise.reject(unsupportedError('请先选择设备'));
    return apiPut('/api/devices/' + encodeURIComponent(deviceId) + '/mirror/settings', {
      fullscreen: body.fullscreen !== false,
      client_id: body.clientId || body.client_id || (state.session && state.session.client_id) || ''
    }).then(function (payload) {
      return requireSuccessful(payload, '全屏画质切换失败') || { ok: true };
    });
  }

  function handlerQualityUpdate(opts) {
    var body = (opts && opts.body) || {};
    var deviceId = body.deviceId || body.device_id || state.deviceId;
    if (!deviceId) return Promise.reject(unsupportedError('请先选择设备'));
    if (!body.presetId) return Promise.reject(unsupportedError('请选择画质预设'));
    var videoBody = { profile: String(body.presetId) };
    if (body.defaultMode) videoBody.scrcpy_stream_mode = pageModeToServer(body.defaultMode);
    videoBody.client_id = body.clientId || body.client_id || (state.session && state.session.client_id) || '';
    return apiPut('/api/devices/' + encodeURIComponent(deviceId) + '/mirror/settings', videoBody)
      .then(function (payload) { return requireSuccessful(payload, '画质应用失败'); })
      .then(function (applied) {
        if (state.deviceId && String(deviceId) !== String(state.deviceId)) return { stale: true };
        return handlerQualityConfig().then(function (config) {
          if (state.deviceId && String(deviceId) !== String(state.deviceId)) return { stale: true };
          adoptEffectiveQuality(config, applied.effective || applied.preferences);
          config.applyResult = applied;
          config.applied = applied;
          config.restarted = !!applied.restarted;
          config.deferred = !!applied.deferred;
          return config;
        });
      });
  }

  function handlerAdminQualityUpdate(opts) {
    var body = (opts && opts.body) || {};
    var adminUpdates = body.presetId === undefined && body.resMode === undefined ? {} : qualityVideoBody(body);
    if (body.presets && typeof body.presets === 'object' && !Array.isArray(body.presets)) {
      adminUpdates.presets = body.presets;
    }
    var uqKeys = ['default_preset', 'default_preset_id', 'video_default_preset', 'enabled_presets', 'bandwidth_preset', 'bandwidth_profile', 'bandwidth_profile_id', 'max_size_limit'];
    uqKeys.forEach(function (k) { if (body[k] !== undefined) adminUpdates[k] = body[k]; });
    ['viewer_focus_enabled', 'viewer_focus_grace_seconds', 'viewer_focus_timeout_seconds', 'viewer_focus_reset_seconds', 'viewer_idle_minutes', 'control_idle_minutes', 'viewer_warning_seconds', 'viewer_grid_idle_enabled', 'viewer_control_renew_enabled', 'disconnect_seconds', 'unwatched_seconds', 'viewer_hidden_stop_enabled', 'viewer_hidden_stop_minutes', 'viewer_blur_stop_enabled', 'viewer_blur_stop_minutes', 'viewer_stop_settings_synced'].forEach(function (k) {
      if (body[k] !== undefined) adminUpdates[k] = body[k];
    });
    if (body.viewerHiddenStopEnabled !== undefined) adminUpdates.viewer_hidden_stop_enabled = body.viewerHiddenStopEnabled;
    if (body.viewerHiddenStopMin !== undefined) adminUpdates.viewer_hidden_stop_minutes = Number(body.viewerHiddenStopMin);
    if (body.viewerBlurStopEnabled !== undefined) adminUpdates.viewer_blur_stop_enabled = body.viewerBlurStopEnabled;
    if (body.viewerBlurStopMin !== undefined) adminUpdates.viewer_blur_stop_minutes = Number(body.viewerBlurStopMin);
    if (body.viewerStopSettingsSynced !== undefined) adminUpdates.viewer_stop_settings_synced = body.viewerStopSettingsSynced;
    if (body.fullscreenQuality !== undefined) adminUpdates.fullscreen_profile = body.fullscreenQuality || '';
    if (body.rawV2 !== undefined || body.protoAvail !== undefined || body.legacyAvail !== undefined) {
      var modes = [];
      if (body.rawV2 !== false) modes.push('raw');
      if (body.protoAvail === true) modes.push('protocol');
      if (body.legacyAvail === true) modes.push('legacy');
      adminUpdates.enabled_stream_modes = modes.length ? modes : ['raw'];
    }
    var hasSession = body.sessionLimitH !== undefined && body.sessionLimitH !== '' && !isNaN(Number(body.sessionLimitH));
    if (hasSession) {
      var sessionVal = Number(body.sessionLimitH);
      adminUpdates.max_session_minutes = body.sessionLimitUnit === 'h' ? Math.round(sessionVal * 60) : Math.round(sessionVal);
    }
    return apiPut('/api/admin/video', adminUpdates)
      .then(function (payload) { return requireSuccessful(payload, '画质设置保存失败'); })
      .then(handlerAdminQualityConfig);
  }

  function handlerQualityPresets(action, opts) {
    var body = (opts && opts.body) || {};
    var params = (opts && opts.params) || {};
    var id = params.id || params.presetId || '';
    var path = '/api/admin/video/presets' + (action === 'create' ? '' : '/' + encodeURIComponent(id));
    var request;
    if (action === 'create') {
      request = apiPost(path, {
        name: body.name,
        width: Number(body.width),
        height: Number(body.height),
        fps: Number(body.fps),
        bitrate: Number(body.bitrate),
        fullscreen_only: body.fullscreen_only === true
      });
    } else if (action === 'update') {
      request = apiPut(path, {
        name: body.name,
        width: Number(body.width),
        height: Number(body.height),
        fps: Number(body.fps),
        bitrate: Number(body.bitrate),
        fullscreen_only: body.fullscreen_only === true
      });
    } else {
      request = apiDelete(path);
    }
    return request.then(function (payload) {
      return requireSuccessful(payload, '画质预设操作失败');
    }).then(function () {
      return handlerAdminQualityConfig();
    });
  }

  function handlerQualityStatus() {
    return apiGet('/api/admin/video/status').then(function (payload) {
      var result = Object.assign({}, payload || {});
      if (result.updatedAt !== undefined) result.updatedAt = fmtTs(result.updatedAt);
      return result;
    });
  }

  function handlerQualityClients() {
    return apiGet('/api/admin/video/status').then(function (payload) {
      var clients = (payload.clients || []).map(function (client) {
        return {
          id: client.client_id,
          name: client.username,
          username: client.username,
          device: client.device_name || client.device_id,
          conn: fmtTs(client.connected_at),
          queue: Number(client.queue_size) || 0,
          bytes: Math.round((Number(client.queue_bytes) || 0) / 1024),
          drop: Number(client.drops) || 0,
          role: client.has_control ? 'control' : 'watch'
        };
      });
      return { clients: clients, items: clients };
    });
  }

  function handlerAdminQualityReset(opts) {
    var params = (opts && opts.params) || {};
    var id = params.id || params.presetId || (opts && opts.body && (opts.body.preset_id || opts.body.presetId));
    if (!id) return Promise.reject(unsupportedError('请选择要恢复的内置预设'));
    return apiPost('/api/admin/video/presets/' + encodeURIComponent(id) + '/reset', {})
      .then(function (payload) { return requireSuccessful(payload, '恢复默认设置失败'); })
      .then(handlerAdminQualityConfig);
  }

  function handlerAdminQualityRestart() {
    return apiPost('/api/admin/video/restart', {}).then(function (payload) {
      return payload || { ok: true, restarted: [], deferred: [], failed: [] };
    });
  }

  function handlerLogsList(opts) {
    var query = (opts && opts.query) || {};
    var limit = Number(query.limit) || 40;
    var offset = Number(query.offset) || 0;
    var serverQuery = { lines: 2000, segment: query.segment || 0 };
    if (query.end) {
      serverQuery.end = query.end;
      serverQuery.identity = query.identity;
    }
    return apiGet('/api/admin/runtime-logs', serverQuery).then(function (payload) {
      return adaptRuntimeLogs(payload, query, offset, limit);
    });
  }

  function auditServerFilters(query) {
    var bounds = timeRangeBounds(query.timeRange, query.from, query.to);
    var filters = {};
    if (bounds.fromTs !== null) filters.from_ts = bounds.fromTs;
    if (bounds.toTs !== null) filters.to_ts = bounds.toTs;
    if (query.q) filters.keyword = query.q;
    if (query.eventType) filters.category = query.eventType;
    if (query.actor && query.actor !== 'all') filters.actor = query.actor;
    if (query.device && query.device !== 'all') filters.device_id = query.device;
    if (query.ip) filters.source_ip = query.ip;
    if (query.target) filters.target = query.target;
    if (query.result && query.result !== 'all') filters.outcome = query.result;
    return filters;
  }

  var auditFacetsRequest = null;
  var auditFacetsAt = 0;
  function fetchAuditFacets() {
    if (!auditFacetsRequest || Date.now() - auditFacetsAt > 60000) {
      auditFacetsAt = Date.now();
      auditFacetsRequest = apiGet('/api/admin/logs/facets').catch(function () {
        auditFacetsRequest = null;
        return null;
      });
    }
    return auditFacetsRequest;
  }

  function handlerLogsAudit(opts) {
    var query = (opts && opts.query) || {};
    var limit = Number(query.limit) || 40;
    var serverQuery = Object.assign({}, query.savedFilters || auditServerFilters(query), { limit: Math.min(200, Math.max(1, limit)) });
    if (query.before !== undefined && query.before !== null && query.before !== '') serverQuery.before = query.before;
    return Promise.all([apiGet('/api/admin/logs', serverQuery), fetchAuditFacets()]).then(function (results) {
      var payload = results[0];
      if (results[1]) payload.facets = results[1];
      var result = adaptAuditList(payload);
      delete serverQuery.limit;
      result.filters = serverQuery;
      if (result.audits.length) result.filters.before = Number(result.audits[0].id) + 1;
      return result;
    });
  }

  function handlerLogsAuditDetail(opts) {
    var params = (opts && opts.params) || {};
    var eventId = params.id || params.eventId;
    if (!eventId) return Promise.reject(new Error('缺少审计事件 ID'));
    return apiGet('/api/admin/logs/' + encodeURIComponent(eventId)).then(function (payload) {
      return { event: adaptAuditRecord((payload && payload.event) || {}) };
    });
  }

  function handlerAdminAlerts(opts) {
    opts = opts || {};
    var query = opts.query || {};
    var includeHandled = query.include_handled === true || query.includeHandled === true;
    return apiGet('/api/admin/alerts', includeHandled ? { include_handled: true } : undefined).then(function (payload) {
      var data = payload || {};
      var raw = Array.isArray(data.alerts) ? data.alerts : (Array.isArray(data.items) ? data.items : []);
      var items = raw.map(adaptAlertRecord);
      return {
        items: items,
        alerts: items,
        pendingCount: Number(data.pending_count != null ? data.pending_count : items.filter(function (item) { return !item.handled; }).length),
        total: Number(data.total != null ? data.total : items.length)
      };
    });
  }

  function handlerAdminAlertResolve(opts) {
    opts = opts || {};
    var params = opts.params || {};
    var eventId = params.id || params.eventId || (opts.body && (opts.body.event_id || opts.body.eventId));
    if (!eventId) return Promise.reject(new Error('缺少告警事件 ID'));
    return apiPost('/api/admin/alerts/' + encodeURIComponent(eventId) + '/resolve', {})
      .then(function (payload) {
        var result = payload || {};
        return Object.assign({}, result, {
          alert: result.alert ? adaptAlertRecord(result.alert) : null,
          pendingCount: Number(result.pending_count != null ? result.pending_count : 0)
        });
      });
  }

  function auditCsvCell(value) {
    if (value && typeof value === 'object') {
      try { value = JSON.stringify(value); } catch (e) { value = String(value); }
    }
    var text = String(value == null ? '' : value);
    if (/^[=+\-@]/.test(text)) text = "'" + text;
    return text;
  }
  function auditCsvEscape(text) {
    if (/[",\r\n]/.test(text)) return '"' + text.replace(/"/g, '""') + '"';
    return text;
  }
  function auditToCsv(events) {
    var cols = ['ts', 'event_id', 'username', 'actor_role', 'action', 'target_type', 'target_id', 'outcome', 'reason', 'severity', 'request_id', 'source_ip', 'detail', 'metadata'];
    var rows = [cols.join(',')];
    (events || []).forEach(function (e) {
      rows.push(cols.map(function (c) { return auditCsvEscape(auditCsvCell(e[c])); }).join(','));
    });
    return '\ufeff' + rows.join('\r\n');
  }

  function handlerLogsExport(opts) {
    var body = (opts && opts.body) || {};
    var filters = body.filters || {};
    if (body.type === 'audit') {
      // 统一走 JSON 分支取回完整事件,再由客户端合成目标格式:
      // 避免 text/csv 附件响应在个别浏览器(headless Chrome)被吞成 204 空响应。
      var reqBody = Object.assign({ format: 'json' }, filters);
      reqBody.all_time = filters.from_ts == null && filters.to_ts == null;
      if ((filters.to_ts != null && filters.from_ts == null) || (filters.from_ts != null && (filters.to_ts || nowTs()) - filters.from_ts > 31 * 86400))
        return Promise.reject(unsupportedError('自定义导出最长 31 天，请缩小范围或使用完整日志'));
      return apiPost('/api/admin/logs/export', reqBody).then(function (payload) {
        var events = payload && Array.isArray(payload.events) ? payload.events : [];
        if (payload && payload.truncated) throw unsupportedError('结果过多，请缩小时间范围后导出');
        if (events.length !== body.count) throw unsupportedError('审计记录已变化，请刷新后重新导出');
        if (body.format === 'csv') {
          return { content: auditToCsv(events), filename: 'scrcpygate-audit.csv' };
        }
        if (body.format === 'text') {
          var lines = events.map(function (e) {
            return [fmtTs(e.ts), e.username || '', e.action || '', e.outcome || '', e.source_ip || '', e.detail || ''].join(' | ');
          });
          return { content: lines.join('\n') || '(无记录)', filename: 'scrcpygate-audit.txt' };
        }
        return { content: JSON.stringify(events, null, 2), filename: 'scrcpygate-audit.json' };
      });
    }
    var rows = body.rows || [];
    var content = rows.map(function (e) { return e.raw; }).join('\n');
    var ext = 'txt';
    if (body.format === 'json') { ext = 'json'; content = JSON.stringify(rows, null, 2); }
    if (body.format === 'csv') {
      ext = 'csv';
      var cols = ['time', 'level', 'source', 'user', 'device', 'summary', 'raw'];
      content = '\ufeff' + [cols.join(',')].concat(rows.map(function (row) {
        return cols.map(function (key) { return auditCsvEscape(auditCsvCell(row[key])); }).join(',');
      })).join('\r\n');
    }
    return Promise.resolve({ content: content, filename: 'scrcpygate-runtime.' + ext });
  }

  function handlerLogsIntegrity() {
    return apiPost('/api/admin/logs/integrity-check', {}).then(function (r) {
      var ok = !!(r && r.ok);
      return {
        ok: ok,
        status: ok ? '通过' : '未通过',
        state: ok ? 'passed' : 'failed',
        resultLabel: ok ? '通过' : '未通过',
        checkedAt: new Date().toLocaleString(),
        range: '全部保留的审计记录',
        verifiedCount: r && r.checked != null ? r.checked : 0,
        reason: r.error || '',
        auditId: r.audit_id,
        pruned: r.pruned_count
      };
    });
  }

  function handlerAccountPasswordReminderDismiss() {
    return apiPost('/api/account/password-reminder/dismiss', {});
  }

  function internalIdFor(publicId) {
    var ref = state.deviceRefMap && state.deviceRefMap[publicId];
    if (ref && ref.internalId) return ref.internalId;
    return publicId;
  }

  // 新建/更新设备后立刻登记 public→internal 映射：否则紧接着的
  // 测试连接 / 编辑 / 删除会把 public id 当成内部 id 发给后端并得到 404。
  function rememberDeviceRef(publicId, device) {
    var internalId = String((device && (device.id || device.device_id)) || publicId || '');
    var resolvedPublic = String(publicId || internalId);
    if (!resolvedPublic || !internalId) return;
    var ref = {
      publicId: resolvedPublic,
      internalId: internalId,
      address: (device && (device.address || device.adb)) || '',
      name: (device && (device.name || device.display_name)) || ''
    };
    if (!state.deviceRefMap) state.deviceRefMap = {};
    state.deviceRefMap[resolvedPublic] = ref;
    state.deviceRefMap[internalId] = ref;
  }

  function handlerDevicesCheck(opts) {
    var params = (opts && opts.params) || {};
    var publicId = params.id;
    var cached = state.deviceRefMap[publicId] || {};
    return apiPost('/api/admin/devices/' + encodeURIComponent(internalIdFor(publicId)) + '/adb/test', {}).then(function (r) {
      var d = r || {};
      var connection = deviceConnection(Object.assign({}, d, {
        adb_state: d.adb_state || d.state || (d.ok === true ? 'online' : 'check-fail')
      }));
      var failed = d.ok === false || !!String(d.last_error || '').trim();
      return {
        device: {
          id: publicId,
          internalId: cached.internalId || internalIdFor(publicId),
          ...connection,
          adb: d.address || cached.address || '',
          codec: d.codec || null,
          latency: d.latency_ms != null ? d.latency_ms : null,
          heartbeat: fmtTs(d.last_checked_at),
          lastError: failed ? (d.last_error || d.error || d.detail || null) : null,
          statusDetail: d.detail || d.diagnostic || '',
          checkOk: !failed
        }
      };
    });
  }

  function handlerDevicesCreate(opts) {
    var body = (opts && opts.body) || {};
    return apiPut('/api/admin/devices', {
      address: body.address || body.adb || '',
      name: body.name || '',
      enabled: body.enabled !== false
    }).then(function (r) {
      var devices = r.devices || [];
      var created = null;
      if (r.device_id) {
        for (var i = 0; i < devices.length; i++) {
          if (devices[i].id === r.device_id || devices[i].device_id === r.device_id) created = devices[i];
        }
      }
      if (!created && devices.length) created = devices[devices.length - 1];
      if (!created) return { ok: true, device: { id: r.public_device_id || r.device_id } };
      var adminById = {};
      devices.forEach(function (device) {
        adminById[device.id] = device;
        if (device.public_id) adminById[device.public_id] = device;
      });
      var publicId = created.public_id || created.id;
      rememberDeviceRef(publicId, created);
      return { ok: true, device: adaptDevice(Object.assign({}, created, { id: publicId, device_id: publicId }), adminById) };
    });
  }

  function handlerDevicesUpdate(opts) {
    var params = (opts && opts.params) || {};
    var body = (opts && opts.body) || {};
    var publicId = params.id;
    // 只下发调用方真正给出的字段：这里以前无条件带 address:'' ，
    // 于是「停用/启用设备」这种单字段请求会因为 address_required 被服务端拒绝。
    var req = { device_id: internalIdFor(publicId) };
    var address = body.address || body.adb;
    if (address) req.address = address;
    if (body.name !== undefined) req.name = body.name;
    if (body.enabled !== undefined) req.enabled = !!body.enabled;
    return apiPut('/api/admin/devices', req).then(function (r) {
      var devices = r.devices || [];
      var updated = null;
      for (var i = 0; i < devices.length; i++) {
        if (devices[i].id === internalIdFor(publicId)) updated = devices[i];
      }
      if (!updated) return { ok: true, device: { id: publicId } };
      var adminById = {};
      devices.forEach(function (device) {
        adminById[device.id] = device;
        if (device.public_id) adminById[device.public_id] = device;
      });
      var resolvedPublicId = updated.public_id || publicId;
      rememberDeviceRef(resolvedPublicId, updated);
      return { ok: true, device: adaptDevice(Object.assign({}, updated, { id: resolvedPublicId, device_id: resolvedPublicId }), adminById) };
    });
  }

  function handlerDevicesDelete(opts) {
    var params = (opts && opts.params) || {};
    return apiDelete('/api/admin/devices/' + encodeURIComponent(internalIdFor(params.id))).then(function (r) {
      return r || { ok: true };
    });
  }

  /* 工作台通知中心：读当前用户的收件箱（/api/notifications），
     服务端只存 kind + data，文案在这里按语言生成。 */
  var NOTIFICATION_TITLES = {
    account_expiring: ['账户即将到期', 'Account expiring soon'],
    account_expired: ['账户已到期', 'Account expired'],
    alas_guard_failed: ['ALAS 实例恢复失败', 'ALAS instance recovery failed'],
    login_environment_changed: ['登录环境发生变化', 'Sign-in environment changed'],
    account_updated: ['账户信息已更新', 'Account updated'],
    permission_changed: ['权限已变更', 'Permissions changed'],
    session_disconnected: ['投屏会话已断开', 'Casting session ended'],
    device_unavailable: ['设备已不可用', 'Device unavailable']
  };
  var NOTIFICATION_SEVERITY_TONE = {
    error: 'error',
    warning: 'warn',
    warn: 'warn',
    success: 'success',
    info: 'info'
  };
  var ACCOUNT_FIELD_LABELS = {
    created: ['新建', 'created'],
    enabled: ['启用状态', 'enabled'],
    role: ['角色', 'role'],
    expires_at: ['到期时间', 'expiry'],
    password: ['密码', 'password']
  };

  function notificationDate(epochSeconds) {
    var numeric = Number(epochSeconds);
    if (!isFinite(numeric) || numeric <= 0) return '';
    var date = new Date(numeric * 1000);
    if (isNaN(date.getTime())) return '';
    return date.getFullYear() + '-' + pad2(date.getMonth() + 1) + '-' + pad2(date.getDate());
  }

  function notificationMessage(kind, data) {
    data = data || {};
    var en = auditIsEnglish();
    var days = Number(data.days);
    var expires = notificationDate(data.expires_at);
    var device = String(data.device || '').trim();
    var actor = String(data.actor || '').trim();
    if (kind === 'alas_guard_failed') {
      var config = String(data.config || '').trim();
      return (en ? 'Could not recover ALAS instance' : '无法恢复 ALAS 实例') + (config ? ' ' + config : '');
    }
    if (kind === 'account_expiring') {
      if (en) {
        return (expires ? 'Expires on ' + expires : 'Expiring soon')
          + (isFinite(days) && days > 0 ? ' · ' + days + ' days left' : '')
          + ' — ask an administrator to renew';
      }
      return (expires ? '将于 ' + expires + ' 到期' : '即将到期')
        + (isFinite(days) && days > 0 ? '，还剩 ' + days + ' 天' : '')
        + '，请联系管理员续期';
    }
    if (kind === 'account_expired') {
      if (en) {
        return (expires ? 'Expired on ' + expires : 'Expired') + ' — device and ALAS access has stopped';
      }
      return (expires ? '已于 ' + expires + ' 到期' : '已到期') + '，设备投屏与 ALAS 权限已失效';
    }
    if (kind === 'login_environment_changed') {
      var change = data.device ? (en ? 'Different browser' : '浏览器标识发生变化') : (en ? 'Different IP address' : '登录 IP 发生变化');
      return change + (en ? '. If unexpected, change your password and sign out other devices.' : '。如非本人操作，请修改密码并退出其他设备。');
    }
    if (kind === 'account_updated') {
      var changed = (data.changed || []).map(function (key) {
        var labels = ACCOUNT_FIELD_LABELS[key];
        return labels ? labels[en ? 1 : 0] : String(key || '');
      }).filter(Boolean);
      var list = changed.join(en ? ', ' : '、');
      if (en) {
        return 'An administrator' + (actor ? ' ' + actor : '') + ' updated your account'
          + (list ? ' (' + list + ')' : '');
      }
      return '管理员' + (actor ? ' ' + actor + ' ' : '') + '更新了你的账户' + (list ? '（' + list + '）' : '');
    }
    if (kind === 'permission_changed') {
      var scope = String(data.scope || '').toLowerCase();
      var detail = String(data.detail || '').trim();
      if (en) {
        var what = scope === 'alas' ? 'ALAS config' : (scope === 'device' ? 'Device' : 'Permission');
        return what + ' access ' + (data.revoked ? 'was revoked' : 'was updated')
          + (detail ? ': ' + detail : '')
          + (actor ? ' (by ' + actor + ')' : '');
      }
      var label = scope === 'alas' ? 'ALAS 配置' : (scope === 'device' ? '设备' : '权限');
      return label + '权限' + (data.revoked ? '已被收回' : '已更新')
        + (detail ? '：' + detail : '')
        + (actor ? '（管理员 ' + actor + '）' : '');
    }
    if (kind === 'session_disconnected') {
      if (en) {
        return 'An administrator' + (actor ? ' ' + actor : '') + ' ended '
          + (device ? 'the "' + device + '"' : 'your') + ' casting session';
      }
      return '管理员' + (actor ? ' ' + actor + ' ' : '') + '结束了'
        + (device ? '「' + device + '」' : '你的') + '投屏会话';
    }
    if (kind === 'device_unavailable') {
      if (en) return (device ? 'Device "' + device + '"' : 'A device you used') + ' was disabled or removed';
      return (device ? '设备「' + device + '」' : '你使用的设备') + '已被停用或删除';
    }
    return '';
  }

  function adaptNotification(item) {
    var raw = item && typeof item === 'object' ? item : {};
    var kind = String(raw.kind || '').trim();
    var data = raw.data && typeof raw.data === 'object' ? raw.data : {};
    var titlePair = NOTIFICATION_TITLES[kind] || [];
    var title = titlePair.length ? titlePair[auditIsEnglish() ? 1 : 0] : (auditIsEnglish() ? 'Notice' : '通知');
    var message = notificationMessage(kind, data);
    var severity = String(raw.severity || 'info').toLowerCase();
    return {
      id: String(raw.id == null ? '' : raw.id),
      kind: kind,
      title: title,
      message: message,
      href: String(raw.href || ''),
      severity: severity,
      result: severity === 'error' ? 'failure' : (severity === 'warning' ? 'denied' : 'success'),
      type: NOTIFICATION_SEVERITY_TONE[severity] || 'info',
      createdAt: Number(raw.created_at) || 0,
      time: Number(raw.created_at) || 0,
      read: raw.read === true
    };
  }

  function handlerNotificationsList(opts) {
    var query = (opts && opts.query) || {};
    var serverQuery = {};
    var limit = Number(query.limit);
    if (isFinite(limit) && limit > 0) serverQuery.limit = Math.min(100, Math.round(limit));
    return apiGet('/api/notifications', serverQuery).then(function (payload) {
      payload = payload && typeof payload === 'object' ? payload : {};
      var source = Array.isArray(payload.items) ? payload.items : [];
      var items = source.map(adaptNotification).filter(function (item) { return !!item.id; });
      return {
        items: items,
        notifications: items,
        total: Number(payload.total != null ? payload.total : items.length),
        unread: Number(payload.unread != null ? payload.unread : items.filter(function (item) { return !item.read; }).length)
      };
    });
  }

  function handlerNotificationsMarkRead(opts) {
    var body = (opts && opts.body) || {};
    var request = {};
    if (body.all === true || body.mark_all === true) request.all = true;
    else if (Array.isArray(body.ids)) request.ids = body.ids.map(Number).filter(function (value) { return isFinite(value); });
    if (!request.all && !(request.ids && request.ids.length)) {
      return Promise.resolve({ ok: true, marked: 0 });
    }
    return apiPost('/api/notifications/read', request).then(function (payload) {
      var result = payload && typeof payload === 'object' ? payload : {};
      return { ok: true, marked: Number(result.marked) || 0, unread: Number(result.unread) || 0 };
    });
  }

  function handlerAuthLogin(opts) {
    var body = (opts && opts.body) || {};
    return apiPost('/api/auth/login', {
      username: body.username,
      password: body.password,
      confirm_password: body.confirm_password,
      remember: body.remember === true,
      proof: body.proof || undefined
    }).then(function (payload) {
      updateCsrfMeta(payload && payload.csrf_token);
      return payload;
    });
  }

  function handlerLoginGuard(opts) {
    return apiGet('/api/admin/login-guard').then(function (payload) { return payload || {}; });
  }

  function handlerLoginGuardUpdate(opts) {
    var body = (opts && opts.body) || {};
    return apiPut('/api/admin/login-guard', body.config || body);
  }

  function handlerLoginGuardUnlock(opts) {
    var body = (opts && opts.body) || {};
    return apiPost('/api/admin/login-guard/unlock', { key: body.key });
  }

  /* 账户到期提醒只读写 /api/admin/settings 的对应字段。 */
  function accountPolicyPayload(payload) {
    var settings = (payload && payload.settings) || payload || {};
    return {
      expiryReminderDays: settings.expiryReminderDays == null ? 3 : Number(settings.expiryReminderDays)
    };
  }

  function handlerAccountPolicy() {
    return apiGet('/api/admin/settings').then(function (payload) { return accountPolicyPayload(payload); });
  }

  function handlerAccountPolicyUpdate(opts) {
    var body = (opts && opts.body) || {};
    var request = {};
    if (body.expiryReminderDays !== undefined) request.expiryReminderDays = Number(body.expiryReminderDays);
    if (!Object.keys(request).length) return handlerUnsupported('没有需要保存的账户策略');
    return apiPut('/api/admin/settings', request).then(function (payload) { return accountPolicyPayload(payload); });
  }

  /* 日志保存时长：同样只读写 /api/admin/settings 的一个字段（0 = 永久保留）。 */
  function logRetentionPayload(payload) {
    var settings = (payload && payload.settings) || payload || {};
    var days = settings.logRetentionDays;
    days = days == null ? 90 : Number(days);
    if (!isFinite(days) || days < 0) days = 0;
    return { logRetentionDays: Math.floor(days), runtimeRetentionDays: settings.runtimeRetentionDays,
      accessRetentionDays: settings.accessRetentionDays };
  }

  function handlerLogRetention() {
    return apiGet('/api/admin/settings').then(function (payload) { return logRetentionPayload(payload); });
  }

  function handlerLogRetentionUpdate(opts) {
    var body = (opts && opts.body) || {};
    var updates = {};
    ['logRetentionDays', 'runtimeRetentionDays', 'accessRetentionDays'].forEach(function (key) {
      if (body[key] !== undefined) updates[key] = Number(body[key]);
    });
    return apiPut('/api/admin/settings', updates)
      .then(function (payload) { return logRetentionPayload(payload); });
  }

  /* 访问记录（VIS）：IP 汇总 + 明细 + 线索 + 观测健康 + 导出。
     服务端已在写入时脱敏（无 query/Referer/body），这里只做形状归一化。 */
  function accessPayload(payload) {
    var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
    var page = data.page || {};
    return {
      items: Array.isArray(data.items) ? data.items : [],
      page: page,
      hasMore: page.hasMore === true || page.has_more === true,
      nextBeforeId: page.nextBeforeId != null ? page.nextBeforeId : (page.next_before_id != null ? page.next_before_id : null),
      offset: Number(page.offset) || 0,
      window: data.window || {},
      stats: data.stats || {},
      hints: data.hints || null,
      observation: data.observation || null,
      settings: data.settings || null
    };
  }

  function handlerAccessSummary(opts) {
    var query = (opts && opts.query) || {};
    return apiGet('/api/admin/access/summary', query).then(function (payload) { return accessPayload(payload); });
  }

  function handlerAccessRecords(opts) {
    var query = (opts && opts.query) || {};
    return apiGet('/api/admin/access/records', query).then(function (payload) { return accessPayload(payload); });
  }

  function handlerAccessHints(opts) {
    var query = (opts && opts.query) || {};
    return apiGet('/api/admin/access/hints', query).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return {
        hints: Array.isArray(data.hints) ? data.hints : [],
        window: data.window || {},
        thresholds: data.thresholds || {},
        note: String(data.note || '')
      };
    });
  }

  function handlerAccessStatus(opts) {
    return apiGet('/api/admin/access/status', {}).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return {
        enabled: data.enabled !== false,
        writer: data.writer || {},
        retentionDays: data.retentionDays != null ? data.retentionDays : (data.retention_days != null ? data.retention_days : null),
        rowCap: data.rowCap != null ? data.rowCap : (data.row_cap != null ? data.row_cap : null),
        dropped: data.dropped || {},
        degraded: data.degraded === true
      };
    });
  }

  /* 访问记录导出：与审计日志导出同样只取 JSON 分支，再由客户端合成目标格式。
     服务端确实有 text/csv 分支，但附件响应在个别浏览器（headless Chrome）会被
     吞成空响应，且 api.js 对非 JSON 响应只保留前 240 字符。 */
  var ACCESS_CSV_COLUMNS = ['ts', 'source_ip', 'ip_version', 'country', 'identity', 'account', 'method',
    'kind', 'route_template', 'path_sample', 'status', 'duration_ms', 'decision', 'request_id', 'user_agent'];

  function accessCsvCell(value) {
    if (value === null || value === undefined) return '';
    var text = String(value);
    // 防表格公式注入：与审计日志导出一致的处理。
    if (/^[=+\-@\t\r]/.test(text)) text = "'" + text;
    return text;
  }

  function accessCsvEscape(text) {
    return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
  }

  function accessToCsv(records) {
    var rows = [ACCESS_CSV_COLUMNS.join(',')];
    (records || []).forEach(function (item) {
      rows.push(ACCESS_CSV_COLUMNS.map(function (column) {
        return accessCsvEscape(accessCsvCell(item[column]));
      }).join(','));
    });
    return '\ufeff' + rows.join('\r\n');
  }

  function handlerAccessExport(opts) {
    var body = (opts && opts.body) || {};
    var format = body.format === 'json' ? 'json' : 'csv';
    var reqBody = { format: 'json' };
    ['from_ts', 'to_ts', 'source_ip', 'country', 'ban_state', 'identity', 'status', 'status_class',
      'decision', 'kind', 'account', 'request_id', 'q', 'include_admin_poll'].forEach(function (key) {
        if (body[key] !== undefined && body[key] !== null && body[key] !== '') reqBody[key] = body[key];
      });
    return apiPost('/api/admin/access/export', reqBody).then(function (payload) {
      var records = (payload && Array.isArray(payload.records)) ? payload.records : [];
      var truncated = !!(payload && payload.truncated);
      if (format === 'json') {
        return {
          content: JSON.stringify({ records: records, exported_count: records.length, truncated: truncated }, null, 2),
          filename: 'scrcpygate-access.json',
          count: records.length,
          truncated: truncated
        };
      }
      return { content: accessToCsv(records), filename: 'scrcpygate-access.csv', count: records.length, truncated: truncated };
    });
  }

  /* 访问记录设置（采集开关 + 保留档位）：走 /api/admin/settings，与日志保留同一通道。
     只提交显式给出的字段，避免把另一项也一起回写。 */
  function accessSettingsPayload(payload) {
    var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
    var settings = data.settings || {};
    return {
      ok: true,
      enabled: settings.accessLogEnabled === true,
      retentionDays: settings.accessRetentionDays == null ? null : Number(settings.accessRetentionDays)
    };
  }

  function handlerAccessSettingsUpdate(opts) {
    var body = (opts && opts.body) || {};
    var request = {};
    if (body.accessLogEnabled !== undefined) request.accessLogEnabled = body.accessLogEnabled === true;
    if (body.accessRetentionDays !== undefined) request.accessRetentionDays = Number(body.accessRetentionDays);
    if (!Object.keys(request).length) return handlerUnsupported('没有需要保存的访问记录设置');
    return apiPut('/api/admin/settings', request).then(accessSettingsPayload);
  }

  /* ---- IP 封禁（BAN）---- */
  function banRow(row) {
    return {
      ip: String(row.ip || ''),
      active: row.active !== false,
      permanent: row.permanent === true,
      expiresTs: row.expires_ts == null ? null : Number(row.expires_ts),
      remainingSeconds: row.remaining_seconds == null ? null : Number(row.remaining_seconds),
      reason: String(row.reason || ''),
      actor: String(row.actor || ''),
      createdTs: Number(row.created_ts || 0),
      updatedTs: Number(row.updated_ts || 0),
      revokedTs: row.revoked_ts == null ? null : Number(row.revoked_ts)
    };
  }

  function handlerBanList(opts) {
    var query = (opts && opts.query) || {};
    return apiGet('/api/admin/ip-bans', query).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      var page = data.page || {};
      return {
        items: (Array.isArray(data.items) ? data.items : []).map(banRow),
        hasMore: page.has_more === true || page.hasMore === true,
        offset: Number(page.offset) || 0,
        counters: data.counters || {},
        presets: Array.isArray(data.presets) ? data.presets : [],
        maxSeconds: Number(data.max_seconds || 0),
        snapshotTtlSeconds: Number(data.snapshot_ttl_seconds || 0)
      };
    });
  }

  function handlerBanCreate(opts) {
    var body = (opts && opts.body) || {};
    var request = { ip: String(body.ip || '').trim() };
    if (body.preset) request.preset = String(body.preset);
    if (body.seconds !== undefined && body.seconds !== null && body.seconds !== '') request.seconds = Number(body.seconds);
    if (body.reason) request.reason = String(body.reason).slice(0, 200);
    if (body.confirmSelfBan === true) request.confirmSelfBan = true;
    return apiPost('/api/admin/ip-bans', request).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return {
        ok: data.ok !== false,
        ban: data.ban ? banRow(data.ban) : null,
        closedConnections: Number(data.closed_connections || 0),
        selfBan: data.self_ban === true,
        counters: data.counters || {}
      };
    });
  }

  function handlerBanLift(opts) {
    var body = (opts && opts.body) || {};
    return apiDelete('/api/admin/ip-bans/' + encodeURIComponent(String(body.ip || '').trim())).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return { ok: data.ok !== false, ban: data.ban ? banRow(data.ban) : null, counters: data.counters || {} };
    });
  }

  function handlerBanEvents(opts) {
    var query = (opts && opts.query) || {};
    var ip = String(query.ip || '').trim();
    if (!ip) return handlerUnsupported('缺少要查询的 IP 地址');
    var request = {};
    if (query.limit) request.limit = Number(query.limit);
    if (query.offset) request.offset = Number(query.offset);
    return apiGet('/api/admin/ip-bans/' + encodeURIComponent(ip) + '/events', request).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return {
        ip: ip,
        items: (Array.isArray(data.items) ? data.items : []).map(function (item) {
          return {
            id: Number(item.id || 0),
            ts: Number(item.ts || 0),
            action: String(item.action || ''),
            actor: String(item.actor || ''),
            detail: item.detail && typeof item.detail === 'object' ? item.detail : {}
          };
        }),
        hasMore: data.has_more === true || data.hasMore === true
      };
    });
  }

  /* ---- 地域限制（GEO）---- */
  function geoStatusPayload(payload) {
    var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
    var database = data.database || {};
    var policy = data.policy || {};
    return {
      ok: true,
      running: data.running === true,
      jobState: String(data.job_state || 'idle'),
      downloadSettings: data.download_settings || { source: 'github', editions: ['GeoLite2-City'], proxy_mode: 'system' },
      events: Array.isArray(data.events) ? data.events : [],
      credentialSource: String(data.credential_source || "none"),
      credentialsManaged: data.credentials_managed === true,
      credentialsSaved: data.credentials_saved === true,
      credentialsError: String(data.credentials_error || ""),
      credentialVerification: String(data.credential_verification || 'unverified'),
      credentialCheckedTs: Number(data.credential_checked_ts || 0),
      credentialVerifiedTs: Number(data.credential_verified_ts || 0),
      accountIdPresent: data.account_id_present === true,
      enabled: data.enabled !== false,
      licenseKeyPresent: data.license_key_present === true,
      downloadBase: String(data.download_base || ''),
      edition: String(data.edition || ''),
      intervalHours: Number(data.interval_hours || 0),
      jitterSeconds: Number(data.jitter_seconds || 0),
      minManualIntervalSeconds: Number(data.min_manual_interval_seconds || 0),
      retryAfterSeconds: Number(data.retry_after_seconds || 0),
      retryIntervalSeconds: Number(data.retry_interval_seconds || 30),
      maxDownloadsPerDay: Number(data.max_downloads_per_day || 0),
      downloadsToday: Number(data.downloads_today || 0),
      attemptsToday: Number(data.attempts_today || 0),
      canUpdateNow: data.can_update_now === true,
      blockedReason: String(data.blocked_reason || ''),
      lastSuccessTs: Number(data.last_success_ts || 0),
      lastError: String(data.last_error || ''),
      lastHttpError: data.last_http_error || {},
      lastErrorTs: Number(data.last_error_ts || 0),
      nextDueTs: Number(data.next_due_ts || 0),
      removedOldDatabases: Number(data.removed_old_databases || 0),
      oldDatabaseMaxAgeDays: Number(data.old_database_max_age_days || 0),
      databaseAvailable: database.available === true,
      databaseFile: String(database.file || ''),
      databaseType: String(database.type || ''),
      cityAvailable: database.city_available === true,
      progress: (function (raw) {
        var source = raw && typeof raw === 'object' ? raw : {};
        return {
          stage: String(source.stage || 'idle'),
          edition: String(source.edition || ''),
          index: Number(source.index || 0),
          count: Number(source.count || 0),
          percent: Math.max(0, Math.min(100, Number(source.percent || 0))),
          downloadedBytes: Number(source.downloaded_bytes || 0),
          totalBytes: Number(source.total_bytes || 0)
        };
      })(data.progress),
      databaseEpoch: Number(database.epoch || 0),
      databaseSizeBytes: Number(database.size_bytes || 0),
      databases: Array.isArray(data.databases) ? data.databases : [],
      uploadMaxBytes: Number(data.upload_max_bytes || 268435456),
      uploadArchiveMaxBytes: Number(data.upload_archive_max_bytes || 134217728),
      databaseError: String(database.error || ''),
      mode: String(policy.mode || 'off'),
      forcedOff: policy.forced_off === true,
      allowedCountries: Array.isArray(policy.allowed_countries) ? policy.allowed_countries : [],
      unknownAction: String(policy.unknown_action || 'deny'),
      allowCidrs: Array.isArray(policy.allow_cidrs) ? policy.allow_cidrs : [],
      maxAllowedCountries: Number(data.max_allowed_countries || 0),
      maxAllowCidrs: Number(data.max_allow_cidrs || 0)
    };
  }

  function geoSimulation(payload) {
    var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
    var sim = data.simulation && typeof data.simulation === 'object' ? data.simulation : data;
    return {
      ok: true,
      ip: String(sim.ip || ''),
      ipClass: String(sim.ip_class || ''),
      country: String(sim.country || ''),
      would: String(sim.would || ''),
      reason: String(sim.reason || ''),
      mode: String(sim.mode || ''),
      self: sim.self === true,
      databaseAvailable: sim.database_available === true,
      databaseError: String(sim.database_error || '')
    };
  }

  function handlerGeoStatus() {
    return apiGet('/api/admin/geo/status', {}).then(geoStatusPayload);
  }

  function handlerGeoCheck() {
    return apiPost('/api/admin/geo/check', {}).then(function (payload) {
      var data = (payload && payload.data && typeof payload.data === 'object') ? payload.data : (payload || {});
      return { ok: data.ok !== false, status: geoStatusPayload(data.status || {}) };
    });
  }

  function handlerGeoSimulate(opts) {
    var query = (opts && opts.query) || {};
    var request = {};
    ['ip', 'mode', 'countries', 'unknown_action', 'allow_cidrs'].forEach(function (key) {
      if (query[key] !== undefined && query[key] !== null) request[key] = query[key];
    });
    return apiGet('/api/admin/geo/simulate', request).then(geoSimulation);
  }

  function handlerGeoPreview(opts) {
    var body = (opts && opts.body) || {};
    return apiPost('/api/admin/geo/preview', body).then(geoSimulation);
  }

  /* 地域设置走 /api/admin/settings；被自锁预检拦下（409）时把状态回传给界面，
     由界面显示警告并要求显式确认后再提交（绝不能默默拦住不说原因）。 */
  function handlerGeoSettingsUpdate(opts) {
    var body = (opts && opts.body) || {};
    var request = {};
    if (body.geoMode !== undefined) request.geoMode = String(body.geoMode);
    if (body.geoAllowedCountries !== undefined) request.geoAllowedCountries = String(body.geoAllowedCountries);
    if (body.geoUnknownAction !== undefined) request.geoUnknownAction = String(body.geoUnknownAction);
    if (body.geoAllowCidrs !== undefined) request.geoAllowCidrs = String(body.geoAllowCidrs);
    if (body.geoConfirmSelfLock === true) request.geoConfirmSelfLock = true;
    if (!Object.keys(request).length) return handlerUnsupported('没有需要保存的地域设置');
    return apiPut('/api/admin/settings', request).then(function () {
      // 保存本身已经成功。这里再取一次状态只为刷新界面：如果管理员刚把自己锁在外面，
      // 这次刷新必然 403——不能因此把「保存成功」报成失败（那会让人以为设置没生效而反复重试）。
      return handlerGeoStatus().then(function (status) {
        return { ok: true, status: status };
      }).catch(function () {
        return { ok: true, status: null, refreshFailed: true };
      });
    }).catch(function (error) {
      var detail = error && error.detail ? error.detail : {};
      var status = Number(detail.status || 0);
      var headers = detail.headers || {};
      var selfLock = String(headers['x-geo-self-lockout'] || headers['X-Geo-Self-Lockout'] || '') === '1';
      if (selfLock || (status === 409 && /自锁|self.lock|lockout|自己的来源/i.test((error && error.message) || ""))) {
        return { ok: false, selfLockBlocked: true, message: (error && error.message) || '' };
      }
      throw error;
    });
  }

  function handlerAuthLogout() {
    return apiPost('/api/auth/logout', {}).then(function (payload) {
      return payload || { ok: true };
    });
  }

  function handlerAccountPassword(opts) {
    var body = (opts && opts.body) || {};
    return apiPut('/api/account/password', {
      current_password: body.current,
      new_password: body.password || body.new_password,
      confirm_password: body.confirm
    });
  }

  function unsupportedError(detail) {
    var err = new Error(detail || '该功能暂未支持');
    err.code = 'HTTP_ERROR';
    err.name = 'ScrcpyGateApiError';
    err.detail = { status: 501, payload: { detail: detail || '该功能暂未支持' } };
    return err;
  }

  function handlerUnsupported(detail) {
    return Promise.reject(unsupportedError(detail));
  }

  const media = window.ScrcpyGateMirrorTransport?.({
    Api, state, apiPost, apiRequest, requireSuccessful, unsupportedError, httpStatus, dispatch, wsBase,
    currentUserIsAdmin, pad2, browserDeviceId, adaptQuality, adoptViewerStopSettings, currentLatencyTuning,
    PROFILE_LATENCY_TUNING, profileWidth, profileHeight, targetVideoMbps
  });
  const shared = { state, apiGet, apiPost, apiPut, apiRequest, requireSuccessful, settingBoolean, userStatusOf, dateStr };
  var HANDLERS = {
    ...media?.handlers,
    ...window.ScrcpyGateUsersApi?.({ ...shared, calendarDaysUntil, expiryEpoch }),
    ...window.ScrcpyGateAlasApi?.({ ...shared, dashboardAlasEntry, deviceConnection, fmtTs, unsupportedError }),
    'auth.login': handlerAuthLogin,
    'auth.logout': handlerAuthLogout,
    'session.current': handlerSessionCurrent,
    'account.password': handlerAccountPassword,
    'account.password-reminder.dismiss': handlerAccountPasswordReminderDismiss,
    'login.guard': handlerLoginGuard,
    'login.guard.update': handlerLoginGuardUpdate,
    'login.guard.unlock': handlerLoginGuardUnlock,
    'account.policy': handlerAccountPolicy,
    'account.policy.update': handlerAccountPolicyUpdate,
    'logs.retention': handlerLogRetention,
    'logs.retention.update': handlerLogRetentionUpdate,
    'access.summary': handlerAccessSummary,
    'access.records': handlerAccessRecords,
    'access.hints': handlerAccessHints,
    'access.status': handlerAccessStatus,
    'access.export': handlerAccessExport,
    'access.settings.update': handlerAccessSettingsUpdate,
    'ban.list': handlerBanList,
    'ban.create': handlerBanCreate,
    'ban.lift': handlerBanLift,
    'ban.events': handlerBanEvents,
    'geo.credentials.save': function (opts) { return apiPut('/api/admin/geo/credentials', (opts && opts.body) || {}); },
    'geo.credentials.clear': function () { return apiDelete('/api/admin/geo/credentials'); },
    'geo.schedule.save': function (opts) { return apiPut('/api/admin/geo/schedule', (opts && opts.body) || {}); },
    'geo.downloads.save': function (opts) { return apiPut('/api/admin/geo/downloads', (opts && opts.body) || {}); },
    'geo.database.delete': function (opts) { return apiDelete('/api/admin/geo/databases/' + encodeURIComponent((opts && opts.params && opts.params.edition) || '')); },
    'geo.status': handlerGeoStatus,
    'geo.check': handlerGeoCheck,
    'geo.upload': function (opts) {
      // File bodies bypass mirroring diagnostics; keep shared auth/CSRF/error handling.
      return Api.request('/api/admin/geo/upload', { method: 'POST', body: opts.file,
        query: { edition: opts.edition, format: opts.format }, timeout: 660000 });
    },
    'geo.simulate': handlerGeoSimulate,
    'geo.preview': handlerGeoPreview,
    'geo.settings.update': handlerGeoSettingsUpdate,
    'dashboard.overview': handlerDashboardOverview,
    'workbench.snapshot': handlerWorkbenchSnapshot,
    'devices.list': handlerDevicesList,
    'sessions.control.transfer': function (opts) {
      var params = (opts && opts.params) || {};
      var body = (opts && opts.body) || {};
      var deviceId = body.deviceId || params.deviceId;
      var targetClientId = body.targetClientId || body.target_client_id;
      if (!deviceId || !targetClientId) return handlerUnsupported('缺少控制权转交目标');
      return apiPost('/api/admin/devices/' + encodeURIComponent(deviceId) + '/control/transfer', {
        target_client_id: targetClientId
      }).then(function (payload) { return requireSuccessful(payload, '控制权转交失败'); });
    },
    'quality.config': handlerQualityConfig,
    'quality.update': handlerQualityUpdate,
    'mirror.fullscreen': handlerMirrorFullscreen,
    'quality.admin.config': handlerAdminQualityConfig,
    'quality.admin.update': handlerAdminQualityUpdate,
    'quality.status': handlerQualityStatus,
    'quality.clients': handlerQualityClients,
    'quality.reset': handlerAdminQualityReset,
    'quality.restart': handlerAdminQualityRestart,
    'quality.presets.create': function (opts) { return handlerQualityPresets('create', opts); },
    'quality.presets.update': function (opts) { return handlerQualityPresets('update', opts); },
    'quality.presets.delete': function (opts) { return handlerQualityPresets('delete', opts); },
    'devices.check': handlerDevicesCheck,
    'devices.create': handlerDevicesCreate,
    'devices.update': handlerDevicesUpdate,
    'devices.delete': handlerDevicesDelete,
    'permissions.catalog': function () { return apiGet('/api/admin/permissions'); },
    'logs.list': handlerLogsList,
    'logs.audit': handlerLogsAudit,
    'logs.audit.detail': handlerLogsAuditDetail,
    'alerts.list': handlerAdminAlerts,
    'alerts.resolve': handlerAdminAlertResolve,
    'logs.export': handlerLogsExport,
    'logs.storage': function () {
      return Api.request('/api/admin/logs/storage', { method: 'GET', force: true, cache: false });
    },
    'logs.cleanup': function (opts) {
      return Api.request('/api/admin/logs/cleanup', { method: 'POST', body: opts.body });
    },
    'logs.export.full': function (opts) {
      var runtimeOnly = !!(opts && opts.query && opts.query.runtime_only);
      return Api.request('/api/admin/logs/export-full' + (runtimeOnly ? '?runtime_only=true' : ''), { method: 'POST', body: {}, timeout: 180000 })
        .then(function (payload) {
          if (!payload || payload.encoding !== 'base64' || typeof payload.content !== 'string') throw new Error('Invalid log archive response');
          var parts = [];
          for (var offset = 0; offset < payload.content.length; offset += 65536) {
            var binary = window.atob(payload.content.slice(offset, offset + 65536));
            var bytes = new Uint8Array(binary.length);
            for (var index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
            parts.push(bytes);
          }
          return { blob: new Blob(parts, { type: 'application/octet-stream' }), filename: runtimeOnly ? 'scrcpygate-logs-runtime.zip' : 'scrcpygate-logs-full.zip' };
        });
    },
    'logs.integrity': handlerLogsIntegrity,
    'notifications.list': handlerNotificationsList,
    'notifications.markRead': handlerNotificationsMarkRead,
    'permissions.request': function () { return handlerUnsupported('该功能暂未支持：请由管理员在后台直接调整权限'); },
    'devices.permission.request': function () { return handlerUnsupported('该功能暂未支持：请由管理员在后台直接调整设备权限'); },
    'account.renewal.request': function () { return handlerUnsupported('该功能暂未支持：请由管理员在后台延长账户有效期'); },
    'users.renewal.request': function () { return handlerUnsupported('该功能暂未支持：请由管理员在后台延长账户有效期'); }
  };

  /* ---------------- 拦截与安装 ---------------- */

  var originalConfigured = Api.configured ? Api.configured.bind(Api) : function (name, opts) { return Api.call(name, opts); };
  var originalIsConfigured = Api.isConfigured ? Api.isConfigured.bind(Api) : function (name) { return false; };

  function dispatch(name, opts) {
    var handler = HANDLERS[name];
    if (handler) {
      // Invoke local handlers in the originating event stack. Mobile and
      // desktop browsers may reject focus() for the hidden keyboard proxy
      // once user activation has crossed a Promise microtask boundary.
      try {
        return Promise.resolve(handler(opts || {}));
      } catch (error) {
        return Promise.reject(error);
      }
    }
    return originalConfigured(name, opts);
  }

  Api.configured = function (name, opts) { return dispatch(name, opts); };
  Api.get = function (name, opts) { return dispatch(name, Object.assign({}, opts, { method: 'GET' })); };
  Api.post = function (name, opts) { return dispatch(name, Object.assign({}, opts, { method: 'POST' })); };
  Api.put = function (name, opts) { return dispatch(name, Object.assign({}, opts, { method: 'PUT' })); };
  Api.patch = function (name, opts) { return dispatch(name, Object.assign({}, opts, { method: 'PATCH' })); };
  Api.del = function (name, opts) { return dispatch(name, Object.assign({}, opts, { method: 'DELETE' })); };
  Api.isConfigured = function (name) { return !!HANDLERS[name] || originalIsConfigured(name); };

  /* ---------------- 全局退出登录委托 ---------------- */

  document.addEventListener('click', function (event) {
    // 退出登录只认账户菜单里的危险项：这里曾经是全局的 `.menu-item.danger`，
    // 于是任何页面只要用这个类做「删除/停用」这类危险动作，点一下就把自己登出了。
    // 账户菜单都是 `.menu-panel`（8 个后台页），/mirror 用 `.logout`/`data-logout`。
    var target = event.target && event.target.closest ? event.target.closest('.menu-item.logout, .menu-panel .menu-item.danger, [data-logout], #up-logout') : null;
    if (!target) return;
    event.preventDefault();
    event.stopPropagation();
    handlerAuthLogout({}).then(function () {
      try { window.location.href = '/login'; } catch (e) {}
    }).catch(function () {
      try { document.dispatchEvent(new CustomEvent('scrcpygate:logout-failed')); } catch (e) {}
    });
  }, true);

  /* ---------------- 公开工具(供调试/测试) ---------------- */

  window.ScrcpyGateV2 = {
    ...media?.publicApi,
    state: state,
    resolutionCapLabel: profileLabel,
    fmtTs: fmtTs,
    timeRangeBounds: timeRangeBounds,
    withinTimeBounds: withinTimeBounds,
    normalizeLogLevel: normalizeLogLevel,
    auditActionKey: auditActionKey,
    reverseAuditActionLabel: reverseAuditActionLabel,
    auditIsAlertRecord: auditIsAlertRecord,
    auditActionLabel: auditActionLabel,
    auditCategoryLabel: auditCategoryLabel,
    auditReasonLabel: auditReasonLabel,
    auditReadableText: auditReadableText,
    auditRecordTitle: auditRecordTitle,
    runtimeEventLabel: runtimeEventLabel,
    adaptAuditList: adaptAuditList,
    adaptRuntimeLogs: adaptRuntimeLogs,
    // 本浏览器的稳定设备标识（同一台设备进出记录/登录会话都用它）。
    browserDeviceId: browserDeviceId,
    deviceIdentity: { browserId: browserDeviceId },
    getWorkbenchAlasVisible: function () { return state.workbenchAlasVisible !== false; },
    getWorkbenchFeatures: function () { return state.workbenchFeatures || null; },
    getWorkbenchLayout: function () { return state.workbenchLayout || null; },
  };
})(window, document);
