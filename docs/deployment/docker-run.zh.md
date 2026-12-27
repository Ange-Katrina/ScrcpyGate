# 使用 docker run 运行独立网关

[部署指南](guide.zh.md) · [English](docker-run.md)

没有 Compose 插件时可以直接拉取预构建的 Go 网关镜像。整套版的服务依赖和共享令牌卷由 [Compose](guide.zh.md#docker-compose) 管理。

```sh
docker run -d --name scrcpygate --restart unless-stopped \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -p 127.0.0.1:5000:5000 -v scrcpygate-standalone:/app/data \
  -e SCRCPYGATE_COMPOSE_DEFAULTS=true -e SCRCPYGATE_WS_ONLY=true \
  ghcr.io/neanc/scrcpygate:latest
docker logs --tail 20 scrcpygate
docker exec scrcpygate cat /app/data/initial_admin_password.txt
```

等待容器健康后，在 [登录页](http://127.0.0.1:5000) 使用 `admin` 登录并修改初始密码。按 [连接设备](guide.zh.md#连接设备) 添加设备。网关容器以 `app` 用户运行。

对外部署时，在镜像名之前添加 `-e PUBLIC_BASE_URL=https://gate.example.com` 并替换为自己的地址。代理配置见 [安全与反向代理](guide.zh.md#安全与反向代理)。

更新前停止容器并备份 `scrcpygate-standalone` 卷和外部密钥。运行 `docker pull ghcr.io/neanc/scrcpygate:latest`，用 `docker rm scrcpygate` 移除已停止的容器，再使用同一卷和原有选项运行新镜像。回退时恢复旧镜像和对应的数据快照。
