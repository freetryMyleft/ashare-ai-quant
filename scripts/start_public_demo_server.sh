#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-8788}"
DEMO_URL="${DEMO_URL:-https://freetrymyleft.github.io/ashare-ai-quant/}"
DEMO_CODE="${DEMO_CODE:-}"
WITH_TUNNEL=0

usage() {
  cat <<'EOF'
用法:
  bash scripts/start_public_demo_server.sh [--tunnel] [--code AQ-XXXX-XXXX] [--demo-url URL]

参数:
  --tunnel             同步启动 cloudflared 临时隧道并自动打印完整直达链接
  --code <CODE>        直接拼入直达链接的授权码（也可用环境变量 DEMO_CODE）
  --demo-url <URL>     自定义在线 Demo 地址（默认 https://freetrymyleft.github.io/ashare-ai-quant/）
  -h, --help           显示此帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tunnel)
      WITH_TUNNEL=1
      shift
      ;;
    --code)
      if [[ $# -lt 2 || -z "${2}" ]]; then
        echo "错误：--code 缺少参数值" >&2
        usage >&2
        exit 1
      fi
      DEMO_CODE="$2"
      shift 2
      ;;
    --code=*)
      DEMO_CODE="${1#--code=}"
      shift
      ;;
    --demo-url)
      if [[ $# -lt 2 || -z "${2}" ]]; then
        echo "错误：--demo-url 缺少参数值" >&2
        usage >&2
        exit 1
      fi
      DEMO_URL="$2"
      shift 2
      ;;
    --demo-url=*)
      DEMO_URL="${1#--demo-url=}"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误：未知参数: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

echo "============================================================"
echo "启动 A 股看盘公网体验沙盒网关（PUBLIC_DEMO_SERVER=1）"
echo "监听地址: http://127.0.0.1:${PORT}"
echo "------------------------------------------------------------"
echo "授权码管理 CLI 示例："
echo "  签发: python3 -B dashboard/public_gateway.py issue --label 体验用户 --hours 24 --max-calls 30"
echo "  列表: python3 -B dashboard/public_gateway.py list"
echo "  日志: python3 -B dashboard/public_gateway.py logs --limit 50"
echo "  吊销: python3 -B dashboard/public_gateway.py revoke --code AQ-XXXX-XXXX"
echo "------------------------------------------------------------"

if command -v cloudflared >/dev/null 2>&1; then
  if [[ "${WITH_TUNNEL}" -eq 1 ]]; then
    echo "已启用 --tunnel，将在后台同步启动 Cloudflare 临时隧道："
    echo "  cloudflared tunnel --url http://127.0.0.1:${PORT}"
    echo "  捕获到公网地址后会自动打印可复制的完整直达链接"
  else
    echo "检测到本机已安装 cloudflared，可直接一步启动并打印完整直达链接："
    echo "  bash scripts/start_public_demo_server.sh --tunnel --code AQ-XXXX-XXXX"
    echo "也可在另一终端手动暴露公网 HTTPS 隧道："
    echo "  cloudflared tunnel --url http://127.0.0.1:${PORT}"
  fi
else
  echo "未检测到 cloudflared；如需公网 HTTPS 隧道，请先安装："
  echo "  brew install cloudflared"
  echo "安装后运行："
  echo "  bash scripts/start_public_demo_server.sh --tunnel --code AQ-XXXX-XXXX"
fi
echo "============================================================"

cd "${ROOT_DIR}"

if [[ "${WITH_TUNNEL}" -eq 1 ]]; then
  if ! command -v cloudflared >/dev/null 2>&1; then
    echo "错误：未安装 cloudflared，无法使用 --tunnel 模式。请先运行 brew install cloudflared" >&2
    exit 1
  fi

  TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/ashare-tunnel.XXXXXX")"
  FIFO="${TMP_DIR}/cloudflared.fifo"
  mkfifo "${FIFO}"

  SERVER_PID=""
  CF_PID=""
  CLEANED=0
  cleanup() {
    if [[ "${CLEANED}" -eq 1 ]]; then
      return
    fi
    CLEANED=1
    if [[ -n "${CF_PID}" ]]; then
      kill "${CF_PID}" 2>/dev/null || true
      wait "${CF_PID}" 2>/dev/null || true
    fi
    if [[ -n "${SERVER_PID}" ]]; then
      kill "${SERVER_PID}" 2>/dev/null || true
      wait "${SERVER_PID}" 2>/dev/null || true
    fi
    rm -rf "${TMP_DIR}" 2>/dev/null || true
  }
  trap cleanup EXIT INT TERM

  PUBLIC_DEMO_SERVER=1 PORT="${PORT}" python3 -B dashboard/server.py &
  SERVER_PID=$!

  cloudflared tunnel --url "http://127.0.0.1:${PORT}" >"${FIFO}" 2>&1 &
  CF_PID=$!

  PRINTED_LINK=0
  TUNNEL_RE='https://[A-Za-z0-9.-]+\.trycloudflare\.com'
  while IFS= read -r line; do
    printf '%s\n' "${line}"
    if [[ "${PRINTED_LINK}" -eq 0 ]] && [[ "${line}" =~ ${TUNNEL_RE} ]]; then
      TUNNEL_URL="${BASH_REMATCH[0]}"
      PRINTED_LINK=1
      echo ""
      echo "============================================================"
      echo "公网隧道已就绪！直接复制以下链接："
      echo "  公网后端: ${TUNNEL_URL}"
      if [[ -n "${DEMO_CODE}" ]]; then
        echo "  直达链接: ${DEMO_URL}?api=${TUNNEL_URL}&code=${DEMO_CODE}"
      else
        echo "  直达链接模板: ${DEMO_URL}?api=${TUNNEL_URL}&code=你的授权码"
        echo "  提示: 下次启动时加上 --code AQ-XXXX-XXXX 可直接拼好完整链接"
      fi
      echo "============================================================"
      echo ""
    fi
  done <"${FIFO}"
else
  exec env PUBLIC_DEMO_SERVER=1 PORT="${PORT}" python3 -B dashboard/server.py
fi
