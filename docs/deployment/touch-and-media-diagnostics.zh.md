# 投屏触控取样与链路导出

单屏投屏的本地诊断（管理员或已同意参与多端记录的观看者）每次触控突发只保留一段最长 2 秒的浏览器观察。同一段内的后续触控不逐次采样。日志不记录触控坐标。浏览器 WebSocket 的成功发送调用是相对时钟原点，表示向浏览器缓冲区提交，**不证明网关或设备已经收到或执行**。所有 `*_ms` 是时长或相对位置，`null` 表示未观察、没有足够数据或不适用，而不是 0。

- **WebRTC**：同一个统计来源、接收流身份和计数器周期内，两次确实发生在发送后的有效统计采样之间，报告收到的完整视频帧数、解码帧数及解码时间差。区间端点 `rtc_sample_start_ms` / `rtc_sample_end_ms` 明列；不把一秒轮询得出的较短子区间当成完整两秒。无法安全对齐时钟、切流或缺失字段时留空。不再把 Raw v2 的“提交”和“序号缺失”假报为零。
- **Raw v2**：`received` / `fed` 分别表示浏览器接受的完整视频单元和提交给播放器的单元，**不是解码数**。兼容 Annex-B 通道不从 NAL 消息数推断完整帧。
- **画面**：`display_callbacks` 是浏览器实际返回的视频帧回调数。`first_compositor_frame_ms` 和 `compositor_frames_lower_bound` 分别是首次观察到浏览器向合成器提交新帧的相对时间和观察下限；不是像素物理显示、也不是某次触控造成画面变化的证据。没有设备回执或画面因果关联，`android_applied_ms` 和 `causal_response_frame_ms` 保持空值。浏览器隐藏、停止、切换协议或重建播放器会撤销不再有效的观察。
- **协议导出**：`media_route.media` 是完成首帧就绪的播放通道，等待首帧时为空；`compatibility_video` 才是 WebSocket 握手里的 Raw v2/Annex-B 协议。设备到网关的上游来自已打开源的白名单提示或明确的 RTC 就绪通知，未知时为空，网页回退不会自动把设备上游改写为 ADB。控制同时标出浏览器 WebSocket、网关到设备的 scrcpy/ADB 转发架构和本地控制权，均不代表送达。开始播放、回退原因、流重置、连接与控制权变化作为 `media_route` 事件留在原有有界时间线中。

定义参考：[W3C WebRTC Statistics](https://www.w3.org/TR/webrtc-stats/) 与 [WICG 视频帧回调](https://wicg.github.io/video-rvfc/)。
