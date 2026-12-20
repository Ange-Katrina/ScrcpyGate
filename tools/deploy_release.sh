#!/bin/sh
# 按镜像 digest 部署 ScrcpyGate：拉取 → 切换 .env 里的镜像引用 → 重建 → 健康门 → 失败自动回滚。
#
# 为什么需要它：CI 构建出来的是 ghcr.io/<owner>/scrcpygate@sha256:<digest>，目标机上如果只
# `docker compose up -d`，用的是本地 build 出来的 tag —— 「CI 里验证过的产物」和「线上跑的
# 东西」就不是同一个字节。这个脚本让部署指向不可变的 digest，并且健康检查不过就自动退回上一版。
#
# 用法：
#   sh tools/deploy_release.sh --image <ref> [--compose-dir DIR] [--service NAME] [--project NAME]
#                             [--env-key KEY] [--health-url URL] [--timeout SECONDS] [--dry-run]
#
# 退出码：0 成功；2 健康检查失败但已回滚到上一版；3 未能验证回滚后的镜像与健康状态；
#        1 参数/环境错误（缺 docker/curl、compose.yaml 不支持 image 变量等）。
set -eu
umask 077

IMAGE=""
COMPOSE_DIR="$(pwd)"
SERVICE="scrcpygate"
PROJECT="scrcpygate"
ENV_KEY="SCRCPYGATE_IMAGE"
HEALTH_URL="http://127.0.0.1:5000/healthz"
TIMEOUT=120
DRY_RUN=0
ENV_FILE=""

usage() {
  cat <<'USAGE'
用法: deploy_release.sh --image <镜像引用> [选项]
  --image REF         要部署的镜像（建议带 digest：ghcr.io/owner/name@sha256:...）
  --compose-dir DIR   部署目录（默认当前目录，需含 compose.yaml 与 .env）
  --service NAME      compose 服务名（默认 scrcpygate）
  --project NAME      compose 项目名（默认 scrcpygate）
  --env-key KEY       .env 里存镜像引用的键（默认 SCRCPYGATE_IMAGE）
  --health-url URL    健康检查地址（默认 http://127.0.0.1:5000/healthz）
  --timeout SECONDS   健康检查最长等待秒数（默认 120）
  --dry-run           只打印将要做什么，不动 .env、不调用 docker
USAGE
}

log() { printf '[deploy-release] %s\n' "$*"; }
die() { printf '[deploy-release] 错误：%s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --image) [ $# -ge 2 ] || die "--image 需要参数"; IMAGE=$2; shift 2 ;;
    --compose-dir) [ $# -ge 2 ] || die "--compose-dir 需要参数"; COMPOSE_DIR=$2; shift 2 ;;
    --service) [ $# -ge 2 ] || die "--service 需要参数"; SERVICE=$2; shift 2 ;;
    --project) [ $# -ge 2 ] || die "--project 需要参数"; PROJECT=$2; shift 2 ;;
    --env-key) [ $# -ge 2 ] || die "--env-key 需要参数"; ENV_KEY=$2; shift 2 ;;
    --health-url) [ $# -ge 2 ] || die "--health-url 需要参数"; HEALTH_URL=$2; shift 2 ;;
    --timeout) [ $# -ge 2 ] || die "--timeout 需要参数"; TIMEOUT=$2; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "未知参数：$1" ;;
  esac
done

[ -n "$IMAGE" ] || { usage >&2; die "缺少 --image"; }
[ -d "$COMPOSE_DIR" ] || die "找不到部署目录：$COMPOSE_DIR"
[ -f "$COMPOSE_DIR/compose.yaml" ] || die "部署目录里没有 compose.yaml：$COMPOSE_DIR"
case "$ENV_KEY" in ''|[0-9]*|*[!A-Za-z0-9_]*) die "--env-key 必须是有效的变量名" ;; esac
case "$IMAGE" in -*|*[!a-zA-Z0-9._/@:-]*) die "镜像引用格式无效" ;; esac
case "$TIMEOUT" in ''|*[!0-9]*) die "--timeout 必须是整数秒" ;; esac
TIMEOUT=$(printf '%s' "$TIMEOUT" | sed 's/^0*//')
[ -n "$TIMEOUT" ] && [ "$TIMEOUT" -le 86400 ] 2>/dev/null || die "--timeout 应为 1 至 86400 秒"
COMPOSE_DIR=$(cd "$COMPOSE_DIR" && pwd -P)
ENV_FILE="$COMPOSE_DIR/.env"

grep -Fq '${'"$ENV_KEY" "$COMPOSE_DIR/compose.yaml" \
  || die "compose.yaml 没有使用 $ENV_KEY，无法按引用部署"

if [ "$DRY_RUN" = 1 ]; then
  log "dry-run：目标 $IMAGE，项目 $PROJECT，服务 $SERVICE；验证运行镜像、$HEALTH_URL 和容器健康状态。不会调用 Docker 或改写 .env。"
  exit 0
fi
command -v docker >/dev/null 2>&1 || die "找不到 docker"
command -v curl >/dev/null 2>&1 || die "找不到 curl"

compose() (unset "$ENV_KEY"; cd "$COMPOSE_DIR" && docker compose -f compose.yaml -p "$PROJECT" "$@")

# A service name need not match its container or project name. Only act on an
# existing single running replica; multiple IDs cannot identify a rollback target.
service_container() {
  cid=$(compose ps --quiet "$SERVICE") || return 1
  case "$cid" in ''|*[!a-fA-F0-9]*) return 1 ;; esac
  printf '%s\n' "$cid"
}

set_env_value() (
  ref=$1
  tmp=$(mktemp "$ENV_FILE.tmp.XXXXXX") || exit 1
  trap 'rm -f -- "$tmp"' 0
  # Keep non-image settings unchanged and collapse duplicate image assignments.
  if [ -f "$ENV_FILE" ]; then source=$ENV_FILE; else source=/dev/null; fi
  awk -v key="$ENV_KEY" -v value="$ref" '
    $0 ~ "^[[:space:]]*(export[[:space:]]+)?" key "[[:space:]]*=" {
      if (!done) print key "=" value
      done = 1; next
    }
    { print }
    END { if (!done) print key "=" value }
  ' "$source" > "$tmp" && mv "$tmp" "$ENV_FILE"
)

apply_image() {
  set_env_value "$1" || return 1
  # The calling shell takes precedence over .env in Compose interpolation.
  # Select the requested reference explicitly, including on rollback.
  (cd "$COMPOSE_DIR" && env "$ENV_KEY=$1" docker compose -f compose.yaml -p "$PROJECT" \
    up -d --no-build --pull never "$SERVICE")
}

health_ok() {
  expected=$1
  deadline=$(( $(date +%s) + TIMEOUT ))
  while :; do
    left=$((deadline - $(date +%s)))
    [ "$left" -gt 0 ] || return 1
    cid=$(service_container) || return 1
    actual=$(docker inspect --format '{{.Image}}' "$cid") || return 1
    [ "$actual" = "$expected" ] || return 1
    state=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid") || return 1
    case "$state" in
      healthy|running)
        [ "$left" -le 3 ] || left=3
        code=$(curl -s --max-time "$left" -o /dev/null -w '%{http_code}' "$HEALTH_URL" 2>/dev/null) || code=""
        [ "$code" != 200 ] || return 0 ;;
      exited|dead) return 1 ;;
    esac
    sleep 1
  done
}

PREVIOUS_CID=$(service_container) || die "需要已运行的单实例 Compose 服务，未改动配置"
PREVIOUS_ID=$(docker inspect --format '{{.Image}}' "$PREVIOUS_CID") || die "无法读取当前运行镜像"
[ -n "$PREVIOUS_ID" ] || die "当前镜像 ID 为空"
log "当前镜像：$PREVIOUS_ID；目标：$IMAGE"

# Prefer cached immutable or local-only references; never reuse a stale
# namespace/tag in place of the requested published release.
need_pull=true
case "$IMAGE" in
  *@sha256:*|sha256:*) docker image inspect "$IMAGE" >/dev/null 2>&1 && need_pull=false ;;
  */*) : ;;   # published tag
  *) docker image inspect "$IMAGE" >/dev/null 2>&1 && need_pull=false ;;
esac
if [ "$need_pull" = true ]; then
  docker pull "$IMAGE" >/dev/null || die "拉取失败；未更改服务"
fi
TARGET_ID=$(docker image inspect --format '{{.Id}}' "$IMAGE") || die "无法确认目标镜像"
[ -n "$TARGET_ID" ] || die "目标镜像 ID 为空"

stamp=$(date -u +%Y%m%d-%H%M%S)-$$
ROLLBACK_REF="scrcpygate:rollback-$stamp"
docker image tag "$PREVIOUS_ID" "$ROLLBACK_REF" || die "无法保留当前运行镜像，未更改服务"
if [ -f "$ENV_FILE" ]; then
  backup="$ENV_FILE.release-$stamp.bak"
  (set -C; cat "$ENV_FILE" > "$backup") || die "无法备份配置，未更改服务"
  log "已备份 .env → $backup"
fi

if apply_image "$IMAGE" && health_ok "$TARGET_ID"; then
  log "部署成功：$IMAGE（已验证运行镜像 $TARGET_ID）"
  exit 0
fi
log "部署或验证失败，回滚到 $ROLLBACK_REF"
if apply_image "$ROLLBACK_REF" && health_ok "$PREVIOUS_ID"; then
  log "已验证原镜像 $PREVIOUS_ID 恢复健康；本次发布失败"
  exit 2
fi
log "未能确认回滚镜像及健康状态，请人工介入"
exit 3
