#!/usr/bin/env bash
# 打包脚本：把代码 + 配置 + 拓扑数据打成 tar.gz，拷到另一台设备解压后 ./deploy.sh 即可
# 自动排除：.venv（跨设备会坏，deploy.sh 会重建）、虚拟机磁盘/ISO（几十 G，运行时数据）、抓包/快照
# 打包的是 sandbox 目录的【内容】（不带外层 sandbox/），解压后顶层直接就是 deploy.sh、run.sh
set -e
cd "$(dirname "$0")"   # 进到 sandbox 目录

NAME="sandbox-$(date +%Y%m%d-%H%M%S).tar.gz"

tar czf "../$NAME" \
  --exclude='./.venv' \
  --exclude='./.git' \
  --exclude='./data/*.json' \
  --exclude='./data/vms' \
  --exclude='./data/isos' \
  --exclude='./data/pcap' \
  --exclude='./data/snapshots' \
  --exclude='./__pycache__' \
  --exclude='*/__pycache__' \
  .

echo "✅ 打包完成：$(cd .. && pwd)/$NAME"
ls -lh "../$NAME"
echo ""
echo "拷到另一台设备后："
echo "  1. 解压到空目录：mkdir sandbox && tar xzf $NAME -C sandbox"
echo "  2. 进目录跑部署：cd sandbox && ./deploy.sh"
echo "  3. 浏览器打开 http://127.0.0.1:7160"
