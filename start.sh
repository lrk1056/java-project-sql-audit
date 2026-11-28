#!/usr/bin/env bash
# SQL 审计平台一键启动脚本
# 用法: bash start.sh
set -e

cd "$(dirname "$0")"

PORT=8000

# 1) 创建/复用虚拟环境
if [ ! -d "venv" ]; then
  echo "[1/3] 首次运行，正在创建 Python 虚拟环境..."
  python3 -m venv venv
fi

# 2) 安装依赖（仅在缺失时安装；默认源失败则回退官方源）
if ! venv/bin/python -c "import fastapi, uvicorn, pymysql" 2>/dev/null; then
  echo "[2/3] 正在安装依赖（fastapi / uvicorn / pymysql）..."
  venv/bin/pip install --quiet -r requirements.txt 2>/dev/null \
    || venv/bin/pip install --quiet --index-url https://pypi.org/simple \
         --trusted-host pypi.org -r requirements.txt
else
  echo "[2/3] 依赖已就绪。"
fi

# 3) 启动服务并打开浏览器
echo "[3/3] 启动 SQL 审计平台: http://127.0.0.1:${PORT}"
( sleep 1.5 && open "http://127.0.0.1:${PORT}" 2>/dev/null || true ) &
exec venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port "${PORT}"
