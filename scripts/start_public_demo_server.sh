#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-8788}"
WITH_TUNNEL=0

if [[ "${1:-}" == "--tunnel" ]]; then
  WITH_TUNNEL=1
fi

echo "============================================================"
echo "启动 A 股看盘公网体验沙盒网关（PUBLIC_DEMO_SERVER=1）"
echo "监听地址: http://127.0.0.1:${PORT}"
echo "------------------------------------------------------------"
echo "授权码管理 CLI 示例："
echo "  签发: python3 -B dashboard/public_gateway.py issue --label 体验用户 --hours 24 --max-calls 30"
echo "  列表: python3 -B dashboard/public_gateway.py list"
echo "  吊销: python3 -B dashboard/public_gateway.py revoke --code AQ-XXXX-XXXX"
echo "------------------------------------------------------------"

if command -v cloudflared >/dev/null 2>&1; then
  if [[ "${WITH_TUNNEL}" -eq 1 ]]; then
    echo "已启用 --tunnel，将在后台同步启动 Cloudflare 临时隧道："
    echo "  cloudflared tunnel --url http://127.0.0.1:${PORT}"
  else
    echo "检测到本机已安装 cloudflared，可在另一终端暴露公网 HTTPS 隧道："
    echo "  cloudflared tunnel --url http://127.0.0.1:${PORT}"
    echo "也可直接运行: bash scripts/start_public_demo_server.sh --tunnel"
  fi
else
  echo "未检测到 cloudflared；如需公网 HTTPS 隧道，请先安装："
  echo "  brew install cloudflared"
  echo "安装后在另一终端运行："
  echo "  cloudflared tunnel --url http://127.0.0.1:${PORT}"
fi
echo "============================================================"

cd "${ROOT_DIR}"

if [[ "${WITH_TUNNEL}" -eq 1 ]]; then
  if ! command -v cloudflared >/dev/null 2>&1; then
    echo "错误：未安装 cloudflared，无法使用 --tunnel 模式。请先运行 brew install cloudflared" >&2
    exit 1
  fi
  PUBLIC_DEMO_SERVER=1 PORT="${PORT}" python3 -B dashboard/server.py &
  SERVER_PID=$!
  cleanup() {
    kill "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  }
  trap cleanup EXIT INT TERM
  cloudflared tunnel --url "http://127.0.0.1:${PORT}"
else
  exec env PUBLIC_DEMO_SERVER=1 PORT="${PORT}" python3 -B dashboard/server.py
fi
