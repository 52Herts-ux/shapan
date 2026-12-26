"""M5：把连线流量中继到宿主上的 Burp（或任何 TCP 代理）。

连线右键「设置代理」→ 在工具容器里起 socat 监听宿主机端口，
把 10.66.X.1:<port> 转发到 <target>（默认 127.0.0.1:8080 = 宿主 Burp）。
同时在两端容器写 /etc/profile.d/shapan-proxy.sh，新开的 shell 自动带 http_proxy/https_proxy，
抓包/渗透时不用每次手动 export。
"""

from __future__ import annotations

import hashlib
import socket
import subprocess

from . import linktools

PORT_BASE = 6300


class ProxyError(RuntimeError):
    """中继相关错误。"""


def port_for(link_id: str) -> int:
    return PORT_BASE + int(hashlib.md5(link_id.encode()).hexdigest()[:4], 16) % 300


def target_reachable(target: str, timeout: float = 2.0) -> bool:
    """中继目标（宿主 Burp）通不通。不通的话容器里的 apt/HTTP 会全部失败，
    这也是最容易踩的坑，所以启动中继时先探一下。"""
    host, _, port = target.rpartition(":")
    if not host or not port.isdigit():
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _sh(container: str, script: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return linktools._run(["exec", container, "sh", "-c", script], timeout=timeout)


def start(link_id: str, gateway: str, containers: list[str], target: str) -> dict:
    """在 toolbx 起 socat 中继，并给容器写好代理环境变量。"""
    port = port_for(link_id)
    linktools.ensure_toolbox()
    relay = f"{gateway}:{port}"

    # 先杀掉同端口旧进程，再后台起新的（不接管道，避免 docker exec 卡住）
    # fuser -k 按端口杀，避免 pkill -f 匹配到本脚本自己的命令行（会把自己杀掉）
    script = (f"fuser -k {port}/tcp >/dev/null 2>&1; sleep 0.3; "
              f"nohup socat TCP-LISTEN:{port},bind=0.0.0.0,fork,reuseaddr TCP:{target} "
              f">/tmp/proxy-{port}.log 2>&1 & sleep 1; "
              f"nc -z 127.0.0.1 {port} >/dev/null 2>&1 && echo up || echo down")
    try:
        subprocess.run([linktools.DOCKER_BIN, "exec", "-d", linktools.TOOLBOX_NAME, "sh", "-c", script],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
    except subprocess.TimeoutExpired:
        pass

    # shell 环境变量只对新开的 shell 生效，图形浏览器（Firefox）不读它，
    # 所以同时写 Firefox 企业策略 + 已有 profile 的 user.js，浏览器重启后走中继。
    gw_host, _, gw_port = relay.rpartition(":")
    policies = (
        '{"policies":{"Proxy":{"Mode":"manual",'
        f'"HTTPProxy":"{relay}","SSLProxy":"{relay}","UseHTTPProxyForAllProtocols":true,'
        '"Passthrough":"localhost,127.0.0.1","Locked":false}}}'
    )
    user_js = (
        "user_pref(\"network.proxy.type\", 1);"
        f'user_pref(\"network.proxy.http\", \"{gw_host}\");'
        f"user_pref(\"network.proxy.http_port\", {gw_port});"
        f'user_pref(\"network.proxy.ssl\", \"{gw_host}\");'
        f"user_pref(\"network.proxy.ssl_port\", {gw_port});"
        'user_pref(\"network.proxy.no_proxies_on\", \"localhost,127.0.0.1\");'
    )
    env_script = (
        "printf '%s\\n' '# shapan 代理由连线右键设置' "
        f"'export http_proxy=http://{relay}' 'export https_proxy=http://{relay}' "
        f"'export HTTP_PROXY=http://{relay}' 'export HTTPS_PROXY=http://{relay}' "
        "'export no_proxy=localhost,127.0.0.1' > /etc/profile.d/shapan-proxy.sh; "
        "for d in /usr/lib/firefox-esr/distribution /usr/lib/firefox/distribution; do "
        "[ -d \"$(dirname $d)\" ] && mkdir -p $d && "
        f"printf '%s' '{policies}' > $d/policies.json; done; "
        "for prof in /root/.mozilla/firefox/*.default* /root/.config/mozilla/firefox/*.default* /home/*/.mozilla/firefox/*.default* /home/*/.config/mozilla/firefox/*.default*; do "
        "[ -d \"$prof\" ] && "
        f"printf '%s\\n' '{user_js}' > \"$prof/user.js\"; done; true"
    )
    applied = []
    for c in containers:
        p = _sh(c, env_script)
        applied.append({"container": c, "ok": p.returncode == 0})

    reachable = target_reachable(target)
    hint = f"在容器里 export http_proxy=http://{relay}（新开的 shell 与重启后的 Firefox 已自动生效）"
    if not reachable:
        hint = (f"⚠ 目标 {target} 现在连不上：容器里的 apt / HTTP 请求会全部失败。"
                f"先把 Burp 开起来（或者改中继目标），否则建议点「停止代理」。")
    return {
        "link": link_id,
        "relay": relay,
        "target": target,
        "port": port,
        "containers": applied,
        "target_reachable": reachable,
        "hint": hint,
    }


def stop(link_id: str, containers: list[str]) -> dict:
    port = port_for(link_id)
    try:
        linktools.ensure_toolbox()
        subprocess.run([linktools.DOCKER_BIN, "exec", linktools.TOOLBOX_NAME, "sh", "-c",
                        f"fuser -k {port}/tcp >/dev/null 2>&1; true"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    except (subprocess.TimeoutExpired, linktools.LinkToolError):
        pass
    for c in containers:
        _sh(c, "rm -f /etc/profile.d/shapan-proxy.sh "
               "/usr/lib/firefox-esr/distribution/policies.json "
               "/usr/lib/firefox/distribution/policies.json; "
               "rm -f /root/.mozilla/firefox/*.default*/user.js /root/.config/mozilla/firefox/*.default*/user.js "
               "/home/*/.mozilla/firefox/*.default*/user.js; true")
    return {"link": link_id, "running": False}


def status(link_id: str) -> dict:
    port = port_for(link_id)
    try:
        linktools.ensure_toolbox()
        p = subprocess.run(
            [linktools.DOCKER_BIN, "exec", linktools.TOOLBOX_NAME, "sh", "-c",
             f"nc -z 127.0.0.1 {port} >/dev/null 2>&1 && echo 1 || echo 0"],
            capture_output=True, text=True, timeout=15,
        )
        running = p.stdout.strip() == "1"
    except (subprocess.TimeoutExpired, linktools.LinkToolError):
        running = False
    return {"link": link_id, "port": port, "running": running}
