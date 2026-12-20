# ScrcpyGate 可选 WebRTC 视频通道

设备默认不启用 WebRTC。适用于 Android ARM64 设备和 raw 模式。开启 WebRTC 的设备在新投屏会话中使用 scrcpy 5.1，其他设备使用普通投屏设置的版本。设备和浏览器均需通过 UDP 到达网关。

## 实现

设备程序读取当前 SCID 的本机 scrcpy H.264 视频，经一个 WebRTC UDP 连接发给网关。每个浏览器拥有独立的连接和一个待发送帧位。控制仍走原鉴权逻辑及 ADB。设备程序部署和少量信令需要 ADB。桥接程序将兼容流交给本机 Python，供 MSE、宫格及重连使用。回环套接字仅供内部使用。

网关本地创建 offer 与 ADB 推送设备 helper 并行，二者均完成才启动协商。如果前置准备失败，走原有 ADB；如果 ICE 已成功、但设备 helper 未接到 scrcpy 视频 socket，先停掉本次 helper、进程并移除转发，再试一次标准 ADB。不重试已经运行的共享编码器。

已授权浏览器开始观看时并行准备空连接，服务端接受请求后才协商媒体。WebRTC 播放元素先挂上页面但不覆盖画面或触控；收到已解码画面才交接，优先使用视频帧回调。若探针因透明而没有回调，80 ms 后有当前画面数据才交接，不能仅凭 metadata 停掉 MSE。首帧超时、连接失败或收包却不解码时回退到 MSE。回退优先恢复对应观看端，不等 Go 连接清理。只补发从 IDR 到最新帧的连续缓存，且须在帧数、字节、队列和 2 秒画面跨度限制内；不把只剩旧 IDR 的预览当成恢复。静止期间没有新画面时，连续缓存不会仅因静置时间变长而失效。缓存不可用时等下一个带配置的 IDR；只有当前观看端是唯一观看端、没有待接入观看端且短暂等待后仍无进展，才按冷却限流请求一次设备重置视频编码来取得新 IDR。多人观看时不会因回退重置共享编码器，仍可能要等待自然关键帧。换画质使用新的会话代数；退出、撤权或断开视频 WebSocket 时回收对应连接。

设备和网关都校验参数集和帧依赖。单路积压或解码端请求关键帧时只让该路等待下一个可独立解码的 IDR，保留正常观看端。设备到网关的上行遇到同一帧的相邻 RTP 包颠倒时最多暂存一个包，包括帧首两个 FU-A 分片颠倒、后续分片先到的情况。只有同一时间戳的缺失包在 8 ms 内补齐才按原序校验并立即分发；正常顺序不查时钟、不等待，不建定时器或跨帧播放队列。更大缺口、超时和确实丢包仍需等新的完整 IDR。不会用旧关键帧拼接不连续的 P 帧。极静态画面可能保持原播放器。

## 使用已发布的 WebRTC 镜像

在原部署目录运行 `sh ./deploy.sh --update --image ghcr.io/ange-katrina/scrcpygate:dev-WebRTC`。镜像自带 /app/bin/sg-bridge 和 /app/bin/sg-android，无需安装 Go 或挂载本地助手。更新会重建服务，请选择空闲时段。旧的自定义助手路径优先于内置路径。

打开管理后台的「画质与传输 → 运行设置」，在「配置范围」选中测试设备，开启「WebRTC 视频（5.1 · raw）」并保存。使用 raw 模式，等原投屏会话结束后重新打开单设备投屏。若 UDP 连接失败，页面可回退到 MSE。更新沿用原有 Docker 网络和端口。

在「画质与传输 → 传输链路」点击「WebRTC 与 scrcpy 设置」可直接打开全局开关和普通投屏的版本选择。全局开关默认开启，允许按设备启用 WebRTC。关闭后新投屏走普通 ADB，已有 WebRTC 观看端继续播放，新加入的观看端使用 WebSocket。重新开启后保留单台设备的选择。普通投屏可选 3.1 或 5.1，保存后下次启动投屏时生效。

可选环境变量 SG_RTC_TARGET 将 WebRTC 限定到一个完整的 ADB 地址。环境变量 SCRCPY_SERVER_VERSION=5.1 的旧部署继续默认启用该目标，后台可对它选择关闭或继承。目标留空时由管理员逐台开启。网页调整普通投屏的版本不会改变这个规则。

## 构建和测试

使用 Go 1.25 或更高版本。从项目根目录运行：

~~~sh
sh rtc/build.sh         # 按本机架构构建 Linux 网关 + Android ARM64 helper
sh rtc/build.sh arm64   # 从其他电脑给 Linux ARM64（如 AM60）交叉编译
(cd rtc && go test -mod=readonly ./... && go vet -mod=readonly ./...)
python -m unittest tools.check_rtc tools.check_multiview tools.check_scrcpy_wire tools.check_viewer_policy
node --test tools/check_rtc_viewer.js tools/check_video_startup.js
~~~

输出 `build/rtc/sg-bridge`、`build/rtc/sg-android`，不安装软件或接触 Android。普通 Linux 服务若不用 Compose，将 `SG_RTC_BRIDGE` 和 `SG_RTC_AGENT` 分别指向这两个文件。二进制相同源码但编译架构不同，不要交换。

### 独立局域网试跑（Linux Docker）

在 AM60 等实际 Linux Docker 宿主机上，从此分支源码构建。需要 Docker Compose 2.24+、Python 3 和 iproute2；不要从另一个 Docker context 或远程客户端代跑。准备一台未被生产服务使用、已开启调试的 ARM64 Android 设备。用网关的内网 IPv4 和测试设备的实际 ADB 连接地址填写 `.env.rtc-lab`：

~~~sh
cp rtc/env.lan.example .env.rtc-lab
# 编辑 .env.rtc-lab：SG_RTC_LAB_TARGET=设备IP:端口，SG_RTC_LAB_LAN_IP=网关LAN地址
sh rtc/build.sh                # AM60 会得到 arm64 网关及 arm64 设备 helper
python3 rtc/check_lab.py        # 只读；不启动 Docker 容器、不连设备
rtc_lab() {
    docker compose --project-name scrcpygate-rtc-lab --env-file .env.rtc-lab \
        -f compose.build.yaml -f compose.rtc.yaml -f compose.rtc.lan.yaml "$@"
}
rtc_lab up -d --build --wait
rtc_lab exec -T scrcpygate python -m app.cli initial-password
~~~

预检读取 Compose 的实际配置，并检查宿主网卡、希望使用的 HTTP 端口和两个 helper 的 ELF 架构；它不会验证 ADB 授权或 UDP。若提示地址不在网卡上，用 `ip -br -4 addr show up` 找 AM60 的内网地址，不填手机或 Docker 网桥 IP；若端口已占用，改 `SG_RTC_LAB_HTTP_PORT` 后重新预检。

试跑容器使用自身文件系统内的 ADB socket，不占用或复用宿主机的 TCP 5037。已有的宿主机 ADB 授权不会自动复用。若手机使用「无线调试」配对，在容器启动后运行 `rtc_lab exec scrcpygate adb pair <设备IPv4:配对端口>` 并在提示时输入手机显示的配对码；添加设备仍使用手机显示的**连接端口**，不是配对端口。普通已开启 TCP 调试的测试机按设备提示授权。查看容器内状态用 `rtc_lab exec -T scrcpygate adb devices -l`；不要重启宿主机的 ADB 来修复试跑实例。

访问 `http://127.0.0.1:5001`，在设备管理添加同一 ADB 地址，再打开**单设备投屏**。从其他电脑访问，先在同一局域网使用 SSH 把网页端口转到本机，例如 `ssh -NT -L 5001:127.0.0.1:5001 user@网关`；网页与信令走 SSH，WebRTC 视频 UDP 仍走局域网。默认只监听环回网页端口、使用独立容器和数据卷、无公网映射；宿主网络供 ICE 收集真实的 LAN 地址。端口如已更改，网页和 SSH 转发命令也要用新端口。Android 与浏览器都要能通过 UDP 到网关。这个配置不用于公网，不要开放 ADB，不要复制生产的 `.env`，也不要在两套服务上同时投同一设备。

退出试跑用 `rtc_lab down`（保留独立数据卷）。这次浏览器会话要走 MSE，可执行 `sessionStorage.setItem('sg.webrtc', '0')` 后重新打开投屏。执行 `sessionStorage.removeItem('sg.webrtc')` 恢复。要停用某台设备的 WebRTC，在后台选择该设备并将 WebRTC 设为关闭，保存后在下次起流时生效。

## 配置

在隔离的开发服务设置 SCRCPY_SERVER_VERSION=5.1、SCRCPY_STREAM_MODE=raw、SG_RTC_TARGET 为设备完整地址。SG_RTC_BRIDGE 和 SG_RTC_AGENT 分别指向网关和设备二进制。只有目标精确匹配且程序存在才启用。排查启动可看 `RTC_UPSTREAM_FALLBACK stage=…` 和 `MIRROR_TIMING`（阶段与耗时，不记录 SDP）。`agent_push`/`agent_permissions` 指向 ADB 安装；`upstream_ice` 指向设备到网关的 UDP 候选与路由；`video_handshake` 表示 ICE 成功但没有接到 scrcpy 首个 socket。浏览器投屏记录中的 WebRTC 首帧时间和回退原因用于区分下行握手与解码。

Rockchip 可按需将 SCRCPY_RK_SHORT_GOP_TARGET 设为同一目标。需探测到 OMX.rk.video_encoder.avc、30 FPS、关键帧间隔 1 秒、raw 和 5.1 才请求短关键帧。更频繁的关键帧可能增加带宽或降低相同码率下的细节。启用此项且使用设备端 RTC 时，30 fps 档对采集端使用 31 fps 截止值，给源时间戳波动留出余量。名义编码帧率保持 30，实际输出可能略超 30。严格要求 30 fps 时请不要启用该可选项。

自动网络档在启动时就套用单人可用上行预算。升档前检查最近两个测量窗口的输出是否低于有效预算的 85%，首个窗口用量低于一半时可提前恢复。只记录字节计数，不缓存视频。预算是目标，设备硬编码器可能超出请求值。

未配置 ICE 服务器时，设备上行允许通过已验证的对端反射地址立即提名。若直连握手超时，释放原连接并复用已经上传的设备助手重新协商一次。两次 ICE 等待分别为 1.5 秒和 2.5 秒，进程启动及信令处理另计。配置 ICE 服务器时保留原来的单次协商策略。需要重新构建网关和设备端两个程序。

可选 compose.rtc.yaml 配合 compose.build.yaml 使用，按只读方式挂载 build/rtc，不更改网络和端口。需保证容器用户能执行网关程序、读取设备程序。默认 Docker 网络的 ICE 地址可能无法从设备或观看端到达，需在部署网络另行验收。SG_RTC_IPS 和 SG_RTC_INTERFACES 用逗号分隔，筛选网关本地候选，SG_RTC_ICE_JSON 是网关 Pion 使用的 ICE 服务器数组。浏览器当前只收集本地候选。不要将 ADB 端口发布到公网。中途上行断开由原会话重连流程处理。

SG_RTC_TRACE_GAPS=1 可临时记录本地完整帧间隔至少 90 ms、写入至少 30 ms 或 RTP 序号缺口。source 在设备读出完整帧后计时，hub 在网关重组完后计时。按同一会话的 prev 和 rtp 匹配，分别比较本地时间间隔。write_us 表示本次写入或分发耗时，prev_write_us 表示上一次，holes 表示检测到的缺口次数。诊断默认关闭，记录不含视频或 SDP。该数据无法独立分解 Android 采集、编码和调度时间。

参考 [Pion 广播示例](https://github.com/pion/webrtc/tree/v4.2.30/examples/broadcast)、[Pion H.264 封包实现](https://github.com/pion/rtp/blob/v1.10.6/codecs/h264_packet.go) 和 [scrcpy 5.1 Streamer](https://github.com/Genymobile/scrcpy/blob/v5.1/server/src/main/java/com/genymobile/scrcpy/device/Streamer.java)。协议栈使用 Pion，设备接入、帧依赖校验、分发、信令和播放器生命周期由本项目实现。

### 复现相邻分片乱序与设备 A/B

运行 `cd rtc && go test -mod=readonly -v -run 'TestAdjacentReorder|TestLeadingReorderCannotSplicePictures|TestMissingFragmentStillWaitsForFreshIDR|TestReorderWindowFailClosed'`。回归输入固定为 90 帧，每 30 帧一个 IDR，每组颠倒一个 P 帧的相邻 RTP 分片；还单独覆盖有序输入、确实丢包以及过期乱序。只处理上行同一帧的相邻 RTP 包颠倒，不会修复编码器空档、跨帧乱序或浏览器下行丢包。

实机对照：用独立测试服务，先用原版，再替换为基于本补丁重建的网关 `sg-bridge`（设备端和浏览器不需改动）。在同一设备、同一画质/网络和相同观看人数下重复播放同一段持续运动画面；不要用静止桌面的低帧率判卡顿。确认浏览器实际显示 WebRTC，记录卡住的次数和持续时间。临时打开 `SG_RTC_TRACE_GAPS=1`，按匹配的 RTP 时间戳对照 source 和 hub 的 gap/holes：若空档在 source 已经出现，应另查采集或编码；若只有浏览器卡，检查下行和解码。完成后关闭诊断。不要对公网开放 ADB。


网关有序 24 KiB P 帧分片组装的本地分配基准：`cd rtc && go test -run '^$' -bench BenchmarkGatewayOrderedDelta24KiB -benchmem -cpu=1`。该指标只覆盖组装，不是整机 FPS 或端到端延迟。
