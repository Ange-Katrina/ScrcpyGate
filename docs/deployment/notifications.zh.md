# 通知推送

管理员可在「管理后台 → 通知推送」选择 OnePush 渠道。当前支持 Bark、Webhook、NapCat / go-cqhttp、钉钉、Discord、PushPlus、PushDeer、Qmsg、Server酱、Server酱 Turbo、SMTP、Telegram、企业微信应用、企业微信群机器人、飞书 / Lark、Gotify、ntfy 和 WPush。

每个渠道显示自己的地址、密钥和接收目标字段。保存空白密钥会保留已有值，清除选项会删除该字段。自定义 Webhook 可设置 GET 或 POST 与 JSON 模板，模板变量包括 `{event}`、`{username}`、`{qq}`、`{device}`、`{title}`、`{message}`、`{expires_at}` 和 `{days}`。

点击「发送测试」只投递模拟消息，不需要启用自动事件。可选的测试接收人会覆盖当前渠道的接收字段。go-cqhttp 要求填写有效 QQ 号。其他渠道可使用已保存的收件目标。

外部通知配置保存在加密设置中，接口只返回已配置状态，不返回密钥或完整服务地址。公网 HTTP 请求要求 HTTPS。内网目标需在 `NOTIFICATION_ALLOWED_HOSTS` 中按主机名明确允许。SMTP 必须启用 SSL 或 STARTTLS，避免明文发送认证信息。

网关通知使用上面选择的渠道。独立的 ALAS 模板同步只会把账户已填写的 QQ 号写入指定收件字段，保留手动配置和共享配置。

维护渠道字段时运行 `python -m tools.check_onepush_providers`。该检查会将页面目录与当前 Python 环境里的 `onepush.all_providers()` 对比，并通过获准的本地回环地址验证 worker 的真实发送路径。
