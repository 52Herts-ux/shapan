# 网络设备镜像：alpine + FRRouting（真实路由协议：OSPF/BGP/RIP/静态路由）+ python3（跑 netcli.py 华为翻译层）
# FRR 的 vtysh 提供思科风格 CLI；netcli.py 把华为 VRP 命令翻译到 vtysh，两边配置都进真实路由守护进程
# 构建：docker build -t shapan/netdev:latest -f docker/netdev/Dockerfile docker/netdev
FROM alpine:3.20

RUN apk add --no-cache python3 iproute2 nftables iptables frr

# FRR 守护进程启动脚本（alpine 没有 systemd，手动起）
COPY frr-start.sh /frr-start.sh
RUN chmod +x /frr-start.sh

CMD ["sleep", "infinity"]
