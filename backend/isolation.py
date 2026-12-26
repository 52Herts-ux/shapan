"""拓扑级网络隔离：只有画布上连了线的两个容器能互相通信。

做法（在容器自己的网络命名空间里，用工具容器的 nsenter + iptables，不需要宿主机 root）：

    INPUT  链 → SHAPAN-IN  ：lo、已建立连接、白名单邻居 IP 放行；同网段其它 IP 直接 DROP
    OUTPUT 链 → SHAPAN-OUT ：同上（按目标 IP 判断）

- 规则都放在自定义链 SHAPAN-IN / SHAPAN-OUT 里，只插一次跳转，重建时只 flush 自己这两条链，
  不会碰用户/镜像自带的 iptables 规则。
- 白名单 = 该节点所有 state=up 的连线对端 IP。断开（down）的连线不放行。
- 关闭隔离 = 删跳转 + flush + 删链，网络恢复全通。
- 网段外（DNS、外网）不受影响：DROP 规则只写同网段源/目的。
"""

from __future__ import annotations

from . import linktools

CHAIN_IN = "SHAPAN-IN"
CHAIN_OUT = "SHAPAN-OUT"
CHAIN_IN_LOCAL = "SHAPAN-IN-LOCAL"
CHAIN_OUT_LOCAL = "SHAPAN-OUT-LOCAL"


class IsolationError(RuntimeError):
    """隔离规则下发失败。"""


def gateway_of(subnet: str) -> str:
    """10.66.58.0/24 -> 10.66.58.1：宿主机/工具容器访问容器走的就是这个地址，
    必须放行，否则开隔离后 VNC、日志拉取这类宿主机侧操作会被一起挡掉。"""
    head = subnet.split("/")[0]
    parts = head.split(".")
    if len(parts) == 4:
        return ".".join(parts[:3]) + ".1"
    return ""


def _build_script(subnet: str, peers: list[str], enabled: bool) -> str:
    if not enabled:
        return (
            f"iptables -D INPUT -j {CHAIN_IN} 2>/dev/null; "
            f"iptables -D OUTPUT -j {CHAIN_OUT} 2>/dev/null; "
            f"iptables -F {CHAIN_IN} 2>/dev/null; iptables -X {CHAIN_IN} 2>/dev/null; "
            f"iptables -F {CHAIN_OUT} 2>/dev/null; iptables -X {CHAIN_OUT} 2>/dev/null; "
            f"iptables -F {CHAIN_IN_LOCAL} 2>/dev/null; iptables -X {CHAIN_IN_LOCAL} 2>/dev/null; "
            f"iptables -F {CHAIN_OUT_LOCAL} 2>/dev/null; iptables -X {CHAIN_OUT_LOCAL} 2>/dev/null; "
            f"true"
        )

    gw = gateway_of(subnet)
    lines = [
        # ---- 主链：只做分流，具体放行/丢弃交给 LOCAL 子链 ----
        f"iptables -N {CHAIN_IN} 2>/dev/null || true",
        f"iptables -F {CHAIN_IN}",
        f"iptables -N {CHAIN_OUT} 2>/dev/null || true",
        f"iptables -F {CHAIN_OUT}",
        f"iptables -N {CHAIN_IN_LOCAL} 2>/dev/null || true",
        f"iptables -F {CHAIN_IN_LOCAL}",
        f"iptables -N {CHAIN_OUT_LOCAL} 2>/dev/null || true",
        f"iptables -F {CHAIN_OUT_LOCAL}",
        # 回环永远放行
        f"iptables -A {CHAIN_IN} -i lo -j RETURN",
        f"iptables -A {CHAIN_OUT} -o lo -j RETURN",
        # 关键：同网段的流量先甩进 LOCAL 子链，白名单检查优先于 conntrack。
        # 否则一条 ping 正在进行时删掉连线，ESTABLISHED 规则会让它继续通到进程结束。
        f"iptables -A {CHAIN_IN} -s {subnet} -j {CHAIN_IN_LOCAL}",
        f"iptables -A {CHAIN_OUT} -d {subnet} -j {CHAIN_OUT_LOCAL}",
        # 网段之外（DNS、外网 apt/curl）仍然靠 conntrack 放行回包
        f"iptables -A {CHAIN_IN} -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN",
        f"iptables -A {CHAIN_OUT} -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN",
        f"iptables -A {CHAIN_IN} -j RETURN",
        f"iptables -A {CHAIN_OUT} -j RETURN",
    ]
    # ---- LOCAL 子链：只有白名单能过，其余一律 DROP ----
    if gw:
        lines.append(f"iptables -A {CHAIN_IN_LOCAL} -s {gw} -j RETURN")
        lines.append(f"iptables -A {CHAIN_OUT_LOCAL} -d {gw} -j RETURN")
    for ip in peers:
        lines.append(f"iptables -A {CHAIN_IN_LOCAL} -s {ip} -j RETURN")
        lines.append(f"iptables -A {CHAIN_OUT_LOCAL} -d {ip} -j RETURN")
    lines.append(f"iptables -A {CHAIN_IN_LOCAL} -j DROP")
    lines.append(f"iptables -A {CHAIN_OUT_LOCAL} -j DROP")
    # 跳转只插一次
    lines.append(f"iptables -C INPUT -j {CHAIN_IN} 2>/dev/null || iptables -I INPUT 1 -j {CHAIN_IN}")
    lines.append(f"iptables -C OUTPUT -j {CHAIN_OUT} 2>/dev/null || iptables -I OUTPUT 1 -j {CHAIN_OUT}")
    lines.append("true")
    return "; ".join(lines)


def _apply_one(container: str, subnet: str, peers: list[str], enabled: bool) -> dict:
    pid = linktools.container_pid(container)
    script = _build_script(subnet, peers, enabled)
    p = linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c", script])
    return {
        "container": container,
        "enabled": enabled,
        "peers": peers,
        "ok": p.returncode == 0,
        "out": (p.stderr or p.stdout or "").strip()[-200:],
    }


def apply(topo, enabled: bool) -> list[dict]:
    """对整个拓扑下发（或撤销）隔离规则，返回每个节点的执行结果。"""
    subnet = subnet_of(topo)
    results: list[dict] = []
    for node in topo.nodes:
        rt = node.runtime or {}
        if rt.get("status") != "running" or not rt.get("container") or not rt.get("ip"):
            continue
        peers = peer_ips(topo, node)
        try:
            results.append(_apply_one(rt["container"], subnet, peers, enabled))
        except linktools.LinkToolError as e:
            results.append({"container": rt.get("container"), "enabled": enabled,
                            "peers": peers, "ok": False, "out": str(e)[:200]})
    return results


def subnet_of(topo) -> str:
    from .driver import network_for

    return network_for(topo.id)[1]


def peer_ips(topo, node) -> list[str]:
    """该节点所有 state=up 连线对端的 IP（去重保序）。

    普通模式网络设备是"透明"的：通过它相连的节点也算 peer，
    实现"连线即互通"——Kali—普通路由器—DVWA，则 Kali 与 DVWA 互相放行。
    网络设备可能有多块网卡（runtime.ip 逗号分隔），逐段拆开。
    """
    by_id = {n.id: n for n in topo.nodes}
    peers: list[str] = []
    seen: set[str] = set()

    def add_ip(other) -> None:
        ip = (other.runtime or {}).get("ip") or ""
        for part in ip.split(","):
            part = part.strip()
            if part and part not in peers:
                peers.append(part)

    def collect(n_id: str) -> None:
        for link in topo.links:
            if getattr(link, "state", "up") == "down":
                continue
            other_id = None
            if link.source == n_id:
                other_id = link.target
            elif link.target == n_id:
                other_id = link.source
            if not other_id or other_id in seen:
                continue
            seen.add(other_id)
            other = by_id.get(other_id)
            if other is None:
                continue
            add_ip(other)
            # 普通模式网络设备：透明穿过，继续收集它的邻居
            if (other.config or {}).get("netdev_mode") == "simple":
                collect(other_id)

    seen.add(node.id)
    collect(node.id)
    return peers
