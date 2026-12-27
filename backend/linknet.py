"""v2 真二层引擎：每根画布连线 = 一个独立 Docker bridge（真实二层域）。

真实环境怎么模拟：
- 容器 --network none 启动（等于一台没插网线的设备）
- 画布上连线 = docker network connect（真插线，两端网卡接进同一 bridge）
- 画布上断线/删线 = docker network disconnect（真拔线）
- 没连线的设备根本不在同一个二层域 → 天生不通（不再需要 iptables 白名单模拟）

网段模型：
- 每根线独立网段 10.66.{octet}.{n}.0/24，n = 线在 links 里的序号（1 起，稳定）
- .1 = bridge 宿主机侧网关（docker 自带 NAT，容器默认路由指它出外网）
- .2 = source 端，.3 = target 端
- 设备/主机连 N 根线 → N 块网卡（eth0..ethN-1，按连线顺序）

安全：只创建/删除 Docker 自定义网络、只对容器做 connect/disconnect，
绝不碰宿主机默认路由和宿主网卡，不会把宿主机搞断网。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .driver import DOCKER_BIN, DriverError, safe_name


def topo_octet(topology_id: str) -> int:
    """拓扑专属的第三段号。v2 引擎从 128 起（10.66.128-227 / 10.88.128-227），
    避开 v1 引擎的 10.66.10-127 段（旧拓扑的下游段还在用）。"""
    h = int(hashlib.md5(topology_id.encode()).hexdigest()[:2], 16)
    return 128 + (h % 100)


def node_mgmt_net_name(topology_id: str, node_id: str) -> str:
    return f"shapan-m-{safe_name(topology_id)}-{safe_name(node_id)[:20]}"


def node_mgmt_subnet(topology_id: str, idx: int) -> str:
    """每节点一个独享管理口网段 10.88.{octet}.{idx*4}/30：.1 网关（外网 NAT），.2 容器。"""
    return f"10.88.{topo_octet(topology_id)}.{idx * 4}/30"


def node_mgmt_ip(topology_id: str, idx: int) -> str:
    """管理口网段的第二个可用地址（.1 是 docker 网关，容器用下一个）。"""
    parts = node_mgmt_subnet(topology_id, idx).split("/")[0].split(".")
    parts[-1] = str(int(parts[-1]) + 2)
    return ".".join(parts)


def node_mgmt_gw(topology_id: str, idx: int) -> str:
    """管理口网关（网段 +1，宿主机侧，外网出口）。"""
    parts = node_mgmt_subnet(topology_id, idx).split("/")[0].split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def node_index(topo, node_id: str) -> int:
    """节点在 nodes 里的序号（0 起，稳定）——决定管理口网段。"""
    for i, n in enumerate(getattr(topo, "nodes", [])):
        if n.id == node_id:
            return i
    return 0


def ensure_node_mgmt(topo, node) -> tuple[str, str]:
    """确保节点的管理口 bridge 存在（每节点独享 /30）。返回 (网络名, 管理 IP)。"""
    idx = node_index(topo, node.id)
    net = node_mgmt_net_name(topo.id, node.id)
    subnet = node_mgmt_subnet(topo.id, idx)
    p = _run(["network", "inspect", net], timeout=15)
    if p.returncode == 0:
        return net, node_mgmt_ip(topo.id, idx)
    p = _run(["network", "create", "--driver", "bridge", "--subnet", subnet, net], timeout=40)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        if "overlaps" in err or "pool overlaps" in err:
            p = _run(["network", "create", "--driver", "bridge", net], timeout=40)
            if p.returncode == 0:
                # fallback：docker 自动分配了网段，读真实 subnet 返回 .2 作为容器 IP
                # （否则还用 10.88 段的固定 IP，docker run --ip 会报"no configured subnet contains IP"）
                p2 = _run(["network", "inspect", net, "--format",
                           "{{range .IPAM.Config}}{{.Subnet}}{{end}}"], timeout=15)
                real = (p2.stdout or "").strip().split("/")[0]
                if real:
                    parts = real.split(".")
                    try:
                        parts[-1] = str(int(parts[-1]) + 2)
                        return net, ".".join(parts)
                    except ValueError:
                        pass
        if p.returncode != 0:
            raise DriverError(f"创建管理口网络失败: {(p.stderr or '').strip()}")
    return net, node_mgmt_ip(topo.id, idx)


def remove_node_mgmt(topo, node) -> None:
    """删节点时清理它的管理口网络，避免 orphan 网段占用导致后续节点 subnet 冲突。"""
    net = node_mgmt_net_name(topo.id, node.id)
    try:
        _run(["network", "rm", net], timeout=30)
    except Exception:      # noqa: BLE001 - 网络可能已被别处删掉，忽略
        pass


def link_net_name(topology_id: str, link_id: str) -> str:
    return f"shapan-l-{safe_name(topology_id)}-{safe_name(link_id)[:20]}"


def link_subnet(topology_id: str, n: int) -> str:
    """第 n 根线（1 起）的网段：10.66.{topo_octet}.{(n-1)*8}/29。

    每根线一个 /29（8 个地址，够两端 + .1 网关），一个拓扑最多 31 根线。
    """
    return f"10.66.{topo_octet(topology_id)}.{(n - 1) * 8}/29"


def subnet_gw(subnet: str) -> str:
    """网段的 +1（docker 网关，宿主机侧，外网 NAT 出口）。"""
    parts = subnet.split("/")[0].split(".")
    last = int(parts[-1])
    return ".".join(parts[:-1] + [str(last + 1)])


@dataclass
class LinkPlan:
    """一根线的连接计划。"""
    link_id: str
    n: int                       # 序号（决定网段）
    net_name: str
    subnet: str
    ip_a: str                    # source 端 IP（.2）
    ip_b: str                    # target 端 IP（.3）
    a_id: str
    b_id: str


def _run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([DOCKER_BIN, *args], capture_output=True, text=True, timeout=timeout)


def link_index(topo, link) -> int:
    """线在 links 里的序号（1 起）。顺序稳定，网段跟着稳定。"""
    for i, l in enumerate(getattr(topo, "links", [])):
        if l.id == link.id:
            return i + 1
    return max(1, len(getattr(topo, "links", [])))


def plan_for(topo, link) -> LinkPlan:
    n = getattr(link, "n", 0) or link_index(topo, link)
    subnet = link_subnet(topo.id, n)
    # IP 在网段基地址上 +2/+3（+1 是 docker 网关）
    parts = subnet.split("/")[0].split(".")
    last = int(parts[-1])
    head = ".".join(parts[:-1])
    return LinkPlan(
        link_id=link.id,
        n=n,
        net_name=link_net_name(topo.id, link.id),
        subnet=subnet,
        ip_a=f"{head}.{last + 2}",
        ip_b=f"{head}.{last + 3}",
        a_id=link.source,
        b_id=link.target,
    )


def ensure_link_network(topo, link) -> str:
    """确保这根线对应的 bridge 存在（不存在就建）。"""
    plan = plan_for(topo, link)
    p = _run(["network", "inspect", plan.net_name], timeout=15)
    if p.returncode == 0:
        return plan.net_name
    p = _run(["network", "create", "--driver", "bridge",
              "--subnet", plan.subnet, plan.net_name], timeout=40)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        if "overlaps" in err or "pool overlaps" in err:
            # 网段被孤儿网络占着（旧线删线时没删干净的 bridge）：找到它删掉，再重建
            _remove_orphan_networks(plan.subnet)
            p = _run(["network", "create", "--driver", "bridge",
                      "--subnet", plan.subnet, plan.net_name], timeout=40)
        if p.returncode != 0:
            raise DriverError(f"创建线路网络失败: {(p.stderr or '').strip()}")
    return plan.net_name


def _remove_orphan_networks(subnet: str) -> None:
    """找占用某网段的孤儿 shapan 网络（没有容器连接）并删除。

    删线时 bridge 若没删干净，网段会被占住，新线撞网段连不上。
    """
    try:
        p = _run(["network", "ls", "-q", "--filter", "name=shapan-l-"], timeout=15)
        for net in (p.stdout or "").split():
            net = net.strip()
            if not net:
                continue
            insp = _run(["network", "inspect", net], timeout=15)
            if insp.returncode != 0:
                continue
            try:
                data = json.loads(insp.stdout)
            except json.JSONDecodeError:
                continue
            containers = (data[0].get("Containers") or {}) if data else {}
            if containers:
                continue                      # 有容器在用，不能动
            for cfg in (data[0].get("IPAM", {}).get("Config") or []):
                if cfg.get("Subnet") == subnet:
                    _run(["network", "rm", net], timeout=30)
                    return
    except Exception:      # noqa: BLE001
        pass


def _del_default_route(container: str) -> None:
    """临时删掉容器 default 路由（docker connect 的坑，见 connect_endpoint）。"""
    from . import linktools
    try:
        pid = linktools.container_pid(container)
        linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                       "ip route del default 2>/dev/null || true"],
                      timeout=15, check=False)
    except Exception:      # noqa: BLE001
        pass


def connect_endpoint(topo, link, container: str, ip: str) -> None:
    """把容器的一块新网卡接进这根线的 bridge（真插线）。

    Docker 的坑：容器已有 default 路由时，connect 会报
    "failed to set gateway: file exists"（它要把线的网关设成 default，
    撞上已有路由）。所以先删 default，connect 后再由调用方恢复管理口。
    """
    net = ensure_link_network(topo, link)
    _del_default_route(container)
    p = _run(["network", "connect", "--ip", ip, net, container], timeout=40)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        # 已经接过了：幂等。只精确匹配重复连接，别把 IP 冲突/subnet 不含等真错误吞掉
        if "already exists" in err or "already attached" in err:
            return
        raise DriverError(f"接入线路失败: {err}")


def disconnect_endpoint(container: str, net_name: str) -> None:
    """把容器从这根线的 bridge 拔出来（真拔线）。"""
    p = _run(["network", "disconnect", net_name, container], timeout=40)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        if "not connected" in err or "No such" in err or "is not connected" in err:
            return
        raise DriverError(f"断开线路失败: {err}")


def links_of_node(topo, node_id: str) -> list:
    """节点参与的所有线（按 links 顺序）。"""
    out = []
    for l in getattr(topo, "links", []):
        if l.source == node_id or l.target == node_id:
            out.append(l)
    return out


def endpoint_ip(topo, link, node_id: str) -> str:
    """节点在这根线上的自动 IP（.2=source，.3=target）。"""
    plan = plan_for(topo, link)
    return plan.ip_a if link.source == node_id else plan.ip_b


def sync_node_links(topo, node, container: str) -> list[dict]:
    """把节点的所有 up 线都接上（容器启动/重建时调用）。

    返回接口清单 [{name, link, ip, subnet, gw}]，按连线顺序 = 网卡顺序。
    网卡从 eth1 起：eth0 是管理口（每节点独享 /30，外网出口），
    和真实设备的 console/mgmt 口 + 业务口一个语义。
    """
    interfaces: list[dict] = []
    for link in links_of_node(topo, node.id):
        if getattr(link, "state", "up") == "down":
            continue
        ip = endpoint_ip(topo, link, node.id)
        connect_endpoint(topo, link, container, ip)
        plan = plan_for(topo, link)
        interfaces.append({
            "name": f"eth{len(interfaces) + 1}",
            "link": link.id,
            "ip": ip,
            "subnet": plan.subnet,
            "gw": subnet_gw(plan.subnet),
        })
    return interfaces


def remove_link_network(topo, link) -> None:
    """删线：两端容器拔出来，然后把这条线的 bridge 也删掉。

    必须删网络：线的网段按 links 序号推导，旧线网络留着会占住网段，
    之后在同位置新建的线撞网段走 fallback（随机 172.30.x），connect 指定 IP 就会失败。
    """
    plan = plan_for(topo, link)
    by_id = {n.id: n for n in topo.nodes}
    for nid in (link.source, link.target):
        n = by_id.get(nid)
        if not n:
            continue
        rt = n.runtime or {}
        container = rt.get("container")
        if container and rt.get("status") == "running":
            try:
                disconnect_endpoint(container, plan.net_name)
            except DriverError:
                pass
        # 清掉接口记录
        ifaces = list(rt.get("interfaces") or [])
        rt["interfaces"] = [i for i in ifaces if i.get("link") != link.id]
        n.runtime = rt
    # 虚拟机的网卡是 tap 直接挂在 bridge 上（不是容器 veth），不摘掉的话
    # network rm 删不掉、虚拟机还能继续通 —— 删线后长跑的 ping -t 还通就是这原因
    try:
        _detach_bridge_slaves(_bridge_linux_name(plan.net_name))
    except Exception:      # noqa: BLE001
        pass
    # 拔干净后把 bridge 删掉（网络里没容器、没 tap 才能删成功）
    try:
        _run(["network", "rm", plan.net_name], timeout=30)
    except Exception:      # noqa: BLE001
        pass


def interface_map(node) -> list[dict]:
    """节点的接口清单（runtime.interfaces，按网卡顺序）。"""
    return list((node.runtime or {}).get("interfaces") or [])


def ip_of_interface(node, name: str) -> str:
    for i in interface_map(node):
        if i.get("name") == name:
            return str(i.get("ip") or "")
    return ""


def dump_plan(topo, link) -> dict:
    plan = plan_for(topo, link)
    return {
        "link": plan.link_id, "net": plan.net_name, "subnet": plan.subnet,
        "ip_a": plan.ip_a, "ip_b": plan.ip_b,
    }


def add_default_route(container: str, gw: str) -> None:
    """给容器配默认路由（第一根线的 .1，外网出口）。"""
    from . import linktools
    try:
        pid = linktools.container_pid(container)
        linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                       f"ip route replace default via {gw} 2>/dev/null || true"],
                      timeout=20, check=False)
    except Exception:      # noqa: BLE001 - 默认路由失败不该拖挂启动
        pass


def remove_default_route(container: str, gw: str) -> None:
    """清掉容器里经某网关的默认路由。"""
    from . import linktools
    try:
        pid = linktools.container_pid(container)
        linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                       f"ip route del default via {gw} 2>/dev/null || true"],
                      timeout=20, check=False)
    except Exception:      # noqa: BLE001
        pass


def set_iface_ip(container: str, iface: str, ip: str, subnet: str = "") -> None:
    """给容器某块网卡配 IP（普通模式设备自动配接口地址用）。

    掩码从线的 subnet 提取（每根线 /29，绝不能用 /24——会把相邻线的网段
    路由撞掉，导致后续 connect 报 route conflict）。
    """
    from . import linktools
    mask = subnet.split("/")[1] if "/" in subnet else "29"
    try:
        pid = linktools.container_pid(container)
        linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                       f"ip addr replace {ip}/{mask} dev {iface} 2>/dev/null || true"],
                      timeout=20, check=False)
    except Exception:      # noqa: BLE001
        pass


def clear_host_route(container: str, cidr: str, gw: str) -> None:
    """清掉主机容器里一条去某网段的路由（普通模式路由重算时先清旧）。"""
    from . import linktools
    try:
        pid = linktools.container_pid(container)
        linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                       f"ip route del {cidr} via {gw} 2>/dev/null || true"],
                      timeout=20, check=False)
    except Exception:      # noqa: BLE001
        pass


def simple_gateway_routes(topo, dev_id: str) -> list[tuple[str, str]]:
    """普通模式设备的路由：BFS 穿过普通模式设备，去所有可达线的网段。

    返回 [(cidr, 下一跳 IP)]，下一跳 = 路径上第一个邻居在那根共享线上的 IP。
    """
    by_id = {n.id: n for n in topo.nodes}
    my_subnets = {plan_for(topo, l).subnet for l in links_of_node(topo, dev_id)}
    routes: list[tuple[str, str]] = []
    visited: set[str] = {dev_id}
    frontier: list[tuple[str, str]] = []
    for l in links_of_node(topo, dev_id):
        if getattr(l, "state", "up") == "down":
            continue
        other_id = l.target if l.source == dev_id else l.source
        if other_id in by_id:
            frontier.append((other_id, endpoint_ip(topo, l, other_id)))
    while frontier:
        nxt: list[tuple[str, str]] = []
        for nid, first_ip in frontier:
            if nid in visited:
                continue
            visited.add(nid)
            node = by_id.get(nid)
            if node is None or (node.config or {}).get("netdev_mode") != "simple":
                continue
            for l in links_of_node(topo, nid):
                if getattr(l, "state", "up") == "down":
                    continue
                subnet = plan_for(topo, l).subnet
                if subnet not in my_subnets:
                    routes.append((subnet, first_ip))
                other_id = l.target if l.source == nid else l.source
                if other_id not in visited and other_id in by_id:
                    nxt.append((other_id, first_ip))
        frontier = nxt
    return routes


def simple_host_routes(topo, host_id: str) -> list[tuple[str, str]]:
    """普通主机的跨线路由：连的对端是普通模式设备时，去该设备连的其他线网段。"""
    by_id = {n.id: n for n in topo.nodes}
    routes: list[tuple[str, str]] = []
    for l in links_of_node(topo, host_id):
        if getattr(l, "state", "up") == "down":
            continue
        other_id = l.target if l.source == host_id else l.source
        other = by_id.get(other_id)
        if other is None or (other.config or {}).get("netdev_mode") != "simple":
            continue
        gw_ip = endpoint_ip(topo, l, other_id)
        for l2 in links_of_node(topo, other_id):
            if l2.id == l.id or getattr(l2, "state", "up") == "down":
                continue
            routes.append((plan_for(topo, l2).subnet, gw_ip))
    return routes


def cleanup_topology_networks(topo) -> None:
    """删除拓扑时：清掉所有线 bridge（容器删掉后 network 才能删干净）。"""
    for l in getattr(topo, "links", []):
        net = link_net_name(topo.id, l.id)
        try:
            _run(["network", "rm", net], timeout=30)
        except Exception:      # noqa: BLE001
            pass
    # 旧 v1 引擎的 main/下游段网络也顺手清
    try:
        p = _run(["network", "ls", "-q", "--filter", f"name=shapan-{safe_name(topo.id)}"], timeout=15)
        for net in (p.stdout or "").split():
            _run(["network", "rm", net.strip()], timeout=30)
    except Exception:      # noqa: BLE001
        pass


# ---------------- QEMU 虚拟机接二层网络（qemu-bridge-helper 接 docker bridge） ----------------
# 容器接网走 docker network connect；QEMU 虚拟机是宿主机进程，没有容器可 connect。
# 用 qemu-bridge-helper（setuid root）：QEMU -netdev bridge,br=<br-hash> 让 helper 自动
# 建 TAP 并挂进 docker bridge 底层的 Linux bridge（br-<12位网络ID>），虚拟机网卡就进了
# 和容器同一个二层域。QEMU 本身仍普通用户运行，不引入 sudo/root 进程的停止权限问题。

QEMU_BRIDGE_HELPER = "/usr/lib/qemu/qemu-bridge-helper"


def _bridge_linux_name(net_name: str) -> str:
    """docker bridge 网络的底层 Linux bridge 名（br-<12位网络ID>）。"""
    p = _run(["network", "inspect", net_name, "--format", "{{.Id}}"], timeout=15)
    net_id = (p.stdout or "").strip()
    if not net_id:
        raise DriverError(f"拿不到 docker 网络底层 ID：{net_name}")
    return f"br-{net_id[:12]}"


def _detach_bridge_slaves(bridge: str) -> None:
    """把 bridge 上残留的接口（QEMU 的 tap）从 bridge 上摘下来并关掉。

    容器 veth 走 docker network disconnect 已经拔掉了，剩下的 slave 就是虚拟机的 tap。
    不摘的话：① docker network rm 删不掉 bridge（残留 slave）→ 网络成孤儿；
    ② 虚拟机那块网卡还在桥里，删了线长跑的 ping -t 照样通。
    """
    from . import linktools
    script = (
        "for d in $(ip -o link show master " + bridge + " 2>/dev/null "
        "| awk -F': ' '{print $2}'); do "
        "n=${d%%@*}; ip link set dev $n nomaster 2>/dev/null; "
        "ip link set dev $n down 2>/dev/null; done; true"
    )
    try:
        linktools._tb(["sh", "-c", script], timeout=25, check=False)
    except Exception:      # noqa: BLE001 - 工具容器不可用不该让删线失败
        pass


def vm_mac(node_id: str, idx: int) -> str:
    """虚拟机第 idx 块网卡的确定性 MAC（52:54:00:xx:xx:xx），dnsmasq 静态绑定用。"""
    h = hashlib.md5(f"{node_id}:{idx}".encode()).hexdigest()
    return f"52:54:00:{h[0:2]}:{h[2:4]}:{h[4:6]}"


def vm_nics(topo, node) -> list[dict]:
    """虚拟机的所有网卡（eth0=管理口，eth1+=业务口），供 QEMU 和 dnsmasq 用。

    返回 [{br, mac, ip, gw, prefix}]，按网卡顺序：eth0 管理口，eth1+ 业务口。
    """
    nics: list[dict] = []
    # eth0 = 管理口（独享 /30，出外网）
    net, mgmt_ip = ensure_node_mgmt(topo, node)
    idx = node_index(topo, node.id)
    nics.append({
        "br": _bridge_linux_name(net),
        "mac": vm_mac(node.id, 0),
        "ip": mgmt_ip,
        "gw": node_mgmt_gw(topo.id, idx),
        "prefix": 30,
        "subnet": node_mgmt_subnet(topo.id, idx),
    })
    # eth1+ = 业务口（每根 up 连线一块网卡）
    n = 1
    for link in links_of_node(topo, node.id):
        if getattr(link, "state", "up") == "down":
            continue
        ensure_link_network(topo, link)
        plan = plan_for(topo, link)
        nics.append({
            "br": _bridge_linux_name(plan.net_name),
            "mac": vm_mac(node.id, n),
            "ip": endpoint_ip(topo, link, node.id),
            "gw": subnet_gw(plan.subnet),
            "prefix": int(plan.subnet.split("/")[1]),
            "subnet": plan.subnet,
        })
        n += 1
    return nics


DHCP_DIR = Path(__file__).resolve().parent.parent / "data" / "dhcp"


def _netmask(prefix: int) -> str:
    """CIDR 前缀 → 点分十进制掩码。"""
    mask = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF
    return ".".join(str((mask >> (8 * i)) & 0xFF) for i in range(3, -1, -1))


def ensure_vm_dhcp(topo, node, nics: list[dict], routes: list[tuple[str, str]] | None = None) -> None:
    """为虚拟机每块网卡启动一个 dnsmasq，提供 DHCP（MAC 静态绑定到正确 IP）。

    docker bridge 没有内置 DHCP，Windows 虚拟机开机拿不到 IP，所以每块网卡
    的 bridge 上跑一个 dnsmasq，--dhcp-host 把虚拟机网卡 MAC 绑到它该有的 IP，
    Windows 开机自动获取，无需手动配静态 IP。幂等：已在跑就跳过。

    routes：跨线路由 [(cidr, gw)]（去画布上其它连线的网段走路由器），配到业务口，
    用 classless static route（RFC 3442，Windows 支持）自动下发，否则虚拟机
    只能 ping 通同一根线的对端，ping 不通别的网段。
    """
    routes = routes or []
    for idx, nic in enumerate(nics):
        pidfile = _dhcp_pidfile(topo.id, node.id, idx)
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text().strip()), 0)
                continue       # 还在跑，跳过
            except (ValueError, OSError, ProcessLookupError):
                pidfile.unlink(missing_ok=True)
        netmask = _netmask(int(nic["prefix"]))
        args = [
            "dnsmasq", "--no-daemon", "--keep-in-foreground",
            "--port=0",   # 只做 DHCP，不抢 53 端口（宿主机已有 DNS）
            f"--interface={nic['br']}", "--bind-interfaces",
            f"--dhcp-range={nic['ip']},{nic['ip']},{netmask},1h",
            f"--dhcp-host={nic['mac']},{nic['ip']}",
            "--dhcp-option=6,223.5.5.5",
            "--dhcp-leasefile=" + str(pidfile.with_suffix(".leases")),
            "--log-facility=" + str(pidfile.with_suffix(".log")),
        ]
        if idx == 0:
            # 管理口：配默认网关（出外网）
            args.append(f"--dhcp-option=3,{nic['gw']}")
        elif routes:
            # 业务口：不配默认网关（否则两块网卡两个默认路由，Windows 可能选错，
            # 导致跨线 ping 走管理口回不去）。只配 classless static route（RFC 3442），
            # 让 Windows 把「去其它连线网段」的流量走路由器。
            # 注意：多条路由必须塞进**同一个** option 121 —— 分成多个 --dhcp-option=121
            # 时 dnsmasq 会报 "Ignoring duplicate dhcp-option 121" 只保留一条，
            # Windows 就只拿到最后一个网段的路由（表现为 ping 得通新网段、老网段却不通了）
            flat: list[str] = []
            for cidr, gw in routes:
                flat += [cidr, gw]
            args.append("--dhcp-option=121," + ",".join(flat))
        with open(pidfile.with_suffix(".log"), "ab") as logf:
            p = subprocess.Popen(args, stdout=logf, stderr=logf)
        pidfile.write_text(str(p.pid))


def _dhcp_pidfile(topo_id: str, node_id: str, idx: int) -> Path:
    d = DHCP_DIR / topo_id
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{node_id}-{idx}.pid"


def remove_vm_dhcp(topo, node) -> None:
    """删节点时停掉它的所有 dnsmasq 进程并清理 pid 文件。"""
    d = DHCP_DIR / topo.id
    if not d.exists():
        return
    for pidfile in d.glob(f"{node.id}-*.pid"):
        try:
            os.kill(int(pidfile.read_text().strip()), 15)
        except (ValueError, OSError, ProcessLookupError):
            pass
        for ext in (".pid", ".leases", ".log"):
            pidfile.with_suffix(ext).unlink(missing_ok=True)


# ---------------- 一键断网/联网（全局外网开关） ----------------
# 断网 = 阻断管理口（10.88.x.x）出外网，保留业务口（10.66.x.x）画布内互通。
# 管理口是每个节点的独享外网出口（.1 网关 NAT），业务口是连线的二层域；
# 所以在宿主机 FORWARD 链 DROP 管理口→外网的流量，就能断外网而不影响画布互通。
# 规则放在工具容器（--net=host + NET_ADMIN）里跑，等于操作宿主机 iptables，无需 sudo。

OFFLINE_CHAIN = "SHAPAN-OFFLINE"


def install_host_guard() -> None:
    """宿主机兜底规则：目的地是沙盘网段（10.66/10.88）的包，不允许被转发到 docker 网桥以外。

    踩过的坑：路由器把「该丢」的包沿默认路由交给宿主机，而宿主机默认路由是
    Clash/Mihomo 的 TUN，TUN 又把包放出去（甚至还能收到回包）→ 用户删了线，
    Windows 里 ping -t 还通。只拦「目的地是沙盘网段、出口不是 docker 网桥（br-*）」的包，
    沙盘内部互通不受影响（内部转发出口都是 br-xxx）。
    """
    from . import linktools
    script = "; ".join(
        f"iptables -C FORWARD -d {dst} ! -o br-+ -j DROP 2>/dev/null "
        f"|| iptables -I FORWARD -d {dst} ! -o br-+ -j DROP"
        for dst in ("10.66.0.0/16", "10.88.0.0/16")
    ) + "; true"
    try:
        linktools._tb(["sh", "-c", script], timeout=25, check=False)
    except Exception:      # noqa: BLE001 - 没有工具容器就算了，不影响主流程
        pass


def set_offline(enabled: bool) -> dict:
    """一键断网/联网。返回 {enabled, ok, out}。"""
    from . import linktools
    if enabled:
        script = (
            f"iptables -N {OFFLINE_CHAIN} 2>/dev/null || iptables -F {OFFLINE_CHAIN}; "
            # 画布内互通放行：业务口↔业务口（10.66）、管理口↔业务口、管理口↔管理口
            f"iptables -A {OFFLINE_CHAIN} -s 10.66.0.0/16 -d 10.66.0.0/16 -j RETURN; "
            f"iptables -A {OFFLINE_CHAIN} -s 10.88.0.0/16 -d 10.66.0.0/16 -j RETURN; "
            f"iptables -A {OFFLINE_CHAIN} -s 10.66.0.0/16 -d 10.88.0.0/16 -j RETURN; "
            f"iptables -A {OFFLINE_CHAIN} -s 10.88.0.0/16 -d 10.88.0.0/16 -j RETURN; "
            # 出外网 DROP：管理口（10.88）和业务口（10.66）都不能出去。
            # 业务口也要断：Windows 默认路由可能指到业务口网关，ping 会从 10.66 出去
            f"iptables -A {OFFLINE_CHAIN} -s 10.88.0.0/16 -j DROP; "
            f"iptables -A {OFFLINE_CHAIN} -s 10.66.0.0/16 -j DROP; "
            # 外网新连接回来也 DROP（双向）
            f"iptables -A {OFFLINE_CHAIN} -d 10.88.0.0/16 -m conntrack --ctstate NEW -j DROP; "
            f"iptables -A {OFFLINE_CHAIN} -d 10.66.0.0/16 -m conntrack --ctstate NEW -j DROP; "
            f"iptables -C FORWARD -j {OFFLINE_CHAIN} 2>/dev/null || iptables -I FORWARD 1 -j {OFFLINE_CHAIN}; "
            f"true"
        )
    else:
        script = (
            f"iptables -D FORWARD -j {OFFLINE_CHAIN} 2>/dev/null; "
            f"iptables -F {OFFLINE_CHAIN} 2>/dev/null; "
            f"iptables -X {OFFLINE_CHAIN} 2>/dev/null; "
            f"true"
        )
    try:
        p = linktools._tb(["sh", "-c", script], timeout=30, check=False)
        ok = p.returncode == 0
        out = (p.stderr or p.stdout or "").strip()[-200:]
    except Exception as e:      # noqa: BLE001
        ok = False
        out = str(e)[:200]
    return {"enabled": enabled, "ok": ok, "out": out}


def __getattr__(name):   # 兼容旧 import（json 等），避免误用报错
    if name == "json":
        return json
    raise AttributeError(name)
