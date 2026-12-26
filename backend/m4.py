"""M4：克隆 / 快照 / 模板。

- 克隆：docker commit 运行中的容器成镜像，再复制节点配置起一个新容器。
- 快照：把拓扑里每个运行中的容器 commit 成 `shapan-snap-<snap>-<node>` 镜像，
  连同节点配置写成 JSON；恢复时用快照镜像重建容器。
- 模板：把当前拓扑（去掉 runtime 状态）另存为可复用的模板，可从模板新建拓扑。

存储：
    data/snapshots/<topology_id>/<snapshot_id>.json
    data/templates/<template_id>.json
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .driver import DriverError, driver
from .models import Node, Topology, new_id, now_iso

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SNAP_DIR = DATA_DIR / "snapshots"
TPL_DIR = DATA_DIR / "templates"


class M4Error(RuntimeError):
    """克隆/快照/模板相关错误。"""


def _ensure_dirs() -> None:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    TPL_DIR.mkdir(parents=True, exist_ok=True)


# ---------- 克隆 ----------

def clone_node(topo: Topology, node: Node) -> Node:
    """复制一个节点；源容器在跑时先 commit 成镜像，克隆体直接带同样环境。"""
    rt = node.runtime or {}
    copy = node.model_copy(deep=True)
    copy.id = new_id()
    copy.label = (node.label or node.type) + "-副本"
    copy.x = (node.x or 0) + 48
    copy.y = (node.y or 0) + 48
    copy.runtime = {}
    copy.config = dict(node.config or {})

    if rt.get("status") == "running" and rt.get("container"):
        tag = f"shapan-clone-{copy.id}:latest"
        try:
            driver.commit(topo.id, node.id, tag)
            copy.image = tag
        except DriverError as e:
            raise M4Error(f"容器固化成镜像失败：{e}")
    return copy


# ---------- 快照 ----------

def _snap_path(topology_id: str, snapshot_id: str) -> Path:
    return SNAP_DIR / topology_id / f"{snapshot_id}.json"


def create_snapshot(topo: Topology, name: str) -> dict:
    _ensure_dirs()
    snap = {
        "id": new_id(),
        "topology_id": topo.id,
        "name": name or f"快照 {now_iso()}",
        "created_at": now_iso(),
        "nodes": [],
    }
    for node in topo.nodes:
        rt = node.runtime or {}
        entry = {
            "node_id": node.id,
            "label": node.label,
            "type": node.type,
            "image": node.image or "",
            "status": rt.get("status") or "stopped",
            "ip": rt.get("ip") or "",
        }
        if rt.get("status") == "running" and rt.get("container"):
            tag = f"shapan-snap-{snap['id']}-{node.id}:latest"
            try:
                driver.commit(topo.id, node.id, tag)
                entry["snapshot_image"] = tag
            except DriverError as e:
                entry["error"] = str(e)
        snap["nodes"].append(entry)

    path = _snap_path(topo.id, snap["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    return snap


def list_snapshots(topology_id: str) -> list[dict]:
    _ensure_dirs()
    out: list[dict] = []
    d = SNAP_DIR / topology_id
    if not d.exists():
        return out
    for f in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            snap = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append({
            "id": snap.get("id"),
            "name": snap.get("name"),
            "created_at": snap.get("created_at"),
            "node_count": len(snap.get("nodes") or []),
            "with_image": sum(1 for n in (snap.get("nodes") or []) if n.get("snapshot_image")),
        })
    return out


def read_snapshot(topology_id: str, snapshot_id: str) -> dict:
    path = _snap_path(topology_id, snapshot_id)
    if not path.exists():
        raise M4Error("快照不存在：" + snapshot_id)
    return json.loads(path.read_text(encoding="utf-8"))


def delete_snapshot(topology_id: str, snapshot_id: str) -> None:
    snap = read_snapshot(topology_id, snapshot_id)
    for entry in snap.get("nodes") or []:
        tag = entry.get("snapshot_image")
        if tag:
            driver.remove_image(tag)
    _snap_path(topology_id, snapshot_id).unlink(missing_ok=True)


def restore_snapshot(topo: Topology, snapshot_id: str) -> list[dict]:
    """用快照镜像重建每个节点的容器（节点配置不删，只换 image 后重启）。"""
    snap = read_snapshot(topo.id, snapshot_id)
    results: list[dict] = []
    for entry in snap.get("nodes") or []:
        node = next((n for n in topo.nodes if n.id == entry.get("node_id")), None)
        if node is None:
            results.append({"node_id": entry.get("node_id"), "ok": False, "msg": "拓扑里没有这个节点了"})
            continue
        tag = entry.get("snapshot_image")
        if not tag:
            results.append({"node_id": node.id, "label": node.label, "ok": False, "msg": "该节点当时没在运行，无镜像"})
            continue
        try:
            driver.stop(topo.id, node.id)          # 停旧容器（不存在也不报错）
            node.image = tag
            node.runtime = {}
            results.append({"node_id": node.id, "label": node.label, "ok": True, "msg": "已恢复为快照镜像 " + tag})
        except DriverError as e:
            results.append({"node_id": node.id, "label": node.label, "ok": False, "msg": str(e)})
    return results


# ---------- 模板 ----------

def _tpl_path(template_id: str) -> Path:
    return TPL_DIR / f"{template_id}.json"


def save_as_template(topo: Topology, name: str) -> dict:
    _ensure_dirs()
    tpl = {
        "id": new_id(),
        "name": name or topo.name,
        "created_at": now_iso(),
        "source_topology": topo.id,
        "isolation": bool(getattr(topo, "isolation", False)),
        "nodes": [],
        "links": [],
    }
    for n in topo.nodes:
        tpl["nodes"].append({
            "type": n.type, "label": n.label, "x": n.x, "y": n.y,
            "image": n.image, "config": n.config or {},
        })
    for l in topo.links:
        # 模板按索引记连线，恢复时重新映射 id
        src_i = next((i for i, n in enumerate(topo.nodes) if n.id == l.source), None)
        dst_i = next((i for i, n in enumerate(topo.nodes) if n.id == l.target), None)
        if src_i is None or dst_i is None:
            continue
        tpl["links"].append({"source_index": src_i, "target_index": dst_i,
                             "state": getattr(l, "state", "up")})
    _tpl_path(tpl["id"]).write_text(json.dumps(tpl, ensure_ascii=False, indent=2), encoding="utf-8")
    return tpl


def list_templates() -> list[dict]:
    _ensure_dirs()
    out: list[dict] = []
    for f in sorted(TPL_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            tpl = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append({
            "id": tpl.get("id"),
            "name": tpl.get("name"),
            "created_at": tpl.get("created_at"),
            "node_count": len(tpl.get("nodes") or []),
            "link_count": len(tpl.get("links") or []),
        })
    return out


def read_template(template_id: str) -> dict:
    path = _tpl_path(template_id)
    if not path.exists():
        raise M4Error("模板不存在：" + template_id)
    return json.loads(path.read_text(encoding="utf-8"))


def delete_template(template_id: str) -> None:
    read_template(template_id)
    _tpl_path(template_id).unlink(missing_ok=True)


def purge_topology(topology_id: str) -> None:
    """拓扑删除时清掉它的快照目录。"""
    d = SNAP_DIR / topology_id
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
