/* Raw v2 帧头解析（纯函数）。
 *
 * 该协议由服务端 `app/mirror_runtime.py` 生成：32 字节大端头 + H.264 负载。
 * 这里只做无状态的解析，供工作台单画面适配器（v2-adapter.js）与宫格播放器
 * （mirror-grid.js）共用，避免两份实现漂移。
 *
 * 头部布局：
 *   0..3   magic 'SGV2'
 *   4      版本（当前 1）
 *   5      flags：1=关键帧 2=含配置 4=不连续
 *   6..7   头长度（固定 32）
 *   8..11  帧序号（u32）
 *   12..15 配置代次（u32）
 *   16..23 服务端发布时刻（u64，微秒）
 *   24..25 宽（u16，raw 模式下为 0）
 *   26..27 高（u16，raw 模式下为 0）
 *   28..31 负载长度（u32）
 */
(function (global) {
  'use strict';

  var HEADER_LENGTH = 32;
  var MAX_PACKET_BYTES = 25165824;
  var FLAG_KEYFRAME = 0x01;
  var FLAG_CONFIG = 0x02;
  var FLAG_DISCONTINUITY = 0x04;

  function u16(bytes, offset) {
    return ((bytes[offset] << 8) | bytes[offset + 1]) >>> 0;
  }

  function u32(bytes, offset) {
    return ((bytes[offset] * 0x1000000) + ((bytes[offset + 1] << 16) | (bytes[offset + 2] << 8) | bytes[offset + 3])) >>> 0;
  }

  function parse(data) {
    var bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
    if (bytes.length < HEADER_LENGTH) throw new Error('raw-v2-short-header');
    if (bytes.length > MAX_PACKET_BYTES) throw new Error('raw-v2-packet-too-large');
    if (bytes[0] !== 0x53 || bytes[1] !== 0x47 || bytes[2] !== 0x56 || bytes[3] !== 0x32) throw new Error('raw-v2-magic');
    if (bytes[4] !== 1) throw new Error('raw-v2-version');
    var flags = bytes[5];
    if (flags & ~(FLAG_KEYFRAME | FLAG_CONFIG | FLAG_DISCONTINUITY)) throw new Error('raw-v2-flags');
    var headerLength = u16(bytes, 6);
    if (headerLength !== HEADER_LENGTH) throw new Error('raw-v2-header-length');
    var payloadLength = u32(bytes, 28);
    if (headerLength + payloadLength !== bytes.length) throw new Error('raw-v2-payload-length');
    return {
      sequence: u32(bytes, 8),
      configGeneration: u32(bytes, 12),
      publishedMs: Math.round((u32(bytes, 16) * 4294967296 + u32(bytes, 20)) / 1000),
      width: u16(bytes, 24),
      height: u16(bytes, 26),
      keyframe: !!(flags & FLAG_KEYFRAME),
      containsConfig: !!(flags & FLAG_CONFIG),
      discontinuity: !!(flags & FLAG_DISCONTINUITY),
      payload: bytes.subarray(headerLength)
    };
  }

  function sequenceIsNewer(next, current) {
    var distance = (Number(next) - Number(current)) >>> 0;
    return distance !== 0 && distance < 0x80000000;
  }

  // Bundled JMuxer retains the last NAL until a new start code and buffers
  // the last picture when duration is zero. Raw v2 already has whole pictures.
  var aud = new Uint8Array([0, 0, 1, 9, 240]);
  var startupTimers = new WeakMap();

  function cancelStartup(player) {
    if (!startupTimers.has(player)) return;
    clearTimeout(startupTimers.get(player));
    startupTimers.delete(player);
  }

  // max_fps is a ceiling. At 15 fps, assigning 33 ms to every sample
  // drains MSE twice as fast as frames arrive. Use the server clock so
  // WebSocket bursts don't rewrite the cadence. Never replay idle time.
  var clocks = new WeakMap();
  function sampleDuration(player, packet) {
    var fallback = player.frameDuration || 0;
    if (!player.useServerCadence) return fallback;
    var now = packet.publishedMs;
    var last = clocks.get(player);
    var clock = { time: now, generation: packet.configGeneration, sequence: packet.sequence, carry: 0 };
    clocks.set(player, clock);
    if (!last || !last.time || !now || packet.discontinuity ||
        last.generation !== clock.generation || ((last.sequence + 1) >>> 0) !== clock.sequence) return fallback;
    var gap = now - last.time;
    if (gap < 0 || gap > Math.max(150, fallback * 2)) return fallback;
    // Bound individual samples and carry small rounding/batching errors
    // forward, without holding the current frame for the next packet.
    // Build at most 80 ms of jitter reserve over four frames after idle.
    // Leave the first response immediate and never accumulate it per GOP.
    clock.warmup = (last.warmup || 0) + 1;
    var target = gap + last.carry + (clock.warmup <= 4 ? 20 : 0);
    var duration = Math.max(5, Math.min(Math.max(85, fallback), target));
    clock.carry = Math.max(-25, Math.min(25, target - duration));
    return duration;
  }

  function feedAccessUnit(player, video, packet) {
    cancelStartup(player);
    var bytes = new Uint8Array(packet.payload.byteLength + aud.length);
    bytes.set(packet.payload);
    bytes.set(aud, packet.payload.byteLength);
    var input = { video: bytes, duration: sampleDuration(player, packet), isLastVideoFrameComplete: true };
    player.feed(input);
    if (!packet.keyframe || !video || video.readyState >= 2) return;
    // Some MSE decoders need a second sample even on a static screen.
    // Repeat only an isolated IDR locally, never across a delta or teardown.
    startupTimers.set(player, setTimeout(function () {
      startupTimers.delete(player);
      if (video.readyState >= 2) return;
      try { player.feed({ video: bytes, duration: input.duration, isLastVideoFrameComplete: true }); } catch (e) {}
    }, 150));
  }

  global.ScrcpyGateRawV2 = {
    feedAccessUnit: feedAccessUnit,
    cancelStartup: cancelStartup,
    HEADER_LENGTH: HEADER_LENGTH,
    MAX_PACKET_BYTES: MAX_PACKET_BYTES,
    FLAG_KEYFRAME: FLAG_KEYFRAME,
    FLAG_CONFIG: FLAG_CONFIG,
    FLAG_DISCONTINUITY: FLAG_DISCONTINUITY,
    parse: parse,
    sequenceIsNewer: sequenceIsNewer
  };
})(typeof window !== 'undefined' ? window : this);
