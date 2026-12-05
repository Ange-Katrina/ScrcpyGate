# 配置说明

ScrcpyGate 的部署参数分成三层。

1. Compose 部署层负责镜像、宿主端口、数据目录和网络模式。
2. 应用环境层负责安全、ADB、投屏、日志和 ALAS 限制。
3. 数据库设置层由管理后台和 SQLite 负责。

普通部署可以不创建 `.env`。应用环境层使用代码默认值，只有需要覆盖默认行为时才把变量写入 `.env`。
Compose 通过可选的 `env_file` 加载该文件，文件不存在时继续使用默认值。此能力需要 Docker Compose 2.24.0 或更新版本。

## 推荐配置

| 场景 | 变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| 宿主端口 | `WEB_SCRCPY_BIND` | `127.0.0.1` | bridge 模式只控制宿主发布地址，容器内部仍监听 `0.0.0.0:5000` |
| 宿主端口 | `WEB_SCRCPY_PORT` | `5000` | bridge 映射的宿主端口 |
| 数据目录 | `WEB_SCRCPY_DATA_HOST` | `./data` | Compose bind mount 的宿主路径 |
| 公网地址 | `PUBLIC_BASE_URL` | 空 | 反向代理后的完整 HTTP/HTTPS 地址 |
| 镜像 | `SCRCPYGATE_IMAGE` | `ghcr.io/ange-katrina/scrcpygate:dev` | 可指定 tag 或 digest |
| ADB | `ADB_AUTOCONNECT` | `true` | 是否允许网路 ADB 自动执行 `adb connect` |
| ADB | `ADB_SERVER_SOCKET` | 空 | 只在宿主网络模式下复用宿主 ADB server |
| ADB | `ADB_PATH` | 空 | 留空时按 PATH 查找 `adb` |
| 投屏 | `SCRCPY_STREAM_MODE` | `raw` | 保持 Raw v2 默认传输 |
| ALAS 自愈 | `ALAS_HEALTH_CHECK_ENABLED` | `true` | 启用每日 ALAS 状态检查和保守的异常恢复 |
| ALAS 自愈 | `ALAS_HEALTH_CHECK_INTERVAL_SECONDS` | `86400` | 检查间隔，限制在 5 分钟到 7 天 |
| ALAS 自愈 | `ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS` | `60` | 应用启动后首次检查前的等待时间 |
| 日志 | `LOG_LEVEL` | `INFO` | 应用日志级别 |
| 文档 | `ENABLE_API_DOCS` | `false` | 是否启用 API 文档入口 |

## 反向代理最小配置

反向代理部署至少设置公网地址和来源边界。例如：

```dotenv
PUBLIC_BASE_URL=https://scrcpy.example.com
ALLOWED_HOSTS=scrcpy.example.com
ALLOWED_ORIGINS=https://scrcpy.example.com
TRUST_PROXY=true
TRUSTED_PROXY_IPS=127.0.0.1,::1
SESSION_COOKIE_SECURE=true
```

`TRUST_PROXY` 只应对可信代理地址开启。不要为了绕过来源校验而打开 `ALLOW_NULL_ORIGIN` 或 `ALLOW_MISSING_WEBSOCKET_ORIGIN`。

## 高级变量

高级变量保留环境覆盖能力，适用于压测、异常设备和受控运维场景。

- `ADB_*` 控制设备探测、重连和转屏兼容回退。
- `SCRCPY_*` 控制编码器提示、Raw v2 限制、连接超时和 socket keepalive。
- `VIDEO_*`、`MIRROR_*` 控制队列、观看端清理和记录上传上限。
- `ALAS_*` 控制 ALAS 代理大小、策略遍历预算、出口限制和每日健康检查。
- `LOGIN_*`、`MIN_PASSWORD_LENGTH`、`PASSWORD_PBKDF2_ITERATIONS` 控制登录保护和密码策略。
- `LOG_*`、`AUDIT_*` 控制日志输出、队列和审计保留边界。

未列出的变量仍可按 `.env.example` 覆盖。变量值只在进程启动或模块初始化时读取的，修改后需要重启容器。
数据库设置不会被环境默认值重置，现有数据库值继续优先于对应的默认设置。

## Compose 规则

Compose 的插值和容器环境是两个阶段。`${VAR:-default}` 在 Compose 解析阶段处理，`env_file` 将变量传入容器，
服务中的 `environment` 显式值优先级更高。宿主 shell 变量也不会自动进入容器，除非 Compose 显式声明。

官方参考：

- [Docker Compose 环境变量](https://docs.docker.com/compose/how-tos/environment-variables/)
- [Docker Compose 环境变量优先级](https://docs.docker.com/compose/how-tos/environment-variables/envvars-precedence/)
- [Compose `env_file` 规范](https://docs.docker.com/reference/compose-file/container-spec/#env_file)
- [Compose 插值](https://docs.docker.com/reference/compose-file/interpolation/)
