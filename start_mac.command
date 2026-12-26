#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "=== 外墙精修大师 (macOS) ==="

if [ -f ".python_path" ]; then
  CUSTOM_PY="$(head -n 1 .python_path | tr -d '\r')"
  if [ -n "$CUSTOM_PY" ] && [ -x "$CUSTOM_PY" ]; then
    PY_EXE="$CUSTOM_PY"
  fi
fi

if [ -z "${PY_EXE:-}" ]; then
  if [ -x ".venv/bin/python" ]; then
    PY_EXE=".venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    echo "首次运行：正在创建虚拟环境 .venv 并安装依赖..."
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip >/dev/null
    .venv/bin/pip install -r requirements.txt
    PY_EXE=".venv/bin/python"
  else
    echo "[错误] 未找到 python3，请先从 https://www.python.org/downloads/ 安装 Python 3.10+"
    echo "或通过 Homebrew 安装：brew install python"
    read -r -p "按回车键退出..." _
    exit 1
  fi
fi

if ! "$PY_EXE" -c "import aiohttp, cv2, numpy, PIL, scipy" >/dev/null 2>&1; then
  echo "正在补装缺失的 Python 依赖..."
  "$PY_EXE" -m pip install -r requirements.txt
fi

"$PY_EXE" app.py || {
  echo ""
  echo "[提示] 程序已退出或发生错误。"
  read -r -p "按回车键关闭窗口..." _
}