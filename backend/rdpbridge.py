"""RDP→VNC 桌面桥：VMware 引擎的 Windows 没有可用 VNC（Workstation 26 RemoteDisplay 残缺），
在桥容器里用 xfreerdp 连 Windows 的 3389，画面投到 Xvfb 虚拟显示，再经 x11vnc 出 RFB，
前端复用 noVNC 画布（runtime.vnc_addr 指向 x11vnc 端口，与 QEMU 引擎同一条链路）。

进程模型：
- 所有桥进程跑在 docker 容器 shapan-rdp-bridge（--net=host，能连 VMware NAT 网段的 Windows
  也能把 x11vnc 开在宿主机 127.0.0.1 上），宿主机自身不需要任何 GUI 组件。
- 每节点一组进程：Xvfb :<disp> + xfreerdp3 + x11vnc -rfbport <vmware.vnc_port_for(node_id)>。
- x11vnc 密码与 vmware.vnc_password_for(node_id) 一致：前端 /vnc 接口拿到的密码直接能连。
- RDP 账号默认红日靶场 Administrator/hongrisec@2019，节点 config 可覆盖
  （rdp_host/rdp_user/rdp_pass，host 不填时用 getGuestIPAddress 拿到的 guest IP）。

坑（踩过）：
- docker exec -d 不能配 capture_output（继承管道永不 EOF，调用方卡死）：stdout/stderr 全 DEVNULL。
- 容器内杀进程用 pidfile + kill，别用 pkill -f "Xvfb :N"（会匹配到执行它的 shell 自己）。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess

DOCKER_BIN = shutil.which("docker") or "docker"
CT_NAME = "shapan-rdp-bridge"

# Alpine 的 freerdp 包二进制名是 xfreerdp3（3.x）；老版本发行版叫 xfreerdp。启动脚本里两者都试。
_XRDP_PROBE = "command -v xfreerdp3 >/dev/null 2>&1 && echo xfreerdp3 || echo xfreerdp"

DEFAULT_USER = "Administrator"
DEFAULT_PASS = "hongrisec@2019"
SIZE = "1280x800"

from . import vmware  # noqa: E402  (vnc_port_for / vnc_password_for)

# 桥的 x11vnc 端口 = vmware.vnc_port_for + 200（6120-6199）：
# VMware 26 的 RemoteDisplay 会真实监听 5920-5999（残缺 VNC），x11vnc 不能再开同一段；
# 6200-6899 是 vnc.py 容器方案的段，避开。宿主机只监听 127.0.0.1。
BRIDGE_PORT_OFFSET = 200


def bridge_port_for(node_id: str) -> int:
    return vmware.vnc_port_for(node_id) + BRIDGE_PORT_OFFSET


def _display_for(node_id: str) -> int:
    h = int(hashlib.md5(node_id.encode()).hexdigest(), 16)
    return 30 + (h % 70)   # :30 ~ :99，避开 vnc.py 容器方案用的 :1


def _exec(args: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run([DOCKER_BIN, "exec", CT_NAME, "sh", "-c", " ".join(args)],
                          capture_output=True, text=True, timeout=timeout)


def _exec_detached(script: str) -> None:
    """后台跑：stdout/stderr 必须 DEVNULL，否则 docker CLI 等管道 EOF 卡死。"""
    subprocess.Popen([DOCKER_BIN, "exec", "-d", CT_NAME, "sh", "-c", script],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _pid_dir(node_id: str) -> str:
    return f"/tmp/rdp-{node_id}"


def alive(node_id: str) -> bool:
    """x11vnc 是否还在（桥的最终输出端；它活着说明整条链在跑）。"""
    try:
        p = _exec([f"cat {_pid_dir(node_id)}/vnc.pid 2>/dev/null"], timeout=10)
        pid = (p.stdout or "").strip()
        if not pid:
            return False
        q = _exec([f"kill -0 {pid} 2>/dev/null && echo ok"], timeout=10)
        return "ok" in (q.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def ensure(node_id: str, host: str, user: str, password: str, rfb_port: int) -> dict:
    """拉起（或复用）桥。幂等：x11vnc 活着就直接返回，不重复拉。"""
    if alive(node_id):
        return {"ok": True, "vnc_addr": f"127.0.0.1:{rfb_port}", "vnc_port": rfb_port}
    if not host:
        return {"ok": False, "msg": "guest IP 还没拿到（VMware Tools 未就绪），稍后自动重试"}
    disp = _display_for(node_id)
    pd = _pid_dir(node_id)
    pwd = vmware.vnc_password_for(node_id)
    # 分号拼接交给 sh -c；路径/参数里没有 shell 特殊字符（IP/密码都是字母数字@点）
    # RDP 会话会被服务端各种原因踢断（用户注销/单会话互踢/网络抖动）：
    # 用 while 循环包住 xfreerdp，断了 3 秒后自动重连，画布永远有画面。
    # 二进制探测必须内联成 $(command -v ...)：shell 局部变量不会传给 nohup 子进程，
    # 用 XRDP=...; nohup sh -c '$XRDP ...' 的话内层 $XRDP 是空的（"not found"）。
    rdp_loop = (
        f"while true; do $({_XRDP_PROBE}) /v:{host}:3389 /u:{user} /p:{password} /size:{SIZE} "
        f"/cert:ignore /tls-seclevel:0 /sec:rdp /dynamic-resolution /f +decorations; "
        f"sleep 3; done"
    )
    script = (
        f"mkdir -p {pd}; "
        f"kill $(cat {pd}/xvfb.pid 2>/dev/null) 2>/dev/null; "
        f"kill $(cat {pd}/rdp.pid 2>/dev/null) 2>/dev/null; "
        f"kill $(cat {pd}/vnc.pid 2>/dev/null) 2>/dev/null; sleep 0.3; "
        f"export DISPLAY=:{disp}; "
        f"nohup Xvfb :{disp} -screen 0 {SIZE}x24 -nolisten tcp >{pd}/xvfb.log 2>&1 & echo $! > {pd}/xvfb.pid; "
        f"sleep 1.5; "
        f"nohup sh -c '{rdp_loop}' >{pd}/rdp.log 2>&1 & echo $! > {pd}/rdp.pid; "
        f"sleep 6; "
        f"nohup x11vnc -display :{disp} -forever -shared -rfbport {rfb_port} "
        f"-listen 127.0.0.1 -passwd {pwd} -quiet >{pd}/vnc.log 2>&1 & echo $! > {pd}/vnc.pid; "
        f"sleep 1.5; true"
    )
    try:
        _exec_detached(script)
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "msg": f"拉起桥进程失败：{e}"}
    return {"ok": True, "vnc_addr": f"127.0.0.1:{rfb_port}", "vnc_port": rfb_port}


def stop(node_id: str) -> None:
    """停掉该节点的 Xvfb / xfreerdp3 / x11vnc。"""
    pd = _pid_dir(node_id)
    try:
        _exec_detached(
            f"kill $(cat {pd}/xvfb.pid 2>/dev/null) 2>/dev/null; "
            f"kill $(cat {pd}/rdp.pid 2>/dev/null) 2>/dev/null; "
            f"kill $(cat {pd}/vnc.pid 2>/dev/null) 2>/dev/null; "
            f"rm -rf {pd}; true"
        )
    except (OSError, subprocess.SubprocessError):
        pass


def container_ready() -> bool:
    """桥容器在不在（不在时后端直接跳过桥，桌面退回 VMware 窗口提示）。"""
    try:
        p = subprocess.run([DOCKER_BIN, "ps", "--filter", f"name={CT_NAME}",
                            "--format", "{{.Names}}"],
                           capture_output=True, text=True, timeout=10)
        return CT_NAME in (p.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False
