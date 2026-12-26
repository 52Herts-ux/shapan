#!/usr/bin/env bash
# 沙盘一键部署脚本：git clone 后运行本脚本即可
# 用法：./deploy.sh
set -e
cd "$(dirname "$0")"

echo "== 沙盘一键部署 =="

# 1. 检查 Python（代码用了 3.10+ 的 `str | None` 语法）
if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ 需要 Python 3.10+，请先安装：https://www.python.org/downloads/"
  exit 1
fi

# 2. 检查 Docker（跑容器必须）
if ! command -v docker >/dev/null 2>&1; then
  echo "❌ 需要 Docker，请先安装：https://docs.docker.com/get-docker/"
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "❌ Docker 未运行，请先启动 Docker 服务（或把当前用户加进 docker 组）"
  exit 1
fi

# 3. 创建虚拟环境（已存在则跳过）
if [ ! -d .venv ]; then
  echo "→ 创建虚拟环境 .venv ..."
  python3 -m venv .venv
fi

# 4. 安装依赖（fastapi + uvicorn，很轻）
echo "→ 安装依赖 ..."
.venv/bin/pip install -q -r requirements.txt

# 5. 构建工具容器镜像（断线/抓包/拓扑隔离/VNC 桌面这些功能需要它）
if ! docker image inspect shapan/toolbox:latest >/dev/null 2>&1; then
  echo "→ 构建工具镜像 shapan/toolbox（断线/抓包/隔离功能需要，约 1 分钟）..."
  docker build -t shapan/toolbox:latest -f Dockerfile.toolbox .
fi

# 6. 构建网络设备镜像（路由器/交换机/防火墙的设备 CLI 需要它）
if ! docker image inspect shapan/netdev:latest >/dev/null 2>&1; then
  echo "→ 构建网络设备镜像 shapan/netdev（设备 CLI，约 1 分钟）..."
  docker build -t shapan/netdev:latest -f docker/netdev/Dockerfile docker/netdev
fi

echo ""
echo "✅ 部署完成，启动沙盘：http://127.0.0.1:7160"
echo "   接口文档：http://127.0.0.1:7160/docs"
echo "   （桌面设备需要额外构建镜像，见 README「桌面镜像」一节）"
echo ""
exec .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 7160
