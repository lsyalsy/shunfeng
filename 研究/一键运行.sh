#!/usr/bin/env bash
# Linux/macOS 一键运行：先跑小图自检，再跑官方 M10_3000@200 全流程。
# 用法：bash 研究/一键运行.sh
set -euo pipefail
BASE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$BASE/.." && pwd)"
cd "$BASE"

if [ -f "$BASE/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$BASE/.env"
  set +a
elif [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$ROOT/.env"
  set +a
fi

PY="${SHUNFENG_PYTHON:-}"
if [ -z "$PY" ]; then
  if [ -x "$BASE/.venv/bin/python" ]; then
    PY="$BASE/.venv/bin/python"
  elif [ -x "$ROOT/.venv/bin/python" ]; then
    PY="$ROOT/.venv/bin/python"
  else
    PY="${PYTHON:-python3}"
  fi
fi

export PYTHONHASHSEED="${PYTHONHASHSEED:-0}"
export PYTHONIOENCODING="${PYTHONIOENCODING:-utf-8}"
TAG="${SHUNFENG_TAG:-M10_3000_200agv_research-oneclick}"

echo "=============================================="
echo "  SFCUP 1.3 AGV - Linux/macOS quick run"
echo "  python: $PY"
echo "=============================================="
cd code
echo "[1/2] self-check (12x8 tiny map)"
"$PY" selftest.py
echo
echo "[2/2] full case: M10_3000 / 200 AGV (tag=$TAG)"
set +e
"$PY" run_real.py --map M10 --case 3000 --agv 200 --tag "$TAG"
rc=$?
set -e
if [ "$rc" -eq 3 ]; then
  echo
  echo "提示：当前目录未附带 verifier.py，退出码 3 表示已求解导出但未执行独立校验。"
elif [ "$rc" -ne 0 ]; then
  exit "$rc"
fi
echo
echo "Done. Other official cases:"
echo "  $PY run_real.py --map M10 --case 4500 --agv 300"
echo "  $PY run_real.py --map M10 --case 6000 --agv 400"
echo "  $PY run_real.py --map M05 --case 4500 --agv 300"
echo "  $PY run_real.py --map M20 --case 4500 --agv 300"
