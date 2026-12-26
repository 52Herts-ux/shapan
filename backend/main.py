"""沙盘后端入口：FastAPI 应用 + 静态前端。

- API 挂在 /api 下面（见 backend/api.py）
- 前端（纯 HTML/CSS/JS，无构建）在 frontend/，由 StaticFiles 直接 serve，
  与 同类产品“后端自带完整 Web 前端，浏览器直连端口就能用”同一形态
- 默认端口 7160（避开 同类产品的 7150）
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import api
from .store import TopologyStore

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

api.store = TopologyStore(DATA_DIR)

app = FastAPI(title="沙盘", description="可视化网络靶场编排平台（M1 骨架）", version="0.1.0-m1")
app.include_router(api.router, prefix="/api")

# 前端放最后挂载：/ 走 index.html，其余静态文件按路径 serve
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
