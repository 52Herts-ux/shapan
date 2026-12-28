"""沙盘后端入口：FastAPI 应用 + 静态前端。

- API 挂在 /api 下面（见 backend/api.py）
- 前端（纯 HTML/CSS/JS，无构建）在 frontend/，由 StaticFiles 直接 serve，
  与 同类产品“后端自带完整 Web 前端，浏览器直连端口就能用”同一形态
- 默认端口 7160（避开 同类产品的 7150）
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import api
from .store import TopologyStore

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

api.store = TopologyStore(DATA_DIR)


def _stop_running_vms() -> int:
    """把还在跑的 QEMU 虚拟机停掉（服务退出时调用）。

    QEMU 是 daemonize 出来的独立进程，uvicorn 退出不会带走它；不清理的话
    服务都关了虚拟机还在跑，一直占着磁盘文件（移动硬盘上的 vmdk 之类），
    用户关服务就是想停虚拟机/弹硬盘，结果发现 7160 打不开机器还活着。
    """
    stopped = 0
    try:
        from . import api, qemu
        for summ in api.store.list():
            try:
                topo = api.store.get(summ.id)
            except Exception:      # noqa: BLE001
                continue
            if topo is None:
                continue
            dirty = False
            for node in topo.nodes:
                if not api._is_qemu_vm(node):
                    continue
                if (node.runtime or {}).get("status") != "running":
                    continue
                try:
                    qemu.stop(topo.id, node.id)
                except Exception:      # noqa: BLE001
                    pass
                node.runtime = {**(node.runtime or {}), "status": "stopped",
                                "container": "", "ip": "", "error": ""}
                dirty = True
                stopped += 1
            if dirty:
                try:
                    api.store.save(topo)
                except Exception:      # noqa: BLE001
                    pass
    except Exception:      # noqa: BLE001
        pass
    return stopped


def _stop_orphan_vms() -> int:
    """启动时清孤儿：状态写着 stopped，可 qemu 进程还挂着（上次被杀/崩溃留下的）。"""
    stopped = 0
    try:
        from . import api, qemu
        for summ in api.store.list():
            try:
                topo = api.store.get(summ.id)
            except Exception:      # noqa: BLE001
                continue
            if topo is None:
                continue
            for node in topo.nodes:
                if not api._is_qemu_vm(node):
                    continue
                if (node.runtime or {}).get("status") == "running":
                    continue        # 状态 running 的照旧认领，不动它
                try:
                    if qemu.status(topo.id, node.id).get("status") == "running":
                        qemu.stop(topo.id, node.id)
                        stopped += 1
                except Exception:      # noqa: BLE001
                    pass
    except Exception:      # noqa: BLE001
        pass
    return stopped


_stop_orphan_vms()

app = FastAPI(title="沙盘", description="可视化网络靶场编排平台（M1 骨架）", version="0.1.0-m1")
app.include_router(api.router, prefix="/api")


@app.on_event("shutdown")
def _shutdown() -> None:
    _stop_running_vms()


# 前端放最后挂载：/ 走 index.html，其余静态文件按路径 serve
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

# 宿主机兜底规则：目的地是沙盘网段（10.66/10.88）的包不许被转发到代理 TUN / 物理网卡。
# （宿主机默认路由被 Clash TUN 接管时，路由器漏出来的包会被 TUN 放出去，看着像「没断」）
try:
    from . import linknet
    linknet.install_host_guard()
except Exception:      # noqa: BLE001 - 兜底规则装不上不影响启动
    pass
