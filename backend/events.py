"""拓扑事件流：内存环形缓冲，记录"刚刚发生了什么"。

为什么放内存不放库：这是给人看的时间线（谁启动了什么、哪条 ACL 被改了），
重启丢了也不影响拓扑本身；落库反而要处理清理和一致性。

用法：
    from . import events
    events.push(tid, "node.start", "启动 Kali-1", level="ok")
    events.recent(tid, limit=50)
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

MAX_PER_TOPO = 300

_lock = threading.Lock()
_store: dict[str, deque] = defaultdict(lambda: deque(maxlen=MAX_PER_TOPO))
_seq = 0


def push(topology_id: str, kind: str, text: str, level: str = "info", extra: dict | None = None) -> None:
    """记一条事件。level: info / ok / warn / error"""
    global _seq
    with _lock:
        _seq += 1
        _store[topology_id].appendleft({
            "id": _seq,
            "ts": time.time(),
            "kind": kind,
            "text": text,
            "level": level,
            "extra": extra or {},
        })


def recent(topology_id: str, limit: int = 80) -> list[dict[str, object]]:
    with _lock:
        items = list(_store.get(topology_id, ()))
    return items[: max(1, min(limit, MAX_PER_TOPO))]


def clear(topology_id: str) -> None:
    with _lock:
        _store.pop(topology_id, None)
