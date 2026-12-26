# 持续集成与发布

[部署指南](guide.zh.md) · [English](ci-cd.md) · [工作流](../../.github/workflows/Builds.yml)

## 触发与验证

| 事件 | 发布结果 |
| --- | --- |
| 面向 `main`、`dev`、`dev-WebRTC` 的 PR | 运行检查和镜像验证 |
| 推送到以上分支 | 分别发布 `edge`、`dev`、`dev-WebRTC` |
| 推送匹配 `VERSION` 的版本标签 | 发布版本标签，正式版同时更新 `latest` |
| 手动触发 | 仅对上述发布分支或有效版本标签发布 |

每次发布也生成 `sha-<完整提交哈希>`。工作流不登录部署服务器。镜像发布到 `ghcr.io/<仓库所有者>/scrcpygate`。

1. 检查源文件、工作流、依赖和敏感信息，解析两种 Compose 配置。
2. 在原生 amd64 和 arm64 环境构建网关镜像，验证 RTC 工具、容器启动、首次登录、改密及持久化，扫描镜像并生成 SBOM。
3. 组合已验证的镜像，生成来源和 SBOM 证明，再更新发布标签。发布作业需要 Packages、OIDC 和 Attestations 写权限。首次向外提供镜像时检查包可见性。

镜像验证只覆盖网关。特权 ReDroid、ALAS 和实际设备投屏需要在兼容的 Linux 主机上另行验收。

## 发布版本

按 [版本约定](../contributing/versioning.md) 更新 `VERSION`，合入发布提交。创建与文件内容完全匹配的 `vMAJOR.MINOR.PATCH` 或预发布标签。预发布版本不会改动 `latest`。检查工作流摘要中的平台和镜像摘要。发布中断时先核对候选镜像、证明和标签，再对同一引用重跑失败的作业。

## 手动部署

从可信的成功构建中选择与当前 Compose 文件匹配的 Go 镜像，将完整引用写入 `.env` 的 `SCRCPYGATE_IMAGE`。备份数据并保留原镜像引用。独立版使用以下命令。

```sh
docker compose pull scrcpygate
docker compose up -d --no-build --wait scrcpygate
docker compose ps
```

整套版在每条命令的 `docker compose` 后加 `-f compose.full.yaml`。首次启动整套版时，第二条命令省略末尾的 `scrcpygate` 以启动所有服务。保留配套源码目录，ALAS 需要其中的只读模块。版本不兼容时停服，恢复旧引用和配套数据后重建。详见 [备份与恢复](guide.zh.md#备份与恢复)。
