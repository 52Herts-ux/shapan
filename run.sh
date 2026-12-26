#!/usr/bin/env bash
# 沙盘 M1 启动脚本：http://127.0.0.1:7160
set -e
cd "$(dirname "$0")"
exec .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 7160
