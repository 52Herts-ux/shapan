# 沙盘桌面终端容器：虚拟屏 + 窗口管理器 + x11vnc + noVNC（浏览器直连 6080）
# 构建：docker build -t shapan/vnc-desktop:latest docker/vnc-desktop
# 基础镜像用本机已有的 ubuntu/squid（Ubuntu 24.04），换清华源加速装包
FROM ubuntu/squid:latest

ENV DEBIAN_FRONTEND=noninteractive

RUN set -eux; \
    for f in /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list; do \
      [ -f "$f" ] || continue; \
      sed -i 's|http://archive.ubuntu.com|https://mirrors.tuna.tsinghua.edu.cn|g; \
              s|http://security.ubuntu.com|https://mirrors.tuna.tsinghua.edu.cn|g; \
              s|http://ports.ubuntu.com|https://mirrors.tuna.tsinghua.edu.cn|g' "$f"; \
    done

RUN apt-get update && apt-get install -y --no-install-recommends \
      xvfb x11vnc openbox xterm x11-xserver-utils \
      novnc websockify \
      procps iputils-ping iproute2 curl \
    && rm -rf /var/lib/apt/lists/*

COPY start-vnc.sh /usr/local/bin/start-vnc.sh
RUN chmod +x /usr/local/bin/start-vnc.sh

EXPOSE 5900 6080

# 基础镜像 ubuntu/squid 自带 entrypoint.sh（会去起 squid），必须清掉
ENTRYPOINT []
CMD ["/usr/local/bin/start-vnc.sh"]
