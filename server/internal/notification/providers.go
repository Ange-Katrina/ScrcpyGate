package notification

// providerFields lists the OnePush 1.10.0 parameters exposed by the admin form.
var providerFields = map[string][]string{
	"bark": {"base_url", "key"}, "custom": {"url"}, "gocqhttp": {"endpoint", "token", "user_id"},
	"dingtalk": {"token", "secret"}, "discord": {"webhook"}, "pushplus": {"token", "topic", "channel"},
	"pushdeer": {"url", "pushkey"}, "qmsg": {"key", "qq"}, "serverchan": {"sckey"},
	"serverchanturbo": {"sctkey", "channel", "openid"}, "smtp": {"host", "port", "user", "password", "fromaddr", "to", "ssl", "starttls"},
	"telegram": {"token", "api_url", "userid"}, "wechatworkapp": {"corpid", "corpsecret", "agentid", "touser", "custom_url"},
	"wechatworkbot": {"key"}, "lark": {"webhook", "keyword", "sign"}, "gotify": {"url", "token"},
	"ntfy": {"url", "topic", "token"}, "wpush": {"apikey", "channel", "topic_code"},
}

// providerCatalog returns provider names and field metadata without credentials.
func providerCatalog() []map[string]any {
	providers := make([]map[string]any, 0, len(providerFields))
	for _, name := range []string{"bark", "custom", "gocqhttp", "dingtalk", "discord", "pushplus", "pushdeer", "qmsg", "serverchan", "serverchanturbo", "smtp", "telegram", "wechatworkapp", "wechatworkbot", "lark", "gotify", "ntfy", "wpush"} {
		providers = append(providers, map[string]any{"name": name, "fields": providerFields[name]})
	}
	return providers
}
