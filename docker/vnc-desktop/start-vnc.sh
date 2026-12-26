#!/bin/sh
# 沙盘 VNC 桌面会话：Xvfb 虚拟屏 + openbox + xterm + x11vnc + noVNC(websockify)
set -e

DISPLAY_NUM=${DISPLAY_NUM:-1}
SCREEN=${SCREEN:-1280x800x24}
export DISPLAY=":${DISPLAY_NUM}"

Xvfb "${DISPLAY}" -screen 0 "${SCREEN}" -nolisten tcp >/tmp/xvfb.log 2>&1 &
sleep 1

openbox >/tmp/openbox.log 2>&1 &
sleep 0.5

# 桌面背景 / 默认终端
xsetroot -solid '#0b1b24' 2>/dev/null || true
xterm -geometry 110x32+16+16 -fa 'DejaVu Sans Mono' -fs 11 -bg '#04100c' -fg '#7ff0b6' >/tmp/xterm.log 2>&1 &

# VNC 服务（5900），本地无密码，仅供靶场内部网络使用
x11vnc -display "${DISPLAY}" -nopw -forever -shared -rfbport 5900 -quiet -bg >/tmp/x11vnc.log 2>&1 || \
  x11vnc -display "${DISPLAY}" -nopw -forever -shared -rfbport 5900 -quiet >/tmp/x11vnc.log 2>&1 &

sleep 1

# noVNC 静态页 + websocket 桥（6080），前台跑保持容器存活
exec websockify --web=/usr/share/novnc 0.0.0.0:6080 localhost:5900
