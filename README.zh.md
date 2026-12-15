<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="ScrcpyGate logo">

# ScrcpyGate

**自托管的浏览器投屏与远程控制网关。**

scrcpy server · 原生 WebSocket · Raw v2 分帧 · FastAPI · 前端无需打包

[![Builds](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml/badge.svg?branch=main)](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12-3776AB.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.139-009688.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/docker-amd64%20%7C%20arm64-2496ED.svg)](https://github.com/Ange-Katrina/ScrcpyGate/pkgs/container/scrcpygate)
[![Third party](https://img.shields.io/badge/third--party-THIRD__PARTY.md-lightgrey.svg)](THIRD_PARTY.md)

[English](README.md) · 简体中文

[贡献指南](CONTRIBUTING.md) · [漏洞报告](SECURITY.md)

</div>

---

ScrcpyGate 通过 ADB 驱动官方 **scrcpy server**，把原始 H.264 码流用**原生 WebSocket** 转发到
浏览器，并补齐共享部署真正需要的东西：账号与角色、设备授权、显式控制租约、防篡改审计日志、
画质档位，以及可选的 **ALAS** 集成。

> 它不是把 ADB 直接暴露到网络上的薄壳页面，而是给反向代理 / WAF 后面使用的小型管理网关：
> *谁能看、谁能控、发生了什么* 都是内建能力。

## 安装

```sh
git clone https://github.com/Ange-Katrina/ScrcpyGate.git
cd ScrcpyGate
./deploy.sh --install
```

跑完打开 `http://127.0.0.1:5000`，用 `admin` 登录。

**推荐路径**：安装脚本是受支持的入口 —— 它替你完成配置、构建、启动与健康检查（细节见
[快速开始](#快速开始)）。下面那些是给「想看、想自己驱动每个部件」的人准备的分层入口。

| 路径 | 适用 | 起步命令 |
| --- | --- | --- |
| **[deploy.sh](#推荐-deploysh)** | 首次安装，以及希望被引导的主机 | `./deploy.sh --install` |
| [Docker](#docker-用户-compose) | 你想自己管理 Compose 栈 | `docker compose up -d --pull always` |
| [宿主网络 / USB](#特殊场景-宿主网络与-usb) | 复用宿主 adb server、USB 设备、特殊网络 | `docker compose -f compose.host.yaml up -d --pull always` |
| [开发](#开发-uvicorn) | 从源码直接跑 | `uvicorn app.main:app` |

无论走哪条，跑的都是同一个镜像里的同一个 `app.main:app`。

默认安装不要求完整 `.env`：应用参数由代码中的集中默认值提供，`.env` 只用于覆盖部署专属的值。
两份 Compose 文件都通过可选 `env_file` 读取 `.env`，因此可直接启动一个未配置的实例。
该写法要求 Docker Compose **2.24.0 或更新版本**，启动前可先检查：

```sh
docker compose version --short
```

旧版 Compose 不支持可选 `env_file`，`deploy.sh` 会在执行 Compose 操作前明确退出。

## 目录

- [核心特性](#核心特性)
- [工作原理](#工作原理)
- [快速开始](#快速开始)
  - [推荐: deploy.sh](#推荐-deploysh)
  - [Docker 用户: Compose](#docker-用户-compose)
  - [特殊场景: 宿主网络与 USB](#特殊场景-宿主网络与-usb)
  - [开发: uvicorn](#开发-uvicorn)
- [运维](#运维)
- [高级与故障恢复](#高级与故障恢复)
- [配置](#配置)
- [安全模型](#安全模型)

## 核心特性

| | |
| --- | --- |
| **实时投屏与控制** | 面向网络 ADB 设备，单设备多观看端，同一时刻一个控制者 —— 控制权是带过期的显式租约，管理员强制接管会留审计记录。 |
| **Raw v2 流式通道** | scrcpy server → 每观看端独立有界队列 → WebSocket → 浏览器；关键帧感知恢复、慢观看端隔离、自适应画框，可选低延迟编码器提示。 |
| **跟随设备转屏** | 横竖屏切换保留采集与观看连接；工作台、宫格在解码器切换期间保留上一帧，并加入短暂旋转过渡，遵循系统“减少动态效果”设置。全屏时可请求系统调整屏幕方向。 |
| **账号、角色与权限** | 按用户授权设备，观看与控制分离，会话与到期处理，按角色配置工作台。 |
| **可编排的工作台** | 管理员按角色决定：控制栏按钮、状态条功能块、一级/二级菜单布局、全屏行为开关。 |
| **审计与通知** | 带哈希链的审计事件、告警与保留策略，应用内通知与观看历史。 |
| **ALAS 集成** | 可选：嵌入式 ALAS 界面（带可见性策略边界）、出站网关（主机/CIDR 白名单）、加密令牌和每日保守自愈检查 —— 密钥文件放数据目录，**绝不写进 `.env`**。 |
| **移动优先的前端** | 无打包器的多页静态前端：宫格视图、全屏投屏、边缘把手、触摸映射、中英 i18n。 |
| **Docker 优先** | 多架构镜像（amd64 + arm64）、非 root、健康检查，compose 样例带 `cap_drop: ALL` 与 `no-new-privileges`。 |
| **发布链路** | 镜像出厂前先试跑并扫描，推 GHCR 时带 provenance/SBOM，支持按 digest 部署并自动回滚。每周还会盯着上游 scrcpy：它发了新版就先出一个**未验证的 canary 镜像**，验证通过前 `latest` 不动。 |

## 宫格状态与设备资源

管理员宫格上方列出全部可发现的 ALAS 配置，包括未绑定设备的配置，以迷你胶囊显示名称和当前任务。绿色表示运行，灰色表示空闲或停止，红色表示检查失败，橙色表示等待或过期；悬停及辅助技术可读取完整状态，不显示检查时间。在宫格可见时每 30 秒查询管理员总览并绕过浏览器读取缓存；隐藏标签页或离开宫格后暂停。检查失败与正常停止分别显示。

点击设备卡片上的活动曲线按钮，展开 CPU 使用率、内存、CPU 温度三行数据，再次点击可收起。展开后每 15 秒通过共用串行队列刷新；标签页隐藏时暂停，离开宫格、设备移除或撤权后停止。CPU 为一秒间隔的全核利用率；Android 禁止读取 `/proc/stat` 时，尝试 `dumpsys cpuinfo`，并明确标注为系统最近统计。内存按 `MemTotal - MemAvailable` 计算，不是单个应用的占用。结果（包括指标不可用）缓存十秒，每个应用进程最多两台设备并发采样，CPU/内存 ADB 超时四秒；可选温度查询另设两秒超时，温度失败保留 CPU/内存结果。不支持的指标显示未知，ADB 连接失败与超时分别提示。CPU 温度优先读取 `dumpsys thermalservice` 的当前 CPU 类型传感器，后备读取 `/sys/class/thermal/thermal_zone*/` 中明确命名为 CPU 的可读节点；多个 CPU 传感器取最高读数。不使用缓存、热保护阈值或电池、GPU、机身温度替代；无传感器或权限不足显示不可用，无需电池。数值按绿/橙/红区分，CPU 分界为 60/85%，内存为 70/90%，CPU 温度为 70/85°C；这是视觉参考分级，不是设备专属热保护阈值，未知值保持中性色。采样不启动投屏、不获取控制权，无需增加部署配置或依赖。

宫格、用户卡片和安全表单统一紧凑控件尺寸，并保留触屏点击区域。安全机制沿用管理后台的标题与面板布局，其分区标签及 ALAS 标签采用共享分段控件尺寸。地区库下载配置在桌面将来源、下载内容与连接设置分组并排，限制字段宽度；手机上单列展示。已保存的代理地址继续明文显示，原生文件选择框与其他上传控件对齐。

## 省市归属的覆盖范围

GeoLite2-City 可能只能返回国家，缺失的省市保持未知；IP 归属是估算，不是设备的 GPS 位置。[ip2region](https://github.com/lionsoul2014/ip2region) 可作为后续可选的离线补充来源，官方当前提供独立的 IPv4、IPv6 XDB 库及 Python 客户端，但随仓库提供的数据不定期更新。本版本尚未接入，XDB 不能上传到现有 MMDB 导入入口。后续接入需要标明来源、验证各库，并在来源冲突时保留现有国家访问控制策略。

## 工作原理

```mermaid
flowchart LR
  B["浏览器<br/>投屏 · 宫格 · 管理台"]
  A["FastAPI 应用<br/>app.main:app"]
  D["Android 设备<br/>scrcpy server v3.1"]
  B -- "HTTP" --> A
  A -- "WebSocket · Raw v2" --> B
  A -- "ADB" --> D
  D -- "H.264 · 设备元信息 · 控制" --> A
```

| 路径 | 内容 |
| --- | --- |
| `app/routers/` | HTTP 与 WebSocket 接口 —— 93 条路由：鉴权、设备、投屏、ALAS、管理、审计 |
| `app/mirror_manager.py`、`app/mirror_runtime.py`、`app/mirror_websocket.py` | 会话生命周期、码流分发、每观看端队列、控制租约 |
| `app/scrcpy_demuxer.py`、`app/h264.py` | Raw v2 分帧、NAL / 关键帧处理 |
| `app/alas_*` | ALAS 嵌入传输、策略、网关、密钥、可见性 |
| `app/security.py`、`app/login_guard.py`、`app/audit_*` | 会话、CSRF / Origin 规则、登录防护、审计链 |
| `static/` | 无打包器的前端（页面 + 共享模块 + CSS） |
| `compose.yaml`、`compose.host.yaml` | 两种受支持的部署形态 |
| `docs/` | 高级部署配方（`docker run`）与 README 头图 |
| `tools/` | 部署辅助脚本（不进镜像） |

## 快速开始

**环境要求** —— Linux 主机 + Docker 24 与 Compose v2（安装脚本可以用 `--install-deps` 帮你装），
以及打开 USB 调试、能通过 ADB 访问的 Android 设备。

### 推荐: deploy.sh

```sh
git clone https://github.com/Ange-Katrina/ScrcpyGate.git
cd ScrcpyGate
./deploy.sh --install
```

一条命令，按顺序把首次安装全部做完：

1. 从 `.env.example` 生成 `.env`（或用 `--configure` 进入交互式向导）；
2. 校验配置，并检查端口/容器冲突；
3. 创建数据目录；
4. 拉取发布的 `ghcr.io/ange-katrina/scrcpygate:dev` 镜像并固定运行 digest，再复用 ALAS 令牌加密密钥，或为新数据生成密钥；
5. 修正数据目录属主，使其匹配容器用户（`uid 100` / `gid 101`）；
6. 创建管理员账号并打印密码；
7. 启动整套服务，并等待 `/healthz` 健康门通过。

结束时会打印要访问的地址与管理员密码。源码安装模式下，需要先更新源码再执行安装命令；
已有 `.env` 的值、数据库与密码会保留。日常升级推荐下面的镜像更新方式。

不带参数运行 `./deploy.sh` 会打开交互式菜单，功能与命令行一致 —— 安装/更新、启停重启、状态、
日志、配置、重置管理员、备份、ALAS 令牌状态与迁移、环境检查与卸载。

保留账号和配置重装：先执行 `./deploy.sh --uninstall`，再执行 `./deploy.sh --install`。
普通卸载始终保留 `.env`、本地镜像、数据库及其 ALAS 密钥，重装沿用原密码。
管理菜单中的“更新到已发布镜像”会自动查询 GHCR，按编号选择实际存在的
`latest`（稳定版）、`edge`（main 分支）、`dev`（dev 分支测试版）或最近的正式版本，确认完整镜像地址后才开始更新。
查询需要宿主 Python 3；查询失败时提供标注「未验证」的常用通道，也可使用默认目标或手动输入完整 tag/digest 引用。
输入 **s → 2** 可切换南京大学国内镜像；也可切回 GHCR 官方或配置自定义 GHCR 镜像域名（支持端口和路径前缀）。
版本查询与拉取均使用所选源，成功后记住完整镜像地址；不修改 Docker daemon，也不在失败时偷偷切换来源。
按[南京大学说明](https://doc.nju.edu.cn/books/e1654/page/ghcr)，也可直接执行：

```sh
sudo sh ./deploy.sh --update --image ghcr.nju.edu.cn/ange-katrina/scrcpygate:dev
```

国内源属于第三方缓存，可能存在同步延迟；固定版本或 digest 可减少浮动标签差异。
`latest` 仅在正式发布后存在，换源不能创建未发布的标签。仅有 `edge` / `dev` 时按需要选择对应通道。

**日常更新无需上传源码包**：GitHub Actions 在 `dev` / `main` 推送后构建、验证并发布镜像。
先等待对应提交的 **Builds → Publish verified images to GHCR** 成功，然后在服务器原部署目录执行：

```sh
sudo sh ./deploy.sh --update --image ghcr.io/ange-katrina/scrcpygate:dev
```

这适用于本脚本管理的、正在运行的 bridge 部署，也可从本地源码构建切换到镜像更新。
`dev` 跟随测试分支，`edge` 跟随 main，`latest` 仅随正式版本标签发布，不代表最新提交。
更新会先拉取镜像，再备份数据和配置、重建容器并检查健康；失败尝试回滚镜像。
不会要求重新上传项目，已有账号、数据、密钥和配置继续保留。

当前脚本在更新成功或镜像已相同时记住所选目标；之后只需：

```sh
sudo sh ./deploy.sh --update
```

若服务器仍是旧脚本，继续使用带 `--image` 的完整命令即可；要使用记忆目标和菜单 `dev` 选项，
更新一次 `deploy.sh`。应用镜像更新不会自动覆盖宿主机的部署脚本或 Compose 文件；
只有发布说明要求调整这些文件时才需同步它们。使用 digest/固定版本作为目标会继续保持该版本。
宿主网络部署请按 [对应 Compose 更新步骤](docs/deployment/ci-cd.md#deploy-manually) 操作。

**更新后磁盘越来越满**：菜单 2 是源码构建，会保留 Docker 构建缓存；新镜像替换旧标签后，
还可能留下无标签旧镜像。日常优先用菜单 4 的 GHCR 镜像更新，避免服务器重复构建。
菜单 25「磁盘占用与清理」支持查看占用、清理本项目无标签旧镜像、构建缓存和旧回滚版本：

```sh
sudo sh ./deploy.sh --disk-usage
sudo sh ./deploy.sh --prune-images
sudo sh ./deploy.sh --prune-build-cache
# 小磁盘：清空默认构建器的未使用缓存（不保留 1 GiB）
sudo sh ./deploy.sh --prune-build-cache-all
# 预览并清理旧回滚标签，保留最近一个未被容器引用的版本
sudo sh ./deploy.sh --prune-rollback-images
```

所有清理默认均需确认（自动化可显式传入 `--yes`）；无标签镜像清理只匹配 `io.scrcpygate.managed=true`，不处理旧版未带标识的镜像，
保留带标签的镜像（含回滚镜像）及任何容器引用的镜像。缓存清理作用于当前 Docker context 的默认构建器，
会影响其他项目的构建缓存，尽量保留 1 GiB；它不是磁盘总量上限，自定义 buildx 构建器需单独管理。
缓存仅约 1 GiB 时，保留 1 GiB 的清理可能释放 0B；4 GB 等小磁盘可用子菜单 4 清空未使用缓存。
脚本优先使用新版 `--reserved-space` 参数，旧版使用 `--keep-storage`；不支持保留量参数时停止操作。
子菜单 5 按镜像 ID 保留最近一个未被容器引用的回滚版本（相同镜像的多个标签算一个版本），
保护所有运行中及已停止容器引用的版本、当前配置的镜像引用和无法识别的回滚标签。
删除前显示候选清单，并重新核对标签目标与容器引用；不使用强制删除，不清理任意带标签镜像。
这些操作均不删除容器、数据卷、数据库、密钥和备份。实际释放量以 Docker 输出为准；
镜像与缓存可能共享层，不能将汇总大小相加。释放 0B 仅表示没有符合本次条件的可回收内容。
宿主机旧源码目录、上传压缩包、系统日志以及自定义 buildx 缓存需另外检查，脚本不会自动删除。
GHCR 更新的备份和回滚镜像仍会占空间；可在 `.env` 设置 `SCRCPYGATE_BACKUP_KEEP=3`，
在下次创建备份时保留最近三份常规/更新备份（含配套校验和、配置），恢复前备份和回滚镜像单独保留。
旧脚本的手动清理步骤与范围见 [磁盘维护说明](docs/deployment/ci-cd.md#disk-maintenance)。

菜单中的“卸载 ScrcpyGate”可选择**保留数据卸载**（默认）或**彻底清理**；
如果原密码未保存，请使用 `./deploy.sh --reset-admin`。

需要清除本地数据后全新安装时，才使用 `./deploy.sh --uninstall --purge`。
清理中断或失败会保留 `.env`，可修复原因后重复执行同一命令。项目目录外的数据不会自动删除，
对应配置也会保留，并报告清理未完成。备份不会被删除；迁移部署时须一起保留数据库和匹配的密钥。
交互式彻底清理会要求输入完整数据路径，确认后才开始删除；留空取消，`--yes` 不会跳过确认。
非交互的 `--uninstall --purge` 是明确的破坏性命令，不会再次询问。
如果旧版卸载已删除容器和 `.env`，彻底清理仍可识别默认 `./data` 中带 SQLite 文件头的
`webscrcpy.db` 并清理。无法识别的目录和符号链接会保留；请恢复原 `.env`、核对数据路径后重试。
清理已识别的旧版数据前，会先保存仅含数据路径的最小 `.env`；即使中途已删除数据库，也可再次执行清理。
彻底清理会删除账号、ALAS 凭据和已持久化的 ADB 授权，重装需重新配置。
如果仅丢失 ALAS 密钥，优先使用下方的“仅重置 ALAS Token”恢复方式。
如果旧数据库含加密 ALAS Token 而密钥缺失，脚本会优先提示恢复原密钥。
交互安装会询问是否强行重置 ALAS Token 并继续安装，默认选择“不重置”；确认后只清空 ALAS Token、
生成新密钥，账号、密码、设备和其他配置保留。非交互安装不会自动接受重置，`--yes` 也不会跳过此确认。
确实无法找回时，可明确执行 `./deploy.sh --clear-alas-token`，再重装并重新填写 ALAS Token；
这只清空保存的 ALAS 凭据，不删除账号。已有但无效的密钥文件仍须单独修复，重装不会擅自覆盖。
安装源码修复时不要使用 `--skip-build`。

### Docker 用户: Compose

如果你更想自己驱动整个栈，安装脚本做的其实就是下面这些 —— 只是这些部件都由你自己管：

```sh
git clone https://github.com/Ange-Katrina/ScrcpyGate.git
cd ScrcpyGate
cp .env.example .env

# 在 .env 里设置首启管理员密码（长度至少 MIN_PASSWORD_LENGTH＝12）：
#   INITIAL_ADMIN_PASSWORD=<至少 12 位的强密码>

# 容器以 uid 100(app):gid 101(app) 运行，宿主数据目录必须可被它写入，
# 否则启动即 PermissionError: /app/data/.init-db.lock 并反复重启。
mkdir -p ./data && sudo chown -R 100:101 ./data

docker compose up -d --pull always
```

默认 `compose.yaml` 使用已发布镜像，不会隐式运行 BuildKit。首次安装会拉取配置的镜像，`deploy.sh` 会把实际运行 digest 与 `SCRCPYGATE_UPDATE_IMAGE` 分开保存。需要显式构建当前源码时，使用源码变体：

```sh
docker compose -f compose.build.yaml up -d --build
```

有两件事安装脚本替你做了、而 Compose 不会：上面的数据目录属主，以及创建管理员账号。如果没设密码，
应用会把生成的密码写进 `./data/initial_admin_password.txt`（权限 `0600`，重启保留，改密或重置后删除，满 24 小时后在启动或定期维护时清理），
请及时修改密码。清理仅移除明文文件，账号密码仍有效。已有管理员不会被 `INITIAL_ADMIN_PASSWORD` 覆盖，遗失密码请见[高级与故障恢复](#高级与故障恢复)。

容器入口会为新数据或尚未加密的数据配置 ALAS 密钥，复用已有密钥。
数据库含加密 Token 却缺失密钥时，不生成替代密钥；请恢复匹配密钥，核心服务仍可启动并显示 ALAS 告警。
在 `.env` 中设置 `SCRCPYGATE_ADMIN_PASSWORD_FILE=false` 可关闭首次密码落盘。

容器内 ADB 的授权身份现在保存在 `data/.android`。替换使用旧 `/tmp` 路径的容器前，
请先按 [ADB 迁移步骤](docs/deployment/docker-run.zh.md#5-生命周期与升级) 保留原身份。

### 特殊场景: 宿主网络与 USB

需要容器与宿主共用网络栈时用 `compose.host.yaml` —— 典型场景是复用宿主已有的 adb server
（宿主 `adb devices` 已能看到 USB 直连的手机），或访问只在宿主 loopback 上监听的服务：

```sh
docker compose -f compose.host.yaml up -d --pull always
```

它从 `compose.yaml` 继承整份服务定义，所以环境变量只有一处要维护。这个模式下没有端口映射：
绑定位置由 `WEB_SCRCPY_BIND` / `WEB_SCRCPY_PORT` 决定，记得与 `PUBLIC_BASE_URL` 保持一致。

要让容器使用宿主的 adb server，在 `.env` 里设 `ADB_SERVER_SOCKET=tcp:127.0.0.1:5037`；
反过来，想把 USB 设备直接交给容器则需要 `--device /dev/bus/usb --privileged`。

### 开发: uvicorn

```sh
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export WEB_SCRCPY_DATA_DIR=./data PUBLIC_BASE_URL=http://127.0.0.1:5000 \
       ALLOWED_HOSTS=127.0.0.1,localhost SESSION_COOKIE_SECURE=false
uvicorn app.main:app --host 127.0.0.1 --port 5000
```

> [!IMPORTANT]
> 应用**从不读取 `.env`**（没有 dotenv 装载），只读**进程环境变量**。`.env` 是给
> `docker compose`（`${VAR}` 插值）和 `deploy.sh`（按名取值）用的。直接跑 `uvicorn` 必须自己导出。

## 工作台控制

发送按键、文字或触摸操作前，先获取设备控制权。**更多 → 文本输入 → 实体键盘输入方式**提供两种模式：

- **本机输入法（默认）**：使用电脑输入法选出中文。中文和表情通过设备剪贴板粘贴，手机当前输入框必须支持粘贴。单次文字提交最多 4096 个 UTF-8 字节；超过限制会提示，不会截断后发送。
- **设备输入法**：像 QtScrcpy 的普通键盘路径一样，将实体键盘按键发给 Android。电脑切换为英文输入，手机使用兼容的输入法，在手机端选出中文。此模式需要桌面实体键盘。

在画面上右击可返回或唤醒设备，中键点击可回到主页。**更多**还提供音量、电源键以及明确的关闭/点亮屏幕命令。**关闭设备屏幕**用于请求关闭实体屏幕并继续投屏，支持情况取决于设备。「指令已发送」只表示已传输，请确认设备实际响应。

旋转按钮只改变本地画面；**更多 → 恢复自动方向**恢复自动适配，不修改 Android 的旋转设置。获取控制后，首次上下滚动会通过 ADB 检查前台窗口，结果短暂缓存。仅识别到碧蓝航线时模拟手指滑动，其他应用或识别失败时使用原生滚轮。按住 Alt 可强制使用原生滚轮，Ctrl + 滚轮保留浏览器缩放。滚轮和触摸坐标随显示方向转换。切换方向或离开浏览器时，会在控制通道可用的情况下释放正在进行的手势。

控制协议对应项目自带的 scrcpy **3.1** 服务端。参考上游[键盘说明](https://github.com/Genymobile/scrcpy/blob/v3.1/doc/keyboard.md)、[快捷操作](https://github.com/Genymobile/scrcpy/blob/v3.1/doc/shortcuts.md)与 [QtScrcpy FAQ](https://github.com/barry-ran/QtScrcpy/blob/dev/docs/FAQ.md)。ScrcpyGate 尚未提供 scrcpy 的 UHID/AOA 键盘模式。

**投屏管理**现已覆盖文本输入、全屏自动获取控制、恢复自动方向、音量、电源、设备熄屏/亮屏等功能。管理员和普通用户可分别编排到一级控制栏、二级「更多」或停用；升级保留已有排序与停用设置。停用全屏自动获取控制后，不再自动申请控制权，但保留浏览器原来的偏好值。菜单配置控制工作台界面，不替代设备权限和控制权校验。

2.4.3 起，工作台左侧偏好卡片和设备列表增加了适量宽度与文字尺寸，使实际页面更接近确认的布局。三项偏好仍集中在一张卡片中，使用低调的左侧图标和简短标签。账号有效期仍以仅含剩余天数的小胶囊显示；退出按钮上方保留按账号保存的 ALAS 退出后检测开关，以及按浏览器保存的“投屏自动获取控制”开关。新开关默认关闭；每次开始观看仅在该设备允许控制且控制权空闲时尝试获取一次，不会自动接管他人。原有「更多」中的全屏自动获取控制偏好仍独立保留。

2.4.4 起，账户进入到期提醒窗口后，登录会留在工作台并弹出到期提醒，不再让可选的修改密码提醒先打开账户菜单。强制修改密码仍优先处理。关闭到期提醒后，仅对该账户及该到期日期在当前本地日内不再弹出。

2.4.5 起，工作台顶部状态栏用 **720p**、**1080p** 等常用档位显示标准分辨率上限，切换画质或开始投屏后也使用同一标签。非标准上限仍显示准确的像素值。档位表示配置上限，实际画面继续保持设备比例。本版同时将 Werkzeug 更新至 3.1.9，修复 PYSEC-2026-4312 并满足运行依赖安全检查。

2.4.6 起，主画面区分设备加载中、此账户无设备绑定及设备服务异常；没有设备时隐藏开始观看按钮。底栏键盘保持固定名称，开关状态只跟随主动操作，不再随画面焦点闪变。侧栏收起与展开时，菜单图标保持水平位置，避免先居中再滑动。ALAS 作为核心功能保留一级入口，手机端收纳其他操作时也不会移入更多；推荐布局将其放在观看与控制之后，保留紧凑状态反馈。设备授权与键盘输入路径保持原有行为。

2.6.2 起，宿主网络模式在没有显式内部监听变量时回退使用 `WEB_SCRCPY_BIND` 和 `WEB_SCRCPY_PORT`，直接启动与 Compose 的监听行为保持一致。2.6.1 起，工作台会保留最后一次有效的 ALAS 配置和状态。更新器重启或接口短暂中断时显示“更新中”，按钮不会变成不可用，接口恢复后自动继续轮询。2.6.0 起，鼠标滚轮使用 scrcpy 滚动线协议发送到 Android，并隔离页面滚动。网关新增每日 ALAS 健康检查，检查所有可发现配置；明确异常会自动重启，曾观察到运行后变为停止、空闲或未知的配置也会恢复。检查默认开启，启动 60 秒后首次执行，默认每 24 小时执行一次，可用 `ALAS_HEALTH_CHECK_*` 调整或关闭。2.5.2 起，应用部署参数使用集中代码默认值和可选 `.env` 覆盖，两份 Compose 入口无需完整模板即可启动；宿主端口与容器内部监听分离，管理员、密钥和 GEO 原有机制不变。2.5.1 起，默认安装使用已发布 `dev` 镜像并固定运行 digest，更新来源单独保留，同时提供 `compose.build.yaml` 与 `--build-from-source` 显式源码构建入口。2.5.0 起，底栏最外侧可见按钮自动匹配外框圆角，排序、隐藏和窄屏收纳后重新计算，中间按钮不变。投屏管理提供电脑／手机预览、功能搜索、位置选择、触屏上下排序、当前角色重置草稿、撤销和保存保护。ARM 模拟器菜单移除电源、息屏和亮屏操作；新增安卓通知栏、快捷设置和收起系统面板三个可选功能，默认不启用，可按角色加入菜单。新指令沿用严格 scrcpy 消息校验和原有控制权检查，保留已保存的自定义布局。

### 应用更新与 ALAS 定时更新

ScrcpyGate 在部署服务器上通过 `deploy.sh --update` 和已发布镜像引用更新。更新前在 GHCR 核对标签或 digest；`latest`、`dev`、`edge` 等浮动标签可能在版本号不变时指向新镜像。应用自身不检查或安装更新，也不需要 Docker 访问权限。

ALAS 独立更新。[官方配置模板](https://github.com/LmeSzinc/AzurLaneAutoScript/blob/master/deploy/template)支持在 **ALAS 自己的** `config/deploy.yaml` 中配置（合并到已有分组，不要覆盖整个文件）：

```yaml
Deploy:
  Git:
    AutoUpdate: true
  Update:
    EnableReload: true
    CheckUpdateInterval: 5
    AutoRestartTime: '03:50'
```

`AutoUpdate` 表示启动时更新；`CheckUpdateInterval` 只控制检查间隔（分钟，`0` 关闭）。`AutoRestartTime` 表示每天在该时刻有更新才安装，`null` 关闭，以 ALAS 运行环境时间为准。定时重启需要 `EnableReload` 以及官方 `gui.py` 这类支持重载的启动方式。更新会停止并恢复运行中的实例，等待任务退出超过十分钟时，上游更新器可能强制停止任务。需要可写的 Git 源码目录、能连接上游及安装依赖的权限；只读或仅镜像部署的 ALAS 需采用其镜像更新流程。ScrcpyGate 目前不读取或修改这些设置，因此无法报告 ALAS 是否已启用自动更新。

ALAS 网页的更新按钮通过 PyWebIO 回调执行官方更新器。当前 Alas-Gyre `/api/gyre` 未提供 ALAS 主程序更新接口；其独立 `/runtime/update` 仅更新 Gyre Overlay、启动器与更新器文件，不能用来升级 ALAS 主程序。ScrcpyGate 中的 ALAS 管理入口可打开原生页面。

### 画质与活动记录

预设卡片使用 720p、1080p 等直观档位名称。这些是尺寸上限档位，实际编码尺寸仍保持设备比例，并不固定为标准宽高。

预设一键应用；手动修改分辨率、帧率和码率后，点击 **应用画质** 统一生效，避免输入过程中反复重启视频流。编码参数变化可能短暂重启共享视频流；有其他观看端时，服务端可能先保存偏好、延后重启。

分辨率是 scrcpy 的 **长边上限**，保持设备比例；参考宽高不代表固定输出尺寸。帧率是上限，静止画面自然会降低帧率。日常建议先用 30 fps，游戏可尝试 60 fps；带宽或解码能力不足时先降低分辨率或目标码率。每个观看端分别占用上行带宽。现有管理员预设不会被自动覆盖。这些语义参考 [scrcpy 3.1 官方文档](https://github.com/Genymobile/scrcpy/blob/v3.1/doc/video.md)；[QtScrcpy](https://github.com/barry-ran/QtScrcpy) 同样区分帧率上限与跳过过期帧的低延迟策略。

后台 ALAS 状态将 `idle` 显示为已停止，并显示服务端检查时间；手动刷新会绕过短时状态缓存。

**用户与权限**采用可搜索、筛选的用户卡片。点击卡片可查看登录 IP、上次登录、累计投屏时长、投屏次数、最近开始/结束及当前连接。最近设备记录和登录记录默认收起；展开登录记录时读取审计保留期内最近最多 20 条成功登录。编辑与权限按钮保留在卡片上，重置密码和删除位于详情窗口。

2.3.4 起，用户详情里的删除操作与其他操作使用相同的胶囊形按钮。必须修改密码的账户登录后会立即看到聚焦的密码弹窗；完成修改前不请求设备和通知。普通账户没有设备授权时，工作台左侧明确显示未绑定设备。单画面切换设备时仅关闭浏览器的视频与控制通道，不主动停掉设备流；四秒内切回会尝试利用服务端可配置的观看端重连宽限恢复。手动停止或离开该视图仍会结束观看。

用户时间按浏览器本地时区显示。上次登录指认证成功，不是打开页面；观看时长累加仍保留的视频连接记录，多端同时观看分别计时，刷新或重连会新增次数。新增的 `viewer_watch_start` / `viewer_watch_end` 审计事件包含观看会话 ID 及对应时间戳；不改写历史事件。审计记录支持在分页前按用户和设备筛选，导出使用相同条件。运行日志只筛选有界的近期内容，历史排查请使用审计记录或导出完整日志。

## 运维

CI/CD 验证 amd64 和 arm64 镜像后发布到 GHCR，服务器手动部署。
版本标签、包权限、镜像证明和部署步骤见 [CI/CD 与手动部署](docs/deployment/ci-cd.zh.md)。

产品版本统一定义在 [`VERSION`](VERSION)，版本递增、开发镜像标识与显示规则见
[版本号规范](docs/contributing/versioning.zh.md)。
全部页面的层级、标签、切换和响应式约定见 [界面布局规范](docs/contributing/ui-layout.zh.md)。

在「用户与权限」中，新增用户时可同时授权设备并绑定 ALAS 配置。点击卡片查看详情，点击右上角铅笔编辑账户和权限。

管理员可在「通知推送」配置 ScrcpyGate 的 OnePush `custom` Webhook 或 go-cqhttp/NapCat 接口。
用户详情中的 QQ 可选；留空不外推。设备从在线转离线、账户进入提前提醒窗口或到期时，
服务端按用户定向发送，并按事件去重、失败退避重试。Webhook 正文是 JSON 模板，可用
`{event}`、`{username}`、`{qq}`、`{device}`、`{title}`、`{message}`、`{expires_at}`、`{days}`。
接口地址、令牌、请求头和模板加密保存，不在读取接口回显。公开地址须使用 HTTPS；
私有地址需在 `NOTIFICATION_ALLOWED_HOSTS` 中列出准确主机名。测试发送由管理员手动触发。
保存渠道后即可预览设备离线、账户到期等示例并手动测试，无需开启自动推送。
测试不计入投递记录。自定义 Webhook 需在模板值中引用 `{qq}` 才能收到所选 QQ 号。
ALAS 保留自身 OnePush 推送；可在同页选择现有 ALAS 配置为模板及 QQ 字段路径，
绑定配置时只替换该字段。修改 QQ 会同步已有托管配置，清空 QQ 会移除可修改的托管收件人。
已有手工推送或运行中的配置不会被覆盖，写入结果会提示管理员。

健康检查：`GET /healthz`；日志：stdout（JSON，`LOG_FORMAT=json`），可选写入数据目录。

画面出问题（"黑一下""卡住""自己停了"）时，管理员可以在工作台侧边栏打开**投屏记录**：按时间
列出连接状态、关键帧等待、序列跳号、解码器重建、延迟回跳、服务端重置、通道关闭码、码率与
分辨率变化、控制权变更等事件，可一键复制或导出 JSON。选择**仅本端记录**时，时间线保留在
当前标签页内存里；选择**多端记录**时，邀请正在观看同一设备的其他客户端，对方可参与或拒绝。
管理员停止并汇总时，已同意的客户端上传时间线，服务端通过内存转发给发起端浏览器。
汇总导出按客户端分段，不混排不同机器的时钟。中继不持久化时间线内容，操作元数据另有审计；
服务端事件看 `/logs`。

日志审计页的「导出完整日志」会下载 ZIP，包含当前仍保留的全部审计事件 `audit.jsonl`、告警（含已处理）`alerts.jsonl`、审计链状态 `integrity.jsonl` 和运行日志 `webscrcpy.log` 及数字轮转文件。它不受页面筛选、分页、31 天或 1 万条视图导出限制影响；每条审计记录保留全部存储字段，`metadata_json` 为原始存储 JSON 字符串。`manifest.json` 记录各文件条数、字节数、SHA-256 和快照说明。已被保留策略删除的记录、仅输出到 Docker/stdout 的日志不能恢复；日志文件未启用时，清单中的运行日志文件数可能为零。审计与告警使用同一个数据库读取快照，运行日志随后按打开时的文件长度读取。

完整导出仅限管理员并校验 CSRF；不包含数据库、环境配置或凭据文件。默认未压缩内容上限 512 MiB（`LOG_EXPORT_MAX_BYTES`），单进程一次只生成一个包，最长生成 120 秒。超限、读取失败或轮转冲突会明确失败，不静默截断；临时归档在下载结束或断开后清理。归档保留日志中的来源 IP、账号等现有审计信息，分享前请检查内容。

页面通过 base64 JSON 接收归档，再由浏览器本地保存 ZIP，避免下载管理器另行发起附件请求。base64 会使压缩后的传输体积增加约三分之一；浏览器需要缓存响应及解码后的归档，较大的导出需要足够的浏览器内存。

未登记中文/英文名称的日志仍然入库和导出。列表按事件前缀使用通用标题，未知原因可能显示「需查看详情」，未识别的结果显示「未知」；错误颜色由已有 `severity` / `outcome` 决定，不会因缺少文案被当作成功。请在原始记录中查看 `action`、`reason`、`metadata`。ALAS WebSocket 失败现在附带异常类型、连接阶段及可用的握手状态/关闭码；正常浏览器离开和正常上游关闭不再记为上游错误。旧记录不重写。

每个浏览器保留最近 **800 条事件**，满后移除最早事件。服务端保留已接受上传的字段及未知键，
但不能恢复浏览器已淘汰的事件。默认会话有效期为 15 分钟，停止后上传窗口为 20 秒，
最多邀请 12 个参与端，时间线限制为 20000 条、2 MiB。整个 JSON 请求还受
`API_REQUEST_BODY_MAX_BYTES` 限制（默认 1 MiB）；需要接受更大时间线时也须调整这个上限，
并为会话号、客户端号等请求封装预留空间。可在 Compose `.env` 中配置
`MIRROR_RECORD_TTL_SECONDS`、`MIRROR_RECORD_UPLOAD_GRACE_SECONDS`、`MIRROR_RECORD_UPLOAD_MAX_BYTES`、
`MIRROR_RECORD_MAX_ENTRIES`、`MIRROR_RECORD_MAX_PARTICIPANTS`，两种网络模式都会继承；
直接运行 Python 时则导出对应环境变量。

用安装脚本（推荐 —— 它包的是同一个 Compose 项目）：

| 命令 | 作用 |
| --- | --- |
| `./deploy.sh --install` | 安装或更新，带健康门 |
| `./deploy.sh --configure` / `--menu` | 交互式 `.env` 向导 / 管理菜单 |
| `./deploy.sh --install-deps` / `--build-from-source` / `--pull` / `--skip-build` | 安装依赖、显式选择源码构建、刷新源码基础镜像或复用 `scrcpygate:local` |
| `./deploy.sh --start` / `--stop` / `--restart` / `--status` | 生命周期与状态 |
| `./deploy.sh --logs [行数]` | 日志尾部 |
| `./deploy.sh --check` / `--check-conflicts` / `--check-production` | 只读自检、端口/容器冲突检查、生产边界校验 |
| `./deploy.sh --backup [路径] [--keep N]` / `--list-backups` | 备份数据目录（在线 SQLite 快照 + ALAS 密钥 + 清单 + 校验和，`--keep N` 只留最近 N 份）/ 列出归档 |
| `./deploy.sh --restore <归档> [--yes] [--no-restart] [--data-only]` | 恢复备份：先把当前数据另存为归档，重启并过健康门，失败自动回滚 |
| `./deploy.sh --candidate-manifest [文件]` | 干净 checkout 的文件哈希与镜像 digest |
| `./deploy.sh --uninstall [--purge]` | 移除整套服务（带 `--purge` 连数据目录一起删） |

用 Compose 安装、并且想继续留在 Compose 里，就用这些：

```sh
docker compose ps
docker compose logs -f
docker compose up -d                            # 应用配置变更
docker compose pull && docker compose up -d     # 升级镜像
docker compose down
```

带门的发布 —— 不可变 digest + 健康检查 + 失败自动回滚：

```sh
sh tools/deploy_release.sh \
  --image ghcr.io/<owner>/scrcpygate@sha256:<digest> \
  --compose-dir /path/to/deployment \
  --health-url http://127.0.0.1:5000/healthz
# 退出码：0 已部署 · 2 已回滚到上一版 · 3 回滚后仍不健康 · 1 参数/环境错误
```

## 高级与故障恢复

**忘记管理员密码。** 创建管理员账号时如果没设密码，生成的密码会被写进
`data/initial_admin_password.txt`（权限 `0600`），改密或重置后删除，满 24 小时后清理；如果它也没了，就重置：

```sh
docker exec -e SCRCPYGATE_SHOW_GENERATED_PASSWORD=true scrcpygate python -m app.cli reset-admin
# 或者，在有安装脚本的场景下：
./deploy.sh --reset-admin
```

**容器内生命周期命令**（`app/cli.py`），都可以通过 `docker exec` / `docker compose exec` 执行：

| 命令 | 作用 |
| --- | --- |
| `bootstrap-admin` | 创建管理员账号；需要 `SCRCPYGATE_SHOW_GENERATED_PASSWORD=true` 才会打印生成的密码 |
| `reset-admin` | 生成新的管理员密码（同样需要上面的显示开关） |
| `initial-password` | 若「本次调用刚创建账号」且环境里的密码仍与库中一致，则打印它 |
| `generate-alas-key` | 生成服务端 ALAS 令牌密钥（不会打印密钥值） |
| `alas-token-status` / `migrate-alas-token` | 历史 ALAS 令牌状态（只读）/ 导入并轮换 |

**ALAS 令牌迁移**也可以走安装脚本：

```sh
./deploy.sh --token-status
./deploy.sh --migrate-alas-token
```

**不用 Compose 的 `docker run`** —— bridge 与宿主网络配方、密码处理、USB 直通与手工升级见
[docs/deployment/docker-run.zh.md](docs/deployment/docker-run.zh.md)。它们与两份 compose 文件等价；
一旦走这条路，升级与回滚都由你自己负责。

## 配置

可选 [YAML 示例](config.example.yaml) 与 [运行参数速查表](docs/deployment/configuration.zh.md#运行参数)。

升级前用 `python -m app.deployment check` 检查配置。登录策略、公告和部署诊断位于全局运行设置。详见 [容器检查与密钥挂载](docs/deployment/configuration.zh.md#启动前检查)。

管理员打开 **画质与传输 → 运行设置**（`/quality#runtime`），选择全局或单台设备。保存后写入 SQLite。点击某项的「继承」再保存即可移除覆盖。设备编码参数优先于全局设置，全局设置优先于环境变量、可选 YAML 和内置默认值。最终目标码率仍受用户请求、设备上限、全局上限和 10 Mbps 应用限制约束。

编码器设置在下次投屏启动时生效，队列和并发限制用于新连接，ADB 设置在下一轮检测使用，应用日志动态重载。保存不会主动重启共享视频流。旧版 `.env` 仍可用，端口、挂载、访问边界和密钥继续由部署端管理。运行设置保存在业务数据库中，备份时请包含数据库；现有界面设置导出不包含这些参数。

`.env.example` 是**可选的覆盖模板**，不要求逐项填写。未设置的应用参数使用代码默认值；
宿主端口映射、数据目录和发布镜像等部署层值由 Compose 或脚本处理。
源码构建和宿主网络模式都继承同目录的 `compose.yaml`，请保留主文件。常规设置写入项目 `.env` 即可。
Compose 继续为容器指定 `VIDEO_QUEUE_SOFT_LIMIT=0` 和 `MAX_VIDEO_CONNECTIONS_PER_USER=4`，直接运行 Python 时默认分别为 8 和 12。

完整的分层说明、反向代理最小配置和高级变量见
[配置说明](docs/deployment/configuration.zh.md)。

模板由 `docker compose` 与 `deploy.sh` 读取，应用自身仍不读取 `.env`。
宿主环境中没有在 Compose `environment` 或 `env_file` 声明的变量不会自动进入容器。

| 分组 | 变量 |
| --- | --- |
| 网络 | `WEB_SCRCPY_BIND`、`WEB_SCRCPY_PORT`、`WEB_SCRCPY_DATA_HOST`、`PUBLIC_BASE_URL`、`ALLOWED_HOSTS`、`ALLOWED_ORIGINS`、`TRUST_PROXY`、`TRUSTED_PROXY_IPS` |
| 会话与登录防护 | `SESSION_COOKIE_SECURE`、`MIN_PASSWORD_LENGTH`、`LOGIN_RATE_LIMIT_*`、`LOGIN_CAPTCHA_*` |
| ADB 与设备 | `ADB_AUTOCONNECT`、`ADB_PATH`、`ADB_SERVER_SOCKET`、`ADB_HEARTBEAT_INTERVAL`、`ADB_ROTATION_RESTART_FALLBACK`、`ADB_ROTATION_POLL_INTERVAL`、`ADB_CONNECT_TIMEOUT` |
| 流媒体 | `SCRCPY_STREAM_MODE`、`SCRCPY_SERVER_LOG_LEVEL`、`SCRCPY_I_FRAME_INTERVAL`、`SCRCPY_BITRATE_MODE`、`VIDEO_QUEUE_*`、`SCRCPY_RAW_*` |
| 日志与审计 | `LOG_*`、`AUDIT_*`、`VIEWER_WATCH_RETENTION_DAYS` |
| ALAS（可选） | `ALAS_EMBED_ORIGIN`、`ALAS_ALLOWED_HOSTS`、`ALAS_ALLOWED_CIDRS`、`ALAS_POLICY_*`、`ALAS_TOKEN_*`、`ALAS_HEALTH_CHECK_*` |
| 通知推送（可选） | `NOTIFICATION_ALLOWED_HOSTS`（允许访问的私有主机名或 IP） |
| 镜像与构建 | `SCRCPYGATE_IMAGE`、`PYTHON_IMAGE`、`PIP_INDEX_URL` |

- 默认开启 `SCRCPY_CODEC_PROBE=1`。ADB 上线后临时推送探测器，查询默认 H.264 编码器并清理临时文件。关闭 ADB 自动连接时，首次投屏或手动检测连接才运行探测。设备详情的「检测连接」可强制刷新，结果用于下一次起流。
- `SCRCPY_BITRATE_MODE=auto` 沿用设备默认策略。设置 `vbr` 或 `cbr` 后，只有声明支持的设备才会收到该参数。探测关闭或失败时使用默认编码器和自动模式。目标码率受设备声明范围和 10 Mbps 全局上限约束，无法保证瞬时网络带宽。详见[探测器说明](app/codec/README.md)。
- 工作台胶囊显示接收帧率和目标 / 接收码率。悬停可查看最近 5 秒的接收均值。统计仅包含视频载荷，静止画面读数可能降至零。
- `SCRCPYGATE_IMAGE` 决定跑哪个镜像：留空时主配置使用 `ghcr.io/ange-katrina/scrcpygate:dev`，源码构建使用 `scrcpygate:local`；发布时钉不可变引用
  `ghcr.io/<owner>/scrcpygate@sha256:<digest>`。
- 网络慢时构建前设置 `PIP_INDEX_URL` 指向就近的 PyPI 镜像。
- 正常转屏由 scrcpy 原生处理。仅在设备编码器无法跟随转屏时，设置
  `ADB_ROTATION_RESTART_FALLBACK=true` 并重建容器，启用会短暂重启采集的兼容模式；
  旧配置中的 `ADB_ROTATION_POLL_INTERVAL` 本身不会启用重启。
- ALAS 令牌加密密钥由你的密钥管理服务注入，或一次性生成到数据目录；**不要**把密钥材料写进 `.env`。

## 安全模型

- Host / Origin 白名单、可选的反向代理信任（显式 CIDR）、写操作 CSRF 令牌、`SameSite`/secure
  会话 Cookie，生产默认关闭 API 文档。
- 登录防护：失败计数、封禁窗口、连续失败后要求内置 PoW 点击验证。
- 设备按用户授权；观看与控制是两种权限；控制是显式租约，可释放也可被接管（两者都进审计）。
- ALAS：出站请求受主机/CIDR 白名单与响应体积上限约束；嵌入式界面执行可见性策略，被拒绝的动作
  记审计。
- 审计事件带哈希链；审计日志有保留与告警上限。
- 账户密码以 PBKDF2-HMAC-SHA256 哈希存储（`pbkdf2_sha256$…`，默认 31 万次迭代、每账户随机盐、
  恒定时间比较），不可逆；**会话令牌以 SHA-256 哈希入库**，因此拿到数据库副本也无法冒充在线会话；
  ALAS 令牌用 AES-GCM 加密，密钥存放在数据库之外。数据库文件本身不加密 —— 那一层交给磁盘/卷加密。
- 自动生成的初始管理员密码和 CLI 重置密码必须在登录后修改。自行配置的初始密码不受影响。
- 在个人设备勾选保持登录后，普通用户保留 30 天，管理员 7 天。切换角色时撤销原会话。
  不勾选时使用会话 Cookie，闲置 12 小时或登录满 7 天失效。退出登录或撤销会话会提前失效。
- 设备状态区分离线、无法连接、ADB 未授权及检测失败。尚无检测结果时显示未检查，后台复查期间保留上次结果。
- 「安全机制」页可列出当前登录会话（账户、客户端、来源 IP、最近活动）并**按会话踢出** ——
  踢出会同时关闭该会话正在使用的 WebSocket；`MAX_SESSIONS_PER_USER` 限制单账户并发会话数，
  超出时在登录那一刻淘汰最旧的会话。
- 容器以非 root 运行；compose 样例丢弃全部 capabilities 并启用 `no-new-privileges`。

登录默认使用 ScrcpyGate 自身的 SHA-256 PoW：点击验证按钮后显示加载动画，完成后显示勾选。四道有界小题降低等待波动；签名挑战绑定账号和来源、有有效期且只能成功使用一次。PoW 用来提高自动化成本，不能证明用户是真人，也不能代替限流、TLS 或 WAF。

需要 HTTPS（本机测试可用 localhost）以使用 WebCrypto。默认构建不包含 ALTCHA/Cap 源码或依赖，也不请求外部验证码服务。`LOGIN_POW_PROVIDER=builtin` 选择内置实现；其他提供方需单独安装受信任的适配器包（`scrcpygate.pow` entry point、API v1、专用静态目录及 `client.js`、`issue`/`verify` 方法），仅安装上游库不能直接兼容。Docker 应在派生镜像里安装适配器，再配置其 entry-point 名称并重启。未安装或不兼容的扩展会阻止启动，不会跳过验证。切换后须重新取得挑战；登录限流仍包含进程内状态，不支持多 Worker/多副本部署。

### 后台安全配置

- **访问记录**：点击「明细」原地展开并平滑定位；点击「封禁」弹窗选择时长与原因，改期保留已有原因。封禁会断开现有连接；封禁自己的来源会失去访问权限，可在服务器执行 `./deploy.sh --unban <ip>` 恢复。
- **登录保护**：可调整 PoW 首题难度、失败递增、难度上限、挑战有效期、签发间隔与失败阈值。轻量／均衡／加强预设只修改计算难度，每增加 1 bit 期望计算量约翻倍。先试算并用手机验证；内置计算期限为 30 秒。保存后对新签发的挑战生效。
- **地域限制 → 地区库与自动更新**：默认从 [P3TERX/GeoLite.mmdb 的 GitHub Release](https://github.com/P3TERX/GeoLite.mmdb/releases/latest) 更新，无需 Account ID、License Key 或 GitHub Token。选择 Country / City 后点击「立即检查更新」。可在「更新来源」切换到 MaxMind 官方源，再填写同一账户的 **Account ID 与 License Key**；保存凭据不会开启地域强制执行。

后台凭据作为私有配置文件保存在 `data/.geo-credentials.json`（或自定义数据目录），**不做文件内容加密**。Linux 权限为 `0600`；Windows 请限制数据目录 ACL。接口不会回显 Key，凭据不进入 Git、Docker 构建上下文、SQLite 或设置导出。`deploy.sh` 会将其纳入私有数据备份，备份须按密钥管理。保留数据重装会保留配置，彻底清理数据会删除配置；仅在后台清除凭据，不会删除地区库或取消地域策略。

仅选择 MaxMind 官方源时使用凭据；环境变量 `GEO_ACCOUNT_ID` 或 `GEO_LICENSE_KEY` 任一非空时，整个环境凭据对优先，因此两项均须配置，不会与后台值混用。GitHub 源不会发送这些凭据。`GEO_UPDATE_ENABLED=false` 会关闭所有源的在线更新，适用于外部管理的只读地区库。

升级后，未指定来源的旧下载配置自动使用 GitHub，保留原 Country / City 选择、代理地址和官方凭据；可在后台切回 MaxMind。GitHub 是第三方数据镜像，仍需遵守数据许可。更新器通过 GitHub API 获取最新正式发布，固定下载该版本资产，要求发布元数据包含大小和 SHA-256；校验下载内容、MMDB 类型和构建日期后才启用。缺少校验信息、过期、损坏或早于已安装版本的库均拒绝替换。相同发布信息、本地大小与 SHA-256、库有效期共同满足时跳过重复下载。代理设置同时用于发布查询和文件下载，服务器需能访问 `api.github.com`、`github.com` 和 `release-assets.githubusercontent.com`。GitHub API 限频或网络失败会显示错误并保留现有库，不会静默改用其他源。

后台显示凭据配置状态、最近检查和最近验证通过的时间。MaxMind 下载认证没有网页登录会话，不提供可查询的账户/Key 到期日；网络故障不会显示为凭据失效，轮换凭据后需重新验证。参见 [MaxMind 更新文档](https://dev.maxmind.com/geoip/updating-databases/) 与 [License Key 文档](https://support.maxmind.com/knowledge-base/articles/using-maxmind-license-keys)。

可在后台保存 1–168 小时的自动检查周期（推荐 12），优先于 `GEO_UPDATE_INTERVAL_HOURS` 默认值，持久化并立即重新调度，无需重启；禁用自动更新的环境开关仍然有效。国家/地区预设仅填入代码，保存地域设置后才生效。访问记录列表按当前地区库查询归属；国家筛选、历史明细和导出仍按记录时的值，内网地址不定位。

自动更新默认下载 **GeoLite2 City**。在「下载选项」中可分别开关 Country 国家库和 City 省市库；City 已包含国家信息。保存后下次检查生效，全部取消即暂停下载，不会立即删除已有数据库，但原有过期与清理规则仍然适用。两项都选时，先检查 Country、再检查 City，全部成功后使用 City；后续库失败时保留前面已成功的文件，整次任务标记为失败。已有 Country 库在 City 下载、校验和激活成功前继续使用。City 可显示“中国大陆 · 广东省 · 深圳市”等可用信息；缺少中文名称时使用英文，缺少省市时回退到国家。国家代码及地域限制判定不变，历史明细和导出不补写省市。

进度条下方的「下载运行记录」显示各数据库的阶段、已下载字节、耗时与错误提示，可切换是否跟随最新记录。仅在内存保留本次任务最近 120 条，开始新任务、修改下载设置或重启服务后清空，不输出密钥或代理地址。

下载连接可选择「跟随服务器代理」（默认）、直接连接或自定义代理。支持带端口的 HTTP/HTTPS 代理，例如 `http://proxy.example:7890` 或 `https://user:password@proxy.example:8443`；账号密码中的特殊字符需 URL 编码。这里填写正向代理地址，不是镜像下载链接。HTTPS 证书保持校验，代理失败不会自动改为直连。Docker bridge 模式下的 `127.0.0.1` 指向容器自身，宿主机代理需填写容器可访问的地址。

下载选项及代理地址私密保存在数据卷 `.geo-downloads.json`（Unix 权限 0600；Windows 需限制目录 ACL），代理输入框默认显示，保存、刷新后继续显示已保存地址，管理员可直接修改；仅管理员可通过禁止缓存的状态接口读取，不写入运行记录、审计或投屏诊断导出。地址留空保留已保存值；需要删除时勾选「清除已保存的代理地址」并切换为非自定义连接模式。部署备份会包含此文件，请按凭据保护备份。保存不代表代理连通性已验证，点击「立即检查更新」才会验证实际下载链路。

地区库面板按 Country / City 显示库大小、构建时间、更新时间、来源、启用状态及备份占用。服务器无法连接下载服务时，可在 **手动上传地区库** 选择类型，上传从 MaxMind 获取的 `.mmdb`（最大 256 MiB）或官方 `.tar.gz`（最大 128 MiB），再点击 **校验并启用**。此入口仅管理员可用，包含 CSRF 校验和审计，不需要下载凭据；如经过反向代理，请允许对应请求体大小及最长 10 分钟上传时间。类型不符、损坏、超过 30 天或早于当前版本的上传会被拒绝。新库通过校验后才替换，激活或状态保存失败恢复原库，每种类型最多保留一份 `.mmdb.bak`；相同内容不重复替换或新增备份。

在线更新联合比较远端 `Last-Modified`、文件大小和强 ETag / `Content-MD5`，同时重新验证本地库类型、有效期、大小及 SHA-256；所有证据一致才跳过下载。ETag 只作为版本标识，不当作 MD5。服务器提供 `Content-MD5` 时会验证下载内容，同时验证声明大小和 MMDB。旧版本缺少校验记录或远端信息不足时会下载一次进行确认，但相同内容不会重复落盘；临时上传和解压文件会在结束后清理。

省市查询完全使用服务器本地 MMDB，不将访问者 IP 发送给第三方；不显示经纬度或街道。City 数据库更大，首次更新耗时和内存需求会增加。IP 定位可能受 VPN、代理和移动网络影响，不代表个人实际位置。参见 [MaxMind City / Country 数据说明](https://dev.maxmind.com/geoip/docs/databases/city-and-country/)。

**删除库**需确认后才删除所选 Country / City 主文件及备份，也可清理仅剩备份的条目。操作仅限管理员并校验 CSRF，与下载、上传共用锁。强制执行模式下禁止删除当前使用的库；确需删除时，先切换观察或关闭模式并保存。下载选项保持不变，仍勾选的库会在后续更新时重新下载。状态保存失败会恢复原文件；恢复或清理失败会明确提示，并保留 `.recovery` 文件供手动恢复。删除不清除凭据，也不改变访问策略。

国家预设、可编辑的 ISO 代码与提示文字分别显示独立标签和控件，保存后才生效。

Account ID 与 License Key 作为一组凭据，统一显示「未配置 / 配置不完整 / 已配置 / 有未保存修改」，两项齐全才显示已配置。更改 Country/City 或代理后，可直接点「保存选项并检查更新」，先保存再检查，避免仍使用旧选项；凭据修改需先点「保存下载凭据」。下载权限状态与下载进度分开显示，运行错误会区分 DNS、证书、代理、超时及文件操作失败。

运行记录会显示下载错误的 HTTP 状态码、请求方法（HEAD/GET）及环节（MaxMind / 文件存储服务），不记录响应正文、签名下载地址或凭据。同一次失败只显示一条失败记录。HEAD 检查收到 405/501 时，在相同超时和尝试预算内改用 GET；认证拒绝、限频等其他错误不会触发此回退。已有地区库不阻止下载：新库下载并校验通过后，旧库才复制为同目录的 `.mmdb.bak`，随后原子替换；下载失败保留现有库，运行记录会标示备份步骤。不要为解决 HTTP 错误而预先删除地区库。

默认每 12 小时附加随机延迟检查一次，通过官方 HTTPS 下载并限制重定向目标。成功检查后间隔 10 分钟；失败或实际更改凭据、下载选项后，间隔缩短为 30 秒，均从上次尝试开始计时。页面显示倒计时，到期自动恢复重试按钮。每日仍限制 30 次尝试（UTC 日期，失败计入），重复保存相同配置不会重置冷却或配额。较大的 City 下载允许最长 10 分钟传输时间，单次连接或读取最长等待 30 秒。远端版本未变时不重复下载，下载或校验失败保留最后可用库。构建超过 30 天的地区库被本项目新鲜度策略视为不可用；强制执行模式下会拒绝访问，启用前请确认更新可用。

建议先「只观察」并预演当前来源。使用 WAF/CDN 时正确配置可信代理网段，不要无条件信任转发头。VPN、代理和移动网络可能影响定位准确性，地域限制不能替代认证与 IP 封禁。误锁恢复：`./deploy.sh --geo-off`，或配置 `GEO_ENFORCE_DISABLED=true` 并重启。

MaxMind 官方文档：[创建 License Key](https://support.maxmind.com/hc/en-us/articles/4407111582235-Generate-a-License-Key) · [下载与更新周期](https://support.maxmind.com/hc/en-us/articles/4408216129947-Download-and-Update-Databases)。数据库发布时间以 MaxMind 官方说明为准；定期检查不代表每次都会发布新库。

---

<sub>Apache-2.0，见 [LICENSE](LICENSE) · 随仓库分发的第三方组件见 [THIRD_PARTY.md](THIRD_PARTY.md)</sub>
