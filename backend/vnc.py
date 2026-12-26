"""按需 VNC 桌面：右键容器「启动 VNC」才在该容器里拉起图形会话。

设计（不污染镜像、不影响不需要桌面的服务类容器）：
- 目标容器里只跑 Xvfb + openbox + xterm + x11vnc（5900），noVNC 不装进目标容器。
- noVNC 静态页 + websockify 跑在工具容器 `shapan-toolbox`（--net=host，能访问容器 IP），
  每个节点分一个宿主机端口（6200-6899），代理到该容器 5900。
- 浏览器只访问 http://<宿主机>:<port>/vnc.html，容器内网不用暴露。
- 首次启动时按容器发行版自动补装图形组件（apt-get / apk / dnf / yum），状态可查。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
import time

from . import linktools

DOCKER_BIN = shutil.which("docker") or "docker"
VNC_DEPS = ("Xvfb", "x11vnc", "openbox", "xterm")

START_SCRIPT = (
    "export DISPLAY=:1; "
    # 用 pkill -x（按进程名）而不是 -f：-f 会匹配到本脚本自己的命令行，把自己杀掉
    "pkill -x Xvfb >/dev/null 2>&1; pkill -x x11vnc >/dev/null 2>&1; "
    "pkill -x openbox >/dev/null 2>&1; pkill -x xterm >/dev/null 2>&1; "
    "sleep 0.3; "
    "nohup Xvfb :1 -screen 0 1280x800x24 -nolisten tcp >/tmp/xvfb.log 2>&1 & "
    "sleep 1.5; "
    "nohup openbox >/tmp/openbox.log 2>&1 & "
    "xsetroot -solid '#0b1b24' >/dev/null 2>&1; "
    "nohup xterm -geometry 110x32+16+16 -bg '#04100c' -fg '#7ff0b6' >/tmp/xterm.log 2>&1 & "
    "nohup x11vnc -display :1 -nopw -forever -shared -rfbport 5900 -quiet >/tmp/x11vnc.log 2>&1 & "
    "sleep 1; true"
)

STOP_SCRIPT = (
    "pkill -x x11vnc >/dev/null 2>&1; "
    "pkill -x Xvfb >/dev/null 2>&1; "
    "pkill -x openbox >/dev/null 2>&1; "
    "pkill -x xterm >/dev/null 2>&1; true"
)

PKG_INSTALL = (
    ("apt-get", "apt-get update -qq && apt-get install -y -qq --no-install-recommends "
                "xvfb x11vnc openbox xterm x11-xserver-utils"),
    ("apk", "apk add --no-cache xvfb x11vnc openbox xterm xsetroot"),
    ("dnf", "dnf install -y xorg-x11-server-Xvfb x11vnc openbox xterm xsetroot"),
    ("yum", "yum install -y xorg-x11-server-Xvfb x11vnc openbox xterm xsetroot"),
)

_states: dict[str, dict] = {}
_lock = threading.Lock()


class VncError(RuntimeError):
    """VNC 相关错误，消息可直接给用户看。"""


def _run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([DOCKER_BIN, *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise VncError("找不到 docker 命令")
    except subprocess.TimeoutExpired:
        raise VncError(f"docker {' '.join(args[:2])} 超时（{timeout}s）")


def _run_detached(args: list[str], timeout: int = 30) -> None:
    """docker exec -d 用：不接管道。

    capture_output 时 docker CLI 会等着容器内进程继承的管道关闭，
    nohup 的后台进程握着管道 → CLI 一直不返回，请求就卡死。
    """
    try:
        subprocess.run([DOCKER_BIN, *args], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        pass          # 后台进程已提交，超时不算失败
    except FileNotFoundError:
        raise VncError("找不到 docker 命令")


def port_for(node_id: str) -> int:
    """每个节点固定一个宿主机端口（6200-6899），重启后不变，方便复用。"""
    return 6200 + int(hashlib.md5(node_id.encode()).hexdigest()[:4], 16) % 700


def _has_bin(container: str, name: str) -> bool:
    p = _run(["exec", container, "sh", "-c", f"command -v {name} >/dev/null 2>&1 && echo y || echo n"], timeout=20)
    return p.stdout.strip() == "y"


def _missing_deps(container: str) -> list[str]:
    return [d for d in VNC_DEPS if not _has_bin(container, d)]


def _install_cmd(container: str) -> str | None:
    for mgr, cmd in PKG_INSTALL:
        if _has_bin(container, mgr):
            return cmd
    return None


def _port_open(port: int) -> bool:
    p = _run(["exec", linktools.TOOLBOX_NAME, "sh", "-c",
              f"nc -z 127.0.0.1 {port} >/dev/null 2>&1 && echo y || echo n"], timeout=15)
    return p.stdout.strip() == "y"


def state_of(node_id: str) -> dict:
    with _lock:
        st = _states.get(node_id)
    if st:
        return dict(st)
    return {"state": "idle", "port": port_for(node_id), "msg": ""}


def _set(node_id: str, **kw) -> None:
    with _lock:
        cur = _states.setdefault(node_id, {"state": "idle", "port": port_for(node_id), "msg": ""})
        cur.update(kw)


def start(node_id: str, container: str, ip: str) -> dict:
    """异步启动：立即返回状态，前端轮询 GET /vnc 看进度（首次要装包，会慢）。"""
    cur = state_of(node_id)
    if cur["state"] in ("installing", "starting", "ready"):
        return cur
    port = port_for(node_id)
    _set(node_id, state="installing", msg="检查图形组件…", port=port, ip=ip, container=container, url="")
    threading.Thread(target=_worker, args=(node_id, container, ip, port), daemon=True).start()
    return state_of(node_id)


def _worker(node_id: str, container: str, ip: str, port: int) -> None:
    try:
        missing = _missing_deps(container)
        if missing:
            cmd = _install_cmd(container)
            if not cmd:
                raise VncError("容器里没有 apt-get / apk / dnf / yum，装不了图形组件")
            _set(node_id, state="installing", msg="安装图形组件：" + "、".join(missing) + "（首次约 1-3 分钟）")
            p = _run(["exec", container, "sh", "-lc", cmd], timeout=1200)
            if p.returncode != 0:
                tail = [l for l in (p.stderr or p.stdout or "").strip().splitlines() if l.strip()][-3:]
                blob = " ".join(tail)
                hint = ""
                if any(k in blob for k in ("404", "Failed to fetch", "Could not resolve",
                                          "No address associated", "Temporary failure")):
                    hint = ("；该镜像的软件源已失效或解析不了（常见于 Debian 8 这类停止维护的镜像），"
                            "换可用源再试，或改用桌面类镜像")
                raise VncError("安装图形组件失败" + hint + "：" + " | ".join(tail)[:280])

        _set(node_id, state="starting", msg="启动 Xvfb / openbox / x11vnc…")
        _run_detached(["exec", "-d", container, "sh", "-c", START_SCRIPT], timeout=25)
        ok = False
        for _ in range(25):
            time.sleep(0.8)
            p = _run(["exec", container, "sh", "-c",
                      "pgrep -x x11vnc >/dev/null 2>&1 && echo y || echo n"], timeout=15)
            if p.stdout.strip() == "y":
                ok = True
                break
        if not ok:
            log = _run(["exec", container, "sh", "-c", "tail -5 /tmp/x11vnc.log 2>/dev/null"], timeout=15)
            raise VncError("x11vnc 没起来：" + (log.stdout or "").strip()[:200])

        linktools.ensure_toolbox()
        if not _port_open(port):
            ws = (f"nohup websockify --web=/usr/share/novnc 0.0.0.0:{port} {ip}:5900 "
                  f">/tmp/ws-{port}.log 2>&1 & sleep 1; true")
            _run_detached(["exec", "-d", linktools.TOOLBOX_NAME, "sh", "-c", ws], timeout=25)
        ready = False
        for _ in range(20):
            time.sleep(0.5)
            if _port_open(port):
                ready = True
                break
        if not ready:
            log = _run(["exec", linktools.TOOLBOX_NAME, "sh", "-c",
                        f"tail -5 /tmp/ws-{port}.log 2>/dev/null"], timeout=15)
            raise VncError("noVNC 端口没起来：" + (log.stdout or "").strip()[:200])
        _set(node_id, state="ready", msg=f"桌面已就绪（端口 {port}）", url=f"/vnc/{node_id}/vnc.html")
    except Exception as e:                      # noqa: BLE001 - 状态机里不能抛
        _set(node_id, state="error", msg=str(e)[:300])


def stop(node_id: str, container: str | None = None) -> dict:
    port = port_for(node_id)
    if container:
        _run(["exec", container, "sh", "-c", STOP_SCRIPT], timeout=25)
    try:
        linktools.ensure_toolbox()
        _run(["exec", linktools.TOOLBOX_NAME, "sh", "-c",
              f"pkill -f '[w]ebsockify .*:{port}' >/dev/null 2>&1; true"], timeout=20)
    except linktools.LinkToolError:
        pass
    _set(node_id, state="idle", msg="已停止", url="")
    return state_of(node_id)
