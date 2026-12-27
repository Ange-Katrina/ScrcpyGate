<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="ScrcpyGate logo">

# ScrcpyGate

**在浏览器里共享 Android 设备。多人同时观看，一人操作。**

[![Builds](https://github.com/NEANC/ScrcpyGate/actions/workflows/Builds.yml/badge.svg?branch=master)](https://github.com/NEANC/ScrcpyGate/actions/workflows/Builds.yml?query=branch%3Amaster)
[![Container](https://img.shields.io/badge/GHCR-amd64%20%7C%20arm64-2496ED.svg)](https://github.com/users/NEANC/packages/container/package/scrcpygate)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

[English](README.md) · 简体中文

[快速开始](#快速开始) · [界面预览](#界面预览) · [连接 ALAS](#连接-alas) · [使用文档](#使用文档) · [问题反馈](#反馈与致谢)

</div>

本版本由 [NEANC](https://github.com/NEANC/ScrcpyGate) 独立维护，基于 [Ange-Katrina/ScrcpyGate](https://github.com/Ange-Katrina/ScrcpyGate) 开发。

ScrcpyGate 是基于 [scrcpy](https://github.com/Genymobile/scrcpy) 的自托管投屏平台。把手机或模拟器接入服务器后，团队成员登录网页就能查看获授权的设备，无需在自己的电脑上安装 ADB。

![投屏工作台，左侧切换设备，顶部查看连接和控制状态，底部操作当前设备](docs/assets/screenshots/zh-CN-mirror.webp)

*本页截图来自实际运行的 ScrcpyGate。设备和视频流均为模拟数据，画面中的性能数值仅供演示。*

## 快速开始

安装 Docker Engine 和 Compose 2.24+，在空目录中**任选一套**。Compose 会拉取 `ghcr.io/neanc/scrcpygate:latest`，无需源码或 `.env`。每组最后一条命令显示初始密码。

### 独立网关

已有模拟器或手机时使用 [compose.yaml](compose.yaml)。只启动 ScrcpyGate，ALAS 默认关闭。

```sh
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.yaml
docker compose up -d --wait
docker compose exec scrcpygate cat /app/data/initial_admin_password.txt
```

在「设备管理 → 新建设备」填写 ADB 地址。只填 IP 会补上 `:5555`，名称可留空。无线调试请使用设备显示的连接端口并按提示授权。需要时再 [连接 ALAS](#连接-alas)。

### 网关、ALAS 与 ReDroid

[compose.full.yaml](compose.full.yaml) 适用于支持 BinderFS 和 PSI 的 Linux x86_64 主机。仅 ReDroid 需要特权容器。首次启动会从 GitHub 下载 [ALAS 源码](https://github.com/LmeSzinc/AzurLaneAutoScript)，使用 [NEANC 的 Pixi Docker 镜像](https://github.com/NEANC/Linux-X86-Conda-or-Pixi-ALAS/tree/master/Docker)。

```sh
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.yaml
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.full.yaml
docker compose -f compose.full.yaml up -d --wait
docker compose -f compose.full.yaml exec scrcpygate cat /app/data/initial_admin_password.txt
```

新装时自动生成内部令牌，将 `ReDroid` 和默认配置 `alas` 绑定到 `admin`。不会安装游戏或启动游戏任务。两套部署使用独立数据卷，默认占用相同的本机端口。

### 登录和对外访问

打开 [127.0.0.1:5000](http://127.0.0.1:5000)，使用 `admin` 登录并改密。改密后初始密码文件自动删除。远程首次登录可用 [SSH 隧道](docs/deployment/guide.zh.md#快速开始)。在工作台选中设备开始投屏，取得控制权后即可操作。

对外只需将支持 WebSocket 的 HTTPS 反向代理指向 `127.0.0.1:5000`。把 `PUBLIC_BASE_URL=https://gate.example.com` 换成自己的地址写入 `.env`，重新创建网关。无需公开 ADB、ALAS 或 UDP 端口。[查看 Nginx 示例](docs/deployment/guide.zh.md#安全与反向代理)

## 界面预览

| 宫格投屏 | 设备管理 |
| :---: | :---: |
| ![宫格中同时查看四路测试视频](docs/assets/screenshots/zh-CN-grid.webp) | ![查看设备连接状态和当前投屏参数](docs/assets/screenshots/zh-CN-devices.webp) |
| **画质与传输** | **投屏管理** |
| ![调整分辨率、帧率上限和目标码率](docs/assets/screenshots/zh-CN-quality.webp) | ![按角色配置工具栏和顶部状态栏](docs/assets/screenshots/zh-CN-mirror-admin.webp) |

- **一起看，轮流操作。** 在「用户与权限」中按设备分配观看和控制权限，设置账号有效期。其他人可以在操作期间继续观看。
- **从多台设备中找到需要关注的一台。** 在宫格中查看实时画面和连接状态，打开单画面即可申请控制。
- **按网络和用途选择画质。** 调整画质预设和全屏偏好。静止画面下实际帧率可能远低于设定上限。
- **跟进自动化任务。** 接入可选的 [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) 后，可在工作台查看任务状态并打开管理界面。

## 连接 ALAS

整套版已连接。独立版管理员可从「ALAS 管理 → 下载配套包」取得离线 ZIP。把它解压到已有 [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) 目录旁，用 ALAS 的 Python 环境初始化并启动。无需安装 Gyre 客户端。使用现有 Runtime 的站点可继续沿用原地址、令牌和绑定。

进入「连接设置 → 初始化向导 → 手动填写」，提交配套模块的地址和令牌，验证后为普通用户关联设备和配置。详见[远端安装、升级和回退](docs/deployment/guide.zh.md)。

工作台的「打开 ALAS 面板」会在浮窗内打开 ALAS 原生界面。普通用户按设备和配置绑定访问，启停与编辑权限分别授权。原生界面不依赖 Runtime 的参数接口。

[查看地址示例、配置关联和故障排查 →](docs/deployment/guide.zh.md#连接-alas)

## 工作原理

```mermaid
flowchart LR
    B["浏览器"] <-->|HTTPS / WSS| P["反向代理"]
    P <-->|HTTP / WS| S["ScrcpyGate · 5000"]
    S <-->|ADB| D["ReDroid 或自有设备"]
    S -.->|内部令牌| A["ALAS · 可选"]
    A -.->|按需运行| D
```

服务器通过 ADB 启动设备上的 scrcpy 5.1 服务，将 H.264 视频流转发给浏览器。多人观看时共享同一路视频。服务器校验设备权限和当前控制权后，才会转发操作指令。

### 自动网络档的码率反馈

默认 `shared`：一个观看端持续高 RTT 或报告 WebRTC 丢包，可能让同一设备的所有人一起降码率。
多人共用、以操作者体验为主时，可选 `controller_first`（控制者优先）。旁观者反馈不好本身不会拖低健康控制者；
实际上行预算和服务端队列丢帧仍然会降码率。它不生成第二路独立画质。[设置、生效时间与回退](docs/deployment/configuration.zh.md#encoder)。

## 使用文档

| 我想…… | 查看 |
| --- | --- |
| 安装和连接设备 | [部署与使用指南](docs/deployment/guide.zh.md) · [Docker Compose](docs/deployment/guide.zh.md#docker-compose) · [独立 Docker 部署](docs/deployment/docker-run.zh.md) |
| 了解投屏操作 | [键盘、鼠标和画面方向](docs/deployment/guide.zh.md#工作台操作) · [界面布局](docs/contributing/ui-layout.zh.md) |
| 配置服务 | [可选配置](docs/deployment/configuration.zh.md) · [反向代理](docs/deployment/guide.zh.md#安全与反向代理) |
| 维护已有实例 | [备份与恢复](docs/deployment/guide.zh.md#备份与恢复) · [版本更新](docs/deployment/guide.zh.md#更新版本) · [常见问题](docs/deployment/guide.zh.md#常见问题) |
| 参与开发 | [本地运行](docs/deployment/guide.zh.md#本地开发) · [贡献指南](CONTRIBUTING.md) · [持续集成与发布](docs/deployment/ci-cd.zh.md) |

> [!IMPORTANT]
> **3.0.0 升级提示**　Compose 改用预构建的 Go 网关。请同时更新所用的 Compose 文件，整套版需保留两个文件。升级前停服并备份全部数据卷、`.env` 和外部密钥。旧版绑定目录请先按 [迁移说明](server/PREVIEW.md#迁移演练与回退) 演练。

## 反馈与致谢

向[维护者](https://github.com/NEANC)反馈时，请附上镜像版本和复现步骤，隐去设备地址、账号和密钥。安全漏洞请按[安全政策](SECURITY.md)私下报告。

感谢 [scrcpy](https://github.com/Genymobile/scrcpy)、[FastAPI](https://github.com/fastapi/fastapi) 和 [Lucide](https://lucide.dev/) 等开源项目。ScrcpyGate 采用 [Apache 2.0 许可证](LICENSE)，随附组件详见[第三方声明](THIRD_PARTY.md)。
