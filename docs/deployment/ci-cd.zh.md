# CI/CD 与服务器部署

`Builds` 工作流负责源码检查、双架构镜像验证和 GHCR 发布。部署者可选用 SSH 任务，
把同一次发布的镜像 digest 部署到已配置的 bridge 模式服务器；默认不开启自动部署。

## 触发规则

| 触发事件 | 检查与镜像测试 | 发布标签 |
| --- | --- | --- |
| 向 `main` / `dev` 提交 PR | amd64、arm64 都验证 | 不发布 |
| 推送 `main` | 全部执行 | `edge`、`sha-<完整提交号>` |
| 推送 `dev` | 全部执行 | `dev`、`sha-<完整提交号>` |
| 推送 `v1.2.3` 标签 | 全部执行 | `v1.2.3`、`latest`、`sha-<完整提交号>` |
| 推送 `v1.2.3-rc.1` 标签 | 全部执行 | 预发布版本、`sha-<完整提交号>` |
| Actions 页面手动运行 | 全部执行 | 按所选分支或版本标签应用上述规则 |

手动运行时有 **Deploy** 复选框，默认关闭。勾选后，只有镜像发布成功才继续部署。
自动部署需主动设置仓库变量 `SCRCPYGATE_DEPLOY_BRANCH` 为 `main` 或 `dev`；
仅该分支推送成功后触发。PR 不部署，检查或发布失败也不会连接服务器。
部署任务串行执行，避免两个构建同时更新同一台服务器。

手动运行其他分支时只验证。版本标签采用 `v主版本.次版本.修订号[-预发布标识]`，
预发布版本不会修改 `latest`。服务器建议固定镜像 digest。
不同版本标签可以并行发布：`latest` 跟随最后完成的正式发布，不比较版本号大小。
需要确定先后顺序时，请依次发布正式标签。各分支独立串行，分支构建不会取消
正在排队的版本发布。

## 发布门槛

1. 检查跟踪文件边界、Python/JSON/JavaScript 语法、Ruff、Shell 语法、
   两种 Compose 配置、Python 依赖漏洞、Actions 语法和 Git 历史中的凭据。
2. 使用原生 amd64 与 arm64 runner 构建；各自验证 bridge 与宿主网络启动、
   `/healthz`、`/login`、容器健康状态、非 root 运行和系统 ADB 版本命令。
3. Trivy 阻止包含已有修复版本的 CRITICAL 系统包漏洞的镜像通过。
   Python 依赖漏洞由独立的 `pip-audit` 检查负责。
4. 保存已验证镜像和 SPDX SBOM，通过校验和传递给发布任务，临时构建产物保留一天。
5. 发布任务直接载入这些镜像，不重新构建；生成多架构索引及 provenance/SBOM
   证明后，再更新正式镜像标签。

`build-<运行号>-<重试号>[-架构]` 是中间产物标签。部署时使用成功工作流摘要里的
已验证 digest。正式标签更新前失败时，已有正式标签保持原版本。
真实设备投屏和实际 ALAS 服务联调仍需独立验证。

镜像随附 `/app/LICENSE`、`/app/THIRD_PARTY.md` 和第三方组件声明，两种架构的
启动检查都会验证这些文件。`tools/release_manifest.py` 从干净的 checkout 记录
Git 已跟踪的应用与部署输入，包括 Compose 配置、LAN 构建与预检文件以及许可证文档。
它不会记录被 Git 忽略的本地文件，与 CI 生成的镜像 SPDX SBOM 分工不同。

## 首次配置 GitHub

工作流使用 GitHub 自动提供的 `GITHUB_TOKEN`，不需要在源码中保存 PAT 或服务器凭据。
只有发布任务申请包、证明和 OIDC 写权限，PR 无法进入发布任务。

新镜像包首次发布后，检查包的可见性：**公开仓库不代表 GHCR 包自动公开**。
需要匿名拉取时，在包设置中将可见性改为 **Public**。

如果删除并重建了仓库，但原 GHCR 包还在：

1. 进入账号的 **Packages → scrcpygate → Package settings**。
2. 在 **Manage Actions access** 中添加当前仓库，授予 **Write** 权限；
   同时确认 **Connect repository** 指向当前仓库。
3. 已验证构建产物仍在一天保留期内时，选择 **Re-run failed jobs**；过期后选择
   **Re-run all jobs** 重新构建验证。即使 YAML 已设置 `packages: write`，包授权
   缺失仍会返回 `permission_denied: write_package`。

镜像包含 OCI source 标签用于关联来源，但它不能替代旧包的访问权限设置。
把 `packages: write` 移到工作流顶层，或在 `docker push` 与构建 Action 之间切换，
都不会改变包访问权限。本地 GitHub CLI 登录与工作流自动获得的 `GITHUB_TOKEN`
相互独立；给 CLI 增加 Packages scope 不会为工作流授权。
发布任务成功和失败时都会生成摘要；候选镜像推送失败时，还会显示包授权修复步骤。
请结合失败步骤的日志区分权限、仓库服务或网络故障。

## 配置可选的 SSH 部署

先在目标机完成 **bridge 模式**安装。部署目录必须已有当前版本的 `deploy.sh`、
`compose.yaml`、`.env` 和正在运行的 ScrcpyGate 容器。SSH 用户需能写入该目录，
并能无交互地运行 Docker/Compose。服务器必须能拉取 GHCR 镜像；私有包需先在服务器
完成 Docker 登录。流水线只更新应用镜像，不自动安装 Docker、上传部署脚本或修改服务器配置。

在仓库 **Settings → Environments** 创建 `scrcpygate-deploy`，配置以下环境 Secrets：

| Secret | 内容 |
| --- | --- |
| `SCRCPYGATE_DEPLOY_HOST` | GitHub 托管 Runner 可连接的 SSH 域名或 IPv4 地址 |
| `SCRCPYGATE_DEPLOY_PORT` | SSH 端口；留空则为 22 |
| `SCRCPYGATE_DEPLOY_USER` | 具备上述权限的专用 SSH 用户 |
| `SCRCPYGATE_DEPLOY_DIR` | 部署目录绝对路径，例如 `/opt/scrcpygate`；不能含空格 |
| `SCRCPYGATE_DEPLOY_SSH_KEY` | 该用户的 SSH 私钥 |
| `SCRCPYGATE_DEPLOY_KNOWN_HOSTS` | 对应地址和端口的 OpenSSH `known_hosts` 固定条目 |

在仓库外生成专用 SSH 密钥，将公钥加入部署用户的 `authorized_keys`。可以用
`ssh-keyscan -p <端口> <地址>` 取得主机公钥，但**必须先通过独立可信渠道核对指纹**，
再保存为 `known_hosts` Secret。非标准端口的条目需写成 `[地址]:端口`。
工作流严格核验主机密钥，不自动信任首次连接。

可在该 Environment 中设置允许部署的分支/标签和必需审核人。具体规则见 GitHub 官方
[Deployments and environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)。
环境 Secrets 仅在部署任务通过环境保护规则后可用；某些功能受仓库可见性和账号套餐限制。
不要把 `.env`、SSH 私钥或数据备份提交到 Git。

按需部署：打开 **Actions → Builds → Run workflow**，选择已信任的 `main` 或 `dev` 分支，
勾选 **Deploy**。这会先重新构建、验证并发布双架构镜像，然后远程更新。
自动部署：在 **Settings → Secrets and variables → Actions** 添加仓库变量
`SCRCPYGATE_DEPLOY_BRANCH=dev` 或 `main`。删除该变量即可停止自动部署。
每个仓库目前只支持一个部署目标；第二个目标需单独的 fork 或部署工作流。

GitHub 托管 Runner 必须能访问 SSH 入口，仅有内网地址无法直连。可使用安全暴露的 SSH
入口，或把任务适配到可访问该内网的可信自托管 Runner。

远端实际执行 `deploy.sh --update --image ghcr.io/<owner>/scrcpygate@sha256:<发布的digest>`，
沿用脚本的数据/配置备份、健康检查与失败回滚。使用 digest 固定已验证产物，见 Docker 官方
[按 digest 拉取说明](https://docs.docker.com/reference/cli/docker/image/pull/#pull-an-image-by-digest-immutable-identifier)。
不兼容数据库迁移仍需人工恢复对应数据备份。Actions 不连接真实设备，也不验证部署后的
ALAS 行为。若版本修改了宿主部署文件，仍需按部署包更新流程同步服务器上的文件。

## 发布版本

在发布 PR 中将根目录 `VERSION` 改为目标版本（例如 `1.0.0`）。验证并合入
`main` 后，创建与文件内容匹配的版本标签；两者不一致时 CI 会拒绝发布：

```sh
git tag -a v1.0.0 -m "Release v1.0.0"
git push origin v1.0.0
```

候选版本需要先将 `VERSION` 改为 `1.0.0-rc.1`，再使用标签 `v1.0.0-rc.1`。
递增规则和开发镜像标识见[版本号规范](../contributing/versioning.zh.md)。
在 **Actions → Builds** 中确认三个阶段全部成功，
复制摘要中的 `ghcr.io/<owner>/scrcpygate@sha256:...`。

标签工作流发布的是 Docker 镜像，不会自动创建 GitHub Release。
使用已有标签创建 Release 草稿，按[英文发行模板](../../.github/RELEASE_TEMPLATE.md)
填写说明，并点击 GitHub 的 **Generate release notes** 生成分类后的 PR 列表。
[编写指南](../contributing/pull-requests-and-releases.md#release-notes)说明了标签分类、
更新亮点、升级动作和已验证镜像 digest 的填写方式。完整 PR 列表放在说明末尾，
发布前检查草稿；候选版本同时标记为预发布。

## 更新现有 bridge 部署

更新前在 GHCR 核对目标镜像的已发布标签或 digest。
当前镜像和本地构建读取内置 `VERSION`；旧镜像可能仍只有非版本号标记。
请同时核对产品版本与实际镜像引用。

在当前部署目录执行：

```sh
sudo sh ./deploy.sh --update --image ghcr.io/ange-katrina/scrcpygate:edge
```

稳定部署使用已验证的版本或 digest。不传 `--image` 时先取 `SCRCPYGATE_UPDATE_IMAGE`，
再取 `latest`；只有发布正式版后才存在 `latest`。重复更新浮动标签会先拉取，再比较实际
镜像 ID。此命令要求当前目录拥有正在运行的服务，以及 Docker Compose plugin；host
网络安装请按其独立手动部署步骤更新。

脚本先为原容器的实际镜像创建本地回滚标签，再拉取目标。修改配置前取得 SQLite 在线
快照及配套 ALAS 密钥，并在归档旁保留权限受限的 `.env` 副本。无法取得一致快照就停止
更新。显式使用 `--skip-update-backup` 只跳过数据快照，仍保留配置副本与回滚镜像。

启动仅使用已下载镜像，不重建、不再次拉取。失败时尝试恢复原配置及固定镜像，并检查
镜像身份和健康状态。退出码 2 表示镜像回滚通过，3 表示需要人工恢复。**数据库迁移不会
自动回退**；不兼容迁移需要人工恢复配套数据备份。

日志页面新增默认 30 天的按时间清理。已有行数和文件轮转上限仍生效；“不清理”只关闭
按天删除。升级前请导出仍需保留的审计历史。审计清理保留链锚点，只删除连续过期的前缀。

## 服务器手动部署

已有 bridge 模式部署可使用带健康检查和失败回滚的脚本：

```sh
sh tools/deploy_release.sh \
  --image ghcr.io/<owner>/scrcpygate@sha256:<digest> \
  --compose-dir /path/to/deployment
```

标准部署优先使用上文的 `sh ./deploy.sh --update --image <镜像摘要引用>`，它会在升级前备份数据。这里的简化脚本**不备份数据库，也不回退数据库迁移**，请先备份。它要求目标 Compose 项目和服务恰有一个正在运行的实例；名称不同请传 `--project` 和 `--service`，本机 HTTP 端口不是 5000 时请传 `--health-url`。不要并发运行其他部署命令。

脚本先确认目标镜像，再更新配置。已发布的可变标签会重新拉取，已有 digest 可直接复用。它同时核对实际容器的镜像 ID、Docker 健康状态（如已配置）及 HTTP 200。失败时用指向**原镜像 ID** 的本地标签回滚，即使原发布标签已移动也不会回到新镜像。退出码 2 表示已验证回滚镜像及健康状态；3 表示无法确认，需要检查服务，必要时恢复配套数据备份。`--dry-run` 只显示计划，不访问 Docker，也不验证镜像可用性。

Linux 上使用标准预构建镜像时，可按 [WebRTC 网络说明](../../rtc/README.md) 在部署目录的 `.env` 中显式选择 `SCRCPYGATE_NETWORK_MODE=host`。首次切换需在维护时段执行 `sh ./deploy.sh --restart`。此后 `deploy.sh --update` 沿用宿主网络。要切回时显式设置 `SCRCPYGATE_NETWORK_MODE=bridge`，恢复之前的 ADB 和 ICE 接口设置，再执行 `--restart`。

手工管理宿主网络模式时，需要在
服务器 `.env` 中设置 `SCRCPYGATE_IMAGE`，再显式选择配置文件：

```sh
docker compose -f compose.host.yaml pull
docker compose -f compose.host.yaml up -d --no-build
docker compose -f compose.host.yaml ps
```

宿主网络模式应保留上一版 digest，供手动恢复使用。首次安装、数据目录权限、
管理员初始化及 `docker run` 示例见 [README](../../README.zh.md) 和
[Docker 部署文档](docker-run.zh.md)。

Upstream Canary 保持独立实验流程，不会更新 `latest`。
