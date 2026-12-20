# 配置说明

ScrcpyGate 的部署参数分成三层。

1. Compose 部署层负责镜像、宿主端口、数据目录和网络模式。
2. 应用环境层通过环境变量和可选的运行参数 YAML 管理安全、ADB、投屏、日志和 ALAS 限制。
3. 数据库设置层由管理后台和 SQLite 负责。

普通部署可以不创建 `.env`。应用环境层使用代码默认值，只有需要覆盖默认行为时才把变量写入 `.env`。
Compose 通过可选的 `env_file` 加载该文件，文件不存在时继续使用默认值。此能力需要 Docker Compose 2.24.0 或更新版本。

## 推荐配置

| 场景 | 变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| 宿主端口 | `WEB_SCRCPY_BIND` | `127.0.0.1` | bridge 模式只控制宿主发布地址，容器内部仍监听 `0.0.0.0:5000` |
| 宿主端口 | `WEB_SCRCPY_PORT` | `5000` | bridge 映射的宿主端口 |
| 数据目录 | `WEB_SCRCPY_DATA_HOST` | `./data` | Compose bind mount 的宿主路径 |
| 公网地址 | `PUBLIC_BASE_URL` | `http://127.0.0.1:5000`（Compose） | 反向代理后的完整 HTTP/HTTPS 地址 |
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

## 运行参数

默认无需 YAML。管理员可在后台按用途调整运行参数。各页面独立保存，点击「继承」后再保存即可撤销该字段的覆盖。

| 后台入口 | 设置内容 |
| --- | --- |
| 画质与传输 → 运行设置 | 全局 WebRTC 开关、普通投屏的 scrcpy 版本、视频编码、传输与连接、ADB 与设备探测。选择单台设备可配置编码和 WebRTC |
| 安全机制 → 登录与会话 | 登录有效期、保持登录、会话上限和当前会话 |
| 站点设置 | 站点名称、登录公告、版本号显示和只读部署诊断 |
| 日志审计 → 存储与维护 | 日志级别、文件轮转和观看记录保留天数 |

需要在多台主机上复用同一套初始值时，可按以下步骤部署。

1. 将 [示例](../../config.example.yaml) 复制为 `./data/config.yaml`。自定义挂载目录时用实际宿主数据目录。只保留需要的分组和字段。
2. 在项目 `.env` 中写入 `SCRCPYGATE_CONFIG_FILE=/app/data/config.yaml`，然后执行 `docker compose up -d`。路径以容器内为准。直接运行 Python 时请导出指向本地文件的同名环境变量。
3. 修改 YAML 后执行 `docker compose restart scrcpygate`。修改环境变量或移除配置路径后执行 `docker compose up -d` 以重建容器。
4. 在后台检查继承来源和数值。已有覆盖需要点击“继承”并保存后，才会采用下一级设置。

同一字段优先级从高到低为设备编码设置、全局后台设置、非空环境变量、YAML、Compose 默认值、应用默认值。设备码率仍受全局上限约束。
YAML 使用下表的分组名和原始键名，区分大小写。数值和布尔值不要加引号。小写字段仅支持 YAML 和后台。
仅允许以下运行参数。密钥、访问边界和端口请使用部署环境配置。显式指定的文件必须可读且不超过 64 KiB，未知键、重复键、别名和无效值会阻止启动。若保存的队列限制与新 YAML 冲突，请先恢复原文件，再通过后台调整限制。
下表默认值按 Compose 部署列出。直接运行 Python 时队列软限制为 8，每用户连接上限为 12。队列软限制必须小于容量，启动等待不能超过流健康超时。

### `encoder`

设备或全局设置，下次启动投屏生效。

| 配置项 | 用途 | 默认值 | 可选值或范围 |
| --- | --- | --- | --- |
| `SCRCPY_BITRATE_MODE` | 码率模式 | `auto` | auto / cbr / vbr |
| `SG_AUTO_UPLINK_MBPS` | 自动档每台设备的上行预算 (Mbps) | `10.0` | 0.5 – 1000，预留 20% 余量 |
| `SG_AUTO_RATE_POLICY` | 自动档反馈策略 | `shared` | shared / controller_first |
| `max_mbps` | 码率上限 (Mbps) | `10.0` | 0.1 – 10 |
| `SCRCPY_I_FRAME_INTERVAL` | 关键帧间隔 (秒) | `1` | 1 – 60 |
| `SCRCPY_LOW_LATENCY_ENCODER_HINTS` | 低延迟提示 | `true` | true / false |

`SG_AUTO_UPLINK_MBPS` 可从 Compose 使用的宿主环境或 `--env-file` 设置。没有传入该变量时，常规服务仍读取服务 `.env` 中的值。
显式传入空值则忽略环境预算，回落到 YAML 或应用默认值。后台已保存的全局或设备覆盖仍优先，新的预算在设备下次起流时应用。

**控制者优先如何生效：** 在「画质与传输 → 运行设置 → 编码器」设置全局或单台设备的 `SG_AUTO_RATE_POLICY`。
仅网络档为「自动」时生效，修改后从**该设备下次起流**开始使用；加入已有共享流不会切换配置。
`shared` 延用原策略。选择 `controller_first` 时，以当前控制者的 RTT、WebRTC 丢包或探测超时判断，而不以旁观者的网络反馈调低目标。
控制权交接后随新租约切换；找不到唯一匹配的非宫格观看端、控制者从未回复探测，或无法读取有效租约时，暂用共享策略。
所有观看端仍计入预算。网关观测到队列满、丢帧、实际输出按观看人数估算超预算，仍可触发全体降码率。
这不是每人的独立编码或硬限速；在控制者优先时，弱网旁观者可能更卡。

工作台会显示预留 20% 后的有效视频预算、在线观看端数和最低目标下可支撑的观看端数（通常按每端 0.1 Mbps 估算）。
例如配置 0.5 Mbps 后，视频预算为 0.4 Mbps，4 端刚好满足最低目标，第 5 端加入时会提示「上行预算不足」。
提示不会拒绝新观看者或断开现有连接；实际流量仍可能超过目标。修改预算后从该设备下次起流生效。

**回退：** 当前版本内切回 `shared` 并重新起流即可。若要回退至 V8，应先在保存过新字段的全局和各设备范围点该字段的「继承」并保存，再删除 YAML 中的该项。
不能只保存一个显式的 `shared`，旧版不识别新键；原有 V8 配置无需迁移。

### `adb`

全局设置，下次检测生效，转屏策略需重新投屏。

| 配置项 | 用途 | 默认值 | 可选值或范围 |
| --- | --- | --- | --- |
| `SCRCPY_CODEC_PROBE` | 自动检测编码能力 | `true` | true / false |
| `cache_seconds` | 能力缓存 (秒) | `86400` | 60 – 604800 |
| `retry_seconds` | 探测失败重试间隔 (秒) | `300` | 10 – 86400 |
| `probe_timeout` | 探测执行超时 (秒) | `4` | 1 – 30 |
| `ADB_AUTOCONNECT` | 自动连接 | `true` | true / false |
| `ADB_HEARTBEAT_INTERVAL` | 心跳间隔 (秒) | `15` | 3 – 3600 |
| `ADB_CONNECT_TIMEOUT` | 连接超时 (秒) | `8` | 2 – 60 |
| `ADB_RECONNECT_BACKOFF` | 重连退避 (秒) | `5` | 1 – 300 |
| `ADB_HEARTBEAT_CONCURRENCY` | 并发检测数 | `4` | 1 – 32 |
| `ADB_ROTATION_RESTART_FALLBACK` | 转屏重启兼容模式 | `false` | true / false |
| `ADB_ROTATION_POLL_INTERVAL` | 转屏轮询 (秒，0 关闭) | `3` | 0 – 60 |

### `transport`

在「画质与传输 → 传输链路」点击「WebRTC 与 scrcpy 设置」，或到「运行设置 → 全局设置 → 传输与连接」修改并保存。新版本在设备下一次启动投屏时生效。当前投屏继续使用原版本，无需重启服务。

全局开关关闭后，新投屏使用普通 scrcpy，新加入现有投屏的观看端使用 WebSocket。已有 WebRTC 连接继续播放。重新开启后沿用各设备的选择。WebRTC 仅支持 Raw v2，固定使用 scrcpy 5.1。修改普通投屏版本不会改变设备的 WebRTC 选择。部署环境中的 `SG_RTC_TARGET` 仍限制可用设备。

| 配置项 | 用途 | 默认值 | 可选值或范围 |
| --- | --- | --- | --- |
| `SG_RTC_ENABLED` | 允许按设备使用 WebRTC | `true` | true / false |
| `SCRCPY_SERVER_VERSION` | 普通投屏的 scrcpy 版本 | `"3.1"` | `"3.1"` / `"5.1"`，在 YAML 中加引号 |
| `VIDEO_QUEUE_MAXSIZE` | 队列容量 (项) | `24` | 8 – 256 |
| `VIDEO_QUEUE_SOFT_LIMIT` | 软限制 (项，0 跟随容量) | `0` | 0 – 255 |
| `VIDEO_QUEUE_MAX_BYTES` | 队列字节上限 | `8388608` | 262144 – 67108864 |
| `MAX_VIDEO_CONNECTIONS_PER_USER` | 每用户视频连接上限 | `4` | 1 – 128 |
| `VIDEO_SEND_TIMEOUT_SECONDS` | 视频发送超时 (秒) | `3.0` | 1 – 60 |
| `VIDEO_RESET_COOLDOWN` | 重置冷却 (秒) | `0.75` | 0.1 – 60 |
| `SCRCPY_STREAM_START_RESPONSE_TIMEOUT` | 启动等待 (秒) | `0.5` | 0.25 – 30 |
| `MIRROR_VIEWER_DISCONNECT_GRACE` | 断线宽限 (秒) | `5.0` | 1 – 600 |

### `logs`

全局设置，应用日志即时生效，设备日志在下次起流生效，保留天数在下次清理生效。

| 配置项 | 用途 | 默认值 | 可选值或范围 |
| --- | --- | --- | --- |
| `LOG_LEVEL` | 应用日志级别 | `INFO` | DEBUG / INFO / WARNING / ERROR |
| `SCRCPY_SERVER_LOG_LEVEL` | 设备端日志级别（下次起流） | `VERBOSE` | VERBOSE / DEBUG / INFO / WARN / ERROR |
| `LOG_FILE_ENABLED` | 写入日志文件 | `true` | true / false |
| `LOG_MAX_BYTES` | 单文件字节上限 | `5242880` | 262144 – 1073741824 |
| `LOG_BACKUP_COUNT` | 日志备份份数 | `5` | 1 – 50 |
| `VIEWER_WATCH_RETENTION_DAYS` | 观看记录保留天数（0 永久） | `180` | 0 – 3650 |

### `sessions`

管理员在 **安全机制 → 登录与会话** 中修改登录策略。普通登录以空闲期限和绝对期限中较早者为准，保持登录使用角色对应的固定期限。更改策略不会立即踢出已有会话。新登录按当前数量上限淘汰最旧会话，已有普通会话续期不能超过签发时的绝对期限。需要立即停止访问时请撤销会话。

| 配置项 | 用途 | 默认值 | 范围 |
| --- | --- | --- | --- |
| `REMEMBER_ENABLED` | 是否允许保持登录，关闭后隐藏复选框并在服务端忽略请求 | true | true / false |
| `SESSION_IDLE_HOURS` | 普通登录空闲小时数 | 12 | 1–168 |
| `SESSION_MAX_DAYS` | 普通登录最长天数 | 7 | 1–90 |
| `REMEMBER_ADMIN_DAYS` | 管理员保持登录天数 | 7 | 1–90 |
| `REMEMBER_USER_DAYS` | 用户保持登录天数 | 30 | 1–365 |
| `MAX_SESSIONS_PER_USER` | 每人会话数，0 不限 | 5 | 0–500 |

### `login`

| 配置项 | 用途 | 默认值 | 范围 |
| --- | --- | --- | --- |
| `site_title` | 登录页名称 | ScrcpyGate | 1–40 字符 |
| `login_notice` | 公开纯文本公告，禁止填写秘密 | 空 | 0–240 字符 |
| `show_version` | 登录页显示版本号 | true | true / false |

## 启动前检查

使用包含这些功能的新镜像或源码。先检查 Compose，再检查应用参数。源码运行时请先导出环境变量。

```sh
docker compose config --quiet
docker compose run --rm --no-deps scrcpygate python -m app.deployment check
# 源码部署
python -m app.deployment check
```

检查会读取指定 YAML、密钥文件及已有数据库中的全局运行设置，不初始化数据库。退出码 0 表示检查通过，1 表示配置失败。PUBLIC_BASE_URL 为 HTTPS 时始终启用安全 Cookie，显式关闭时诊断会提示该选项已被覆盖。该检查不连接 ADB 或外部代理。在 **站点设置** 中可展开“部署诊断”检查协议、Cookie、代理信任范围数量和被环境变量覆盖的 YAML 键。

升级前核对旧配置。布尔值使用 true/false、yes/no、on/off 或 1/0。无效的安全开关、运行参数越界、开启代理时使用无效网段或全网段都会阻止启动。旧配置中曾依靠自动截断的数值请改为表内允许范围。关闭代理信任时不会解析或使用代理列表进行鉴权。

## 密钥文件

可在 Compose 服务下挂载只读文件，使用容器内路径。请确保容器用户有读取权限。明文变量与对应文件路径不能同时非空。修改后请重启服务。

```yaml
services:
  scrcpygate:
    environment:
      INITIAL_ADMIN_PASSWORD_FILE: /run/secrets/admin_password
      GEO_LICENSE_KEY_FILE: /run/secrets/geo_license
    secrets:
      - admin_password
      - geo_license
secrets:
  admin_password:
    file: ./secrets/admin_password
  geo_license:
    file: ./secrets/geo_license
```

仅在首次创建管理员时使用初始密码，已有账户不会重置。`SCRCPYGATE_ADMIN_PASSWORD_FILE` 是控制自动生成密码是否写入数据目录的旧开关。使用 Geo 密钥时还需配置 `GEO_ACCOUNT_ID`。不使用 Geo 时可删除对应条目。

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

使用 `--env-file` 时，请在指定文件中一并填写 `SCRCPYGATE_CONFIG_FILE` 等需要透传的变量。服务的同名空映射可能覆盖项目 `.env` 中的值。

官方参考：

- [Docker Compose 环境变量](https://docs.docker.com/compose/how-tos/environment-variables/)
- [Docker Compose 环境变量优先级](https://docs.docker.com/compose/how-tos/environment-variables/envvars-precedence/)
- [Compose `env_file` 规范](https://docs.docker.com/reference/compose-file/container-spec/#env_file)
- [Compose 插值](https://docs.docker.com/reference/compose-file/interpolation/)

## 登录验证与锁定

在 **安全机制 → 登录保护** 中调整。关闭人机验证后，失败计数与来源锁定仍可单独使用。启用时，`LOGIN_CAPTCHA_AFTER_FAILURES` 必须小于 `LOGIN_RATE_LIMIT_MAX`。升级前请检查旧配置。锁定时长由 `LOGIN_LOCKOUT_SECONDS` 或后台保存的值决定，登录页以分、秒显示倒计时，结束后再次查询服务端。

内置验证依赖 Web Crypto。公网请使用 HTTPS，本地调试可用 localhost。登录页的“验证已就绪”表示浏览器已准备好提交结果。服务端会在登录时校验，客户端倒计时预留 1 秒用于提交。修改用户名或过期后需重新验证。后台试算使用当前浏览器估计耗时，建议使用低性能手机复核。计算限时 30 秒，有效期过短可能提前结束验证。

## 登录会话与升级

- 将 `PUBLIC_BASE_URL` 设置为实际对外 HTTPS 地址。HTTPS 部署使用 `__Host-wsid`，固定 Secure、HttpOnly、SameSite=Strict 和根路径，不设置 Domain。旧版 `wsid` 不再作为 HTTPS 登录凭据，升级后需要重新登录。HTTP 仅建议用于本机开发。
- 每次登录重新签发会话。改密同时替换当前会话和 CSRF 令牌、撤销其他会话并关闭已有实时连接。当前浏览器刷新工作台，不延长原到期时间，改密后需再次登录才能重新选择保持登录。其他标签页需要刷新。
- 工作台右上角打开账户，输入当前密码并点击“退出其他设备”。这会保留当前会话，包括共享同一 Cookie 的其他标签页。管理员重置已有账户密码或删除用户时需在请求体提供自己的 `current_password`。更新使用这些接口的自定义客户端后再升级。
- 上次登录 IP 改变或与最近一条会话的浏览器标识不同时，会向本人发送站内提醒。网络切换或使用无痕窗口也可能触发。标识仅用于提示，不作为身份凭据。

## 投屏自动停止策略

在 **后台管理 → 画质与传输 → 自动停止策略** 设置。策略存入 SQLite，无需修改 Compose。下表适用于新安装。

| 触发条件 | 默认等待 | 到期行为 |
| --- | --- | --- |
| 没有成功发送设备控制指令 | 5 分钟 | 释放该连接的控制权，保留画面 |
| 工作台没有有效操作 | 30 分钟 | 停止当前页面的观看，包括宫格。宫格可以单独豁免这一项 |
| 切换标签页或最小化 | 5 分钟 | 停止当前页面的观看 |
| 窗口失去焦点 | 默认关闭，预填 10 分钟 | 启用后切换标签页不会重置失焦时间 |
| 最后一名观看者正常离开 | 30 秒 | 没有新的观看者或待连接的预约时停止设备编码 |
| 最后一名观看者异常断线 | 15 秒 | 等待重连，和正常离开的等待时间不叠加 |
| 连续投屏时限 | 默认不限 | 启用后按设备流的启动时间计算，到期结束该设备全部观看 |

点击、拖动、滚动和键盘输入会重置观看空闲时间。鼠标经过、视频刷新、心跳和自动重连不会延时。恢复可见和重新聚焦分别取消对应的离开计时。多个条件并存时，先执行最早到期的策略。默认提前 60 秒提醒，提醒包含在等待时间内。“继续观看”仅重置无操作计时。自动停止后需手动开始观看。

将无操作时限或提前提醒设为 0 可分别关闭该项。正常离开等待设为 0 时使用运行设置中的断线宽限，默认 5 秒。浏览器上报活动和窗口状态，服务端根据最后收到的状态独立检查。后台冻结可能延迟显示提醒，未上报的焦点变化无法从服务端推断。

**从旧版升级**时，原有无人观看分钟值会转换为秒，用作两种等待时间的初值。原值为 0 时保留正常离开的宽限逻辑，异常断线初值为 5 秒。新增的无操作释放控制权和无操作停止观看默认关闭，可在后台启用。原有隐藏和失焦分钟值保留，提醒不再额外延长一分钟。升级后请刷新已打开的工作台。

## 账户到期自动停止 ALAS

「用户管理 → 账户到期策略」的自动停止选项默认关闭。开启后，账户到期或被停用时，只有没有其他有效账户可以运行该共享配置，才会自动停止仍在运行的任务。普通共用账户必须同时保留配置运行权和绑定设备的查看权；只有旁观、编辑或无效授权不阻止停止。无法核对权限时不发出自动停止指令；手动启停仍按原有权限执行。

关闭到期长连接、回收控制锁和记录到期审计不等待 ALAS Runtime。自动停止由独立、有上限的后台队列处理；Runtime 缓慢或不可达可能推迟或无法自动停下。发出停止请求前会重新核对账户与共享权限。
