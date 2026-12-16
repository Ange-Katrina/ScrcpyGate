<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="ScrcpyGate logo">

# ScrcpyGate

**在浏览器中查看和控制 Android 设备，按设备分配观看和控制权限。**

[![Builds](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml/badge.svg?branch=dev)](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml?query=branch%3Adev)
[![Container](https://img.shields.io/badge/GHCR-amd64%20%7C%20arm64-2496ED.svg)](https://github.com/Ange-Katrina/ScrcpyGate/pkgs/container/scrcpygate)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

[English](README.md) · 简体中文

[快速开始](#快速开始) · [连接设备](#连接设备) · [配置](#配置) · [日常维护](#日常维护) · [常见问题](#常见问题)

</div>

ScrcpyGate 是基于 [scrcpy](https://github.com/Genymobile/scrcpy) 的自托管投屏服务。服务器通过 ADB 连接 Android 设备，再通过 WebSocket 将 H.264 视频传给浏览器。观看者无需安装 ADB。多人可以同时观看同一台设备，同一时刻只有一名获授权的用户可以操作它。

| 使用场景 | 可以做什么 |
| --- | --- |
| 查看设备 | 在单画面和宫格之间切换。展开设备卡片可查看设备支持的 CPU 使用率、内存占用和温度。 |
| 团队共享 | 分别授予观看和控制权限，设置账号有效期，在后台查看操作记录。 |
| 调整投屏体验 | 选择画质预设和全屏偏好。管理员可以按角色调整工具栏。 |
| 管理自动化任务 | 可选接入 [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript)，在工作台查看任务状态并打开 ALAS 界面。 |

## 快速开始

准备一台安装了 Git、Docker Engine 和 **Docker Compose 插件 2.24.0 或更高版本**的 Linux 主机。主机需要能访问镜像仓库，并能连接 Android 设备或 ADB 服务。

> [!NOTE]
> 本文对应 `dev` 分支。安装脚本默认拉取已发布的 `ghcr.io/ange-katrina/scrcpygate:dev` 镜像。该标签指向的镜像可能与刚克隆的源码版本不同。如需运行当前源码，请将下方的 `./deploy.sh --install` 换成 `./deploy.sh --build-from-source`。

```sh
git clone --branch dev --single-branch https://github.com/Ange-Katrina/ScrcpyGate.git
cd ScrcpyGate
docker compose version
./deploy.sh --install
```

脚本会准备数据目录、初始化管理员账号、启动服务，并等待 `/healthz` 健康检查通过。

1. 首次安装时，保存终端显示的管理员初始密码。
2. 在部署主机上打开 [http://127.0.0.1:5000](http://127.0.0.1:5000)。
3. 使用 `admin` 登录，修改初始密码，然后[连接第一台设备](#连接设备)。

**部署在远程服务器上？** 默认桥接模式只监听服务器本机地址。在自己的电脑上运行以下命令，将 `user@server` 换成实际的 SSH 用户名和服务器地址。保持连接，再用本机浏览器打开上面的网址。

```sh
ssh -N -L 5000:127.0.0.1:5000 user@server
```

如需供多人访问，请配置 [HTTPS 反向代理](#安全与反向代理)。

## 连接设备

1. 在你管理的 Android 设备上开启调试。使用网络 ADB 时，确保部署环境可以连接设备的 ADB 端口。需要配对的设备请先完成配对。
2. 管理员进入**设备管理**（`/devices`），点击**新建设备**，填写 ADB 地址，例如 `192.0.2.10:5555`。无线调试请填写设备显示的连接端口，注意与配对端口区分。若设备弹出调试授权请求，请核对后允许。
3. 在**用户管理**（`/users`）中为其他账号分配设备。只需观看的用户可以仅授予观看权限。
4. 打开**投屏工作台**（`/mirror`），选择设备并开始观看。需要触控、键盘输入或导航操作时，点击**获取控制**。

通过 USB 连接时，如果在宿主机执行 `adb devices` 已能看到手机，请参考 [Host 网络与 USB](#host-网络与-usb)，并使用设备序列号添加设备。

### 工作台操作

| 操作 | 使用方法 |
| --- | --- |
| 返回与主页 | 在画面上单击鼠标右键可返回或唤醒设备，中键可回到主页。触屏设备可使用工具栏。 |
| 输入文字 | 在「更多 → 文本输入」中选择输入方式。本地输入法通过剪贴板粘贴中文和表情，需要当前输入框支持粘贴。设备输入法会将实体键盘按键发送给 Android。 |
| 调整方向 | 旋转本地画面，或选择「更多 → 恢复自动方向」。这不会改变 Android 的旋转设置。 |
| 切换画质 | 在「画面设置」中选择预设。多人共享视频流时，新设置可能延至下次启动投屏时生效。 |

画质预设中的帧率上限和目标码率是编码参数。实际帧率和码率会随画面变化及设备能力波动，静止画面下帧率可能很低。选择 720p 等画质档位时，画面仍保持设备原有的宽高比。

## 其他部署方式

同一实例请选用一种部署方式。以下示例假设你已克隆仓库，正在项目根目录首次部署，并使用默认数据目录 `./data`。

### Docker Compose

手动管理桥接模式时，先为容器用户创建可写的数据目录，再启动镜像并读取初始密码。

```sh
sudo install -d -m 700 -o 100 -g 101 ./data
docker compose up -d --pull always --wait
sudo cat ./data/initial_admin_password.txt
```

首次创建数据库时，默认配置会将自动生成的密码写入上述私有文件。修改或重置密码后，系统会删除该文件。文件保留满 24 小时后，系统也会在下次启动或定期维护时清理它。已有管理员的密码保持不变。

直接使用 Compose 可以省略 `.env`。自定义参数见[配置说明](docs/deployment/configuration.zh.md)。不使用 Compose 时，请参考 [Docker 独立部署指南](docs/deployment/docker-run.zh.md)。

### Host 网络与 USB

在 Linux 上，[compose.host.yaml](compose.host.yaml) 可以让容器复用宿主机的 ADB 服务。先在宿主机执行 `adb devices`，确认设备状态为 `device`。按上节第一条命令准备数据目录，**启动前**在 `.env` 中设置以下参数。

```dotenv
WEB_SCRCPY_BIND=127.0.0.1
WEB_SCRCPY_PORT=5000
ADB_SERVER_SOCKET=tcp:127.0.0.1:5037
```

然后启动服务。

```sh
docker compose -f compose.host.yaml up -d --pull always --wait
```

> [!WARNING]
> Host 模式直接使用宿主机网络。未指定监听地址时，Host 版本默认绑定 `0.0.0.0`，可能允许其他主机访问。请限制 ADB 的访问范围，并在后续管理该实例的 Compose 命令中继续指定 `-f compose.host.yaml`。

## 配置

| 配置位置 | 适用范围 |
| --- | --- |
| [`.env.example`](.env.example) → `.env` | 监听地址、端口、数据目录、镜像、对外访问地址及环境变量。 |
| [`config.example.yaml`](config.example.yaml) → `data/config.yaml` | 可选的分组配置。在 `.env` 中设置 `SCRCPYGATE_CONFIG_FILE=/app/data/config.yaml` 启用。 |
| 管理后台（`/admin`） | 账号、设备授权、登录保护、画质预设、通知推送和各角色的工作台设置。 |

同一参数支持多种配置方式时，优先级从高到低为**后台保存的设置 → 非空环境变量 → YAML 配置 → 内置默认值**。修改 `.env` 后需通过 Compose 重新创建容器，新环境变量才会生效。

### 安全与反向代理

浏览器通过 HTTP 和 WebSocket 访问 ScrcpyGate。服务端负责校验设备权限和控制权。隐藏工具栏按钮只会改变界面显示。请将 ADB 端口限制在可信网络内。

- 反向代理需支持 HTTPS 和 WebSocket 升级。根据实际对外网址设置 `PUBLIC_BASE_URL`、`ALLOWED_HOSTS` 和 `ALLOWED_ORIGINS`。
- 使用 HTTPS 时设置 `SESSION_COOKIE_SECURE=true`。启用 `TRUST_PROXY` 时，`TRUSTED_PROXY_IPS` 仅填写应用实际看到的可信代理地址。
- 参考[反向代理最小配置](docs/deployment/configuration.zh.md#反向代理最小配置)，在部署目录执行 `./deploy.sh --check-production` 检查 `.env`。
- 地域限制建议先用观察模式验证。强制执行时，地域数据库不可用或过期可能导致访问被拒绝。

## 日常维护

在交互式终端运行 `./deploy.sh` 打开菜单，或用 `./deploy.sh --help` 查看完整命令。以下操作适用于安装脚本管理的桥接模式。

| 操作 | 命令 |
| --- | --- |
| 检查环境和服务 | `./deploy.sh --check` |
| 查看状态或最近 100 行日志 | `./deploy.sh --status` · `./deploy.sh --logs 100` |
| 启动、停止或重启 | `./deploy.sh --start` · `./deploy.sh --stop` · `./deploy.sh --restart` |
| 创建或列出备份 | `./deploy.sh --backup` · `./deploy.sh --list-backups` |
| 重置管理员密码 | `./deploy.sh --reset-admin` |
| 卸载服务并保留数据 | `./deploy.sh --uninstall` |

### 备份与恢复

> [!IMPORTANT]
> **请将已有的 `.env` 和 `data/config.yaml` 单独备份到数据目录以外。** 当前备份归档不包含这两个文件。恢复时会替换整个数据目录，原有的 YAML 配置可能丢失。

请将 SQLite 数据库与配套的 `.alas-token-encryption-key` 一起保存。备份含有敏感信息，应限制访问并在其他主机上保留副本。若脚本提示在线快照失败、已改为直接复制数据库文件，请先停服，再重新备份。

恢复前先核对归档和校验和，并另外保存当前数据与配置。执行 `./deploy.sh --restore /path/to/backup.tar.gz` 时，将示例路径替换为实际归档路径。如需先放回 YAML 配置，请加上 `--no-restart`，恢复配置后再启动服务。确认配置及设备访问正常后再清理旧副本。

### 更新版本

更新前请查看[已发布的镜像](https://github.com/Ange-Katrina/ScrcpyGate/pkgs/container/scrcpygate)和[备份注意事项](#备份与恢复)。服务运行时，可用以下命令从已配置的镜像来源更新。

```sh
./deploy.sh --update
```

指定镜像时，执行 `./deploy.sh --update --image IMAGE_REFERENCE`，将 `IMAGE_REFERENCE` 换成实际镜像引用。如需固定版本，建议使用已发布的镜像摘要（digest）。脚本会检查服务健康状态，新镜像启动失败时会尝试恢复旧镜像。

**回滚镜像会保留数据库变更。** 如果新旧版本的数据库结构不兼容，可能需要恢复配套的数据备份。更新镜像也不会覆盖宿主机上的部署脚本和 Compose 文件，跨版本升级时请单独核对这些文件。

## 常见问题

| 现象 | 优先检查 |
| --- | --- |
| 只有服务器本机能打开登录页 | 使用[快速开始](#快速开始)中的 SSH 隧道，或配置反向代理。 |
| 管理员能看到设备，普通用户看不到 | 在「用户管理」中检查设备授权和账号有效期。 |
| 手机一直离线 | 检查 ADB 地址、设备授权和容器网络连通性。USB 模式还需检查宿主机 ADB 服务和设备序列号。 |
| 通过代理能打开页面，但无法投屏 | 检查 WebSocket 升级配置，并核对访问来源的协议、域名和端口。 |
| 容器提示 `.init-db.lock` 权限不足 | 确认挂载的数据目录允许 UID 100、GID 101 的容器用户写入。 |
| 地域规则阻止管理员访问 | 在宿主机执行 `./deploy.sh --geo-off`，再检查访问规则和地域数据库状态。 |

## 本地开发（Uvicorn）

准备 Python 3.12，在宿主机安装 ADB，然后从仓库根目录启动。开发环境使用独立数据目录，避免影响已有部署。

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
export WEB_SCRCPY_DATA_DIR="$HOME/.local/share/scrcpygate-dev"
export PUBLIC_BASE_URL=http://127.0.0.1:5000
export ALLOWED_HOSTS=127.0.0.1,localhost
export SESSION_COOKIE_SECURE=false
python -m uvicorn app.main:app --host 127.0.0.1 --port 5000
```

直接运行 Uvicorn 时，应用从进程环境读取变量，不会自动加载 `.env`。需要覆盖默认值时，请参照[配置说明](docs/deployment/configuration.zh.md)导出对应变量。静态前端无需构建。

[贡献指南](CONTRIBUTING.md) · [界面布局](docs/contributing/ui-layout.zh.md) · [持续集成与发布](docs/deployment/ci-cd.zh.md) · [报告安全问题](SECURITY.md)

本项目采用 [Apache 2.0 许可证](LICENSE)。随附软件及其许可证见[第三方组件说明](THIRD_PARTY.md)。
