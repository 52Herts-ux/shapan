"""沙盘拓扑数据模型。

设计参考 前期调研 §3.1 / §4.1 的图模型（节点 + 连线），
只取设计思路，全部代码为本项目干净重写：
- 节点：id / type / label / x / y / image / config
- 连线：id / source / target（source、target 为节点 id）
- 拓扑：id / name / nodes / links / created_at / updated_at
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, Field


def new_id() -> str:
    """生成 12 位十六进制短 id，便于在画布和 URL 里使用。"""
    return uuid.uuid4().hex[:12]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class NodeBase(BaseModel):
    type: str = Field(..., min_length=1, description="设备类型，见 /api/devices")
    label: str = Field(default="", description="画布上显示的名称")
    x: float = Field(default=0, description="画布横坐标 px")
    y: float = Field(default=0, description="画布纵坐标 px")
    image: str = Field(default="", description="部署用的镜像名")
    config: dict = Field(default_factory=dict, description="设备附加配置")
    runtime: dict = Field(default_factory=dict, description="运行态：status/container/ip/error（M2）")


class Node(NodeBase):
    id: str = Field(default_factory=new_id)


class NodeUpdate(BaseModel):
    """节点部分更新：只传要改的字段。"""

    type: str | None = None
    label: str | None = None
    x: float | None = None
    y: float | None = None
    image: str | None = None
    config: dict | None = None


class LinkBase(BaseModel):
    source: str = Field(..., description="起点节点 id")
    target: str = Field(..., description="终点节点 id")


class Link(LinkBase):
    id: str = Field(default_factory=new_id)
    state: str = Field(default="up", description="链路状态：up 通 / down 断")
    n: int = Field(default=0, description="线路序号：网段由它推导。分配后永不变，删线不回收，保证网段稳定不漂移")


class TopologyCreate(BaseModel):
    name: str = Field(default="未命名拓扑", min_length=1)
    nodes: list[Node] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    isolation: bool = Field(default=False, description="网络隔离：只有连线的两端能互通")


class TopologyUpdate(BaseModel):
    """拓扑全量更新（前端“保存”用）：名字、节点、连线一次写回。"""

    name: str | None = None
    nodes: list[Node] | None = None
    links: list[Link] | None = None
    isolation: bool | None = None


class Topology(TopologyCreate):
    id: str = Field(default_factory=new_id)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    link_slots: dict[str, int] = Field(default_factory=dict,
                                       description="节点对 → 线序号。删线后保留，同对节点重连复用同网段（IP 不漂移）")


class TopologySummary(BaseModel):
    id: str
    name: str
    node_count: int
    link_count: int
    created_at: str
    updated_at: str
