# ScrcpyGate Go 本地预览

此版本用于隔离验证。请解压到新的可写目录，不要连接生产数据目录、生产设备或正在运行的 ALAS 任务。

1. 双击 `start-preview.bat`，打开 [本机登录页](http://127.0.0.1:15000/login)。
2. 用户名为 `admin`。首次密码由程序随机生成，保存在解压目录的 `preview-data\initial_admin_password.txt`，改密后文件会自动删除。
3. 管理后台可查看工作台、画质、用户与设备。在 ALAS 管理页下载离线配套包，解压后按包内说明接入已有的测试 ALAS。无需安装 Gyre 客户端。
4. 结束试用时按 Ctrl+C。保留 `preview-data` 可继续使用试用账号。该目录含私密数据，请勿分享。

Windows 启动器使用本机 TCP 15000 和 UDP 15001，默认关闭地域库联网更新。需要时，可先设置 `GEO_UPDATE_ENABLED=true` 再运行启动器，或从后台上传本地 MMDB。解压包包含 Pion 网关及两种设备助手。

## 设备与运行依赖

- Go 直接连接已有的 ADB 服务，默认地址为 `localhost:5037`。可用 `ADB_SERVER_SOCKET=tcp:127.0.0.1:5037` 指定服务。此端口属于 ADB 服务，添加设备时仍填写设备序列号或 Android 调试地址。请勿将 ADB 暴露到公网。
- 如需自动启动本机 ADB 服务，请把 Android Platform Tools 加入 PATH 或指定 `ADB_PATH`。使用本地 Unix 套接字时保留 ADB 命令行转发。Docker 镜像已安装 Android 工具。
- 普通投屏与 WebRTC 均使用随包提供的 Android scrcpy 5.1。Go 通过 ADB 直连视频和控制套接字，转发 H.264 并传递多指触控。Raw 模式使用定制包，可在断帧后请求新关键帧。使用官方包时，仅在独占观看时重置编码器，多人观看时等待下一个自然关键帧。
- 登录验证使用 Go 内置 PoW。通知保留 Python OnePush。Windows 发送通知前需安装 Python 3.12，并在解压目录运行 `python -m pip install -r workers/onepush/requirements.txt`。

## 从源码构建

Windows 使用 Go 1.27 和 Git，在仓库根目录运行 `powershell -NoProfile -File tools/build-preview.ps1`。只打包程序、受版本控制的前端与推送文件、投屏资源和许可证。重新构建会替换 `build/ScrcpyGate-Go-Windows-amd64.zip`。

## Linux 与 Docker

默认镜像使用 Go 网关。参见 [两个独立的 Docker 入口](../docs/deployment/guide.zh.md#docker-compose)。使用全新项目和数据卷试运行时，可在仅含 `compose.yaml` 的目录中执行以下命令。

```sh
WEB_SCRCPY_PORT=15000 docker compose -p scrcpygate-preview up -d --wait
docker compose -p scrcpygate-preview exec scrcpygate cat /app/data/initial_admin_password.txt
docker compose -p scrcpygate-preview stop
```

## 迁移演练与回退

旧版数据目录需要显式挂载。在测试副本的 `.env` 中将 `WEB_SCRCPY_DATA_HOST` 设为数据副本绝对路径，确保容器里的 `app` 用户可读写。不要与线上实例共用同一数据目录。

1. 先用旧版导入 `data/.env` 中的令牌，停服后备份两份 SQLite 数据库、配置、密钥和 ADB 身份文件。演练使用数据副本。避免两个版本同时写入同一目录、控制同台设备或消费同一推送队列。
2. `alas-token-status --check` 仅返回脱敏状态。需要换密钥时，`migrate-alas-token` 会在同一事务中轮换 ALAS 与 OnePush 配置。确认 `ok` 为 `true` 且 `needs_rotation` 为 `false` 后再撤掉旧密钥。
3. 检查登录、设备、多人观看、控制权、推送与 ALAS。原生面板仅转发选定配置及界面选项，任务操作使用工作台和受限的面板连接。
4. 回退时先停止 Go 服务，再使用原镜像、原始快照和对应密钥启动旧服务。隔离预览使用独立数据卷，直接停止预览即可。

已在 Linux AMD64 的 ReDroid 和 ALAS 上验证投屏与状态联动。实际手机、跨网 WebRTC 直连和原生 ARM64 部署仍需在目标环境验收。

## English

Extract the Windows archive into a new writable directory. Run `start-preview.bat`, open [the local login page](http://127.0.0.1:15000/login) and sign in as `admin` using `preview-data\initial_admin_password.txt`. Change the password on first use. Stop with Ctrl+C. Keep the data directory private and separate from production.

Windows keeps GeoIP downloads off by default. Set `GEO_UPDATE_ENABLED=true` before launching to enable them, or upload a local database. Go connects to an existing ADB server at `localhost:5037` or the TCP endpoint in `ADB_SERVER_SOCKET`. Install Android Platform Tools on PATH or set `ADB_PATH` to start a local daemon automatically. Unix sockets use the CLI fallback. Keep ADB private. The package includes the official and modified scrcpy 5.1 Android servers and the Pion helpers. Go handles login PoW. Notification delivery uses Python with `workers/onepush/requirements.txt`. Download the offline companion from ALAS administration and use an existing test ALAS installation.

On Linux the default image runs the Go gateway. Use the [Compose guide](../docs/deployment/guide.md#docker-compose) or run `WEB_SCRCPY_PORT=15000 docker compose -p scrcpygate-preview up -d --wait` in a directory containing only `compose.yaml`. Retrieve the initial password with `docker compose -p scrcpygate-preview exec scrcpygate cat /app/data/initial_admin_password.txt`. Run `docker compose -p scrcpygate-preview stop` to stop the preview.

Use a writable data copy and complete legacy `data/.env` imports with the original service first. Never share live databases, notification queues or controlled devices. Keep a stopped backup with matching keys. `migrate-alas-token` rotates ALAS and OnePush together. Check `alas-token-status --check` before retiring the previous key. To roll back, stop Go and restore the original image, snapshot and keys. Linux AMD64 tests covered ReDroid and ALAS. Physical devices, cross-network WebRTC and native ARM64 still require validation.
