"""网络设备（交换机 / 路由器 / 防火墙 / 安全设备）的真实实现。

目标：让画布上的网络设备不是"占位的 sleep 容器"，而是真的站在链路中间转包。

模型（对齐 eNSP 的直觉，但用 Docker 落地）
-------------------------------------------------
一个拓扑可以有多个网段（segment），每个网段对应一个 Docker bridge：

    main : 10.66.X.0/24      ← 拓扑的默认网段，普通主机都挂这儿
    s1   : 10.66.X+1.0/24    ← 第 1 个网关设备的下游段
    s2   : 10.66.X+2.0/24    ← 第 2 个网关设备的下游段
    ...

网关设备（router / firewall / security）是**双网卡**容器：

    eth0 → main （地址 .1，当默认网关用）
    eth1 → s1   （地址 .1）
    打开 net.ipv4.ip_forward
    FORWARD 链按 ACL 决定放行还是丢弃

于是：main 里的主机把网关指向设备的 eth0，发往 s1 的包必然经过这台设备，
ACL 写了 deny 就真的过不去 —— 这才是"安全设备真的起作用"。

ACL 格式（存在 node.config["acl"]）
-------------------------------------------------
    [
      {"action": "allow", "src": "10.66.58.0/24", "dst": "any",       "proto": "any"},
      {"action": "deny",  "src": "any",            "dst": "10.66.58.2", "proto": "icmp"},
      {"action": "allow", "src": "any",            "dst": "any",       "proto": "tcp", "port": 80}
    ]

规则按数组顺序下发，先命中先生效；数组走完还没命中，按 default_action
（router 默认 allow，firewall / security 默认 deny）处理。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from . import linktools
from .driver import DriverError, network_for, safe_name

DOCKER_BIN = shutil.which("docker") or "/usr/bin/docker"

# 这些类型按"网关设备"处理：双网卡 + 转发 + ACL
GATEWAY_TYPES = {"router", "switch", "firewall", "security", "suricata", "ips", "ids"}

# 这些类型打开控制台走「网络设备 CLI」（华为/思科风格），而不是 Linux shell
NETCLI_TYPES = {"router", "switch", "firewall", "security"}

# 默认动作：路由器放行（它就是转发的），防火墙/安全设备默认拦
DEFAULT_ACTION = {
    "router": "allow",
    "switch": "allow",
    "firewall": "deny",
    "security": "deny",
    "ids": "allow",     # 旁路检测型默认放行，命中规则才丢
    "ips": "deny",
    "suricata": "allow",   # IPS 的设备级默认放行；真正丢包交给 Suricata 规则
    "waf": "allow",
}

# 这些类型的设备在转发链路上挂 NFQUEUE，把包交给 Suricata 判定
IPS_TYPES = {"suricata", "ips", "ids"}
NFQUEUE_NUM = 0


@dataclass
class Segment:
    name: str
    cidr: str
    network: str = ""
    gateway_ip: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "cidr": self.cidr, "network": self.network, "gateway_ip": self.gateway_ip}


@dataclass
class GatewayPlan:
    node_id: str
    label: str
    kind: str
    ports: list[dict[str, str]] = field(default_factory=list)
    acl: list[dict[str, Any]] = field(default_factory=list)
    default_action: str = "deny"


def _octet_of(topology_id: str) -> int:
    h = int(hashlib.md5(topology_id.encode()).hexdigest()[:2], 16)
    return 10 + (h % 200)


def _base_segment(topology_id: str) -> Segment:
    name, cidr = network_for(topology_id)
    octet = _octet_of(topology_id)
    # 注意：Docker 建 bridge 时会占掉 .1（宿主机那侧），容器再要 .1 会 "Address already in use"，
    # 所以网关设备一律用 .254，主机默认路由指向 .254。
    return Segment(name="main", cidr=cidr, network=name, gateway_ip=f"10.66.{octet}.254")


def _seg_cidr(topology_id: str, index: int) -> str:
    return f"10.66.{_octet_of(topology_id) + index}.0/24"


def _seg_gw(topology_id: str, index: int) -> str:
    return f"10.66.{_octet_of(topology_id) + index}.254"


def main_gateway_ip(topology_id: str, index: int) -> str:
    """第 index 台网关设备在 main 段的地址（固定推算，兼容老数据）。"""
    octet = _octet_of(topology_id)
    host = 255 - index
    return f"10.66.{octet}.{host}"


def alloc_main_ip(topo, node) -> str:
    """给网关设备在 main 段挑一个没被别的网关占用的地址。

    不能只按序号算：增删设备会让序号整体平移，旧容器还占着旧地址，
    新设备一算就撞车（docker: Address already in use）。
    """
    used: set[str] = set()
    for n in topo.nodes:
        if n.id == node.id or n.type not in GATEWAY_TYPES:
            continue
        for src in ((n.runtime or {}).get("ports") or [], (n.config or {}).get("ports") or []):
            for p in src:
                if p.get("segment") == "main" and p.get("ip"):
                    used.add(str(p["ip"]))
        direct = (n.runtime or {}).get("ip")
        if direct:
            for piece in str(direct).split(","):
                if piece.startswith("10.66."):
                    used.add(piece)
    octet = _octet_of(topo.id)
    for host in range(254, 200, -1):
        ip = f"10.66.{octet}.{host}"
        if ip not in used:
            return ip
    return f"10.66.{octet}.240"


def segment_name(index: int) -> str:
    return "main" if index == 0 else f"s{index}"


def network_name_for(topology_id: str, index: int) -> str:
    if index == 0:
        return network_for(topology_id)[0]
    return f"{network_for(topology_id)[0]}-s{index}"


def gateways(topo) -> list:
    """所有会占一个下游网段的设备。交换机也占一个（它就是一个广播域）。"""
    return [n for n in topo.nodes if n.type in GATEWAY_TYPES]



def _pick_down_segment(topo, node) -> str:
    """给网关设备定下游段。

    优先顺序：config 里显式写的 → 它上次运行时报过的 → 找一个别人没用过的 sN。
    不能只按"第几台"编号：增删设备会让编号整体平移，旧容器占着的段还没释放，
    新设备一算就撞车（eth1 IP 变成 invalid）。
    """
    def _taken(seg: str) -> bool:
        """这个段是不是已经被别的设备占了（看它们实际在跑的端口）。"""
        for other in topo.nodes:
            if other.id == node.id:
                continue
            for src in ((other.runtime or {}).get("ports") or [],
                        (other.config or {}).get("ports") or []):
                for p in src:
                    if p.get("segment") == seg and p.get("ip"):
                        return True
            if (other.config or {}).get("downstream") == seg:
                return True
        return False

    cfg = node.config or {}
    explicit = cfg.get("downstream")
    if explicit and explicit != "main" and not _taken(str(explicit)):
        return str(explicit)
    # 上次跑过的段，只要没被别人占就继续用（保持地址稳定）
    for p in ((node.runtime or {}).get("ports") or []):
        seg = p.get("segment")
        if seg and seg != "main" and not _taken(str(seg)):
            return str(seg)
    for p in (cfg.get("ports") or []):
        seg = p.get("segment")
        if seg and seg != "main" and not _taken(str(seg)):
            return str(seg)
    used: set[str] = set()
    for n in topo.nodes:
        if n.id == node.id:
            continue
        for src in ((n.runtime or {}).get("ports") or [], (n.config or {}).get("ports") or []):
            for p in src:
                seg = p.get("segment")
                if seg and seg != "main":
                    used.add(str(seg))
        d = (n.config or {}).get("downstream")
        if d and d != "main":
            used.add(str(d))
    i = 1
    while f"s{i}" in used:
        i += 1
    return f"s{i}"


def segments(topo) -> dict[str, Segment]:
    """算出这个拓扑的所有网段：main + 各网关设备实际在用的下游段。"""
    out: dict[str, Segment] = {"main": _base_segment(topo.id)}
    names: set[str] = set()
    for n in gateways(topo):
        d = _pick_down_segment(topo, n)
        if d and d != "main":
            names.add(d)
    for name in sorted(names, key=lambda x: (len(x), x)):
        try:
            i = int(name[1:])
        except (ValueError, IndexError):
            continue
        out[name] = Segment(
            name=name,
            cidr=_seg_cidr(topo.id, i),
            network=network_name_for(topo.id, i),
            gateway_ip=_seg_gw(topo.id, i),
        )
    return out


def segment_routes(topo, node) -> list[tuple[str, str]]:
    """普通主机去其它网段该走哪台网关，返回 [(cidr, 网关地址)]。

    ⚠ 不碰默认路由！之前把默认路由直接改成网关设备 .254，主机访问外网也要
    经过防火墙/IPS，而它们默认 deny —— 主机整个断网（DNS 都解析不了）。
    正确做法：默认路由保持 Docker 的 .1（直连外网），只给"去别的段"加具体路由。
    """
    my_seg = segment_of_node(topo, node)
    neighbors: set[str] = set()
    for l in getattr(topo, "links", []):
        if l.source == node.id:
            neighbors.add(l.target)
        elif l.target == node.id:
            neighbors.add(l.source)
    segs = segments(topo)
    out: list[tuple[str, str]] = []
    for n in topo.nodes:
        if n.id not in neighbors or n.type not in GATEWAY_TYPES:
            continue
        plan = gateway_plan(topo, n)
        my_ip = ""
        for port in plan.ports:
            if port.get("segment") == my_seg and port.get("ip"):
                my_ip = str(port["ip"])
                break
        if not my_ip:
            continue
        for port in plan.ports:
            other = port.get("segment")
            if other and other != my_seg and other in segs:
                out.append((segs[other].cidr, my_ip))
    return out


def segment_of_node(topo, node) -> str:
    """节点属于哪个网段。网关设备自身按上游段算（它两边都挂着）。"""
    cfg = node.config or {}
    seg = cfg.get("segment")
    if seg in segments(topo):
        return seg
    return "main"


def gateway_plan(topo, node) -> GatewayPlan:
    """网关设备的端口/ACL 计划。没配过就按"上游 main + 下游新段"自动生成。"""
    cfg = node.config or {}
    kind = node.type
    idx = 0
    for n in gateways(topo):
        idx += 1
        if n.id == node.id:
            break
    up_seg = cfg.get("segment") or "main"
    down_seg = _pick_down_segment(topo, node)
    segs = segments(topo)
    ports = cfg.get("ports")
    if not ports:
        # 上游口：main 段里按序号拿地址（.254 / .253 / ...），避免多台网关撞车
        up_ip = alloc_main_ip(topo, node) if up_seg == "main" else (
            segs.get(up_seg).gateway_ip if segs.get(up_seg) else ""
        )
        ports = [{"name": "eth0", "segment": up_seg, "ip": up_ip}]
        if down_seg != up_seg:
            ports.append({
                "name": "eth1", "segment": down_seg,
                "ip": segs.get(down_seg).gateway_ip if segs.get(down_seg) else _seg_gw(topo.id, idx),
            })
    acl = cfg.get("acl")
    if not isinstance(acl, list):
        acl = []
    return GatewayPlan(
        node_id=node.id,
        label=node.label or node.id,
        kind=kind,
        ports=ports,
        acl=acl,
        default_action=str(cfg.get("default_action") or DEFAULT_ACTION.get(kind, "deny")),
    )


# ---------------------------------------------------------------- Docker 侧

def _run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([DOCKER_BIN, *args], capture_output=True, text=True, timeout=timeout)


def ensure_segment_networks(topo) -> dict[str, str]:
    """确保每个网段对应的 bridge 都存在。返回 {段名: 网络名}。"""
    out: dict[str, str] = {}
    for seg in segments(topo).values():
        p = _run(["network", "inspect", seg.network], timeout=15)
        if p.returncode != 0:
            p = _run(["network", "create", "--driver", "bridge",
                      "--subnet", seg.cidr, seg.network], timeout=40)
            if p.returncode != 0:
                err = (p.stderr or "").strip()
                if "overlaps" in err or "pool overlaps" in err:
                    p = _run(["network", "create", "--driver", "bridge", seg.network], timeout=40)
                if p.returncode != 0:
                    raise DriverError(f"创建网段 {seg.name} 失败: {(p.stderr or '').strip()}")
        out[seg.name] = seg.network
    return out


def container_name(topo_id: str, node_id: str) -> str:
    return f"shapan-{safe_name(topo_id)}-{safe_name(node_id)}"


def start_gateway(topo, node, image: str, command: list[str] | None = None,
                  volumes: list[str] | None = None) -> dict:
    """v2 真二层：网络设备不带网络启动（=没插网线），然后按画布连线一块一块接网卡。

    连 N 根线 = N 块网卡（eth0..ethN-1，按连线顺序），每块网卡都在自己线的独立
    二层域里——和真实路由器"插几根线有几个口"一致。
    """
    from . import linknet

    name = container_name(topo.id, node.id)
    mgmt_ip = ""
    st = _run(["inspect", "--type", "container", "--format", "{{.State.Status}}", name], timeout=10)
    running = st.returncode == 0 and st.stdout.strip() == "running"
    if not running:
        _run(["rm", "-f", name], timeout=40)
        # 管理口：每节点独享 /30，外网出口（真实设备的 console/mgmt 口语义）
        mgmt_net, mgmt_ip = linknet.ensure_node_mgmt(topo, node)
        args = [
            "run", "-d", "--name", name,
            "--network", mgmt_net,
            "--ip", mgmt_ip,
            "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW", "--cap-add", "SYS_ADMIN",
            "--sysctl", "net.ipv4.ip_forward=1",
            "--label", f"shapan.topology={topo.id}", "--label", f"shapan.node={node.id}",
            "--label", "shapan.role=gateway",
            "--restart", "unless-stopped",
        ]
        for vol in (volumes or []):
            args += ["-v", str(vol)]      # 规则文件、配置这类只读挂载
        args.append(image or "alpine:3.20")
        args += (command or ["sh", "-c", "while true; do sleep 3600; done"])
        p = _run(args, timeout=180)
        if p.returncode != 0:
            raise DriverError(f"网关容器创建失败: {(p.stderr or p.stdout).strip()[:300]}")

    # 接上所有 up 线（真插线），顺序 = 业务口顺序（eth1 起）
    interfaces = linknet.sync_node_links(topo, node, name)
    rt = dict(node.runtime or {})
    rt["interfaces"] = interfaces
    node.runtime = rt
    # 恢复默认路由到管理口（docker connect 会把它改成线的网关）
    linknet.add_default_route(name, linknet.node_mgmt_gw(topo.id, linknet.node_index(topo, node.id)))

    # FRR 网络设备：网卡接齐之后再起路由守护进程，zebra 才能看到全部接口
    if node.type in NETCLI_TYPES:
        _run(["exec", name, "/frr-start.sh"], timeout=40)

    # 普通模式：接口自动配 IP（专家模式接口 IP 由用户 CLI 配）
    if (node.config or {}).get("netdev_mode") == "simple":
        for iface in interfaces:
            linknet.set_iface_ip(name, iface["name"], iface["ip"], iface.get("subnet", ""))

    apply_acl(topo, node)

    ips = [f"{i['name']}={i['ip']}" for i in interfaces]
    return {
        "status": "running",
        "container": name,
        "ip": mgmt_ip or linknet.node_mgmt_ip(topo.id, linknet.node_index(topo, node.id)),
        "ports": [{"name": i["name"], "segment": i.get("subnet", ""), "ip": i["ip"]} for i in interfaces],
        "segments": [i.get("subnet", "") for i in interfaces],
        "interfaces": interfaces,
        "summary": " ".join(ips),
    }


def _acl_lines(plan: GatewayPlan) -> list[str]:
    """把 ACL 翻译成 iptables 命令。

    ⚠ 踩过的坑：Docker 起的容器里 FORWARD 链的**真实策略在 nftables**（policy drop），
    `iptables -P FORWARD ACCEPT` 改不动它（iptables-nft 兼容层只报 ACCEPT，nft 里还是 drop），
    表现就是"规则看着全 ACCEPT，包就是过不去"。必须直接用 nft 改 policy。
    """
    lines: list[str] = [
        "nft 'chain ip filter FORWARD { policy accept ; }' 2>/dev/null || true",
        "iptables -F FORWARD",
    ]
    if plan.kind in IPS_TYPES:
        # IPS：转发的包先全塞进 NFQUEUE，交给 Suricata 判定，判定完再放行/丢弃。
        # --queue-bypass 保证 Suricata 没在跑时流量照常通过（不会把整张网卡死）。
        lines.append(f"iptables -A FORWARD -j NFQUEUE --queue-num {NFQUEUE_NUM} --queue-bypass")
    lines.append("iptables -A FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT")
    for i, rule in enumerate(plan.acl):
        action = str(rule.get("action", "deny")).lower()
        target = "ACCEPT" if action in ("allow", "accept", "permit", "pass") else "DROP"
        parts = ["iptables", "-A", "FORWARD"]
        src = str(rule.get("src") or "any")
        dst = str(rule.get("dst") or "any")
        if src != "any":
            parts += ["-s", src]
        if dst != "any":
            parts += ["-d", dst]
        proto = str(rule.get("proto") or "any").lower()
        if proto in ("tcp", "udp"):
            parts += ["-p", proto]
            port = rule.get("port")
            if port:
                parts += ["--dport", str(port)]
        elif proto == "icmp":
            parts += ["-p", "icmp"]
        parts += ["-m", "comment", "--comment", f"shapan-acl-{i}", "-j", target]
        lines.append(" ".join(parts))
    if plan.default_action != "allow":
        # 白名单之外一律丢（防火墙/安全设备的默认姿势）
        lines.append("iptables -A FORWARD -j DROP")
    return lines


def _simple_routes(topo, node) -> list[tuple[str, str]]:
    """v2：普通模式设备路由 = BFS 穿过普通设备算去所有线网段的路径。"""
    from . import linknet
    return linknet.simple_gateway_routes(topo, node.id)


def _vtysh_cfg(container: str, cmds: list[str]) -> None:
    """往网络设备容器里跑 vtysh 配置命令（真进 FRR 守护进程）。"""
    args = ["exec", container, "vtysh"]
    for c in cmds:
        args += ["-c", c]
    _run(args, timeout=40)


def set_simple_mode(topo, node, simple: bool) -> dict:
    """切换普通/专家模式。

    普通模式（simple）：接口自动 IP + ACL 全放行，路由由 api 层统一重算（_apply_simple_routes）。
    专家模式（expert）：清掉自动路由，所有 IP/接口/路由自己配。
    """
    cfg = dict(node.config or {})
    rt = node.runtime or {}
    container = rt.get("container") or ""
    running = rt.get("status") == "running" and bool(container)
    cfg["netdev_mode"] = "simple" if simple else "expert"
    if not simple:
        old = cfg.pop("simple_routes", []) or []
        if running and old and container:
            cmds = ["configure terminal"]
            for cidr, gw in old:
                cmds.append(f"no ip route {cidr} {gw}")
            _vtysh_cfg(container, cmds)
    node.config = cfg
    apply_acl(topo, node)
    if simple and running:
        # 普通模式：接口立即配自动 IP（路由由 api 层统一重算）
        from . import linknet
        for iface in rt.get("interfaces") or []:
            linknet.set_iface_ip(container, iface["name"], iface["ip"], iface.get("subnet", ""))
    return {"mode": "simple" if simple else "expert"}


def apply_acl(topo, node) -> dict:
    """把 ACL 真正下发到网关容器的 FORWARD 链。

    注意：alpine 系镜像里通常**没有** iptables 二进制（同类 router 镜像也没有），
    所以不要 docker exec，而是用特权工具容器 nsenter 进目标 netns，调宿主机的 iptables。
    跟 isolation.py 走的是同一条路。
    """
    plan = gateway_plan(topo, node)
    name = container_name(topo.id, node.id)
    # 普通模式：装饰用，ACL 全放行（连线即互通，不拦任何流量）
    if (node.config or {}).get("netdev_mode") == "simple":
        script = ("nft 'chain ip filter FORWARD { policy accept ; }' 2>/dev/null || true; "
                  "iptables -F FORWARD; true")
        try:
            pid = linktools.container_pid(name)
            p = linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c", script], timeout=40, check=False)
        except linktools.LinkToolError as e:
            return {"ok": False, "rules": 0, "default": "allow", "error": str(e)}
        return {"ok": p.returncode == 0, "rules": 0, "default": "allow",
                "error": (p.stderr or "").strip()[-240:] if p.returncode != 0 else ""}
    script = "; ".join(_acl_lines(plan)) + "; true"
    try:
        pid = linktools.container_pid(name)
        p = linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c", script], timeout=40, check=False)
    except linktools.LinkToolError as e:
        return {"ok": False, "rules": len(plan.acl), "default": plan.default_action, "error": str(e)}
    return {
        "ok": p.returncode == 0,
        "rules": len(plan.acl),
        "default": plan.default_action,
        "error": (p.stderr or "").strip()[-240:] if p.returncode != 0 else "",
    }


def read_counters(topo, node) -> dict:
    """读 FORWARD 链每条规则的包计数，用来做"拦了多少、放了多少"。

    ⚠ 不能用 iptables -L：这些容器的规则在 nftables 里（iptables 只是兼容层，
    而且镜像里往往只有 iptables-legacy，读出来是空表）。必须直接问 nft。
    """
    name = container_name(topo.id, node.id)
    try:
        pid = linktools.container_pid(name)
        p = linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                           "nft -a list chain ip filter FORWARD 2>/dev/null"], timeout=30, check=False)
    except linktools.LinkToolError as e:
        return {"ok": False, "error": str(e), "dropped": 0, "allowed": 0, "rows": []}
    raw = p.stdout or ""
    allowed = dropped = 0
    rows: list[dict] = []
    import re as _re
    for line in raw.splitlines():
        line = line.strip()
        m = _re.search(r"counter packets (\d+) bytes (\d+)", line)
        if not m:
            continue
        pkts, byts = int(m.group(1)), int(m.group(2))
        # 行尾是 "# handle N"，动作在它前面，所以先砍掉注释再取最后一个词
        head = line.split("#")[0].strip()
        tail = head.rsplit(None, 1)[-1].lower()
        if tail in ("accept", "drop", "reject"):
            rows.append({"pkts": pkts, "bytes": byts, "target": tail.upper()})
            if tail in ("drop", "reject"):
                dropped += pkts
            else:
                allowed += pkts
    return {"ok": p.returncode == 0, "dropped": dropped, "allowed": allowed, "rows": rows}


def read_acl_state(topo, node) -> dict:
    """读回容器里真实的 FORWARD 链，便于"我说拦住了但它还通"这种排查。"""
    name = container_name(topo.id, node.id)
    try:
        pid = linktools.container_pid(name)
        p = linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                           "iptables -S FORWARD 2>&1 | head -40"], timeout=30, check=False)
    except linktools.LinkToolError as e:
        return {"ok": False, "raw": str(e)}
    return {"ok": p.returncode == 0, "raw": (p.stdout or p.stderr or "").strip()}
