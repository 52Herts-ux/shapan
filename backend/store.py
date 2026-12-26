"""JSON 文件持久化：每个拓扑一个文件，data/<拓扑 id>.json。

M1 先用文件存（PLAN.md 定）；设备多了再上 SQLite。
写文件用临时文件 + 原子重命名，避免写一半被读到；同一进程内用锁串行化读写。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .models import Topology, TopologySummary, now_iso


class TopologyStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, topology_id: str) -> Path:
        # id 只允许字母数字、下划线、连字符，防止路径穿越
        safe = "".join(c for c in topology_id if c.isalnum() or c in ("-", "_"))
        if not safe or safe != topology_id:
            raise ValueError(f"非法的拓扑 id: {topology_id!r}")
        return self.data_dir / f"{safe}.json"

    def list(self) -> list[TopologySummary]:
        summaries: list[TopologySummary] = []
        with self._lock:
            for path in sorted(self.data_dir.glob("*.json")):
                try:
                    topo = Topology.model_validate_json(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                summaries.append(
                    TopologySummary(
                        id=topo.id,
                        name=topo.name,
                        node_count=len(topo.nodes),
                        link_count=len(topo.links),
                        created_at=topo.created_at,
                        updated_at=topo.updated_at,
                    )
                )
        return summaries

    def get(self, topology_id: str) -> Topology | None:
        try:
            path = self._path(topology_id)
        except ValueError:
            return None
        with self._lock:
            if not path.exists():
                return None
            try:
                return Topology.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception:
                return None

    def save(self, topo: Topology) -> Topology:
        topo.updated_at = now_iso()
        path = self._path(topo.id)
        payload = topo.model_dump_json(indent=2, ensure_ascii=False)
        with self._lock:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)
        return topo

    def delete(self, topology_id: str) -> bool:
        try:
            path = self._path(topology_id)
        except ValueError:
            return False
        with self._lock:
            if not path.exists():
                return False
            path.unlink()
            return True
