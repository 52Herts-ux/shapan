#!/bin/sh
# Kali 桌面容器：Xvfb + XFCE + x11vnc + noVNC
set -e

export DISPLAY=:1
export XDG_RUNTIME_DIR=/tmp/runtime-root
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

# 容器重启后 /tmp 里的 X 锁文件还在，不清掉 Xvfb 会拒绝启动
pkill -x Xvfb 2>/dev/null || true
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 2>/dev/null || true

Xvfb :1 -screen 0 1280x800x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
sleep 2

# XFCE 需要 dbus 会话；地址存下来，后面 xfconf-query 要用
if command -v dbus-launch >/dev/null 2>&1; then
  eval "$(dbus-launch --sh-syntax)"
  printf 'export DISPLAY=%s\nexport DBUS_SESSION_BUS_ADDRESS=%s\n' \
    "$DISPLAY" "$DBUS_SESSION_BUS_ADDRESS" > /tmp/dbus.env
fi

# 用 Kali 自带的全局 XFCE 配置（面板布局 / 应用菜单 / 主题）
if [ -d /etc/xdg/xfce4 ]; then
  mkdir -p /root/.config
  cp -rn /etc/xdg/xfce4 /root/.config/ 2>/dev/null || true
  cp -rn /etc/xdg/xfce4-panel /root/.config/ 2>/dev/null || true
fi

nohup startxfce4 >/tmp/xfce.log 2>&1 &
sleep 6

# Kali 壁纸（kali-themes 自带）
WALL=""
for cand in /usr/share/backgrounds/kali-16x9/kali-cubes.jpg \
            /usr/share/backgrounds/kali/kali-cubes.jpg; do
  [ -f "$cand" ] && WALL="$cand" && break
done
if [ -z "$WALL" ]; then
  WALL=$(find /usr/share/backgrounds -iname 'kali*.jpg' 2>/dev/null | head -1)
fi
if [ -n "$WALL" ] && command -v xfconf-query >/dev/null 2>&1; then
  for m in monitor0 monitorVirtual-1 monitorVirtual-2 monitorVNC-0; do
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/$m/workspace0/last-image" -s "$WALL" 2>/dev/null || true
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/$m/workspace0/image-style" -s 5 2>/dev/null || true
  done
fi

x11vnc -display :1 -nopw -forever -shared -rfbport 5900 -quiet >/tmp/x11vnc.log 2>&1 &
sleep 1

# 前台跑 websockify 保活
exec websockify --web=/usr/share/novnc 0.0.0.0:6080 localhost:5900
