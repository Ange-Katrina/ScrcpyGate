# ScrcpyGate 可选 WebRTC 视频通道

设备默认不启用 WebRTC。此功能支持 Android ARM64 和 x86_64 设备的 raw 模式。开启 WebRTC 的设备在新投屏会话中使用 scrcpy 5.1，其他设备使用普通投屏设置的版本。设备和浏览器均需通过 UDP 到达网关。

## 实现

设备程序读取当前 SCID 的本机 scrcpy H.264 视频，经一个 WebRTC UDP 连接发给网关。每个浏览器拥有独立的连接和一个待发送帧位。控制仍走原鉴权逻辑及 ADB。设备程序部署和少量信令需要 ADB。桥接程序将兼容流交给本机 Python，供 MSE、宫格及重连使用。回环套接字仅供内部使用。

网关本地创建 offer 与 ADB 推送设备 helper 并行，二者均完成才启动协商。如果前置准备失败，走原有 ADB；如果 ICE 已成功、但设备 helper 未接到 scrcpy 视频 socket，先停掉本次 helper、进程并移除转发，再试一次标准 ADB。不重试已经运行的共享编码器。

工作台首次选中在线、有观看权限且启用 WebRTC 的设备时，可在可见页面的空闲时段预建直连空连接，15 秒未使用就关闭。Chrome 首次初始化仍可能同步阻塞页面。服务端接受请求后才协商媒体。WebRTC 播放元素先挂上页面但不覆盖画面或触控；收到已解码画面才交接，优先使用视频帧回调。若探针因透明而没有回调，80 ms 后有当前画面数据才交接，不能仅凭 metadata 停掉 MSE。首帧超时、连接失败或收包却不解码时回退到 MSE。回退优先恢复对应观看端，不等 Go 连接清理。只补发从 IDR 到最新帧的连续缓存，且须在帧数、字节、队列和 2 秒画面跨度限制内；不把只剩旧 IDR 的预览当成恢复。静止期间没有新画面时，连续缓存不会仅因静置时间变长而失效。缓存不可用时等下一个带配置的 IDR。旧服务端仅在单人且没有待接入观看端、短暂等待后仍无进展时才限频重置编码器。多人观看时不会因回退重置共享编码器，仍可能要等待自然关键帧。换画质使用新的会话代数；退出、撤权或断开视频 WebSocket 时回收对应连接。

带同步帧标记的 5.1 扩展服务端支持在 WebRTC 连通、兼容流恢复缺少完整参考帧，或接收端停滞且网关仍有新画面时请求同步帧。请求按采集会话合并，间隔至少 500 毫秒。换代后撤销，视频不等待。编码器可能忽略请求，静止时仍需要下一次编码输出。低延迟提示开启时，WebRTC 使用配置的帧率上限作为低于 60 FPS 的编码标称值，并尝试只对当前采集线程设置 Android 显示优先级。系统拒绝时保留原优先级。

设备和网关都校验参数集和帧依赖。单路积压或解码端请求关键帧时只让该路等待下一个可独立解码的 IDR，保留正常观看端。网关收到 PLI、FIR、队列溢出或上行参考帧损坏时，将同步帧请求发给所属采集会话，沿用 500 ms 限频。设备到网关的上行最多暂存同一帧内提前到达的 4 个 RTP 分片，支持帧首 FU-A 乱序。只有同一时间戳的缺失包在 8 ms 内补齐才按原序校验并立即分发；正常顺序不查时钟、不等待，不建定时器或跨帧播放队列。更大缺口、超时和确实丢包仍需等新的完整 IDR。不会用旧关键帧拼接不连续的 P 帧。极静态画面可能保持原播放器。

直连按到达间隔与源时间戳差值连续修正 RTP 时间，限制补偿量并保留正常回绕。大于 24 包的画面每 12 包按发送进度分批，设备端和网关分别以 2 ms、4 ms 为帧内调度预算。系统调度可能导致实际耗时超出预算。每个观看端仍只有一个待发帧位，不增加直连播放缓冲。

直连浏览器收到可用的 IPv4 或 mDNS 主机候选后最多再收集 100 ms，收集总上限 900 ms。播放中断连 450 ms 后，同一观看端仅尝试一次 ICE 重协商，保留原视频轨。4.5 秒内未恢复则回退到 WebSocket。中转模式不使用直连重协商，也不切换为直连。

自动网络档优先读取观看端最近的 WebRTC 收包、丢包、候选对往返时间、抖动和 NACK 增量。重复、过期或空采样不提供新的调速依据。共享模式下，只有一端持续异常且另有至少两端媒体健康时暂停升码，其他观看端的画质仍受总预算和服务端队列限制。控制者优先策略与旧客户端的探针兼容逻辑保留。

## 使用已发布的 WebRTC 镜像

使用包含共享端口功能的镜像和配套的 `compose.yaml`。老版本只拉镜像不会更新部署目录里的文件。先备份数据和原配置，合并下文的 UDP 映射，保留自己的 HTTP 绑定、数据目录和 WAF 配置。确认镜像已发布后，维护时段在原目录执行 `sh ./deploy.sh --update --image ghcr.io/ange-katrina/scrcpygate:dev-WebRTC`。重建容器会中断观看。镜像自带 /app/bin/sg-bridge 和 /app/bin/sg-android。若使用了自定义助手，需同步更新或切回内置程序。

打开管理后台的「画质与传输 → 运行设置」，在「配置范围」选中测试设备，开启「WebRTC 视频（5.1 · raw）」并保存。使用 raw 模式，等原投屏会话结束后重新打开单设备投屏。若 UDP 连接失败，页面可回退到 MSE。

在「画质与传输 → 传输链路」点击「WebRTC 与 scrcpy 设置」可直接打开全局开关和普通投屏的版本选择。全局开关默认开启，允许按设备启用 WebRTC。关闭后新投屏走普通 ADB，已有 WebRTC 观看端继续播放，新加入的观看端使用 WebSocket。重新开启后保留单台设备的选择。普通投屏可选 3.1 或 5.1，保存后下次启动投屏时生效。

可选环境变量 SG_RTC_TARGET 将 WebRTC 限定到一个完整的 ADB 地址。环境变量 SCRCPY_SERVER_VERSION=5.1 的旧部署继续默认启用该目标，后台可对它选择关闭或继承。目标留空时由管理员逐台开启。网页调整普通投屏的版本不会改变这个规则。

## WAF 与共享 UDP 端口

| 用途 | 默认路径 |
| --- | --- |
| 网页、登录、控制、信令、WebSocket 视频 | 现有 HTTPS/WSS 入口 → WAF → 应用 TCP 5000 |
| 设备 WebRTC 上行 | Android → Docker 宿主机内网 IPv4 的 UDP 5001 → 容器 UDP 5001 |
| 公网 WebRTC 观看 | 浏览器 ↔ 公网 UDP 5001 ↔ Docker 宿主机内网 IPv4 的 UDP 5001 ↔ 容器 UDP 5001 |

1. 使用默认 bridge 网络时，在原有网页端口旁保留新版 `compose.yaml` 的 UDP 映射。默认等价于 `5001:5001/udp`。可用 `SG_RTC_UDP_BIND` 限定发布到的宿主 IPv4，默认发布到全部 IPv4 接口。修改监听端口 `SG_RTC_UDP_PORT` 后需同步修改转发并重建容器。用 `docker compose port --protocol udp scrcpygate 5001` 确认发布结果。宿主网络模式没有 Docker 端口映射。
2. 在「画质与传输 → 运行设置 → 全局设置 → 传输与连接」填写「网关内网 IPv4」。桥接模式填设备可达的 Docker 宿主地址，例如 PVE 内运行 Docker 的虚拟机地址。不要填 Android 地址。原生网卡地址已经可达时可留空。允许设备到网关的 UDP 及返回流量。
3. 仅内网观看可留空「WebRTC 公网地址」。公网观看时，在路由器上将一个外部 UDP 端口转发到宿主机的 UDP 5001，检查各层防火墙。网页填对应的公网 IPv4 或直达该入口的域名及外部端口。域名可使用 DDNS 的 A 记录，不带协议、端口或路径。仅指向 HTTP 代理的域名不能代替 UDP 转发。未指定公网端口时，默认跟随网关监听端口。只有外部端口不同才需要另填，例如公网 UDP 55001 映射到宿主 UDP 5001 时网页填 55001。CGNAT 下需先具备可入站的 UDP 路径。
4. 保存后新观看端使用最新的候选地址，设备上行在下次起流时读取内网地址。网页不会修改路由器、容器或防火墙。内网和公网应分别用单画面验证。原生 ICE 候选保留，域名解析失败时仍可走可达的内网路径。

对应的环境变量为 `SG_RTC_LAN_IP`、`SG_RTC_PUBLIC_HOST`、`SG_RTC_PUBLIC_PORT`。默认部署使用一个应用进程。该进程中的所有设备和观看端共用一个网关 UDP 端口，最后一路采集停止后释放监听。多实例请为各实例安排独立的绑定地址或端口。客户端源端口由系统分配。另配 STUN/TURN 服务时还需允许相应出站流量。保持 ADB 和后端 TCP 5000 在受信任网络内。

## Cloudflare Realtime TURN 与海外流畅模式

管理员在「画质与传输 → 运行设置 → 传输与连接 → Cloudflare TURN 中转」选择关闭、自动或仅 TLS 443。网页设置覆盖环境默认值。保存后刷新工作台并重新连接，已有连接不会中断。密钥状态仅表示两项已填写。

默认走原有的局域网或公网直连。海外用户可以在「投屏偏好 → 观看线路」里选择「双端中转」或「海外流畅」。偏好保存在当前浏览器，下次连接生效。单画面 WebRTC 才会申请中转，Android 到网关、手机控制和其他观看端沿用原路径。

1. 在 [Cloudflare Realtime TURN](https://developers.cloudflare.com/realtime/turn/generate-credentials/) 创建 TURN Key。将 Key ID 和该密钥的 API Token 分别写入服务器部署目录的私有 `.env` 文件，变量名为 `SG_TURN_KEY_ID` 和 `SG_TURN_KEY_API_TOKEN`。不要上传该文件，也不要把服务端密钥填进网页、公网地址或 `SG_RTC_ICE_JSON`。
2. 使用包含此版前端、Python 与 Go 网关的同一镜像，在维护窗口重新创建容器以加载环境。保留 WAF、HTTPS、WebSocket 和 UDP 5001。网关需要通过 HTTPS 443 访问 `rtc.live.cloudflare.com`。默认值 `SG_TURN_TRANSPORT=auto` 让网关与浏览器各自并行收集 `turn.cloudflare.com` 的 UDP 3478、UDP 443 和 TLS 443 中转候选，仅使用[官方接口](https://developers.cloudflare.com/realtime/turn/generate-credentials/)实际返回的地址。两端有可用 IPv4 中转候选后最多再收集 250 毫秒，若提前完成则立即发送。ICE 决定可用路径，不保证选中最低延迟节点。海外 UDP 不稳定时可在部署目录的 `.env` 设置 `SG_TURN_TRANSPORT=tls`，选用中转的观看端和网关都只向该 TURN 域名发起 TLS 443 出站连接。无需新增入站映射。此选项不改变直连、设备上行和播放器缓冲。Cloudflare 未返回 TLS 地址时，该次中转协商失败并保留兼容播放。
3. 页面和视频 WebSocket 均使用现有可信代理规则识别客户端地址。只向识别为公网地址的观看端提供选项。若反代传来的是内网地址，请检查 WAF 是否正确追加来源地址并仅信任实际代理。局域网、来源未知或未配置密钥时不启用此功能。通过公网出口回流的内网客户端可能被识别为公网，默认仍走直连。
4. 两端分别申请 4 小时临时凭据。中转要求浏览器及网关均只协商 relay 候选。观看端可在 Chrome 的 `chrome://webrtc-internals` 核对选中候选对的两端类型。中转未就绪时保留兼容画面，失败后回退 WebSocket。长时间观看请留意凭据有效期，目前没有无缝续期。

「双端中转」使用浏览器默认缓冲。「海外流畅」向支持该能力的浏览器请求 100–200 ms 抖动缓冲，遇到丢包、抖动或冻结时上调，连续稳定后逐步降低。目标值与实际时延可能不同，未支持的浏览器继续使用默认缓冲。此设置不会改变共享编码器码率。中转消耗 [Cloudflare 流量额度](https://developers.cloudflare.com/realtime/pricing/)，跨境效果需在实际线路验证。

## Docker 下已开启却显示 WebSocket

单画面先用 WebSocket 出图，浏览器解码到 WebRTC 首帧后才切换。如果运行日志先出现 `RTC_ICE_RETRY`，接着出现 `RTC_UPSTREAM_FALLBACK stage=upstream_ice reason=TimeoutError`，设备到网关的连接没有建立。此时继续走 ADB 和 WebSocket。新版在状态栏标出「WebSocket · 已回退」，悬停画质可看原因。正常未启用、宫格以及浏览器端回退是不同情况。

先用 `docker inspect -f '{{.HostConfig.NetworkMode}}' scrcpygate` 确认模式。查看启动采集时是否出现 `RTC_GATEWAY_READY udp_port=5001`。监听成功只说明网关已绑定端口。上行超时优先检查宿主内网地址、容器映射和设备到宿主的 UDP 路径。上行成功但外网浏览器回退时，检查公网地址、外部端口及转发。WAF 的 HTTP 反代只负责网页和 WebSocket。

### Linux 预构建镜像可选宿主网络

仅适用于网关宿主和 Android 可通过局域网 UDP 通信的部署。宿主指运行 Docker 的 Linux 实例，可能是 PVE 内的虚拟机或 LXC。此方法取消容器网络隔离，需先评估宿主端口冲突、WAF 到应用的访问、可信代理和防火墙。外网浏览器仍需单独可用的 UDP 路径或 ICE 中继。网页访问成功不能证明该路径可用。

1. 部署目录使用配套新版 `deploy.sh` 和 `compose.host.yaml`。只拉镜像不会更新这些文件。备份 `.env` 和数据，保留原先的镜像引用与网页监听地址。若 WAF 在本机，优先保持网页监听 `127.0.0.1`。若在其他主机，保留原先能被它访问的内网地址。只信任实际代理来源。
2. 在该目录 `.env` 设置 `SCRCPYGATE_NETWORK_MODE=host`，设 `SG_RTC_IPS` 为 Linux 上 `ip -4 route get <设备的局域网地址>` 返回的本机 `src` 地址。它筛选本机接口，不能把容器地址转换成宿主地址。仅使用网络 ADB 且希望与宿主 ADB 分离时，设置 `ADB_SERVER_SOCKET=localfilesystem:/tmp/scrcpygate-adb.sock`。若原本有专用 ADB 服务，保留原设置。
3. 在无人观看的维护时段执行 `sh ./deploy.sh --restart`。这会重建容器、中断现有会话。检查 `docker inspect -f '{{.HostConfig.NetworkMode}}' scrcpygate` 显示 `host`，并检查网页、设备状态与新开的单画面投屏。已存在的旧采集不会在观看中无缝切换协议。
4. 此后可继续执行 `sh ./deploy.sh --update --image ghcr.io/ange-katrina/scrcpygate:dev-WebRTC`。脚本读取部署目录的 `.env`。需要切回时显式写入 `SCRCPYGATE_NETWORK_MODE=bridge`，恢复原来的 ADB 和 SG_RTC_IPS 配置，再在维护时段执行 `sh ./deploy.sh --restart`。CLI 不接管自定义 Compose 叠加文件或独立试验容器。

## 构建和测试

使用 Go 1.25 或更高版本。从项目根目录运行：

~~~sh
sh rtc/build.sh         # 按本机架构构建 Linux 网关 + 两种 Android helper
sh rtc/build.sh arm64   # 从其他电脑给 Linux ARM64（如 AM60）交叉编译
(cd rtc && go test -mod=readonly ./... && go vet -mod=readonly ./...)
python -m unittest tools.check_rtc tools.check_multiview tools.check_scrcpy_wire tools.check_viewer_policy
node --test tools/check_rtc_viewer.js tools/check_video_startup.js
~~~

网关 `build/rtc/sg-bridge` 按服务器架构构建。每种镜像都包含 ARM64 的 `sg-android` 和 x86_64 的 `sg-android-amd64`。网关在建立设备上行时通过 ADB 读取 `ro.product.cpu.abi`，根据 `arm64-v8a` 或 `x86_64` 选择程序。同一上行的多个观看端共用一次检测。未识别的 ABI 或缺少对应文件时回退到普通投屏。

自定义部署可指定网关 `SG_RTC_BRIDGE`、ARM64 程序 `SG_RTC_AGENT` 和 x86_64 程序 `SG_RTC_AGENT_AMD64`。最后一项默认在 ARM64 文件路径后追加 `-amd64`。使用挂载目录时请重新构建并一并挂载两个设备程序。

### 独立局域网试跑（Linux Docker）

在 AM60 等实际 Linux Docker 宿主机上，从此分支源码构建。需要 Docker Compose 2.24+、Python 3 和 iproute2；不要从另一个 Docker context 或远程客户端代跑。准备一台未被生产服务使用、已开启调试的 ARM64 或 x86_64 Android 设备。用网关的内网 IPv4 和测试设备的实际 ADB 连接地址填写 `.env.rtc-lab`：

~~~sh
cp rtc/env.lan.example .env.rtc-lab
# 编辑 .env.rtc-lab：SG_RTC_LAB_TARGET=设备IP:端口，SG_RTC_LAB_LAN_IP=网关LAN地址
sh rtc/build.sh                # AM60 会得到 arm64 网关及两种设备 helper
python3 rtc/check_lab.py        # 只读；不启动 Docker 容器、不连设备
rtc_lab() {
    docker compose --project-name scrcpygate-rtc-lab --env-file .env.rtc-lab \
        -f compose.build.yaml -f compose.rtc.yaml -f compose.rtc.lan.yaml "$@"
}
rtc_lab up -d --build --wait
rtc_lab exec -T scrcpygate python -m app.cli initial-password
~~~

预检读取 Compose 的实际配置，检查宿主网卡、HTTP 和 UDP 端口占用及两个 helper 的 ELF 架构。ADB 授权和 UDP 连通性需另外实测。用 `ip -br -4 addr show up` 找宿主内网地址。试跑环境的 HTTP 与 UDP 可同为 5001，协议相互独立。若有冲突，分别调整 `SG_RTC_LAB_HTTP_PORT` 和 `SG_RTC_UDP_PORT` 后重新预检。

试跑容器使用自身文件系统内的 ADB socket，不占用或复用宿主机的 TCP 5037。已有的宿主机 ADB 授权不会自动复用。若手机使用「无线调试」配对，在容器启动后运行 `rtc_lab exec scrcpygate adb pair <设备IPv4:配对端口>` 并在提示时输入手机显示的配对码；添加设备仍使用手机显示的**连接端口**，不是配对端口。普通已开启 TCP 调试的测试机按设备提示授权。查看容器内状态用 `rtc_lab exec -T scrcpygate adb devices -l`；不要重启宿主机的 ADB 来修复试跑实例。

访问 `http://127.0.0.1:5001`，在设备管理添加同一 ADB 地址，再打开**单设备投屏**。从其他电脑访问，先在同一局域网使用 SSH 把网页端口转到本机，例如 `ssh -NT -L 5001:127.0.0.1:5001 user@网关`；网页与信令走 SSH，WebRTC 视频 UDP 仍走局域网。默认只监听环回网页端口、使用独立容器和数据卷、无公网映射；宿主网络供 ICE 收集真实的 LAN 地址。端口如已更改，网页和 SSH 转发命令也要用新端口。Android 与浏览器都要能通过 UDP 到网关。这个配置不用于公网，不要开放 ADB，不要复制生产的 `.env`，也不要在两套服务上同时投同一设备。

退出试跑用 `rtc_lab down`（保留独立数据卷）。这次浏览器会话要走 MSE，可执行 `sessionStorage.setItem('sg.webrtc', '0')` 后重新打开投屏。执行 `sessionStorage.removeItem('sg.webrtc')` 恢复。要停用某台设备的 WebRTC，在后台选择该设备并将 WebRTC 设为关闭，保存后在下次起流时生效。

## 配置

在隔离的开发服务设置 SCRCPY_SERVER_VERSION=5.1、SCRCPY_STREAM_MODE=raw、SG_RTC_TARGET 为设备完整地址。SG_RTC_BRIDGE 和 SG_RTC_AGENT 分别指向网关和设备二进制。只有目标精确匹配且程序存在才启用。排查启动可看 `RTC_UPSTREAM_FALLBACK stage=…` 和 `MIRROR_TIMING`（阶段与耗时，不记录 SDP）。`agent_push`/`agent_permissions` 指向 ADB 安装；`upstream_ice` 指向设备到网关的 UDP 候选与路由；`video_handshake` 表示 ICE 成功但没有接到 scrcpy 首个 socket。浏览器投屏记录中的 WebRTC 首帧时间和回退原因用于区分下行握手与解码。

Rockchip 可按需将 SCRCPY_RK_SHORT_GOP_TARGET 设为同一目标。需探测到 OMX.rk.video_encoder.avc、30 FPS、关键帧间隔 1 秒、raw 和 5.1 才请求短关键帧。更频繁的关键帧可能增加带宽或降低相同码率下的细节。启用此项且使用设备端 RTC 时，30 fps 档对采集端使用 31 fps 截止值，给源时间戳波动留出余量。名义编码帧率保持 30，实际输出可能略超 30。严格要求 30 fps 时请不要启用该可选项。

固定档关键帧间隔校正（实验，默认关闭）。可将 `SCRCPY_RK_FIXED_GOP_TARGET` 设为一台设备的完整 ADB 地址，留空关闭。仅在 WebRTC 5.1、raw、低延迟提示开启、固定网络档、30 FPS、关键帧间隔 1 秒且探测选中 `OMX.rk.video_encoder.avc` 时，向编码器请求 1.04 秒的间隔。上述短 GOP 选项优先。此设置保留标称帧率、采集上限、目标码率、原有发包节奏与播放缓冲。实测周期性紧邻关键帧减少，仍可能因同步帧请求提前输出。设备固件和负载会影响出帧及恢复时间，未证实能减少长卡顿，建议只在测试设备验证。

自动网络档在启动时就套用单人可用上行预算。升档前检查最近两个测量窗口的输出是否低于有效预算的 85%，首个窗口用量低于一半时可提前恢复。只记录字节计数，不缓存视频。预算是目标，设备硬编码器可能超出请求值。

未配置 ICE 服务器时，设备上行允许通过已验证的对端反射地址立即提名。若直连握手超时，释放原连接并复用已经上传的设备助手重新协商一次。两次 ICE 等待分别为 1.5 秒和 2.5 秒，进程启动及信令处理另计。配置 ICE 服务器时保留原来的单次协商策略。需要重新构建网关和设备端两个程序。

可选 compose.rtc.yaml 配合 compose.build.yaml 使用，按只读方式挂载 build/rtc，不更改网络和端口。需保证容器用户能执行网关程序、读取设备程序。默认 Docker 网络的 ICE 地址可能无法从设备或观看端到达，需在部署网络另行验收。SG_RTC_IPS 和 SG_RTC_INTERFACES 用逗号分隔，筛选网关本地候选，SG_RTC_ICE_JSON 是网关 Pion 使用的 ICE 服务器数组。浏览器当前只收集本地候选。不要将 ADB 端口发布到公网。中途上行断开由原会话重连流程处理。

SG_RTC_TRACE_GAPS=1 可临时记录本地完整帧间隔至少 90 ms、写入至少 30 ms 或 RTP 序号缺口。source 在设备读出完整帧后计时，hub 在网关重组完后计时。按同一会话的 prev 和 rtp 匹配，分别比较本地时间间隔。write_us 表示本次写入或分发耗时，prev_write_us 表示上一次，holes 表示检测到的缺口次数。诊断默认关闭，记录不含视频或 SDP。该数据无法独立分解 Android 采集、编码和调度时间。

参考 [Pion 广播示例](https://github.com/pion/webrtc/tree/v4.2.30/examples/broadcast)、[Pion H.264 封包实现](https://github.com/pion/rtp/blob/v1.10.6/codecs/h264_packet.go) 和 [scrcpy 5.1 Streamer](https://github.com/Genymobile/scrcpy/blob/v5.1/server/src/main/java/com/genymobile/scrcpy/device/Streamer.java)。协议栈使用 Pion，设备接入、帧依赖校验、分发、信令和播放器生命周期由本项目实现。

### 复现帧内分片乱序与设备 A/B

运行 `cd rtc && go test -mod=readonly -v -run 'TestAdjacentReorder|TestLeadingReorderCannotSplicePictures|TestMissingFragmentStillWaitsForFreshIDR|TestReorderWindowFailClosed|TestMultipleReorderedFragments'`。回归输入固定为 90 帧，每 30 帧一个 IDR，每组颠倒一个 P 帧的相邻 RTP 分片；还单独覆盖有序输入、确实丢包以及过期乱序。只处理上行同一帧内的有限乱序，不会修复编码器空档、跨帧乱序或浏览器下行丢包。

实机对照：用独立测试服务，先用原版，再同步替换对应版本的设备助手、网关、Python 和浏览器代码。在同一设备、同一画质/网络和相同观看人数下重复播放同一段持续运动画面；不要用静止桌面的低帧率判卡顿。确认浏览器实际显示 WebRTC，记录卡住的次数和持续时间。临时打开 `SG_RTC_TRACE_GAPS=1`，按匹配的 RTP 时间戳对照 source 和 hub 的 gap/holes：若空档在 source 已经出现，应另查采集或编码；若只有浏览器卡，检查下行和解码。完成后关闭诊断。不要对公网开放 ADB。


网关有序 24 KiB P 帧分片组装的本地分配基准：`cd rtc && go test -run '^$' -bench BenchmarkGatewayOrderedDelta24KiB -benchmem -cpu=1`。该指标只覆盖组装，不是整机 FPS 或端到端延迟。
