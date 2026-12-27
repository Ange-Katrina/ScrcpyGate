# Notification delivery

Administrators can select an OnePush provider under **Administration → Notifications**. The supported channels are Bark, custom webhook, NapCat / go-cqhttp, DingTalk, Discord, PushPlus, PushDeer, Qmsg, ServerChan, ServerChan Turbo, SMTP, Telegram, WeCom app, WeCom bot, Lark, Gotify, ntfy, and WPush.

Each provider has its own address, credential, and recipient fields. Leaving a saved credential blank keeps its current value. Use its clear option to remove it. Custom webhooks support GET or POST with a JSON template. Variables include `{event}`, `{username}`, `{qq}`, `{device}`, `{title}`, `{message}`, `{expires_at}`, and `{days}`.

**Send test** delivers a synthetic message without enabling automatic alerts. An optional test recipient overrides the configured recipient field. go-cqhttp requires a valid QQ number. Other providers can use their saved recipient.

Notification settings are encrypted at rest. The API returns configuration status without credentials or complete service URLs. Public HTTP requests require HTTPS. Private targets must be explicitly allowed by hostname in `NOTIFICATION_ALLOWED_HOSTS`. SMTP requires SSL or STARTTLS to protect authentication.

Gateway notifications use the selected provider. The separate ALAS template sync only writes an explicitly supplied QQ number into the configured recipient field. Existing manual edits and shared configurations are preserved.

Run `python -m tools.check_onepush_providers` when updating the provider catalog. It compares the catalog with `onepush.all_providers()` in the active Python environment and exercises the real worker through an explicitly allowed local loopback endpoint.
