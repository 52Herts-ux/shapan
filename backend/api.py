"""沙盘 REST API。

路由形状参考 前期调研 §3.1（拓扑/节点/连线），按本项目多拓扑
持久化做了调整：所有拓扑操作都挂在 /api/topologies/{拓扑 id} 下面。
M1 范围：拓扑 CRUD + 节点/连线增删改；不含启动/停止/部署（M2+）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import platform
import subprocess
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import attack, events, imagerepo, isolation, linknet, linktools, m4, nettools, proxyrelay, qemu, rdpbridge, vmware, vmscan, vnc, routing
from .devices import BY_TYPE, DEVICE_TYPES
from .paths import RULES_FILE, PROJECT_ROOT

from .driver import DriverError, driver, network_for

RULES_PATH = RULES_FILE
from .models import Link, LinkBase, Node, NodeBase, NodeUpdate, Topology, TopologyCreate, TopologySummary, TopologyUpdate
from .store import TopologyStore

router = APIRouter()
store: TopologyStore | None = None


# 「读-改-写」要串行：前端每 4s 轮询 ?sync=1 会 get→改 runtime→save，
# 如果它和 import/add-node 这类结构修改交错，就会出现"新加的节点被轮询的旧快照覆盖回去"。
# 所有改拓扑结构的接口都在这个锁里做。
_topo_write_lock = threading.RLock()


def _store() -> TopologyStore:
    assert store is not None, "TopologyStore 未初始化"
    return store


def _get_or_404(topology_id: str) -> Topology:
    topo = _store().get(topology_id)
    if topo is None:
        raise HTTPException(status_code=404, detail=f"拓扑不存在: {topology_id}")
    return topo


# ---- 健康检查 / 设备目录 ----

@router.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "shapan", "version": "0.1.0-m1"}


@router.get("/devices")
def list_devices() -> dict:
    return {"devices": DEVICE_TYPES}


# ---- 拓扑 CRUD ----

@router.get("/topologies", response_model=list[TopologySummary])
def list_topologies() -> list[TopologySummary]:
    return _store().list()


@router.post("/topologies", response_model=Topology, status_code=status.HTTP_201_CREATED)
def create_topology(body: TopologyCreate) -> Topology:
    topo = Topology(name=body.name, nodes=body.nodes, links=body.links)
    return _store().save(topo)


@router.get("/topologies/{topology_id}", response_model=Topology)
def get_topology(topology_id: str, sync: bool = False) -> Topology:
    topo = _get_or_404(topology_id)
    if sync:
        # 前端轮询用：把 docker 里的真实状态同步回来
        for n in topo.nodes:
            _sync_node(topo, n)
        _store().save(topo)
    return topo


@router.put("/topologies/{topology_id}", response_model=Topology)
def update_topology(topology_id: str, body: TopologyUpdate) -> Topology:
    topo = _get_or_404(topology_id)
    if body.name is not None:
        topo.name = body.name
    if body.nodes is not None:
        old_map = {n.id: n for n in topo.nodes}
        # 保护导入信息：前端若拿着旧数据 PUT（浏览器没刷新），不能把磁盘路径抹掉
        for n in body.nodes:
            old = old_map.get(n.id)
            if not old:
                continue
            ort = old.runtime or {}
            nrt = n.runtime or {}
            for key in ("vmx_source", "disk_file", "disk_format", "engine",
                        "import_mode", "import_source", "controller", "snapshot"):
                if ort.get(key) and not nrt.get(key):
                    nrt[key] = ort[key]
            if nrt:
                n.runtime = nrt
        topo.nodes = body.nodes
    if body.links is not None:
        prev = {l.id: l for l in topo.links}
        kept: list[Link] = []
        for l in body.links:
            old = prev.get(l.id)
            if old is not None:
                l.state = old.state
                if not getattr(l, "n", 0):
                    l.n = getattr(old, "n", 0)   # 已存在的线保留原序号
            kept.append(l)
        topo.links = kept
        _assign_link_nums(topo)      # 新线补新序号（网段稳定，删线不回收）
    if body.isolation is not None:
        topo.isolation = body.isolation
    _check_links(topo)
    saved = _store().save(topo)
    if body.links is not None:
        # v2 真二层：连线变化 = 插线/拔线 + 普通模式路由重算（隔离不再需要，二层域天然隔离）
        try:
            _apply_v2_link_changes(saved, prev)
            _apply_simple_routes(saved)
            _store().save(saved)      # 新接口记录 / 新 IP / 自动路由落盘
            # 连线有变的 QEMU 虚拟机：网卡是启动时建的 → 重启它按新连线重建（在保存之后做，
            # 否则 start_node 读到旧连线 / 被后面的 save 覆盖掉运行时）
            _restarted = set(_vm_nodes_with_changed_links(saved, prev))
            for _nid in _restarted:
                _refresh_vm_after_link_change(saved.id, _nid)
            if {l.id for l in saved.links} != set(prev):
                # 连线变了 → 其它运行中的虚拟机也要重算 DHCP 跨线路由并续租
                _refresh_vm_dhcp_routes(saved, skip_ids=_restarted)
        except Exception:                     # noqa: BLE001 - 网络动作失败不该拖挂保存
            pass
    return saved


@router.delete("/topologies/{topology_id}")
def delete_topology(topology_id: str) -> dict:
    # 先清理 docker 侧（容器 + 线网络），再删数据
    try:
        topo = _get_or_404(topology_id)
        for n in topo.nodes:
            try:
                driver.remove(topo.id, n.id)
            except DriverError:
                pass
        from . import linknet
        linknet.cleanup_topology_networks(topo)
    except HTTPException:
        pass
    if not _store().delete(topology_id):
        raise HTTPException(status_code=404, detail=f"拓扑不存在: {topology_id}")
    return {"deleted": topology_id}


# ---- 节点 ----

@router.post("/topologies/{topology_id}/nodes", response_model=Node, status_code=status.HTTP_201_CREATED)
def add_node(topology_id: str, body: NodeBase) -> Node:
    topo = _get_or_404(topology_id)
    node = Node(**body.model_dump())
    topo.nodes.append(node)
    _store().save(topo)
    return node


@router.put("/topologies/{topology_id}/nodes/{node_id}", response_model=Node)
def update_node(topology_id: str, node_id: str, body: NodeUpdate) -> Node:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(node, field, value)
    _store().save(topo)
    return node


@router.delete("/topologies/{topology_id}/nodes/{node_id}")
def delete_node(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    # 删节点顺手把它的容器也删掉，避免残留
    try:
        driver.remove(topo.id, node.id)
    except DriverError:
        pass
    # 顺手清掉它的管理口网络，否则 orphan 网段占用，后续节点建管理口会 subnet 冲突（报"网卡错误"）
    from . import linknet
    linknet.remove_node_mgmt(topo, node)
    # QEMU 虚拟机的 dnsmasq DHCP 进程也顺手停掉（删节点清理干净）
    linknet.remove_vm_dhcp(topo, node)
    topo.nodes = [n for n in topo.nodes if n.id != node.id]
    # 级联删除与该节点相连的连线
    removed_links = [l.id for l in topo.links if l.source == node.id or l.target == node.id]
    topo.links = [l for l in topo.links if l.id not in removed_links]
    _store().save(topo)
    return {"deleted": node.id, "removed_links": removed_links}


# ---- 连线 ----

def _reapply_isolation(topo: Topology) -> None:
    """拓扑结构变了（加/删/改连线）后，把隔离白名单重新下发一遍。

    不做这一步的话，新加的连线对端不会进白名单，两个容器照样 ping 不通——
    表现为"连线了但依然隔离"，跟没连一样。
    """
    if not getattr(topo, "isolation", False):
        return
    try:
        isolation.apply(topo, True)
    except Exception:  # noqa: BLE001 - 规则下发失败不该阻断连线本身
        pass

@router.post("/topologies/{topology_id}/links", response_model=Link, status_code=status.HTTP_201_CREATED)
def add_link(topology_id: str, body: LinkBase) -> Link:
    topo = _get_or_404(topology_id)
    if body.source == body.target:
        raise HTTPException(status_code=400, detail="连线两端不能是同一节点")
    _find_node(topo, body.source)
    _find_node(topo, body.target)
    for existing in topo.links:
        if {existing.source, existing.target} == {body.source, body.target}:
            raise HTTPException(status_code=400, detail="这两个节点之间已有连线")
    link = Link(**body.model_dump())
    topo.links.append(link)
    _assign_link_nums(topo)      # 新线拿新序号（网段稳定，不随删线漂移）
    _store().save(topo)
    try:
        _a = _find_node(topo, link.source).label
        _b = _find_node(topo, link.target).label
        events.push(topo.id, "link", f"连线：{_a} ↔ {_b}", "info")
    except HTTPException:
        pass
    _apply_v2_link_changes(topo, {})   # v2：新线两端真插线
    _apply_simple_routes(topo)
    _store().save(topo)                # 两端接口记录/路由变了，落盘（画布要读）
    # QEMU 虚拟机：新线要给它加网卡（启动时按连线建的）→ 重启它
    restarted: set[str] = set()
    for nid in (link.source, link.target):
        n = _find_node(topo, nid)
        if _is_qemu_vm(n):
            _refresh_vm_after_link_change(topo.id, nid)
            restarted.add(nid)
    # 其它运行中的虚拟机：跨线路由（DHCP option 121）变了 → 重起 dnsmasq + 让它续租
    _refresh_vm_dhcp_routes(topo, skip_ids=restarted)
    return link


@router.delete("/topologies/{topology_id}/links/{link_id}")
def delete_link(topology_id: str, link_id: str) -> dict:
    topo = _get_or_404(topology_id)
    before = len(topo.links)
    old = next((l for l in topo.links if l.id == link_id), None)
    topo.links = [l for l in topo.links if l.id != link_id]
    if len(topo.links) == before:
        raise HTTPException(status_code=404, detail=f"连线不存在: {link_id}")
    _store().save(topo)
    events.push(topo.id, "link", "删除了一条连线", "warn")
    if old is not None:
        from . import linknet
        linknet.remove_link_network(topo, old)   # v2：两端真拔线
        _apply_simple_routes(topo)
        _store().save(topo)      # 接口记录被清掉了，落一次盘
        # QEMU 虚拟机的网卡是启动时按连线建的 → 连线变了要重启它重建网卡
        restarted: set[str] = set()
        for nid in (old.source, old.target):
            n = next((x for x in topo.nodes if x.id == nid), None)
            if n is not None and _is_qemu_vm(n):
                _refresh_vm_after_link_change(topo.id, nid)
                restarted.add(nid)
        # 其它运行中的虚拟机：跨线路由变了 → 重起 dnsmasq + 续租
        _refresh_vm_dhcp_routes(topo, skip_ids=restarted)
    return {"deleted": link_id}


# ---- M3：链路通断 / 抓包 ----

class LinkStateReq(BaseModel):
    state: str = "down"        # down=断开，up=恢复


def _link_ctx(topology_id: str, link_id: str):
    """定位连线两端节点的容器与 IP（都必须在运行）。"""
    topo = _get_or_404(topology_id)
    link = next((l for l in topo.links if l.id == link_id), None)
    if link is None:
        raise HTTPException(status_code=404, detail=f"连线不存在: {link_id}")
    a = _find_node(topo, link.source)
    b = _find_node(topo, link.target)
    ra, rb = a.runtime or {}, b.runtime or {}
    missing = [n.label for n, r in ((a, ra), (b, rb)) if not (r.get("ip") and r.get("container"))]
    if missing:
        raise HTTPException(status_code=400, detail="两端节点都要先启动并拿到 IP：" + "、".join(missing))
    return topo, link, a, b, ra, rb


@router.post("/topologies/{topology_id}/links/{link_id}/state")
def set_link_state(topology_id: str, link_id: str, body: LinkStateReq) -> dict:
    topo, link, a, b, ra, rb = _link_ctx(topology_id, link_id)
    want_down = body.state == "down"
    if want_down == (link.state == "down"):
        return {"link": link.id, "state": link.state, "changed": False, "rules": []}
    # 先把状态改掉再动网：sync_node_links 会跳过 state=down 的线，等到最后再改的话
    # 「恢复」时刷出来的接口清单永远是空的（现场 bug：kali 的 eth1 一直不显示）
    link.state = "down" if want_down else "up"
    from . import linknet
    rules: list[dict] = []
    try:
        if want_down:
            # v2 真拔线：两端容器从这根线的 bridge 断开
            for side, nid in ((a, link.source), (b, link.target)):
                rt = side.runtime or {}
                c = rt.get("container") or ""
                if c and rt.get("status") == "running":
                    linknet.disconnect_endpoint(c, linknet.link_net_name(topo.id, link.id))
                    rules.append({"container": c, "action": "disconnect"})
        else:
            # v2 真插线：两端容器接进这根线的 bridge
            plan = linknet.plan_for(topo, link)
            for side, nid in ((a, link.source), (b, link.target)):
                rt = side.runtime or {}
                c = rt.get("container") or ""
                if c and rt.get("status") == "running":
                    ip = plan.ip_a if nid == link.source else plan.ip_b
                    linknet.connect_endpoint(topo, link, c, ip)
                    rules.append({"container": c, "action": "connect", "ip": ip})
            # 恢复的线：刷新两端接口记录
            for side in (a, b):
                rt = side.runtime or {}
                c = rt.get("container") or ""
                if c and rt.get("status") == "running":
                    try:
                        ifaces = linknet.sync_node_links(topo, side, c)
                        rt["interfaces"] = ifaces
                        # 默认路由必须恢复回管理口网关 —— docker network connect 会把
                        # 默认路由改成线的网关，之前这里写 ifaces[0]["gw"]（线的网关）就把
                        # 默认路由留在画布里的线上了：路由器把该丢的包沿默认路由扔给宿主机，
                        # 宿主机又交给代理 TUN 出海 → 「线删了还能 ping 通」。ip 也保持管理口 IP。
                        linknet.add_default_route(
                            c, linknet.node_mgmt_gw(topo.id, linknet.node_index(topo, side.id)))
                        side.runtime = rt
                    except DriverError:
                        pass
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e))
    link.state = "down" if want_down else "up"
    _store().save(topo)
    _apply_simple_routes(topo)      # 断线/恢复后普通模式路由重算
    # QEMU 虚拟机：连线状态变了 → 重启它重建网卡（down 时 vm_nics 会跳过这条线）
    restarted: set[str] = set()
    for side in (a, b):
        if _is_qemu_vm(side):
            _refresh_vm_after_link_change(topo.id, side.id)
            restarted.add(side.id)
    _refresh_vm_dhcp_routes(topo, skip_ids=restarted)
    return {"link": link.id, "state": link.state, "changed": True, "rules": rules}


class CaptureStartReq(BaseModel):
    reset: bool = True


@router.post("/topologies/{topology_id}/links/{link_id}/capture/start")
def start_link_capture(topology_id: str, link_id: str, body: CaptureStartReq | None = None) -> dict:
    topo, link, a, b, ra, rb = _link_ctx(topology_id, link_id)
    from . import linknet
    net_name = linknet.link_net_name(topo.id, link.id)
    try:
        bridge = linktools.bridge_of(net_name)
        res = linktools.start_capture(link.id, bridge, ra["ip"], rb["ip"])
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e))
    time.sleep(0.6)
    res.update(linktools.capture_stats(link.id))
    return res


@router.post("/topologies/{topology_id}/links/{link_id}/capture/stop")
def stop_link_capture(topology_id: str, link_id: str) -> dict:
    _get_or_404(topology_id)
    try:
        res = linktools.stop_capture(link_id)
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e))
    res.update(linktools.capture_stats(link_id))
    return res


@router.get("/topologies/{topology_id}/links/{link_id}/capture/packet/{idx}")
def link_capture_packet(topology_id: str, link_id: str, idx: int) -> dict:
    topo = _get_or_404(topology_id)
    link = _find_link(topo, link_id)
    try:
        return linktools.capture_packet_detail(link.id, idx)
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/topologies/{topology_id}/links/{link_id}/capture/clear")
def link_capture_clear(topology_id: str, link_id: str) -> dict:
    topo = _get_or_404(topology_id)
    link = _find_link(topo, link_id)
    try:
        return linktools.capture_clear(link.id)
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/topologies/{topology_id}/links/{link_id}/capture/open-wireshark")
def link_capture_open_wireshark(topology_id: str, link_id: str) -> dict:
    """在用户桌面上用 Wireshark 打开这个 pcap。

    用 `niri msg action spawn` 而不是直接 Popen：spawn 会继承会话环境
    （DISPLAY/XDG_RUNTIME_DIR/DBUS/WAYLAND_DISPLAY 全对），直接 Popen 出来的
    GUI 在 Xwayland 下容易崩（signal 11）。
    """
    topo = _get_or_404(topology_id)
    link = _find_link(topo, link_id)
    pcap = Path(linktools.pcap_path(link.id))
    if not pcap.exists() or pcap.stat().st_size < 24:
        raise HTTPException(status_code=409, detail="pcap 还没有内容，先抓一点流量")
    ws = shutil.which("wireshark") or ""
    if not ws:
        raise HTTPException(status_code=409, detail="没装 wireshark（sudo pacman -S wireshark-qt）")
    try:
        p = subprocess.run(["niri", "msg", "action", "spawn", "--", ws, str(pcap)],
                           capture_output=True, text=True, timeout=15)
        if p.returncode == 0:
            return {"opened": True, "via": "niri-spawn", "path": str(pcap), "wireshark": ws}
    except (OSError, subprocess.SubprocessError):
        pass
    # 兜底：直接起（环境可能不全，但至少有窗口）
    try:
        subprocess.Popen([ws, str(pcap)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"启动 wireshark 失败：{e}") from e
    return {"opened": True, "via": "popen", "path": str(pcap), "wireshark": ws}


@router.get("/topologies/{topology_id}/links/{link_id}/capture")
def link_capture_status(topology_id: str, link_id: str, limit: int = 120, bpf: str = "") -> dict:
    topo, link, *_ = _link_ctx(topology_id, link_id)
    try:
        stats = linktools.capture_stats(link_id)
        packets = linktools.capture_packets(link_id, limit=limit, bpf=bpf or "")
    except linktools.LinkToolError as e:
        raise HTTPException(status_code=400, detail=str(e))
    a = _find_node(topo, link.source)
    b = _find_node(topo, link.target)
    stats.update({
        "state": link.state,
        "source": {"label": a.label, "ip": (a.runtime or {}).get("ip")},
        "target": {"label": b.label, "ip": (b.runtime or {}).get("ip")},
        "packets_detail": packets,
    })
    return stats


@router.get("/topologies/{topology_id}/links/{link_id}/capture/pcap")
def download_link_pcap(topology_id: str, link_id: str):
    _link_ctx(topology_id, link_id)
    path = linktools.pcap_path(link_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="还没有抓包文件，先点开始抓包")
    return FileResponse(path, media_type="application/vnd.tcpdump.pcap",
                        filename=f"shapan-{link_id}.pcap")


def _reapply_link_blocks(topo: Topology, node: Node) -> None:
    """节点（重）启动后，把与它相关且状态为 down 的链路规则重新装上。

    容器停止会丢掉 netns 里的 iptables 规则，但拓扑里的 state 还是 down，
    不补回来的话界面显示断开、实际却通。
    """
    rt = node.runtime or {}
    if not (rt.get("container") and rt.get("ip")):
        return
    for link in topo.links:
        if link.state != "down" or node.id not in (link.source, link.target):
            continue
        try:
            other = _find_node(topo, link.target if link.source == node.id else link.source)
        except HTTPException:
            continue
        ort = other.runtime or {}
        if not ort.get("ip"):
            continue
        try:
            linktools.set_blocked(rt["container"], ort["ip"], True)
            if ort.get("container"):
                linktools.set_blocked(ort["container"], rt["ip"], True)
        except linktools.LinkToolError:
            pass   # 工具容器不可用时不阻塞启动


# ---- 内部校验 ----

def _find_link(topo: Topology, link_id: str) -> Link:
    link = next((l for l in topo.links if l.id == link_id), None)
    if link is None:
        raise HTTPException(status_code=404, detail=f"连线不存在: {link_id}")
    return link


def _find_node(topo: Topology, node_id: str) -> Node:
    for node in topo.nodes:
        if node.id == node_id:
            return node
    raise HTTPException(status_code=404, detail=f"节点不存在: {node_id}")


def _check_links(topo: Topology) -> None:
    node_ids = {n.id for n in topo.nodes}
    for link in topo.links:
        if link.source not in node_ids or link.target not in node_ids:
            raise HTTPException(
                status_code=400,
                detail=f"连线 {link.id} 引用了不存在的节点",
            )


# ==================== 运行时（M2）：Docker 部署 ====================


class ConsoleReq(BaseModel):
    cmd: str


def _dev_of(node: Node) -> dict:
    dev = BY_TYPE.get(node.type)
    if not dev:
        raise HTTPException(status_code=400, detail=f"未知设备类型: {node.type}")
    return dev


def _set_runtime(node: Node, values: dict) -> dict:
    node.runtime = values
    return node.runtime


def _error(topo: Topology, node: Node, msg: str) -> dict:
    return _set_runtime(node, {
        "status": "error",
        "container": driver.container_name(topo.id, node.id),
        "ip": "",
        "error": msg,
    })


_pull_threads: dict[str, threading.Thread] = {}
_pull_lock = threading.Lock()


def _pull_then_start(topo: Topology, node: Node, image: str) -> None:
    """后台拉镜像，成功后自动启动容器（避免一个 HTTP 请求卡几分钟）。"""
    try:
        driver.pull(image, timeout=600)
    except DriverError as e:
        node.runtime = {"status": "error", "container": driver.container_name(topo.id, node.id),
                        "ip": "", "error": str(e), "image": image}
        _store().save(topo)
        return
    cfg = node.config or {}
    try:
        st = driver.start(topo.id, node.id, node.label or node.type, image,
                          (BY_TYPE.get(node.type) or {}).get("command"),
                          ip=cfg.get("ip") or None,
                          cpus=cfg.get("cpu") or None,
                          memory_mb=cfg.get("memory_mb") or None,
                          cfg=cfg)
        data = st.as_dict()
        data["image"] = image
        node.runtime = data
        if st.status != "running":
            data["status"] = "error"
            data["error"] = "容器没能保持运行（镜像可能一启动就退出）"
    except DriverError as e:
        node.runtime = {"status": "error", "container": driver.container_name(topo.id, node.id),
                        "ip": "", "error": str(e), "image": image}
    _store().save(topo)


def _free_ip_in(topo: Topology, seg_name: str, cidr: str) -> str:
    """在某一段里找一个没被占的地址。网关占 .1，从 .10 起分配。"""
    used = set()
    for n in topo.nodes:
        c = n.config or {}
        rt = n.runtime or {}
        if (c.get("segment") or "main") == seg_name:
            for cand in (c.get("ip"), rt.get("ip")):
                if cand:
                    used.add(str(cand))
    head = cidr.split("/")[0].split(".")
    prefix = ".".join(head[:3])
    for host in range(10, 250):
        cand = f"{prefix}.{host}"
        if cand not in used:
            return cand
    return ""


def _attach_v2_links(topo: Topology, node: Node, data: dict) -> None:
    """v2 真二层：容器启动后把它的所有 up 线接上（真插线）。

    eth0 是管理口（docker 创建时已自动配 IP + 默认路由外网），
    业务口从 eth1 起。connect 会把默认路由改到线的网关，这里改回管理口。
    """
    from . import linknet
    name = data["container"]
    try:
        interfaces = linknet.sync_node_links(topo, node, name)
    except DriverError as e:
        _error(topo, node, str(e))
        return
    data["interfaces"] = interfaces
    # 恢复默认路由到管理口（外网出口；docker connect 会改成线的 .1）
    linknet.add_default_route(name, linknet.node_mgmt_gw(topo.id, linknet.node_index(topo, node.id)))
    node.runtime = data


def _apply_simple_routes(topo: Topology) -> None:
    """拓扑级普通模式路由重算：设备自动路由（FRR）+ 主机跨线路由（ip route）。

    连线变化、模式切换、设备启停后都要调一次，保证"连线即互通"跟画布一致。
    """
    from . import linknet
    for n in topo.nodes:
        cfg = dict(n.config or {})
        rt = n.runtime or {}
        container = rt.get("container") or ""
        if not container or rt.get("status") != "running":
            continue
        if n.type in routing.NETCLI_TYPES:
            if cfg.get("netdev_mode") != "simple":
                continue
            routes = linknet.simple_gateway_routes(topo, n.id)
            old = cfg.get("simple_routes") or []
            cmds = ["configure terminal"]
            for cidr, gw in old:                      # 先清旧（重算幂等）
                cmds.append(f"no ip route {cidr} {gw}")
            for cidr, gw in routes:
                cmds.append(f"ip route {cidr} {gw}")
            try:
                routing._vtysh_cfg(container, cmds)
            except Exception:                          # noqa: BLE001
                pass
            cfg["simple_routes"] = [[c, g] for c, g in routes]
            n.config = cfg
            continue
        # 普通主机：跨线路由（连的对端是普通设备时，去它连的其他线网段）
        routes = linknet.simple_host_routes(topo, n.id)
        old = cfg.get("simple_routes") or []
        for cidr, gw in old:
            linknet.clear_host_route(container, cidr, gw)
        for cidr, gw in routes:
            driver.add_route(container, cidr, gw)
        cfg["simple_routes"] = [[c, g] for c, g in routes]
        n.config = cfg


def _is_qemu_vm(node) -> bool:
    """QEMU 虚拟机（vm-import 等，引擎不是 vmware）——网卡是启动时按连线建好的，改不了。"""
    dev = BY_TYPE.get(node.type) or {}
    if dev.get("runtime") != "vm":
        return False
    return (node.runtime or {}).get("engine") != "vmware"


def _refresh_vm_after_link_change(topo_id: str, node_id: str) -> None:
    """QEMU 虚拟机连线变了：它的网卡是启动时按连线建的，只能重启虚拟机让 vm_nics 重算。

    先停掉旧的 dnsmasq（否则还按旧网卡/旧网段发 DHCP），运行中的虚拟机走
    stop_node → start_node 重来一遍（start_node 里会按新连线重建网卡 + DHCP）。
    """
    from . import linknet
    topo = _store().get(topo_id)
    if not topo:
        return
    node = next((n for n in topo.nodes if n.id == node_id), None)
    if node is None:
        return
    linknet.remove_vm_dhcp(topo, node)
    if (node.runtime or {}).get("status") != "running":
        return
    try:
        stop_node(topo_id, node_id)
        start_node(topo_id, node_id)
    except Exception:      # noqa: BLE001 - 重启失败不该拖挂保存连线
        pass


def _vm_is_windows(node) -> bool:
    """粗略判断虚拟机是不是 Windows（决定 DHCP 续租用什么命令）。"""
    label = (node.label or "").lower()
    return bool(node.type.startswith("win") or "win" in label)


def _renew_vm_dhcp_client(node) -> None:
    """让运行中的虚拟机马上去续租 DHCP，拿到新下发的跨线路由。

    虚拟机的跨线路由靠 DHCP option 121 下发（启动时算一次）。路由器新接了一个
    网段（比如又连了 dvwa）时，Windows 不续租就只能等租约到期（1 小时）才有
    去新网段的路由 → 表现为「win10 ping 不通 dvwa」。有 ssh 账号就直接续租一次。
    """
    cfg = node.config or {}
    rt = node.runtime or {}
    user = str(cfg.get("ssh_user") or "")
    ip = str(rt.get("ip") or "")
    if not user or not ip or ip == "127.0.0.1":
        return
    pw = str(cfg.get("ssh_pass") or "")
    remote_cmd = "ipconfig /renew" if _vm_is_windows(node) else "dhclient -r; dhclient"
    args = ["sshpass", "-p", pw, "ssh",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=5", "-o", "PubkeyAuthentication=no",
            "-p", str(cfg.get("ssh_port") or 22), f"{user}@{ip}", remote_cmd]
    # 续租要等 DHCP 往返（Windows 上 ipconfig /renew 可能要十几秒），
    # 放后台线程跑，别把改连线的 HTTP 请求卡住
    threading.Thread(
        target=lambda: _run_quiet(args, 25), daemon=True,
    ).start()


def _run_quiet(args: list[str], timeout: int) -> None:
    try:
        subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        pass


def _refresh_vm_dhcp_routes(topo: Topology, skip_ids: set[str] | None = None) -> None:
    """连线变了：给所有运行中的 QEMU 虚拟机重算 DHCP 里的跨线路由（option 121）。

    不重算的话，路由器下游多了网段后虚拟机的路由表还是旧的。skip_ids 是刚重启过
    的 VM（重启时已经用新连线重新起过 dnsmasq，不用再来一遍）。

    路由清单真变了的时候，虚拟机里得重新拿一遍 DHCP 才能更新路由表：
    配了 ssh 账号就直接让它续租；没账号（通用情况）只能重启虚拟机，开机重新 DHCP。
    """
    from . import linknet
    skip_ids = skip_ids or set()
    dirty = False
    for n in topo.nodes:
        if n.id in skip_ids or not _is_qemu_vm(n):
            continue
        if (n.runtime or {}).get("status") != "running":
            continue
        routes = [[c, g] for c, g in linknet.simple_host_routes(topo, n.id)]
        prev = (n.runtime or {}).get("vm_routes")
        try:
            linknet.remove_vm_dhcp(topo, n)
            linknet.ensure_vm_dhcp(topo, n, linknet.vm_nics(topo, n),
                                    [(c, g) for c, g in routes])
        except Exception:      # noqa: BLE001
            continue
        if prev == routes:
            continue           # 路由没变：dnsmasq 新配置等它自然续租就行，不用动虚拟机
        if (n.config or {}).get("ssh_user"):
            n.runtime = {**n.runtime, "vm_routes": routes}
            dirty = True
            _renew_vm_dhcp_client(n)
        elif _vm_is_windows(n):
            # 没 ssh 账号的 Windows：用虚拟键盘跑 `ipconfig /renew`（Win+R → cmd /c ...），
            # 不重启虚拟机（之前直接重启，用户正在 ping 时会突然人机器重启）
            n.runtime = {**n.runtime, "vm_routes": routes}
            dirty = True
            try:
                qemu.guest_renew_dhcp(topo.id, n.id, windows=True)
            except qemu.QemuError:
                pass
        else:
            # 非 Windows 又没账号：没别的招，只能重启它重新 DHCP
            try:
                stop_node(topo.id, n.id)
                start_node(topo.id, n.id)
            except Exception:      # noqa: BLE001
                pass
    if dirty:
        try:
            _store().save(topo)
        except Exception:      # noqa: BLE001
            pass


def _vm_nodes_with_changed_links(topo: Topology, prev: dict) -> list[str]:
    """对比旧连线（id -> Link），找出连线有增删、且是 QEMU 虚拟机的节点 id。"""
    changed: set[str] = set()
    now = {l.id for l in topo.links}
    for lid, old in prev.items():
        if lid not in now:
            changed.update([old.source, old.target])
    for l in topo.links:
        if l.id not in prev:
            changed.update([l.source, l.target])
    out: list[str] = []
    for nid in changed:
        n = next((x for x in topo.nodes if x.id == nid), None)
        if n is not None and _is_qemu_vm(n):
            out.append(nid)
    return out


def _apply_v2_link_changes(topo: Topology, prev: dict) -> None:
    """v2：对比新旧连线，新线插上（connect）、删掉的线拔掉（disconnect）。"""
    from . import linknet
    by_id = {n.id: n for n in topo.nodes}
    now_ids = {l.id for l in topo.links}
    # 删掉的线：两端拔线
    for lid, old in prev.items():
        if lid in now_ids:
            continue
        linknet.remove_link_network(topo, old)
    # 新线：两端容器（若在跑）接网 + 记录接口
    for l in topo.links:
        if l.id in prev or getattr(l, "state", "up") == "down":
            continue
        for nid in (l.source, l.target):
            n = by_id.get(nid)
            if not n:
                continue
            rt = n.runtime or {}
            container = rt.get("container") or ""
            if not container or rt.get("status") != "running":
                continue
            try:
                ifaces = linknet.sync_node_links(topo, n, container)
            except DriverError:
                continue
            rt["interfaces"] = ifaces
            # 新线 connect 会把默认路由改到线的网关，改回管理口
            linknet.add_default_route(container, linknet.node_mgmt_gw(topo.id, linknet.node_index(topo, n.id)))
            n.runtime = rt


def _assign_link_nums(topo: Topology) -> None:
    """给没有序号的线分配序号。

    网段由序号推导（10.66.{octet}.{(n-1)*8}/29）。同对节点（source+target
    无序组合）删线重连时复用原序号 → 网段不变 → 两端 IP 不变，ping 不用换地址。
    新节点对才分配 max+1。
    """
    slots = dict(getattr(topo, "link_slots", {}) or {})
    max_n = max([getattr(l, "n", 0) for l in topo.links] + list(slots.values()), default=0)

    def pair_key(l) -> str:
        return "|".join(sorted([l.source, l.target]))

    # 先给"曾有历史序号"的线复用
    for l in topo.links:
        if getattr(l, "n", 0):
            continue
        key = pair_key(l)
        if key in slots:
            l.n = slots[key]
    # 其余新节点对：递增分配
    for l in topo.links:
        if getattr(l, "n", 0):
            continue
        max_n += 1
        l.n = max_n
        slots[pair_key(l)] = max_n
    topo.link_slots = slots


def _start_node(topo: Topology, node: Node, pull: bool = True) -> dict:
    """启动单个节点：镜像检查 → 网络 → 容器 → IP。返回 node.runtime。"""
    dev = _dev_of(node)
    if dev.get("runtime") != "container":
        return _error(topo, node, "这台设备要虚拟机驱动，M5 接入后才能启动；先用容器类设备")
    # 从镜像仓库加进来的节点没有固定图像，镜像名放在 config.image 里
    image = (node.image or (node.config or {}).get("image") or dev.get("image") or "").strip()
    if not image:
        return _error(topo, node, "设备没有配置镜像")

    _set_runtime(node, {
        "status": "starting",
        "container": driver.container_name(topo.id, node.id),
        "ip": "",
        "error": "",
        "image": image,
    })

    if not driver.image_exists(image):
        if not pull:
            return _error(topo, node, f"镜像未就绪: {image}")
        # 拉取放后台：前端状态栏/节点会显示"拉取镜像中"，完成自动启动
        with _pull_lock:
            t = _pull_threads.get(node.id)
            if t and t.is_alive():
                node.runtime = {**node.runtime, "note": f"正在拉取镜像 {image}…"}
                return node.runtime
            node.runtime = {**node.runtime, "note": f"正在拉取镜像 {image}…"}
            t = threading.Thread(target=_pull_then_start, args=(topo, node, image), daemon=True)
            _pull_threads[node.id] = t
            t.start()
        return node.runtime

    cfg = node.config or {}
    # v2 真二层：容器先接独享管理口（外网出口），画布连线再按线接业务口
    from . import linknet
    try:
        mgmt_net, mgmt_ip = linknet.ensure_node_mgmt(topo, node)
        command = (node.config or {}).get("command") or dev.get("command")
        # bash/sh 这类交互 shell 镜像（ubuntu/centos/alpine/busybox 等）默认一启动就退出，
        # 没指定命令时自动加 tail -f /dev/null 让它常驻（避免 Restarting 循环）
        if not command and _image_cmd_is_shell(image):
            command = ["tail", "-f", "/dev/null"]
        st = driver.start(topo.id, node.id, node.label or dev["label"], image, command,
                          ip=mgmt_ip,
                          cpus=cfg.get("cpu") or None,
                          memory_mb=cfg.get("memory_mb") or None,
                          cfg=cfg,
                          network=mgmt_net,
                          caps=dev.get("caps"))
        data = st.as_dict()
        data["image"] = image
        _set_runtime(node, data)
        if st.status != "running":
            data["status"] = "error"
            data["error"] = "容器没能保持运行（镜像可能一启动就退出）"
        else:
            _attach_v2_links(topo, node, data)
    except DriverError as e:
        _error(topo, node, str(e))
    return node.runtime


def _vm_engine(cfg: dict) -> str:
    """虚拟机引擎：显式配了就用配的，没配就 VMware 优先，不可用退 QEMU。

    注意字段有两个名字：导入时写的是 runtime["engine"]，用户配置里习惯写
    vm_engine；两个都要认，否则节点明明标了 qemu 也会被自动选成 vmware。
    """
    engine = str(cfg.get("vm_engine") or cfg.get("engine") or "").strip().lower()
    if engine in ("vmware", "qemu"):
        return engine
    try:
        ok, _ = vmware.available()
    except Exception:  # noqa: BLE001
        ok = False
    return "vmware" if ok else "qemu"


def _sync_node(topo: Topology, node: Node) -> None:
    """把 docker / QEMU 里的真实状态同步回 node.runtime（不启动任何东西）。"""
    # 虚拟机：看 QEMU 进程还在不在（后端重启后 runtime 丢了，这里补回来）
    dev = BY_TYPE.get(node.type) or {}
    if dev.get("runtime") == "vm":
        cfg = {**(node.config or {}), **(node.runtime or {})}
        if _vm_engine(cfg) == "vmware":
            try:
                st = vmware.status(topo.id, node.id)
            except vmware.VmwareError:
                return
            if st["status"] == "running":
                new_ip = st.get("ip") or ""
                node.runtime = {**node.runtime, "status": "running", "engine": "vmware",
                                "vmx": st.get("vmx", ""), "vnc_addr": st.get("vnc_addr", ""),
                                "vnc_port": st.get("vnc_port"),
                                "vnc_password": st.get("vnc_password", ""), "error": ""}
                # guest 真实 IP（VMware NAT 网段，渗透目标地址）：
                # 拿到了就写；拿不到（Tools 没起来）保留原值，别用 127.0.0.1 盖
                if new_ip:
                    node.runtime["ip"] = new_ip
                    # RDP→VNC 桥：VMware 26 自己的 VNC 是残缺的（ServerInit 永不来），
                    # 用 xfreerdp 连 Windows 3389 投到 Xvfb 再 x11vnc 出 RFB，前端桌面
                    # 走和 QEMU 一样的 noVNC 画布。桥容器不在/3389 没开就跳过（下次再试）。
                    try:
                        cfg2 = {**(node.config or {}), **(node.runtime or {})}
                        rdp_user = str(cfg2.get("rdp_user") or rdpbridge.DEFAULT_USER)
                        # 靶机有空密码账户（如 vulnstack Win2K3 autologon）：config 显式配
                        # rdp_pass="" 时用空密码，没配才回落默认密码（or 会吞空字符串）
                        rdp_pass = str(cfg2["rdp_pass"]) if cfg2.get("rdp_pass") is not None else str(rdpbridge.DEFAULT_PASS)
                        br = rdpbridge.ensure(
                            node.id, new_ip, rdp_user, rdp_pass,
                            rdpbridge.bridge_port_for(node.id),
                        )
                        if br.get("ok"):
                            node.runtime["vnc_addr"] = br["vnc_addr"]
                            node.runtime["vnc_port"] = br["vnc_port"]
                            node.runtime["vnc_password"] = vmware.vnc_password_for(node.id)
                    except (OSError, subprocess.SubprocessError):
                        pass   # 桥拉起失败不阻塞状态同步，下次轮询再试
            elif (node.runtime or {}).get("status") == "running":
                node.runtime = {**node.runtime, "status": "stopped", "ip": "", "error": ""}
            return
        try:
            st = qemu.status(topo.id, node.id)
        except qemu.QemuError:
            return
        # 同样要展开保留 disk_file/disk_format/controller/engine，
        # 否则轮询一次就把虚拟机的磁盘信息抹掉，下次启动又要"造空盘"
        if st["status"] == "running":
            node.runtime = {**node.runtime, "engine": "qemu",
                            "status": "running", "vnc_addr": st.get("vnc_addr", ""),
                            "vnc_port": st.get("vnc_port"), "container": "",
                            # ip 保留启动时记的管理口 IP（v2 下不是 127.0.0.1，写死会让
                            # 画布卡片/右侧栏/控制终端 SSH 全连错地址）
                            "ip": node.runtime.get("ip") or "127.0.0.1",
                            "error": ""}
        elif (node.runtime or {}).get("status") == "running":
            node.runtime = {**node.runtime, "status": "stopped", "container": "", "ip": "", "error": ""}
        return

    t = _pull_threads.get(node.id)
    if t and t.is_alive():
        return   # 后台还在拉镜像，别把 note 覆盖掉
    if not node.runtime.get("container") and not node.runtime:
        return
    st = driver.state(driver.container_name(topo.id, node.id))
    if st.status == "stopped" and st.cid == "" and node.runtime.get("status") in (None, "", "stopped"):
        return
    keep = node.runtime.get("image") or (node.image or BY_TYPE.get(node.type, {}).get("image") or "")
    # 用展开保留 disk_file / disk_format / controller / engine / snapshot 这些
    # 卷信息：整体覆盖会让虚拟机下次启动时丢掉外部磁盘，变成"没盘可引导"
    # ip 不覆盖：v2 下 docker inspect 的网络顺序是 Go map 随机序，会覆盖成线 IP；
    # 保持 start 时设的管理口 IP（interfaces 里才是业务口 IP）
    node.runtime = {**node.runtime,
                    "status": st.status, "container": st.container,
                    "error": "" if st.status != "error" else node.runtime.get("error", ""),
                    "image": keep}


@router.get("/runtime/health")
def runtime_health() -> dict:
    ok, detail = driver.available()
    return {"docker": ok, "version": detail if ok else "", "error": "" if ok else detail}


@router.get("/host")
def host_info() -> dict:
    import shutil as _shutil

    def _cpu() -> float:
        def snap():
            with open("/proc/stat") as f:
                vals = [int(x) for x in f.readline().split()[1:8]]
            return vals[3] + vals[4], sum(vals)  # idle, total

        try:
            i1, t1 = snap()
            time.sleep(0.15)
            i2, t2 = snap()
        except OSError:
            return 0.0
        dt = t2 - t1
        return round(100 * (1 - (i2 - i1) / dt), 1) if dt > 0 else 0.0

    mem_total = mem_avail = 0
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    mem_avail = int(line.split()[1]) // 1024
    except OSError:
        pass
    du = _shutil.disk_usage("/")
    return {
        "cpu_percent": _cpu(),
        "mem_used_mb": mem_total - mem_avail,
        "mem_total_mb": mem_total,
        "disk_used_gb": round(du.used / 1024 ** 3, 1),
        "disk_total_gb": round(du.total / 1024 ** 3, 1),
    }


def _vm_start_bg(topo_id: str, node_id: str) -> None:
    """后台启动 VMware 虚拟机：vmrun start 最长阻塞 3 分钟，不能在请求线程里跑。
    完成后把 runtime 写成 running（保留磁盘字段），sync 轮询也会兜底。"""
    topo = _store().get(topo_id)
    if not topo:
        return
    node = _find_node(topo, node_id)
    if not node:
        return
    try:
        cfg = {**(node.config or {}), **(node.runtime or {})}
        st = vmware.start(topo_id, node_id, cfg)
        with _topo_write_lock:
            node.runtime = {**node.runtime, "status": "running",
                            "vnc_addr": st.get("vnc_addr", ""), "vnc_port": st.get("vnc_port"),
                            "pid": st.get("pid"), "container": "",
                            "ip": st.get("ip") or "127.0.0.1", "error": "", "note": ""}
            _store().save(topo)
    except vmware.VmwareError as e:
        with _topo_write_lock:
            node.runtime = {**node.runtime, "status": "error", "error": str(e), "note": ""}
            _store().save(topo)


@router.post("/topologies/{topology_id}/nodes/{node_id}/start")
def start_node(topology_id: str, node_id: str, pull: bool = True) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    dev = BY_TYPE.get(node.type) or {}
    if dev.get("runtime") == "vm":
        # runtime 里放着导入的磁盘路径/格式/控制器（disk_file/disk_format/controller/
        # memory_mb/cpus/machine/snapshot），和 config 合并后一起交给驱动；
        # 只传 config 的话导入的磁盘会被忽略，QEMU 自己去建一个空 qcow2 → 引导失败
        cfg = {**(node.config or {}), **(node.runtime or {})}
        # 没有磁盘/镜像的"空模板"（从左侧栏拖入还没导入）：直接给可操作的提示
        if not (cfg.get("disk_file") or cfg.get("iso") or cfg.get("vmx") or cfg.get("vmx_source")):
            msg = ("这台虚拟机还没有磁盘：它只是模板卡。请到 设置 → 虚拟机 → 导入 "
                   "把 VMware/VirtualBox 的磁盘导进来（导入后左侧栏会出现对应设备，"
                   "拖进来就能启动），或给它挂个系统 ISO 从零安装")
            node.runtime = {**node.runtime, "status": "error", "error": msg}
            _store().save(topo)
            raise HTTPException(status_code=400, detail=msg)
        engine = _vm_engine(cfg)
        if engine == "vmware":
            # vmrun start 会阻塞到 VM 开机完成（最长 3 分钟）：同步跑的话前端一直
            # 卡在「启动中」毫无反馈（用户听到开机音效了画布还没变）。改成后台线程
            # 启动，POST 立即返回 starting，轮询 sync 会在 VM 真起来后更新为 running。
            node.runtime = {**node.runtime, "status": "starting", "error": "",
                            "note": "VMware 启动中（约 1-2 分钟）"}
            _store().save(topo)
            threading.Thread(target=_vm_start_bg, args=(topo.id, node.id), daemon=True).start()
            return {"node_id": node.id, "label": node.label, **node.runtime}
        # 给 QEMU 虚拟机接沙盘二层网络：管理口 + 业务口各一块网卡（qemu-bridge-helper
        # 接 docker bridge），再为每块网卡起 dnsmasq DHCP，Windows 开机自动拿同网段 IP。
        # 接网失败不阻断启动（退回 user NAT 兜底，至少能出外网）。
        _nics: list = []
        _routes: list = []
        try:
            from . import linknet
            _nics = linknet.vm_nics(topo, node)
            _routes = linknet.simple_host_routes(topo, node.id)   # 跨线路由（去其它网段走路由器）
            linknet.ensure_vm_dhcp(topo, node, _nics, _routes)
            cfg = {**cfg, "nics": _nics}
        except Exception:      # noqa: BLE001 - 接网失败退回 NAT
            cfg = {**cfg, "nics": []}
        try:
            st = qemu.start(topo.id, node.id, cfg)
        except qemu.QemuError as e:
            # 必须展开保留 disk_file/vmx_source 等导入信息：整体覆盖会把这些全丢掉，
            # 之后每次启动都变成"没有磁盘文件"
            node.runtime = {**node.runtime, "status": "error", "error": str(e)}
            _store().save(topo)
            raise HTTPException(status_code=400, detail=str(e))
        # 注意用展开保留 disk_file/disk_format/controller/snapshot 等导入信息，
        # 否则下次启动就拿不到外部磁盘，QEMU 会自己造一个空 qcow2。
        # ip 填管理口实际 IP、interfaces 填业务口 IP，画布/右侧栏显示真实地址（不再是 127.0.0.1）
        _vm_ip = _nics[0]["ip"] if _nics else "127.0.0.1"
        _vm_ifaces = [{"name": f"eth{i + 1}", "ip": n["ip"], "subnet": n.get("subnet", ""),
                       "gw": n["gw"]} for i, n in enumerate(_nics[1:])]
        node.runtime = {**node.runtime,
                        "status": "running", "vnc_addr": st.get("vnc_addr", ""),
                        "vnc_port": st.get("vnc_port"), "pid": st.get("pid"),
                        "container": "", "ip": _vm_ip, "interfaces": _vm_ifaces, "error": "",
                        # 记下这次启动下发过的跨线路由（连线变了拿它对比，判断要不要刷新虚拟机）
                        "vm_routes": [[c, g] for c, g in _routes]}
        _store().save(topo)
        return {"node_id": node.id, "label": node.label, **node.runtime}
    # 网络设备（路由器 / 防火墙 / 安全设备）不是普通容器：要双网卡 + 开转发 + 下发 ACL
    if node.type in routing.GATEWAY_TYPES:
        try:
            st = routing.start_gateway(
                topo, node,
                dev.get("image") or (node.config or {}).get("image") or "alpine:3.20",
                dev.get("command"),
                dev.get("volumes"),
            )
        except DriverError as e:
            node.runtime = {"status": "error", "error": str(e)}
            _store().save(topo)
            raise HTTPException(status_code=400, detail=str(e))
        node.runtime = {
            "status": "running",
            "container": st["container"],
            "ip": st["ip"],
            "ports": st["ports"],
            "segments": st["segments"],
            "interfaces": st.get("interfaces") or [],
            "summary": st.get("summary", ""),
            "error": "",
        }
        _store().save(topo)
        events.push(topo.id, "net.start", f"网关设备「{node.label}」已启动（{st.get('summary','')}）", "ok")
        return {"node_id": node.id, "label": node.label, **node.runtime}

    runtime = _start_node(topo, node, pull=pull)
    _store().save(topo)
    if runtime.get("status") == "running":
        events.push(topo.id, "node.start", f"启动「{node.label}」", "ok")
    elif runtime.get("error"):
        events.push(topo.id, "node.start", f"「{node.label}」启动失败：{str(runtime.get('error'))[:80]}", "error")
    _apply_simple_routes(topo)   # 设备启停后普通模式路由重算
    return {"node_id": node.id, "label": node.label, **runtime}


@router.post("/topologies/{topology_id}/nodes/{node_id}/stop")
def stop_node(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    dev = BY_TYPE.get(node.type) or {}
    if dev.get("runtime") == "vm":
        try:
            if _vm_engine({**(node.config or {}), **(node.runtime or {})}) == "vmware":
                vmware.stop(topo.id, node.id)
                rdpbridge.stop(node.id)   # RDP 桥进程（Xvfb/xfreerdp/x11vnc）
            else:
                qemu.stop(topo.id, node.id)
        except (qemu.QemuError, vmware.VmwareError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        node.runtime = {**node.runtime, "status": "stopped", "container": "", "ip": "", "error": ""}
        _store().save(topo)
        return {"node_id": node.id, "label": node.label, **node.runtime}
    try:
        st = driver.stop(topo.id, node.id)
        node.runtime = {**node.runtime, "status": st.status, "container": st.container,
                        "ip": "", "error": ""}
        events.push(topo.id, "node.stop", f"停止「{node.label}」", "info")
    except DriverError as e:
        node.runtime = {**node.runtime, "status": "error", "error": str(e)}
        events.push(topo.id, "node.stop", f"「{node.label}」停止失败：{str(e)[:80]}", "error")
    _store().save(topo)
    return {"node_id": node.id, "label": node.label, **node.runtime}


@router.post("/topologies/{topology_id}/nodes/{node_id}/console")
def console_exec(topology_id: str, node_id: str, body: ConsoleReq) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if node.runtime.get("status") != "running":
        raise HTTPException(status_code=400, detail="节点没在运行，先启动再进控制台")
    try:
        res = driver.exec_command(topo.id, node.id, body.cmd)
    except DriverError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return res


@router.post("/topologies/{topology_id}/nodes/{node_id}/exec/stream")
def exec_stream(topology_id: str, node_id: str, body: ConsoleReq):
    """SSH 式流式执行：边跑边吐输出（ping / tail -f 这类长命令能实时看到）。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if (node.runtime or {}).get("status") != "running":
        raise HTTPException(status_code=400, detail="节点没在运行，先启动再进控制台")

    def gen():
        try:
            for chunk in driver.exec_stream(topo.id, node_id, body.cmd):
                yield chunk
        except DriverError as e:
            yield "\x00ERR:" + str(e) + "\n"
        except Exception as e:                      # noqa: BLE001 - 流里不能抛给框架
            yield "\x00ERR:内部错误：" + str(e) + "\n"

    return StreamingResponse(
        gen(),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ---- 桌面终端：镜像自带 noVNC，右键「桌面」直接看 ----


@router.get("/topologies/{topology_id}/nodes/{node_id}/vnc")
def node_vnc(topology_id: str, node_id: str) -> dict:
    """前端 openVncWindow 拿密码用的别名（它 fetch 的是 /vnc，不是 /desktop）。"""
    return node_desktop(topology_id, node_id)


@router.post("/topologies/{topology_id}/nodes/{node_id}/desktop-open")
def node_desktop_open(topology_id: str, node_id: str) -> dict:
    """VMware 引擎的虚拟机桌面走 RDP→VNC 桥（与 QEMU 同一条 noVNC 画布链路）。
    桥没就绪时给出原因；就绪时前端直接开 RFB 画布。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    rt = node.runtime or {}
    if rt.get("engine") != "vmware":
        return {"ok": True, "msg": "这个设备有浏览器桌面，直接点「桌面」"}
    if rt.get("status") != "running":
        return {"ok": False, "msg": "虚拟机没在运行，先启动"}
    if rdpbridge.alive(node_id):
        return {"ok": True, "msg": "RDP 桥已就绪"}
    return {"ok": False, "msg": "RDP 桥还没就绪：等虚拟机完全开机（约 1-2 分钟）后自动重试，或确认 Windows 的 3389 已开放"}


@router.get("/topologies/{topology_id}/nodes/{node_id}/desktop")
def node_desktop(topology_id: str, node_id: str) -> dict:
    """带桌面的设备（devices.py 里带 vnc 字段）返回 noVNC 地址。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    dev = BY_TYPE.get(node.type) or {}
    rt = node.runtime or {}
    if dev.get("runtime") == "vm":
        if rt.get("status") != "running" or not rt.get("vnc_addr"):
            raise HTTPException(status_code=400, detail="虚拟机没在运行，先启动")
        return {"node": node.id, "label": node.label, "vnc_addr": rt.get("vnc_addr"),
                "protocol": "vnc", "mode": "vm",
                "engine": rt.get("engine") or "qemu",
                # VMware VNC 有密码（RFB security type 2）：runtime 没存就直接按节点 id 算；
                # QEMU 的 VNC 无密码（RFB security type 1），前端必须拿空串，否则 noVNC 会拿密码去
                # 做 VNC auth，和无密码的 QEMU 握手失败。
                "password": (rt.get("vnc_password") if rt.get("engine") == "vmware" else "")
                or (vmware.vnc_password_for(node.id) if rt.get("engine") == "vmware" else ""),
                "note": "虚拟机 VNC，走 /api/ws/vnc 桥"}
    port = dev.get("vnc")
    # 自定义容器（镜像搜索加的）：镜像名带 desktop/kali/vnc/xfce 的，默认也走 6080 的 noVNC
    if not port and node.type == "custom-image":
        img = ((node.config or {}).get("image") or "").lower()
        if any(k in img for k in ("desktop", "kali", "vnc", "xfce", "novnc")):
            port = 6080
    if not port:
        raise HTTPException(status_code=400, detail="这个设备没有图形桌面（用控制台）")
    if rt.get("status") != "running" or not rt.get("ip"):
        raise HTTPException(status_code=400, detail="节点没在运行，先启动")
    url = f"http://{rt['ip']}:{port}/vnc.html?autoconnect=1&resize=scale&reconnect=1&path=websockify"
    return {"node": node.id, "label": node.label, "ip": rt["ip"], "port": port, "url": url,
            "protocol": "vnc", "note": "镜像内置 Xvfb + x11vnc + noVNC"}


@router.post("/topologies/{topology_id}/nodes/{node_id}/guest-terminal")
def node_guest_terminal(topology_id: str, node_id: str) -> dict:
    """虚拟机的「控制终端」：用虚拟键盘在虚拟机画面里弹出终端窗口（不用账号、不用装 ssh）。

    配合前端的 noVNC「桌面」画面使用：Windows 弹出 cmd、其它系统弹终端。
    """
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    rt = node.runtime or {}
    if rt.get("status") != "running":
        raise HTTPException(status_code=400, detail="虚拟机没在运行，先启动")
    if (rt.get("engine") or "qemu") == "vmware":
        raise HTTPException(status_code=400,
                            detail="VMware 引擎没有虚拟键盘通道：用「桌面」看画面，或填 SSH 账号用终端")
    try:
        return qemu.guest_open_terminal(topo.id, node.id, windows=_vm_is_windows(node))
    except qemu.QemuError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---- M5：连线代理中继（到宿主 Burp） ----

class ProxyReq(BaseModel):
    target: str = "127.0.0.1:8080"


def _link_containers(topo, link) -> tuple[list[str], list[str], str]:
    a = _find_node(topo, link.source)
    b = _find_node(topo, link.target)
    containers = [c for c in ((a.runtime or {}).get("container"), (b.runtime or {}).get("container")) if c]
    labels = [n.label for n in (a, b)]
    # v2 引擎：连线是独立 bridge 网段 10.66.{octet}.{(n-1)*8}/29，
    # 宿主机在该网段 .1。旧版 network_for 的网段（v1）容器根本不在上面，
    # 用它做中继地址容器连不上（Burp 抓不到流量的根因）。
    gateway = linknet.subnet_gw(linknet.plan_for(topo, link).subnet)
    return containers, labels, gateway


@router.post("/topologies/{topology_id}/links/{link_id}/proxy")
def start_link_proxy(topology_id: str, link_id: str, body: ProxyReq) -> dict:
    topo = _get_or_404(topology_id)
    link = next((l for l in topo.links if l.id == link_id), None)
    if link is None:
        raise HTTPException(status_code=404, detail="连线不存在")
    containers, labels, gateway = _link_containers(topo, link)
    if not containers:
        raise HTTPException(status_code=400, detail="两端节点都要先启动")
    try:
        res = proxyrelay.start(link.id, gateway, containers, body.target)
    except (proxyrelay.ProxyError, linktools.LinkToolError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    res["labels"] = labels
    return res


@router.delete("/topologies/{topology_id}/links/{link_id}/proxy")
def stop_link_proxy(topology_id: str, link_id: str) -> dict:
    topo = _get_or_404(topology_id)
    link = next((l for l in topo.links if l.id == link_id), None)
    if link is None:
        raise HTTPException(status_code=404, detail="连线不存在")
    containers, _labels, _gw = _link_containers(topo, link)
    return proxyrelay.stop(link.id, containers)


@router.get("/topologies/{topology_id}/links/{link_id}/proxy")
def link_proxy_status(topology_id: str, link_id: str) -> dict:
    _get_or_404(topology_id)
    return proxyrelay.status(link_id)


@router.get("/system/qemu")
def qemu_health() -> dict:
    ok, msg = qemu.available()
    return {"available": ok, "message": msg}


# ---- M4：克隆 / 快照 / 模板 ----

class SnapshotReq(BaseModel):
    name: str = ""


class TemplateReq(BaseModel):
    name: str = ""


@router.post("/topologies/{topology_id}/nodes/{node_id}/clone", status_code=status.HTTP_201_CREATED)
def clone_node(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    src = _find_node(topo, node_id)
    try:
        copy = m4.clone_node(topo, src)
    except m4.M4Error as e:
        raise HTTPException(status_code=400, detail=str(e))
    topo.nodes.append(copy)
    _store().save(topo)
    return {"node": copy.model_dump(), "from": src.id}


@router.post("/topologies/{topology_id}/snapshots", status_code=status.HTTP_201_CREATED)
def create_snapshot(topology_id: str, body: SnapshotReq) -> dict:
    topo = _get_or_404(topology_id)
    try:
        return m4.create_snapshot(topo, body.name)
    except m4.M4Error as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/topologies/{topology_id}/snapshots")
def list_snapshots(topology_id: str) -> dict:
    _get_or_404(topology_id)
    return {"items": m4.list_snapshots(topology_id)}


@router.post("/topologies/{topology_id}/snapshots/{snapshot_id}/restore")
def restore_snapshot(topology_id: str, snapshot_id: str) -> dict:
    topo = _get_or_404(topology_id)
    try:
        results = m4.restore_snapshot(topo, snapshot_id)
    except m4.M4Error as e:
        raise HTTPException(status_code=404, detail=str(e))
    _store().save(topo)
    return {"restored": results}


@router.delete("/topologies/{topology_id}/snapshots/{snapshot_id}")
def delete_snapshot(topology_id: str, snapshot_id: str) -> dict:
    _get_or_404(topology_id)
    try:
        m4.delete_snapshot(topology_id, snapshot_id)
    except m4.M4Error as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"deleted": snapshot_id}


@router.post("/topologies/{topology_id}/templates", status_code=status.HTTP_201_CREATED)
def save_template(topology_id: str, body: TemplateReq) -> dict:
    topo = _get_or_404(topology_id)
    return m4.save_as_template(topo, body.name)


@router.get("/templates")
def list_templates() -> dict:
    return {"items": m4.list_templates()}


@router.delete("/templates/{template_id}")
def delete_template(template_id: str) -> dict:
    try:
        m4.delete_template(template_id)
    except m4.M4Error as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"deleted": template_id}


@router.post("/topologies/from-template/{template_id}", status_code=status.HTTP_201_CREATED)
def topology_from_template(template_id: str, body: TemplateReq) -> Topology:
    try:
        tpl = m4.read_template(template_id)
    except m4.M4Error as e:
        raise HTTPException(status_code=404, detail=str(e))
    nodes: list[Node] = []
    for item in tpl.get("nodes") or []:
        nodes.append(Node(
            type=item.get("type") or "ubuntu-server",
            label=item.get("label") or item.get("type") or "node",
            x=item.get("x") or 0, y=item.get("y") or 0,
            image=item.get("image"), config=item.get("config") or {},
        ))
    links: list[Link] = []
    for l in tpl.get("links") or []:
        i, j = l.get("source_index"), l.get("target_index")
        if i is None or j is None or i >= len(nodes) or j >= len(nodes):
            continue
        links.append(Link(source=nodes[i].id, target=nodes[j].id,
                          state=l.get("state") or "up"))
    topo = Topology(name=body.name or tpl.get("name") or "来自模板",
                    nodes=nodes, links=links, isolation=bool(tpl.get("isolation")))
    return _store().save(topo)


# ---- VNC 的 WebSocket 桥：浏览器 noVNC RFB ←→ 容器 5900 ----

@router.get("/topologies/{topology_id}/events")
def list_events(topology_id: str, limit: int = 80) -> dict:
    """最近发生的事（启动/停止/ACL 变更/连线变化…），最新的在前。"""
    _get_or_404(topology_id)
    return {"events": events.recent(topology_id, limit)}


@router.delete("/topologies/{topology_id}/events")
def clear_events(topology_id: str) -> dict:
    _get_or_404(topology_id)
    events.clear(topology_id)
    return {"cleared": True}


@router.get("/topologies/{topology_id}/matrix")
def segment_matrix(topology_id: str) -> dict:
    """段间连通矩阵：横竖都是网段，格子标"通/不通 + 经过哪台设备"。

    判断方式：两个段之间必有且只有一台网关设备（它两头挂），
    看那台设备的 ACL 里有没有覆盖这两段的 allow 规则；
    没有就看它的默认动作（allow 则通，deny 则不通）。
    """
    topo = _get_or_404(topology_id)
    segs = list(routing.segments(topo).values())
    cells: list[dict] = []
    for src in segs:
        for dst in segs:
            if src.name == dst.name:
                cells.append({"from": src.name, "to": dst.name, "state": "self",
                              "via": "", "label": "同段"})
                continue
            via = None
            for node in topo.nodes:
                if node.type not in routing.GATEWAY_TYPES:
                    continue
                plan = routing.gateway_plan(topo, node)
                names = {p.get("segment") for p in plan.ports}
                if src.name in names and dst.name in names:
                    via = (node, plan)
                    break
            if via is None:
                cells.append({"from": src.name, "to": dst.name, "state": "none",
                              "via": "", "label": "无路径"})
                continue
            node, plan = via
            # 找一条覆盖 src->dst 的 allow 规则
            ok_rule = False
            for rule in plan.acl:
                if str(rule.get("action", "")).lower() not in ("allow", "accept", "permit", "pass"):
                    continue
                r_src = str(rule.get("src") or "any")
                r_dst = str(rule.get("dst") or "any")
                if r_src in ("any", src.cidr) and r_dst in ("any", dst.cidr):
                    ok_rule = True
                    break
            state = "allow" if (ok_rule or plan.default_action == "allow") else "deny"
            cells.append({
                "from": src.name, "to": dst.name, "state": state,
                "via": node.label or node.type,
                "label": ("通" if state == "allow" else "不通"),
            })
    return {
        "topology_id": topo.id,
        "segments": [{"name": s.name, "cidr": s.cidr} for s in segs],
        "cells": cells,
    }


@router.get("/topologies/{topology_id}/nodes/{node_id}/rules")
def get_ips_rules(topology_id: str, node_id: str) -> dict:
    """读 IPS/Suricata 的规则文件（前端编辑用）。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if node.type not in ("suricata", "ips", "ids"):
        raise HTTPException(status_code=400, detail=f"{node.type} 不是 IPS 设备，没有规则文件")
    path = RULES_PATH
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"读规则失败: {e}")
    return {"node_id": node.id, "path": str(path), "rules": content}


class RulesBody(BaseModel):
    rules: str


@router.post("/topologies/{topology_id}/nodes/{node_id}/rules")
def set_ips_rules(topology_id: str, node_id: str, body: RulesBody) -> dict:
    """写 IPS 规则文件，并重启该 Suricata 容器让规则生效。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if node.type not in ("suricata", "ips", "ids"):
        raise HTTPException(status_code=400, detail=f"{node.type} 不是 IPS 设备，没有规则文件")
    try:
        RULES_PATH.write_text(body.rules, encoding="utf-8")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"写规则失败: {e}")
    result = {"saved": True, "path": str(RULES_PATH), "restarted": False}
    rt = node.runtime or {}
    if rt.get("status") == "running" and rt.get("container"):
        try:
            driver.restart_container(rt["container"])
            result["restarted"] = True
            events.push(topo.id, "acl", f"「{node.label}」IPS 规则已更新并重载", "ok")
        except Exception as e:                      # noqa: BLE001
            result["restart_error"] = str(e)
    return result


class ModeBody(BaseModel):
    mode: str   # simple（普通：连线即互通）| expert（专家：自己配）


@router.post("/topologies/{topology_id}/nodes/{node_id}/mode")
def set_node_mode(topology_id: str, node_id: str, body: ModeBody) -> dict:
    """切换网络设备的 普通/专家 模式。普通模式自动配路由+放行，连线即互通。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if node.type not in routing.NETCLI_TYPES:
        raise HTTPException(status_code=400, detail=f"{node.type} 不是网络设备（路由器/交换机/防火墙），没有模式切换")
    if body.mode not in ("simple", "expert"):
        raise HTTPException(status_code=400, detail="mode 只能是 simple 或 expert")
    result = routing.set_simple_mode(topo, node, body.mode == "simple")
    _store().save(topo)
    _apply_simple_routes(topo)      # 模式变了 → 拓扑级普通模式路由重算
    result["node_id"] = node.id
    events.push(topo.id, "acl", f"「{node.label}」已切换为{'普通' if body.mode == 'simple' else '专家'}模式", "ok")
    return result


@router.get("/topologies/{topology_id}/security")
def security_overview(topology_id: str) -> dict:
    """安全态势：每台网关设备的规则数、默认动作、实际拦/放了多少包。

    计数直接读各容器 FORWARD 链的 counter（iptables -L -n -v），
    所以是"真拦了多少"，不是估算。
    """
    topo = _get_or_404(topology_id)
    devices: list[dict] = []
    total_dropped = total_allowed = 0
    for node in topo.nodes:
        if node.type not in routing.GATEWAY_TYPES:
            continue
        rt = node.runtime or {}
        plan = routing.gateway_plan(topo, node)
        running = rt.get("status") == "running"
        stats = routing.read_counters(topo, node) if running else {"dropped": 0, "allowed": 0, "rows": []}
        item = {
            "node_id": node.id,
            "label": node.label or node.type,
            "type": node.type,
            "status": rt.get("status", "stopped"),
            "running": running,
            "rules": len(plan.acl),
            "default_action": plan.default_action,
            "ports": plan.ports,
            "dropped": stats.get("dropped", 0),
            "allowed": stats.get("allowed", 0),
            "rows": stats.get("rows", []),
            "error": stats.get("error", ""),
        }
        devices.append(item)
        total_dropped += item["dropped"]
        total_allowed += item["allowed"]
    return {
        "topology_id": topo.id,
        "isolation": bool(getattr(topo, "isolation", False)),
        "total_dropped": total_dropped,
        "total_allowed": total_allowed,
        "devices": devices,
    }


@router.get("/topologies/{topology_id}/segments")
def list_segments(topology_id: str) -> dict:
    """这个拓扑用到的所有网段（main + 每个网关设备的下游段）。"""
    topo = _get_or_404(topology_id)
    segs = routing.segments(topo)
    return {"segments": [s.as_dict() for s in segs.values()]}


@router.get("/topologies/{topology_id}/nodes/{node_id}/acl")
def get_acl(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    plan = routing.gateway_plan(topo, node)
    live = routing.read_acl_state(topo, node) if (node.runtime or {}).get("status") == "running" else {}
    return {
        "node_id": node.id,
        "ports": plan.ports,
        "acl": plan.acl,
        "default_action": plan.default_action,
        "live_rules": live.get("raw", ""),
    }


class AclBody(BaseModel):
    acl: list[dict] = []
    default_action: str | None = None
    ports: list[dict] | None = None


@router.post("/topologies/{topology_id}/nodes/{node_id}/acl")
def set_acl(topology_id: str, node_id: str, body: AclBody) -> dict:
    """改 ACL / 默认动作 / 端口。运行中的设备会立刻重下发规则。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    if node.type not in routing.GATEWAY_TYPES:
        raise HTTPException(status_code=400, detail=f"{node.type} 不是网络设备，没有 ACL")
    cfg = dict(node.config or {})
    cfg["acl"] = body.acl or []
    if body.default_action:
        cfg["default_action"] = body.default_action
    if body.ports is not None:
        cfg["ports"] = body.ports
    node.config = cfg
    _store().save(topo)
    result = {"saved": True, "rules": len(cfg["acl"])}
    if (node.runtime or {}).get("status") == "running":
        try:
            result.update(routing.apply_acl(topo, node))
        except Exception as e:                       # noqa: BLE001
            result["apply_error"] = str(e)
    lvl = "ok" if result.get("ok", True) else "error"
    events.push(topo.id, "acl", f"「{node.label}」策略更新：{len(cfg['acl'])} 条规则，默认{('放行' if cfg.get('default_action') == 'allow' else '拒绝')}", lvl)
    return result


@router.websocket("/ws/term/{topology_id}/{node_id}")
async def ws_term(websocket: WebSocket, topology_id: str, node_id: str) -> None:
    """真实终端：docker exec -it 的 PTY 直通到浏览器里的 xterm.js。

    之前那套是"发一条命令 → 收一段流"的伪终端：没有提示符、不能跑交互式命令、
    方向键和 Ctrl-C 都不行。这里直接开 PTY（pty.openpty + docker exec -it），
    双向转发字节流，前端用 xterm.js 渲染，和 SSH 体验一致。
    """
    import asyncio
    import fcntl
    import pty
    import struct
    import termios

    subs = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol=subs[0] if subs else None)

    try:
        topo = _get_or_404(topology_id)
        node = _find_node(topo, node_id)
    except HTTPException as e:
        await websocket.close(code=1008, reason=str(e.detail))
        return

    rt = node.runtime or {}
    container = rt.get("container")
    cfg = node.config or {}
    is_vm = not container
    style = websocket.query_params.get("style", "huawei")   # 前端设置里的 CLI 风格

    if rt.get("status") != "running" or (is_vm and not cfg.get("ssh_user")):
        await websocket.close(
            code=1008,
            reason="虚拟机没在运行，或者没配 SSH 账号（右键属性里填，Windows 需先装 OpenSSH Server）"
            if is_vm else "节点没在运行，先右键启动",
        )
        return

    master_fd, slave_fd = pty.openpty()
    # 初始窗口大小，前端连上后会按实际终端尺寸再 resize
    try:
        fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    except OSError:
        pass

    if is_vm:
        # 虚拟机没有 docker 容器，只能走 ssh。Windows 需要先启用 OpenSSH Server。
        # 目标地址：QEMU 接了沙盘二层（有管理口/业务口 IP）之后没有 hostfwd 端口转发了，
        # 直接连虚拟机自己的管理口 IP；旧 user-NAT 模式下 IP 还是 127.0.0.1，
        # 才走 hostfwd 端口（VNC 端口 + 200 → 22）。端口可用 config.ssh_port 覆盖。
        ssh_user = str(cfg.get("ssh_user"))
        ssh_pass = str(cfg.get("ssh_pass") or "")
        vm_ip = str(rt.get("ip") or "")
        ssh_host = str(cfg.get("ssh_host") or "")
        if not ssh_host:
            ssh_host = vm_ip if (vm_ip and vm_ip != "127.0.0.1") else "127.0.0.1"
        if cfg.get("ssh_port"):
            ssh_port = int(cfg.get("ssh_port"))
        elif ssh_host == "127.0.0.1":
            ssh_port = int((rt.get("vnc_port") or rt.get("port") or 0) + 200)
        else:
            ssh_port = 22
        base = ["ssh", "-tt", "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=8",
                "-o", "PubkeyAuthentication=no", "-p", str(ssh_port),
                f"{ssh_user}@{ssh_host}"]
        shell_cmd = (["sshpass", "-p", ssh_pass, *base] if ssh_pass else base)
    else:
        if node.type in routing.NETCLI_TYPES:
            # 网络设备（路由器/交换机/防火墙）打开的是设备 CLI，不是 Linux shell
            hostname = node.label or node.type
            if style == "cisco":
                # 思科 IOS 风格：FRR 的 vtysh（原生思科语法，配置进真实路由守护进程）
                shell_cmd = ["docker", "exec", "-it", container, "vtysh"]
            else:
                # 华为 VRP 风格：netcli.py（翻译到 FRR / ip 命令，真生效）
                shell_cmd = ["docker", "exec", "-it", "-e", f"NETDEV_HOSTNAME={hostname}",
                             container, "python3", "/netcli.py"]
        else:
            shell_cmd = ["docker", "exec", "-it", container, "sh", "-lc",
                         "if command -v bash >/dev/null 2>&1; then exec bash; else exec sh; fi"]
    proc = subprocess.Popen(
        shell_cmd,
        stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
        preexec_fn=os.setsid, close_fds=True, env={**os.environ, "TERM": "xterm-256color"},
    )
    os.close(slave_fd)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes] = asyncio.Queue()

    def _read_master() -> None:
        while True:
            try:
                data = os.read(master_fd, 65536)
            except OSError:
                data = b""
            loop.call_soon_threadsafe(queue.put_nowait, data)
            if not data:
                return

    threading.Thread(target=_read_master, daemon=True).start()

    async def master_to_ws() -> None:
        while True:
            data = await queue.get()
            if not data:
                return
            await websocket.send_bytes(data)

    async def ws_to_master() -> None:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes"):
                os.write(master_fd, msg["bytes"])
            elif msg.get("text"):
                txt = msg["text"]
                # 控制消息（resize）用 JSON 文本传，其余当普通按键
                if txt.startswith("{") and "resize" in txt:
                    try:
                        info = json.loads(txt)
                        fcntl.ioctl(master_fd, termios.TIOCSWINSZ,
                                    struct.pack("HHHH", int(info.get("rows", 30)),
                                                int(info.get("cols", 100)), 0, 0))
                        proc.send_signal(28)   # SIGWINCH，让 shell 重画
                    except (ValueError, OSError):
                        pass
                else:
                    os.write(master_fd, txt.encode("utf-8", "replace"))

    try:
        await asyncio.gather(master_to_ws(), ws_to_master())
    except (RuntimeError, OSError, WebSocketDisconnect):
        pass
    finally:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        try:
            await websocket.close()
        except RuntimeError:
            pass


@router.websocket("/ws/vnc/{topology_id}/{node_id}")
async def ws_vnc(websocket: WebSocket, topology_id: str, node_id: str) -> None:
    """把 noVNC 的 RFB 字节流在浏览器和容器 5900 之间双向搬运。

    前端不再 iframe 嵌 vnc.html，而是自己 new RFB(canvas, ws://.../ws/vnc/{tid}/{nid})，
    所以容器里那套 websockify 就用不上了（保留也不影响）。
    """
    import asyncio

    subs = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol=subs[0] if subs else None)

    try:
        topo = _get_or_404(topology_id)
        node = _find_node(topo, node_id)
    except HTTPException as e:
        await websocket.close(code=1008, reason=str(e.detail))
        return

    rt = node.runtime or {}
    if rt.get("status") != "running":
        await websocket.close(code=1008, reason="节点没在运行")
        return
    vnc_addr = rt.get("vnc_addr")
    if vnc_addr and ":" in vnc_addr:
        host, _, p = vnc_addr.partition(":")
        target_host, target_port = host, int(p)
    else:
        target_host, target_port = rt.get("ip") or "", 5900
    if not target_host:
        await websocket.close(code=1008, reason="节点没有可连的地址")
        return

    try:
        reader, writer = await asyncio.open_connection(target_host, target_port)
    except OSError as e:
        await websocket.close(code=1011, reason=f"连不上容器 VNC 端口：{e}")
        return

    async def ws_to_tcp() -> None:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                return
            data = msg.get("bytes")
            if data:
                writer.write(data)
                await writer.drain()

    async def tcp_to_ws() -> None:
        while True:
            data = await reader.read(65536)
            if not data:
                return
            await websocket.send_bytes(data)

    t1 = asyncio.create_task(ws_to_tcp())
    t2 = asyncio.create_task(tcp_to_ws())
    try:
        await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (t1, t2):
            t.cancel()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:              # noqa: BLE001
            pass


# ---- 网络隔离 ----
# v2 真二层引擎下：每根连线是独立二层域，没连线的设备天生不通，
# iptables 白名单这套模拟已退役。接口保留，返回 v2 说明。

class IsolationReq(BaseModel):
    enabled: bool = True


@router.post("/topologies/{topology_id}/isolation")
def set_isolation(topology_id: str, body: IsolationReq) -> dict:
    topo = _get_or_404(topology_id)
    topo.isolation = body.enabled
    _store().save(topo)
    return {
        "enabled": body.enabled,
        "applied": 0,
        "total": 0,
        "nodes": [],
        "note": "v2 真二层引擎：连线即真实二层域，天然隔离，不需要 iptables 白名单",
    }


@router.get("/topologies/{topology_id}/isolation")
def get_isolation(topology_id: str) -> dict:
    topo = _get_or_404(topology_id)
    plan = []
    for node in topo.nodes:
        rt = node.runtime or {}
        if rt.get("status") != "running":
            continue
        plan.append({"label": node.label, "ip": rt.get("ip"),
                     "peers": [i.get("ip", "") for i in rt.get("interfaces") or []]})
    return {"enabled": topo.isolation, "subnet": "", "nodes": plan,
            "note": "v2 真二层引擎：白名单由真实连线决定"}


# ---- 一键断网/联网（全局外网开关） ----
# 断网 = 所有节点管理口（10.88.x.x）不能出外网，但业务口（10.66.x.x）画布内互通保留。

class OfflineReq(BaseModel):
    enabled: bool = True


@router.post("/offline")
def set_offline_api(body: OfflineReq) -> dict:
    return linknet.set_offline(body.enabled)


@router.get("/offline")
def get_offline_api() -> dict:
    # 查宿主机 FORWARD 链是否挂了 SHAPAN-OFFLINE 跳转（通过工具容器）
    from . import linktools
    try:
        p = linktools._tb(["sh", "-c",
                           f"iptables -C FORWARD -j {linknet.OFFLINE_CHAIN} 2>/dev/null && echo on || echo off"],
                          timeout=20, check=False)
        enabled = (p.stdout or "").strip() == "on"
    except Exception:      # noqa: BLE001
        enabled = False
    return {"enabled": enabled}


# ---- VNC 桌面（按需，右键启动） ----

@router.get("/topologies/{topology_id}/nodes/{node_id}/vnc")
def vnc_status(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    st = vnc.state_of(node.id)
    rt = node.runtime or {}
    # VMware 的 VNC 有密码（RFB security type 2），前端拿它喂给 noVNC；
    # 容器里的 x11vnc 是 -nopw，返回空串
    password = ""
    if rt.get("engine") == "vmware":
        password = rt.get("vnc_password") or vmware.vnc_password_for(node.id)
    st.update({
        "node": node.id,
        "label": node.label,
        "engine": rt.get("engine") or "container",
        "password": password,
        "running": rt.get("status") == "running",
        "url": f"http://<host>:{st['port']}/vnc.html?autoconnect=1&resize=scale&reconnect=1",
    })
    return st


@router.post("/topologies/{topology_id}/nodes/{node_id}/vnc/start")
def vnc_start(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    rt = node.runtime or {}
    if rt.get("status") != "running" or not rt.get("container"):
        raise HTTPException(status_code=400, detail="节点要先启动才能开桌面")
    return vnc.start(node.id, rt["container"], rt.get("ip") or "")


@router.post("/topologies/{topology_id}/nodes/{node_id}/vnc/stop")
def vnc_stop(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    rt = node.runtime or {}
    return vnc.stop(node.id, rt.get("container"))


@router.post("/topologies/{topology_id}/nodes/{node_id}/exec/kill")
def kill_node_exec(topology_id: str, node_id: str) -> dict:
    """中断该容器里正在跑的控制台命令（ping 这类长命令不要留在容器里）。"""
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    rt = node.runtime or {}
    if not rt.get("container"):
        raise HTTPException(status_code=400, detail="节点没在运行")
    script = (
        'for f in /tmp/.shapan-exec-*.pid; do '
        '[ -f "$f" ] || continue; P=$(cat "$f" 2>/dev/null); '
        'if [ -n "$P" ]; then pkill -P "$P" 2>/dev/null; kill -9 "$P" 2>/dev/null; fi; '
        'rm -f "$f"; done; true'
    )
    try:
        driver._run(["exec", rt["container"], "sh", "-c", script], timeout=15)
    except DriverError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"killed": True, "node": node.id}


def _gateway_of(subnet: str) -> str:
    ip = subnet.split("/")[0]
    parts = ip.split(".")
    return ".".join(parts[:3]) + ".1" if len(parts) == 4 else ""


@router.get("/topologies/{topology_id}/network")
def topology_network(topology_id: str) -> dict:
    topo = _get_or_404(topology_id)
    name, subnet = network_for(topo.id)
    gateway = _gateway_of(subnet)
    return {"name": name, "subnet": subnet, "gateway": gateway,
            "exists": driver.network_exists(topo.id)}


# 资源占位：按分类给默认 CPU/内存（容器本身不设 limit）
RESOURCE_DEFAULTS = {
    "攻击机": (2, 2048),
    "靶机": (1, 1024),
    "主机": (1, 1024),
    "网络设备": (1, 256),
    "安全设备": (2, 2048),
}


@router.get("/topologies/{topology_id}/nodes/{node_id}/detail")
def node_detail(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    dev = BY_TYPE.get(node.type, {})
    rt = node.runtime or {}
    cfg = node.config or {}
    cpu, mem = RESOURCE_DEFAULTS.get(dev.get("category", ""), (1, 512))
    cpu = cfg.get("cpu") or cpu
    mem = cfg.get("memory_mb") or mem
    state = driver.state(driver.container_name(topo.id, node.id)) if rt.get("container") else None
    # v2：IP 分清业务口（画布连线，可互通）与管理口（独享网段，外网出口，互通不了）
    ifaces = rt.get("interfaces") or []
    bus_ips = [str(i.get("ip", "")) for i in ifaces if i.get("ip")]
    bus_nets = [str(i.get("subnet", "")) for i in ifaces if i.get("subnet")]
    bus_gws = [str(i.get("gw", "")) for i in ifaces if i.get("gw")]
    mgmt_ip = str(rt.get("ip") or "")
    return {
        "id": node.id,
        "label": node.label,
        "type": node.type,
        "type_label": dev.get("label", node.type),
        "category": dev.get("category", ""),
        "runtime_kind": dev.get("runtime", ""),
        "image": (node.image or dev.get("image") or ""),
        "status": (state.status if state else (rt.get("status") or "stopped")),
        "container": (state.container if state else rt.get("container", "")),
        "ip": ",".join(bus_ips) or mgmt_ip,
        "mgmt_ip": mgmt_ip,
        "subnet": ",".join(bus_nets) or "—",
        "gateway": ",".join(bus_gws) or "—",
        "cpu": cpu,
        "memory_mb": mem,
        "nics": cfg.get("nics") or 1,
        "error": rt.get("error", ""),
        "description": dev.get("description", ""),
    }


@router.get("/topologies/{topology_id}/nodes/{node_id}/logs")
def node_logs(topology_id: str, node_id: str, tail: int = 200) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    try:
        return {"logs": driver.logs(topo.id, node.id, tail=tail)}
    except DriverError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/topologies/{topology_id}/deploy")
def deploy_topology(topology_id: str) -> dict:
    """一键部署：校验 → 镜像 → 网络 → 容器 → 连通性。前端按 steps 显示进度。"""
    topo = _get_or_404(topology_id)
    steps: list[dict] = []
    if not topo.nodes:
        steps.append({"id": "validate", "state": "error", "detail": "拓扑里还没有节点"})
        return {"steps": steps, "nodes": []}

    online, detail = driver.available()
    if not online:
        steps.append({"id": "validate", "state": "error", "detail": f"Docker 不可用：{detail}"})
        return {"steps": steps, "nodes": []}

    kinds = {n.type for n in topo.nodes}
    unsupported = [t for t in kinds if BY_TYPE.get(t, {}).get("runtime") != "container"]
    steps.append({
        "id": "validate", "state": "done",
        "detail": f"{len(topo.nodes)} 个节点 / {len(topo.links)} 条连线" +
                  (f"（{len([n for n in topo.nodes if n.type in unsupported])} 个虚拟机设备会跳过）" if unsupported else ""),
    })

    # 镜像：先看缺哪些，逐个拉
    missing: list[tuple[Node, str]] = []
    for n in topo.nodes:
        dev = BY_TYPE.get(n.type) or {}
        if dev.get("runtime") != "container":
            continue
        img = (n.image or dev.get("image") or "").strip()
        if img and not driver.image_exists(img):
            missing.append((n, img))
    pulling = 0
    for n, img in missing:
        runtime = _start_node(topo, n, pull=True)   # 触发后台拉取
        if runtime.get("note"):
            pulling += 1
    steps.append({
        "id": "images",
        "state": "running" if pulling else "done",
        "detail": (f"{pulling} 个镜像后台拉取中，完成后自动启动" if pulling else "全部镜像就绪"),
    })

    # 网络
    try:
        net = driver.ensure_network(topo.id)
        steps.append({"id": "network", "state": "done", "detail": f"网络 {net}"})
    except DriverError as e:
        steps.append({"id": "network", "state": "error", "detail": str(e)})
        _store().save(topo)
        return {"steps": steps, "nodes": [{"id": n.id, "label": n.label, **n.runtime} for n in topo.nodes]}

    # 容器
    started = skipped = waiting = 0
    for n in topo.nodes:
        dev = BY_TYPE.get(n.type) or {}
        if dev.get("runtime") != "container":
            skipped += 1
            _error(topo, n, "虚拟机设备，M5 接入后再部署")
            continue
        if str(n.runtime.get("note") or "").startswith("正在拉取"):
            waiting += 1
            continue
        runtime = _start_node(topo, n, pull=False)
        if runtime.get("status") == "running":
            started += 1
    steps.append({
        "id": "containers", "state": "running" if waiting else ("done" if started or skipped else "error"),
        "detail": f"启动 {started} 台" + (f"，{waiting} 台等镜像拉完自动启动" if waiting else "") +
                  (f"，跳过 {skipped} 台虚拟机" if skipped else ""),
    })

    # 连通性（只做 IP 汇总）
    up = [f"{n.label or n.type}={n.runtime.get('ip')}" for n in topo.nodes if n.runtime.get("ip")]
    steps.append({
        "id": "connectivity",
        "state": "running" if waiting else ("done" if up else "error"),
        "detail": ("、".join(up) if up else "暂无节点 IP") +
                  ("；镜像拉完会自动分配（页面上状态点是黄色）" if waiting else ""),
    })
    _store().save(topo)

    return {
        "steps": steps,
        "nodes": [{"id": n.id, "label": n.label, "type": n.type, **n.runtime} for n in topo.nodes],
        "network": network_for(topo.id),
    }


class PullReq(BaseModel):
    images: list[str] = []


@router.get("/images/status")
def images_status() -> dict:
    """每个容器类设备镜像是否已在本地。"""
    out: dict[str, bool] = {}
    for d in DEVICE_TYPES:
        img = d.get("image") or ""
        if d.get("runtime") != "container" or not img:
            continue
        out[img] = driver.image_exists(img)
    return out


@router.post("/images/pull")
def images_pull(body: PullReq | None = None) -> dict:
    wanted = list(body.images) if body and body.images else []
    if not wanted:
        for d in DEVICE_TYPES:
            img = d.get("image") or ""
            if d.get("runtime") == "container" and img and not driver.image_exists(img):
                wanted.append(img)
    pulled, failed = [], []
    for img in wanted:
        try:
            driver.pull(img, timeout=600)
            pulled.append(img)
        except DriverError as e:
            failed.append({"image": img, "error": str(e)})
    return {"requested": wanted, "pulled": pulled, "failed": failed}


@router.get("/cleanup/scan")
def cleanup_scan() -> dict:
    """找出不属于任何拓扑的 shapan 容器与网络。"""
    keep, keep_nets = set(), set()
    for summary in _store().list():
        t = _store().get(summary.id)
        if not t:
            continue
        keep_nets.add(network_for(t.id)[0])
        for n in t.nodes:
            keep.add(driver.container_name(t.id, n.id))
    containers = [c["name"] for c in driver.list_managed() if c["name"] not in keep]
    networks: list[str] = []
    p = driver._run(["network", "ls", "--filter", "name=shapan-", "--format", "{{.Name}}"], timeout=15)
    if p.returncode == 0:
        networks = [x for x in p.stdout.strip().splitlines() if x and x not in keep_nets]
    return {"containers": containers, "networks": networks}


@router.post("/cleanup/run")
def cleanup_run() -> dict:
    scan = cleanup_scan()
    removed_c = removed_n = 0
    for name in scan["containers"]:
        if driver._run(["rm", "-f", name], timeout=40).returncode == 0:
            removed_c += 1
    for name in scan["networks"]:
        if driver._run(["network", "rm", name], timeout=30).returncode == 0:
            removed_n += 1
    return {"removed_containers": removed_c, "removed_networks": removed_n, "scanned": scan}


# ---------------- 右侧工具箱「网络」 ----------------
# 原来这个按钮是 disabled + "M3 接入" 的占位，现在给真实现：
# DNS 解析 / 端口探测 / HTTP 探测 / 网段计算，纯标准库，不碰宿主网络配置。


# ---------------- 导入本地虚拟机（VMware / VirtualBox / qcow2） ----------------
# 沙盘的显示层是 noVNC/RFB，VMware Workstation 本身不提供 VNC 输出，
# 所以引擎仍然是 QEMU，但磁盘可以直接用 VMware 装好的那份 —— 效果等于"用 VMware 里的虚拟机"。


class ImportVMIn(BaseModel):
    path: str
    topology_id: str
    name: str = ""
    mode: str = "link"          # link=原地引用（零拷贝）| convert=复制成沙盘自己的磁盘
    engine: str = "auto"        # auto | vmware | qemu
    controller: str = "sata"    # 仅 QEMU 用：sata | lsi | ide
    memory_mb: int = 2048
    cpus: int = 2
    icon: str = ""          # 画布上显示哪个图标（"brand:windows" / "emoji:🐲"），空则按 guest 推断


def _qemu_img(args: list[str], timeout: int = 60) -> str:
    p = subprocess.run(["qemu-img", *args], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise HTTPException(status_code=400, detail="qemu-img 失败：" + (p.stderr or p.stdout).strip()[:300])
    return p.stdout


# ---------------- 攻击动作库（参考同类产品 /api/attack/*） ----------------
# 在攻击机容器里对靶机跑预设命令；目标限定沙盘网段，命令模板见 backend/attack.py。


class AttackRunIn(BaseModel):
    node_id: str
    action_id: str
    target: str
    port: int | None = None


class AttackInstallIn(BaseModel):
    node_id: str


def _node_container(topo_id: str, node_id: str) -> str:
    topo = _get_or_404(topo_id)
    node = _find_node(topo, node_id)
    name = driver.container_name(topo.id, node.id)
    try:
        st = driver.state(name)
    except DriverError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if st.status != "running":
        raise HTTPException(status_code=409, detail=f"节点「{node.label}」没在运行，先启动再执行攻击动作")
    return name


@router.get("/topologies/{topology_id}/nodes/{node_id}/attack/actions")
def attack_actions(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    name = driver.container_name(topo.id, node.id)
    running = False
    try:
        running = driver.state(name).status == "running"
    except DriverError:
        running = False
    items = attack.actions_with_status(name if running else None)
    with_install = attack.install_status(name)
    return {
        "node_id": node.id,
        "label": node.label,
        "running": running,
        "container": name,
        "tools": {p: True for p in []},   # 保留字段，前端不用
        "install": with_install,
        "actions": items,
        "categories": sorted({a["category"] for a in items}),
    }


@router.post("/topologies/{topology_id}/attack/run")
def attack_run(topology_id: str, payload: AttackRunIn) -> dict:
    name = _node_container(topology_id, payload.node_id)
    try:
        return attack.run_action(name, payload.action_id, payload.target, payload.port)
    except attack.AttackError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/topologies/{topology_id}/attack/install-tools")
def attack_install(topology_id: str, payload: AttackInstallIn) -> dict:
    name = _node_container(topology_id, payload.node_id)
    return attack.start_install(name)


@router.get("/topologies/{topology_id}/attack/install-tools")
def attack_install_status(topology_id: str, node_id: str) -> dict:
    topo = _get_or_404(topology_id)
    node = _find_node(topo, node_id)
    return attack.install_status(driver.container_name(topo.id, node.id))


# ---------------- 虚拟机引擎已统一为 QEMU（VMware 引擎已移除） ----------------


# ---------------- 镜像仓库（参考同类产品 /api/image-repo） ----------------
# 内置一份常用靶场 / 基础 / 服务镜像清单，能看到本地有没有、缺的一键拉，
# 拉完可以直接加成画布上的节点。


class AddNodeFromRepoIn(BaseModel):
    topology_id: str
    name: str = ""
    port: int | None = None


class _IconField(BaseModel):
    icon: str = ""


@router.get("/image-search")
def image_search(q: str = "", limit: int = 20) -> dict:
    """搜索 Docker Hub（效果同 docker search），按下载量（pull_count）排序。"""
    q = (q or "").strip()
    if not q:
        return {"query": "", "results": []}
    try:
        results = imagerepo.search_dockerhub(q, min(max(limit, 1), 50))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"搜索 Docker Hub 失败：{e}") from e
    have = imagerepo.local_images()
    for r in results:
        repo = r["name"]
        r["existing"] = any(k == repo or k.startswith(repo + ":") for k in have)
    return {"query": q, "results": results}


@router.post("/images/pull-bg")
def images_pull_bg(body: dict) -> dict:
    """按镜像名后台拉取（docker search 搜出来的镜像用，不在预置清单里）。"""
    image = (body.get("image") or "").strip()
    if not image:
        raise HTTPException(status_code=400, detail="缺少镜像名")
    return imagerepo.start_pull_by_image(image)


@router.get("/images/pull-bg")
def images_pull_bg_status(image: str = "") -> dict:
    return imagerepo.pull_status_by_image(image.strip())


@router.post("/images/add-node")
def images_add_node(body: dict) -> dict:
    """把任意镜像（搜索出来的）加成一个自定义容器节点。"""
    image = (body.get("image") or "").strip()
    if not image:
        raise HTTPException(status_code=400, detail="缺少镜像名")
    topo_id = (body.get("topology_id") or "").strip()
    if not topo_id:
        raise HTTPException(status_code=400, detail="缺少 topology_id")
    if image not in imagerepo.local_images():
        raise HTTPException(status_code=409, detail=f"镜像 {image} 还没拉到本地，先点「拉取」")
    with _topo_write_lock:
        topo = _get_or_404(topo_id)
        name = (body.get("name") or "").strip()
        label = (name or image.rsplit("/", 1)[-1].rsplit(":", 1)[0]).strip()[:40] or image
        node_id = uuid.uuid4().hex[:12]
        node = Node(
            id=node_id,
            type="custom-image",
            label=label,
            x=float(len(topo.nodes) % 4) * 240.0,
            y=float(len(topo.nodes) // 4) * 160.0,
            config={"image": image, "ports": body.get("ports") or []},
            runtime={"status": "stopped", "image": image, "container": "", "ip": "", "error": ""},
        )
        topo.nodes.append(node)
        _store().save(topo)
        return {"node_id": node.id, "label": node.label, "image": image}


@router.get("/images/local")
def images_local() -> dict:
    """本地已有的镜像列表（docker images）。"""
    have = imagerepo.local_images()
    items = [{"name": k, "size": v} for k, v in sorted(have.items())]
    return {"images": items}


def _image_cmd_is_shell(image: str) -> bool:
    """检测镜像默认 CMD 是否是不常驻的交互 shell（bash/sh 这类，一启动就退出）。"""
    try:
        p = subprocess.run(["docker", "inspect", image, "--format", "{{.Config.Cmd}}"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    cmd = (p.stdout or "").strip()
    return cmd in ("[/bin/bash]", "[/bin/sh]", "[/bin/zsh]", "[/bin/ash]", "[/bin/dash]")


@router.post("/images/run-node")
def images_run_node(body: dict) -> dict:
    """把本地已有镜像一键运行成画布节点（创建容器并启动）。"""
    image = (body.get("image") or "").strip()
    topo_id = (body.get("topology_id") or "").strip()
    if not image:
        raise HTTPException(status_code=400, detail="缺少镜像名")
    if not topo_id:
        raise HTTPException(status_code=400, detail="缺少 topology_id")
    if image not in imagerepo.local_images():
        raise HTTPException(status_code=409, detail=f"镜像 {image} 不在本地，先拉取")
    with _topo_write_lock:
        topo = _get_or_404(topo_id)
        name = (body.get("name") or "").strip()
        label = (name or image.rsplit("/", 1)[-1].rsplit(":", 1)[0]).strip()[:40] or image
        node_id = uuid.uuid4().hex[:12]
        config = {"image": image, "ports": body.get("ports") or []}
        # 交互 shell 类镜像（centos/alpine/busybox 等）默认 bash 一启动就退出，
        # 自动加 tail -f /dev/null 保持常驻
        if _image_cmd_is_shell(image):
            config["command"] = ["tail", "-f", "/dev/null"]
        node = Node(
            id=node_id, type="custom-image", label=label,
            x=float(len(topo.nodes) % 4) * 240.0,
            y=float(len(topo.nodes) // 4) * 160.0,
            config=config,
            runtime={"status": "stopped", "image": image, "container": "", "ip": "", "error": ""},
        )
        topo.nodes.append(node)
        _store().save(topo)
    # 复用 _start_node 启动（镜像已在本地，pull=False）
    topo = _get_or_404(topo_id)
    node = next(n for n in topo.nodes if n.id == node_id)
    rt = _start_node(topo, node, pull=False)
    _store().save(topo)
    return {"node_id": node_id, "label": label, "image": image, "runtime": rt}


@router.get("/containers/running")
def containers_running() -> dict:
    """运行中的容器列表（docker ps，不限沙盘管理的）。"""
    try:
        p = subprocess.run(
            ["docker", "ps", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.Status}}|{{.Ports}}"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return {"containers": [], "error": str(e)}
    rows = []
    for line in (p.stdout or "").splitlines():
        parts = line.split("|")
        if len(parts) >= 3:
            rows.append({
                "id": parts[0][:12],
                "name": parts[1],
                "image": parts[2],
                "status": parts[3] if len(parts) > 3 else "",
                "ports": parts[4] if len(parts) > 4 else "",
            })
    return {"containers": rows}


@router.post("/containers/attach-node")
def containers_attach_node(body: dict) -> dict:
    """把正在运行的容器（docker ps 里的）加到画布作为节点（只显示，不管理生命周期）。"""
    container = (body.get("container") or "").strip()
    image = (body.get("image") or "").strip()
    topo_id = (body.get("topology_id") or "").strip()
    if not container:
        raise HTTPException(status_code=400, detail="缺少容器名")
    if not topo_id:
        raise HTTPException(status_code=400, detail="缺少 topology_id")
    with _topo_write_lock:
        topo = _get_or_404(topo_id)
        name = (body.get("name") or "").strip()
        label = (name or container).strip()[:40]
        node_id = uuid.uuid4().hex[:12]
        node = Node(
            id=node_id, type="custom-image", label=label,
            x=float(len(topo.nodes) % 4) * 240.0,
            y=float(len(topo.nodes) // 4) * 160.0,
            config={"image": image, "external": True},
            runtime={"status": "running", "container": container, "image": image, "ip": "", "error": ""},
        )
        topo.nodes.append(node)
        _store().save(topo)
        return {"node_id": node.id, "label": node.label, "container": container}


@router.get("/image-repo")
def image_repo() -> dict:
    return {"stats": imagerepo.repo_stats(), "items": imagerepo.catalog_with_status()}


@router.post("/image-repo/{item_id}/pull")
def image_repo_pull(item_id: str) -> dict:
    try:
        return imagerepo.start_pull(item_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=f"清单里没有 {item_id}") from e


@router.get("/image-repo/{item_id}/pull")
def image_repo_pull_status(item_id: str) -> dict:
    return imagerepo.pull_status(item_id)


@router.post("/image-repo/{item_id}/add-node")
def image_repo_add_node(item_id: str, payload: AddNodeFromRepoIn) -> dict:
    """把仓库里的镜像加成一个节点（镜像没拉就先拉）。"""
    with _topo_write_lock:
        return _add_node_locked(item_id, payload)


def _add_node_locked(item_id: str, payload: AddNodeFromRepoIn) -> dict:
    item = imagerepo.BY_ID.get(item_id)
    if not item:
        raise HTTPException(status_code=404, detail=f"清单里没有 {item_id}")
    topo = _get_or_404(payload.topology_id)
    image = item["image"]
    if image not in imagerepo.local_images():
        raise HTTPException(status_code=409,
                            detail=f"镜像 {image} 还没拉到本地，先在镜像仓库里点「拉取」")

    node_id = uuid.uuid4().hex[:12]
    label = (payload.name or "").strip() or item["name"]
    ports = [payload.port] if payload.port else item.get("ports") or []
    node = Node(
        id=node_id,
        type="custom-image",
        label=label[:40],
        x=float(len(topo.nodes) % 4) * 240.0,
        y=float(len(topo.nodes) // 4) * 160.0,
        config={"image": image, "ports": ports},
        runtime={"status": "stopped", "image": image, "container": "", "ip": "", "error": ""},
    )
    topo.nodes.append(node)
    _store().save(topo)
    return {"node_id": node.id, "label": node.label, "image": image, "ports": ports}


# ---------------- 一键识别 VMware 虚拟机 ----------------
# 扫 inventory + 常见目录 + 已挂载外接盘，只读 .vmx，不改任何文件。


@router.get("/vmware/vms")
def vmware_vms() -> dict:
    try:
        data = vmscan.scan()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"扫描失败：{e}") from e
    try:
        ok, msg = vmware.available()
    except Exception:  # noqa: BLE001
        ok, msg = False, ""
    data["engine_ready"] = ok
    data["engine_message"] = msg
    return data


@router.get("/vms/scan-folder")
def vm_scan_folder(path: str) -> dict:
    """扫描指定文件夹下的所有虚拟机（.vmx + .vbox），供「填文件夹 → 自动识别」用。"""
    try:
        return vmscan.scan_folder(path)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"扫描失败：{e}") from e


@router.post("/vmware/vms/{vm_id}/start")
def vmware_vm_start(vm_id: str) -> dict:
    """在宿主上直接起这台 VMware 虚拟机（不走沙盘的 vmx 副本）。"""
    data = vmscan.scan()
    vm = next((v for v in data["vms"] if v["id"] == vm_id), None)
    if not vm:
        raise HTTPException(status_code=404, detail="找不到这台虚拟机，重新扫描一下")
    if not vm["available"]:
        raise HTTPException(status_code=409, detail="虚拟机文件不在了（移动硬盘没插？）")
    if vm["running"]:
        return {"status": "running", "name": vm["name"]}
    try:
        p = subprocess.run(["vmrun", "-T", "ws", "start", vm["path"], "nogui"],
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired as e:
        raise HTTPException(status_code=504, detail="vmrun start 超时") from e
    if p.returncode != 0:
        raise HTTPException(status_code=400,
                            detail="启动失败：" + (p.stderr or p.stdout or "").strip()[:300])
    return {"status": "running", "name": vm["name"], "path": vm["path"]}


@router.get("/system/info")
def system_info() -> dict:
    """宿主概况：CPU / 内存 / 磁盘 / 虚拟化能力 / 容器与 QEMU 版本。

    同类产品有个 /api/sysinfo，这里给沙盘一个等价物 —— 顶栏和不阻塞的
    诊断面板都会读它。
    """
    info: dict = {"os": "", "kernel": "", "cpu": {}, "memory": {}, "disk": {}, "runtime": {}}
    try:
        info["kernel"] = platform.release()
        info["os"] = platform.platform()
    except Exception:  # noqa: BLE001
        pass
    try:
        info["cpu"]["count"] = os.cpu_count() or 0
        with open("/proc/cpuinfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    info["cpu"]["model"] = line.split(":", 1)[1].strip()
                    break
        with open("/proc/loadavg", encoding="utf-8") as f:
            la = f.read().split()[:3]
        info["cpu"]["load"] = [float(x) for x in la]
    except Exception:  # noqa: BLE001
        pass
    try:
        mem: dict = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition(":")
                mem[k] = int(v.strip().split()[0]) * 1024
        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", 0)
        info["memory"] = {"total": total, "available": avail, "used": total - avail,
                          "percent": round((total - avail) / total * 100, 1) if total else 0}
    except Exception:  # noqa: BLE001
        pass
    try:
        p = subprocess.run(["df", "-B1", str(PROJECT_ROOT)], capture_output=True, text=True, timeout=10)
        if p.returncode == 0:
            parts = p.stdout.strip().split("\n")[-1].split()
            info["disk"] = {"total": int(parts[1]), "used": int(parts[2]), "free": int(parts[3]),
                            "percent": float(parts[4].rstrip("%"))}
    except Exception:  # noqa: BLE001
        pass
    try:
        p = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                           capture_output=True, text=True, timeout=10)
        info["runtime"]["docker"] = p.stdout.strip() if p.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        info["runtime"]["docker"] = ""
    try:
        ok, msg = qemu.available()
        info["runtime"]["qemu"] = msg
        info["runtime"]["kvm"] = Path("/dev/kvm").exists()
    except Exception:  # noqa: BLE001
        pass
    info["runtime"]["topologies"] = len(_store().list())
    return info


@router.get("/vms/probe")
def vm_probe(path: str) -> dict:
    """看这个磁盘是什么格式、多大 —— 导入前先探一下。"""
    src = Path(path).expanduser()
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在：{src}")
    # .vmx 是 VMware 的虚拟机描述文件，qemu-img 不认，单独处理：
    # 它自己不带数据，真正的磁盘是同目录下的 vmdk
    if src.suffix.lower() == ".vmx":
        raw = vmware._read_vmx(src)
        disks = [v for k, v in raw.items() if k.endswith(".fileName")
                 and ("scsi" in k or "sata" in k or "ide" in k or "nvme" in k)]
        total = 0
        for d in disks:
            p = Path(d) if Path(d).is_absolute() else (src.parent / d)
            if p.exists():
                total += p.stat().st_size
        ok, _msg = vmware.available()
        return {
            "path": str(src),
            "format": "vmx",
            "virtual_size": 0,
            "actual_size": total,
            "disks": disks,
            "guest_os": raw.get("guestOS", ""),
            "memory_mb": raw.get("memsize", ""),
            "cpus": raw.get("numvcpus", ""),
            "vmware_available": ok,
            "supported": True,
        }
    out = _qemu_img(["info", "--output=json", str(src)])
    try:
        info = json.loads(out)
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail="qemu-img 输出解析失败") from e
    return {
        "path": str(src),
        "format": info.get("format", ""),
        "virtual_size": info.get("virtual-size", 0),
        "actual_size": info.get("actual-size", 0),
        "cluster_size": info.get("cluster-size", 0),
        "is_snapshot": "snapshot" in str(info.get("format-specific", {})),
        "supported": info.get("format", "") in ("vmdk", "vdi", "qcow2", "qcow", "raw", "vpc", "vhdx"),
    }


@router.post("/vms/import")
def vm_import(payload: ImportVMIn) -> dict:
    with _topo_write_lock:
        return _vm_import_locked(payload)


def _vm_import_locked(payload: ImportVMIn) -> dict:
    topo = _get_or_404(payload.topology_id)
    src = Path(payload.path).expanduser()
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"磁盘文件不存在：{src}")

    # .vmx 是 VMware 虚拟机描述文件：解析它、改绝对路径 + VNC 就能直接跑，
    # 不用转任何东西（原 .vmx 和 vmdk 都不动）
    is_vmx = src.suffix.lower() == ".vmx"
    # .vbox 是 VirtualBox 描述文件：解析出里面的 .vdi 磁盘，交给 QEMU 引擎跑
    if src.suffix.lower() == ".vbox":
        disk = vmscan.vbox_disk_path(src)
        if not disk:
            raise HTTPException(status_code=400, detail="这个 .vbox 里没找到 .vdi 磁盘")
        src = disk
    engine = payload.engine if payload.engine in ("vmware", "qemu") else ""
    if not engine:
        # 统一走 QEMU：VMware 的 vmx/vmdk、VirtualBox 的 vdi 全都 overlay 零拷贝转换，
        # 不再依赖 vmrun / VMware Workstation。
        engine = "qemu"
    if is_vmx:
        # .vmx 解析出 vmdk 后同样走 QEMU（prepare_overlay 注入 IDE 驱动 + grub 引导）
        engine = "qemu"

    if is_vmx:
        info = {"format": "vmx", "virtual-size": 0, "actual-size": src.stat().st_size}
        fmt = "vmx"
    else:
        info = json.loads(_qemu_img(["info", "--output=json", str(src)]))
        fmt = info.get("format", "")
        if fmt not in ("vmdk", "vdi", "qcow2", "qcow", "raw", "vpc", "vhdx"):
            raise HTTPException(status_code=400, detail=f"不支持的磁盘格式：{fmt}")
        # VMware 只认 vmdk/vhd/raw，qcow2 和 vdi 都得转
        if engine == "vmware" and fmt not in ("vmdk", "vpc", "raw"):
            if payload.mode != "convert":
                raise HTTPException(
                    status_code=409,
                    detail=f"VMware 引擎只能直接读 vmdk，{fmt} 需要先「复制并转换」；"
                           f"或者改用 QEMU 引擎（link 模式零拷贝）")

    node_id = uuid.uuid4().hex[:12]
    label = (payload.name or "").strip() or (src.stem[:40] or "导入虚拟机")

    target_dir = Path("data/vms") / topo.id
    target_dir.mkdir(parents=True, exist_ok=True)

    if is_vmx:
        disk_file, disk_format = "", "vmx"
    elif payload.mode == "convert":
        # VMware 引擎要 vmdk，QEMU 引擎要 qcow2
        out_fmt = "vmdk" if engine == "vmware" else "qcow2"
        dst = target_dir / f"{node_id}.{out_fmt}"
        tmp = target_dir / f"{node_id}.{out_fmt}.part"
        try:
            p = subprocess.run(
                ["qemu-img", "convert", "-p", "-O", out_fmt, str(src), str(tmp)],
                capture_output=True, text=True, timeout=3600,
            )
        except subprocess.TimeoutExpired as e:
            tmp.unlink(missing_ok=True)
            raise HTTPException(status_code=504, detail="转换超时（>1 小时），可以改用 link 模式") from e
        if p.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail="转换失败：" + (p.stderr or p.stdout).strip()[:300])
        tmp.replace(dst)
        disk_file, disk_format = str(dst), out_fmt
    else:
        disk_file, disk_format = str(src.resolve()), fmt

    node = Node(
        id=node_id,
        type="vm-import",
        label=label,
        x=float(len(topo.nodes) % 4) * 240.0,
        y=float(len(topo.nodes) // 4) * 160.0,
        config={"iconKey": (payload.icon or "")},
        runtime={
            "status": "stopped",
            "engine": engine,
            "disk_file": disk_file,
            "disk_format": disk_format,
            "vmx_source": str(src.resolve()) if is_vmx else "",
            "controller": payload.controller,
            "memory_mb": payload.memory_mb,
            "cpus": payload.cpus,
            "import_mode": payload.mode,
            "import_source": str(src),
            # link 模式保护原盘：写操作进临时覆盖层，关机即丢（仅 QEMU 有效，
            # VMware 的 link 模式直接写原盘，靠 VM 内部不落盘来保证）
            "snapshot": payload.mode != "convert",
            "container": "",
            "ip": "",
            "error": "",
        },
    )
    topo.nodes.append(node)
    _store().save(topo)
    return {
        "node_id": node.id,
        "label": node.label,
        "engine": engine,
        "disk_file": disk_file,
        "disk_format": disk_format,
        "mode": "vmx" if is_vmx else payload.mode,
        "controller": payload.controller,
        "source_format": fmt,
        "virtual_size": info.get("virtual-size", 0),
    }


@router.get("/tools/dns")
def tools_dns(host: str) -> dict:
    try:
        return nettools.dns_lookup(host)
    except nettools.NetToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/tools/ports")
def tools_ports(host: str, ports: str = "22,80,443,3306,6379,8080", timeout: float = 1.0) -> dict:
    try:
        return nettools.port_probe(host, ports, timeout)
    except nettools.NetToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/tools/http")
def tools_http(url: str) -> dict:
    try:
        return nettools.http_probe(url)
    except nettools.NetToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/tools/cidr")
def tools_cidr(cidr: str) -> dict:
    try:
        return nettools.cidr_info(cidr)
    except nettools.NetToolError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/topologies/{topology_id}/stop-all")
def stop_all(topology_id: str) -> dict:
    topo = _get_or_404(topology_id)
    stopped = 0
    for n in topo.nodes:
        try:
            driver.stop(topo.id, n.id)
            n.runtime = {**n.runtime, "status": "stopped", "ip": ""}
            stopped += 1
        except DriverError:
            pass
    _store().save(topo)
    return {"stopped": stopped}
