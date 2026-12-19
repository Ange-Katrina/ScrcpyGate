# ScrcpyGate 可选 WebRTC 视频通道

默认关闭。适用于独立测试进程、scrcpy 5.1、raw 模式和单个明确指定的 Android ARM64 设备。其他设备沿用现有视频路径。SCRCPY_SERVER_VERSION 会影响该进程中的全部设备，混用 3.1 的环境应单独运行测试进程。先验证局域网 UDP 可达性。

## 实现

设备程序读取当前 SCID 的本机 scrcpy H.264 视频，经一个 WebRTC UDP 连接发给网关。每个浏览器拥有独立的连接和一个待发送帧位。控制仍走原鉴权逻辑及 ADB。设备程序部署和少量信令需要 ADB。桥接程序将兼容流交给本机 Python，供 MSE、宫格及重连使用。回环套接字仅供内部使用。

已授权浏览器开始观看时并行准备空连接。服务端接受观看请求后才协商媒体。首个视频帧回调触发切换，确认后停止该用户的 WebSocket 视频。首帧超时、连接失败或收包后解码停滞会回到 MSE。换画质使用新的会话代数。退出、撤权或断开视频 WebSocket 时回收对应连接。

设备和网关都校验参数集和帧依赖。单路积压或解码端请求关键帧时只让该路等待下一个可独立解码的 IDR，保留正常观看端。当前不为乱序增加等待，弱网下可能需要等待下一个 IDR。不会用旧关键帧拼接不连续的 P 帧。极静态画面可能保持原播放器。

## 构建和测试

使用 Go 1.25 或更高版本，在项目根目录执行。以下示例面向 Linux amd64 网关和 ARM64 设备，Linux ARM64 网关把第一个 GOARCH 改成 arm64。Windows 本地测试用 GOOS=windows 和 sg-bridge.exe 文件名。

~~~sh
mkdir -p build/rtc
cd rtc
go mod verify
go test -mod=readonly ./...
go vet -mod=readonly ./...
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -mod=readonly -trimpath -o ../build/rtc/sg-bridge .
CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -mod=readonly -trimpath -ldflags='-s -w' -o ../build/rtc/sg-android .
cd ..
python -m unittest tools.check_rtc tools.check_multiview tools.check_scrcpy_wire tools.check_viewer_policy
node --test tools/check_rtc_viewer.js tools/check_video_startup.js
~~~

## 配置

在隔离的开发服务设置 SCRCPY_SERVER_VERSION=5.1、SCRCPY_STREAM_MODE=raw、SG_RTC_TARGET 为设备完整地址。SG_RTC_BRIDGE 和 SG_RTC_AGENT 分别指向网关和设备二进制。只有目标精确匹配且程序存在才启用。设备准备失败时先清理本次资源再走原有 ADB 路径。浏览器可设置 sessionStorage 的 sg.webrtc 为 0 后重连，仅关闭浏览器的 WebRTC 通道。

Rockchip 可按需将 SCRCPY_RK_SHORT_GOP_TARGET 设为同一目标。需探测到 OMX.rk.video_encoder.avc、30 FPS、关键帧间隔 1 秒、raw 和 5.1 才请求短关键帧。更频繁的关键帧可能增加带宽或降低相同码率下的细节。

可选 compose.rtc.yaml 配合 compose.build.yaml 使用，按只读方式挂载 build/rtc，不更改网络和端口。需保证容器用户能执行网关程序、读取设备程序。默认 Docker 网络的 ICE 地址可能无法从设备或观看端到达，需在部署网络另行验收。SG_RTC_IPS 和 SG_RTC_INTERFACES 用逗号分隔，筛选网关本地候选，SG_RTC_ICE_JSON 是网关 Pion 使用的 ICE 服务器数组。浏览器当前只收集本地候选。不要将 ADB 端口发布到公网。中途上行断开由原会话重连流程处理。

SG_RTC_TRACE_GAPS=1 可临时记录本地完整帧间隔至少 90 ms、写入至少 30 ms 或 RTP 序号缺口。source 在设备读出完整帧后计时，hub 在网关重组完后计时。按同一会话的 prev 和 rtp 匹配，分别比较本地时间间隔。write_us 表示本次写入或分发耗时，prev_write_us 表示上一次，holes 表示检测到的缺口次数。诊断默认关闭，记录不含视频或 SDP。该数据无法独立分解 Android 采集、编码和调度时间。

参考 [Pion 广播示例](https://github.com/pion/webrtc/tree/v4.2.30/examples/broadcast)、[Pion H.264 封包实现](https://github.com/pion/rtp/blob/v1.10.6/codecs/h264_packet.go) 和 [scrcpy 5.1 Streamer](https://github.com/Genymobile/scrcpy/blob/v5.1/server/src/main/java/com/genymobile/scrcpy/device/Streamer.java)。协议栈使用 Pion，设备接入、帧依赖校验、分发、信令和播放器生命周期由本项目实现。
