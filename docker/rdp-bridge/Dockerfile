# RDP→VNC 桌面桥容器：xfreerdp3 连 Windows 3389 → Xvfb 虚拟屏 → x11vnc 出 RFB
# 用途：VMware 引擎的 Windows 没有可用 VNC（Workstation 26 RemoteDisplay 残缺），
#       用这个桥把 RDP 画面转成 VNC，前端复用 noVNC 画布。
# 构建：docker build -t shapan/rdp-bridge:latest docker/rdp-bridge
# 运行（--net=host，能连 VMware NAT 网段，也能把 x11vnc 开在宿主机 127.0.0.1）：
#   docker run -d --name shapan-rdp-bridge --net=host --restart=unless-stopped shapan/rdp-bridge:latest
# 基础镜像 shapan/vnc-desktop 已含 Xvfb + x11vnc + openbox（且 apt 源已切清华），这里只补 freerdp。
FROM shapan/vnc-desktop:latest

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
      freerdp3-x11 \
    && rm -rf /var/lib/apt/lists/*

# 桥进程由 backend/rdpbridge.py 用 docker exec -d 动态拉起，容器本体保持存活即可
ENTRYPOINT []
CMD ["sleep", "infinity"]
