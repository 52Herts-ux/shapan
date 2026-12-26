#!/bin/sh
# 在容器里启动 FRR 路由守护进程（alpine 无 systemd，手动起）
# zebra=接口/路由内核交互；staticd=静态路由；ospfd=OSPF；watchfrr=守护监视
set -e
export PATH=/usr/lib/frr:$PATH

mkdir -p /run/frr /var/run/frr
# 初始配置：不覆盖已保存的 frr.conf
if [ ! -f /etc/frr/frr.conf ]; then
  echo "hostname Router" > /etc/frr/frr.conf
fi
chown -R frr:frr /etc/frr /run/frr /var/run/frr 2>/dev/null || true

# 依次启动（已在跑就跳过）。守护进程默认读 /etc/frr/frr.conf（集成配置），不带 -f
# FRR 10.x 必须跑 mgmtd（管理守护进程），否则 vtysh 配置报 "mgmtd is not running"
pgrep -x mgmtd   >/dev/null || mgmtd    -d
pgrep -x zebra   >/dev/null || zebra    -d
pgrep -x staticd >/dev/null || staticd  -d
pgrep -x ospfd   >/dev/null || ospfd    -d
pgrep -x watchfrr >/dev/null || watchfrr -d mgmtd zebra staticd ospfd
echo "FRR 守护进程已启动"
