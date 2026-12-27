# ScrcpyGate 部署与使用

[返回首页](../../README.zh.md) · [English](guide.md)

## 快速开始

安装 Docker Engine 和 Compose 插件 2.24+，在存放 Compose 文件的目录操作。默认只监听宿主机 `127.0.0.1:5000`。远程部署时，在自己的电脑上保持下列 SSH 连接，再打开 [本机登录页](http://127.0.0.1:5000)。已设置 HTTPS 公网地址时直接访问该域名。

```sh
ssh -N -L 5000:127.0.0.1:5000 user@server
```

### Docker Compose

按[快速开始](../../README.zh.md#快速开始)下载 `compose.yaml`。整套版还需将 `compose.full.yaml` 放在同一目录。网关默认从 `ghcr.io/neanc/scrcpygate:latest` 拉取，支持 Linux amd64 和 arm64。

| 目标 | 启动命令 | 首次配置 |
| --- | --- | --- |
| 已有手机或模拟器 | `docker compose up -d --wait` | 添加设备，需要时启用 ALAS |
| 同时创建模拟器和 ALAS | `docker compose -f compose.full.yaml up -d --wait` | 自动建立 `admin → ReDroid → alas` 关联 |

只执行一行。独立版使用项目 `scrcpygate`，整套版使用 `scrcpygate-full`，文件不能叠加。下文命令和后台解封提示以独立版为例，整套版在 `docker compose` 后始终加 `-f compose.full.yaml`，包括查看密码、日志和备份前停服。

```sh
docker compose ps
docker compose exec scrcpygate cat /app/data/initial_admin_password.txt
```

用 `admin` 登录后改密，密码文件随即删除。忘记密码时，在可信终端执行以下命令重置管理员密码并妥善保存输出。

```sh
docker compose exec -e SCRCPYGATE_SHOW_GENERATED_PASSWORD=true scrcpygate /app/bin/scrcpygate reset-admin
```

### 整套版的首次启动

- 使用支持 BinderFS 和 PSI 的 Linux x86_64 主机。只有 ReDroid 使用 `privileged`。先确认主机允许特权 Android 容器，避免让多个实例争用同一组旧式 Binder 设备。
- ScrcpyGate 首次创建管理员时生成内部令牌，保存加密凭据，将连接地址设为 `http://alas:22267`。网关把镜像中的配套模块写入 `link` 卷，ALAS 以只读方式加载模块和令牌。已有管理员的网关不会重复创建绑定或覆盖设置。
- [NEANC 的 ALAS Docker 环境](https://github.com/NEANC/Linux-X86-Conda-or-Pixi-ALAS/tree/master/Docker) 使用 `ghcr.io/neanc/alas-pixi-alpine:latest`。空卷会克隆 [AzurLaneAutoScript](https://github.com/LmeSzinc/AzurLaneAutoScript)，从模板生成 `config/alas.json`，设备为 `redroid:5555`。首次启动需能访问镜像仓库及 GitHub。ALAS 首次下载预留 30 分钟，接口就绪后即可使用。以后使用卷内源码和配置。
- 三项服务健康后，在工作台打开 ReDroid 即可投屏。新安装只启动 ALAS 界面和配套接口。请自行安装游戏、登录及选择要运行的任务。

## 连接设备

在「设备管理 → 新建设备」填写 ADB 地址，显示名称可留空。保存时网关会尝试连接。选中在线设备打开投屏，获取控制权后再操作。普通用户需要管理员分配设备及相应权限。

| 已有设备 | 填法 |
| --- | --- |
| 网络 ADB，端口为 5555 | 只填 IP，如 `192.168.1.30` |
| 非默认端口或同一 Docker 网络的服务 | `192.168.1.30:37121` 或 `emulator:5555` |
| Android 无线调试 | 先在网关容器内配对，再填手机显示的连接端口 |

```sh
docker compose exec scrcpygate adb pair 192.168.1.30:37001
docker compose exec scrcpygate adb devices -l
```

示例中的配对端口和连接端口不同，请按手机显示值替换。提示「等待设备授权」时在设备上确认。提示「网络不可达」时检查容器到设备的路由、防火墙和调试端口。使用 USB 时让网关连接可访问该手机的 ADB 服务，再填其列出的设备序列号。默认容器不挂载宿主机 USB。

### 工作台操作

| 操作 | 使用方法 |
| --- | --- |
| 返回与主页 | 在画面上单击鼠标右键可返回或唤醒设备，中键可回到主页。触屏设备可使用工具栏。 |
| 多指触控 | 获取控制后，可在画面上双指缩放，也可用两指按住不同位置，同时用第三指拖动。抬起任意一指，其余触点仍可操作。最多支持 10 个同时触点，实际数量取决于触屏和浏览器。切换标签页或旋转画面会结束当前手势。 |
| 输入文字 | 在「更多 → 文本输入」中选择输入方式。本地输入法通过剪贴板粘贴中文和表情，需要当前输入框支持粘贴。设备输入法会将实体键盘按键发送给 Android。 |
| 调整方向 | 旋转本地画面，或选择「更多 → 恢复自动方向」。这不会改变 Android 的旋转设置。 |
| 切换画质 | 在「画面设置」中选择预设。多人共享视频流时，新设置可能延至下次启动投屏时生效。 |

画质预设中的帧率上限和目标码率是编码参数。实际帧率和码率会随画面变化及设备能力波动，静止画面下帧率可能很低。选择 720p 等画质档位时，画面仍保持设备原有的宽高比。

## 连接 ALAS

整套版已完成连接。独立版默认关闭 ALAS，管理员可在「ALAS 管理」中手动接入或跳过向导。停用后保留原连接和用户绑定，工作台隐藏相关入口。需要时从「连接设置」重新启用。

### 1. 在 ALAS 主机上准备 Runtime

已有 Runtime 的地址、令牌和绑定可继续使用。新部署无需安装 Gyre 客户端。配套包不包含 ALAS、账号或令牌，使用远端 ALAS 原有的 Python 和依赖。模块与原生 WebUI 共用进程和端口，沿用受鉴权的 `/api/gyre` 接口。

1. 在「ALAS 管理」下载配套包，解压到 ALAS 目录旁。镜像已包含离线包。直接运行网关源码时，先在项目根目录创建 `build`，用 Go 1.27 在 POSIX shell 或 PowerShell 7.4 以上运行 `go -C server run ./cmd/alas-package > build/alas-runtime.zip`。
2. 按包内 README 设置 `ALAS_PYTHON`。Windows 运行 `start.cmd init D:/ALAS`，Linux 运行 `sh start.sh init /srv/ALAS`。首次初始化只写入私有的 `config.json`。默认地址为 `127.0.0.1:22267`。跨机器时用 `--host` 指定受保护的内网接口。Compose 用户按包内示例挂载到原 ALAS 服务。
3. 停止原 WebUI 后运行 `start.cmd start` 或 `sh start.sh start`。将 `config.json` 中的 `api_token` 填入初始化向导并验证。限制原生面板的网络访问，跨不可信网络使用 HTTPS 或安全隧道。
4. 升级前备份配置和原入口，解压到新目录，核对 `manifest.json` 并安全复制旧 `config.json`。先停旧再启新。验证失败时停新并恢复原启动入口。不要同时启动两个实例。

### 2. 选择 ScrcpyGate 能访问的地址

下表示例假设 Runtime 端口为 `22267`。按实际部署替换地址和端口。只填写协议、主机和端口，ScrcpyGate 会自动添加接口路径。

| 部署方式 | Runtime URL 示例 |
| --- | --- |
| ALAS 位于另一台局域网主机，或运行在桥接容器的宿主机上 | `http://192.168.1.20:22267`，Runtime 需监听可达的内网接口 |
| 两个容器在同一个 Docker 网络中，Runtime 服务名为 `alas` | `http://alas:22267`，使用容器内的监听端口 |
| ScrcpyGate 使用 Host 网络，Runtime 在同一宿主机上 | `http://127.0.0.1:22267` |

桥接模式下，`127.0.0.1` 指向 ScrcpyGate 容器自身。请限制 Runtime 端口的访问来源，跨不可信网络时使用受信任的 HTTPS。不要把 Token 写入 URL。

### 3. 保存并验证连接

管理员打开 **ALAS 管理 → 连接设置**（`/alas`），开启「启用 ALAS 服务」。需要工作台入口时，同时开启「在工作台显示 ALAS」。

![ALAS 连接设置，示例地址已填写，API Token 留空以便演示](../assets/screenshots/zh-CN-alas.png)

填写 **Runtime URL** 和 **API Token**，点击「保存连接设置」。重新打开抽屉，点击「检查连接」，确认成功后返回「配置目录」并刷新，检查能否看到预期的配置名称。

> [!IMPORTANT]
> 「检查连接」会使用当前填写的地址和**上次保存的 Token**。首次连接或更换 Token 时，请先保存。保存时留空会保留原 Token。远端 API Token 与 ScrcpyGate 的本地加密密钥用途不同。

### 4. 给普通用户关联设备

在「用户与归属」中选择用户，点击「新增关联」，选择设备和 Runtime 配置。确认用户有该设备的观看权限，按需设置「运行与编辑」和「设为默认」，然后点击「创建关联」。多个用户可以共享同一配置和设备。每个用户的权限和默认配置独立保存，修改共享配置内容会影响所有使用者。一个配置只能绑定一台设备，管理员无需为自己创建用户关联。

共享时不会自动覆盖 OnePush 收件人。请检查旧配置的个人推送目标。升级前备份数据，回退到仅支持单用户归属的版本时请恢复升级前的备份，避免旧版启动时删除共享授权。

用该账号进入投屏工作台，选择关联设备并打开 ALAS，核对配置名称和任务状态。如果管理员能看到配置而用户看不到，请检查用户归属、设备观看权限及工作台入口开关。

### 连接故障排查

| 现象 | 检查项 |
| --- | --- |
| 超时或无法连接 | 从 ScrcpyGate 所在网络检查 Runtime 的监听地址、端口和防火墙。若提示目标不允许，核对 `ALAS_ALLOWED_HOSTS` 和 `ALAS_ALLOWED_CIDRS`。固定内网地址可用 `ALAS_ALLOWED_CIDRS=192.168.1.20/32` 限定范围，修改 `.env` 后重新创建容器。 |
| Token 缺失或无效 | 核对启动当前 Runtime 时使用的 API Token，保存后再检查。若提示解密失败，恢复与数据库配套的 `.alas-token-encryption-key`。 |
| 能打开网页但配置目录为空 | 确认使用配套启动器启动了正确的 ALAS 实例，并且反向代理转发了 `/api/gyre/status` 与 `/api/gyre/configs`。 |

## 安全与反向代理

在根目录 `.env` 写入唯一必需的公网设置，替换为浏览器实际使用的 HTTPS 地址，带上非标准端口。

```dotenv
PUBLIC_BASE_URL=https://gate.example.com
```

将下列片段放入同一宿主机上已配置 TLS 的 Nginx 站点。代理覆盖外部传入的转发头，并将整个域名根路径交给 ScrcpyGate。

```nginx
location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;
}
```

执行 `docker compose up -d --wait scrcpygate` 使配置生效，检查 Nginx 配置并重载。通过域名重新登录，验证投屏和控制。HTTPS 会启用 Secure Cookie。本机反代默认只信任 Docker 网桥的宿主端。其他机器或容器反代见 [可选配置](configuration.zh.md)。

只向外开放反向代理。保持 ADB、ALAS 和内部令牌私有。默认视频和控制均可通过 WebSocket 传输。需要另配 UDP 直连时再读 [WebRTC 说明](../../rtc/README.md)。

## 日常维护

### 备份与恢复

先执行 `docker compose stop`，再用存储系统做一致性快照或归档。用 `docker compose config --volumes` 核对卷名，默认物理卷名前缀为项目名加下划线。

| 卷 | 内容 |
| --- | --- |
| `data` | 数据库、加密密钥、ADB 身份和历史 |
| `link` | 整套版的内部令牌和 ALAS 配套模块 |
| `alas` | 整套版的 ALAS 源码、环境及用户配置 |
| `redroid` | 整套版的 Android 用户数据 |

另存 `.env`、外部密钥和自定义挂载目录。备份含敏感数据，限制访问。恢复时将同一快照的所有卷一并恢复并保留文件权限，再启动同一项目。单独删除 `link` 卷后，已有管理员的网关不会重新签发令牌。`docker compose down -v` 会删除项目卷，日常停服请勿使用。

旧版绑定目录不会自动导入。迁移时停服并复制完整数据，在 `.env` 设置 `WEB_SCRCPY_DATA_HOST=/srv/scrcpygate/data-copy`，确保容器里的 `app` 用户可读写目录。用 [迁移演练](../../server/PREVIEW.md#迁移演练与回退) 检查密钥和数据。两套服务禁止同时写入同一目录。

### 更新版本

先停服备份，再更新对应的 Compose 文件。按[手动部署](ci-cd.zh.md#手动部署)拉取镜像，整套版同时重建 ALAS 容器以加载新模块。卷内 ALAS 源码和配置保留。检查登录、设备和投屏。回退时恢复原镜像、Compose 文件和升级前的数据快照。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 外部电脑无法打开 5000 | 默认是回环绑定，使用 SSH 隧道或 HTTPS 反代 |
| 登录后又回到登录页 | 检查浏览器地址是否与 `PUBLIC_BASE_URL` 一致，检查代理的 Host、协议和可信来源 |
| 网页正常，投屏断开 | 检查 WebSocket 升级头、代理空闲超时及设备授权 |
| 整套启动长时间等待 | 运行 `docker compose -f compose.full.yaml logs --tail 80 alas redroid`，检查源码下载、内核和 Android 启动情况 |
| 切换入口后像新安装 | 核对项目名称、卷和 `WEB_SCRCPY_DATA_HOST`，不要删除旧卷 |

## 本地开发

使用 Go 1.27 和 Android Platform Tools。在源码根目录执行以下命令，本地数据放入独立目录。Windows 打包见 [本地运行](../../server/PREVIEW.md)。

```sh
mkdir -p build
go -C server build -o ../build/scrcpygate ./cmd/scrcpygate
WEB_SCRCPY_INTERNAL_BIND=127.0.0.1 WEB_SCRCPY_DATA_DIR=./build/dev-data ./build/scrcpygate serve
```

[贡献指南](../../CONTRIBUTING.md) · [界面布局](../contributing/ui-layout.zh.md) · [持续集成与发布](ci-cd.zh.md) · [报告安全问题](../../SECURITY.md)
