"""VMware Workstation 虚拟机驱动。

关键发现（实测）：VMware Workstation 26.0.1 仍然支持 `RemoteDisplay.vnc.*`
—— 在 .vmx 里打开它，VMware 自己会开一个 VNC 服务端，端口随便指定。
所以虚拟机可以真正跑在 VMware 上，同时网页里照样实时看画面（走 noVNC/RFB）。

两种用法：
  - create：给个 ISO，沙盘生成 .vmx 让 VMware 装系统
  - import：读你现成的 .vmx（VMware 里装好的系统），改掉 VNC 配置和磁盘路径
    后写到沙盘目录，原 .vmx 一个字节不动
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

VMRUN = "/usr/bin/vmrun"
VMWARE_VMX = "/usr/lib/vmware/bin/vmware-vmx"

# 系统 locale 是 zh_CN.UTF-8 时，vmware-mks 会去找 /usr/lib/vmware/messages/zh_CN/
# 下的消息字典，AUR 的 vmware-workstation 包没带 messages 目录 → vmrun start 报
# "Cannot load message dictionary"。强制 LC_ALL=C 让它用默认消息，绕过这个坑。
_VM_ENV = {**os.environ, "LC_ALL": "C", "LANG": "C"}

# 沙盘给 VMware 的 VNC 端口段（QEMU 用 59xx 的 display 号，这里用真实端口 5920-5999）
PORT_BASE = 5920
PORT_SPAN = 80


class VmwareError(RuntimeError):
    pass


def available() -> tuple[bool, str]:
    if not Path(VMRUN).exists():
        return False, "没装 vmrun（VMware Workstation）"
    if not Path(VMWARE_VMX).exists():
        return False, "没装 vmware-vmx"
    try:
        p = subprocess.run([VMRUN, "-T", "ws", "list"], capture_output=True, text=True, timeout=25, env=_VM_ENV)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"vmrun 不可用：{e}"
    if p.returncode != 0:
        return False, (p.stderr or p.stdout or "").strip()[:200]
    ver = ""
    try:
        q = subprocess.run(["vmware", "--version"], capture_output=True, text=True, timeout=15, env=_VM_ENV)
        ver = (q.stdout or "").strip().splitlines()[0] if q.stdout else ""
    except (OSError, subprocess.SubprocessError):
        pass
    return True, f"VMware Workstation {ver} 就绪（VNC 输出已实测可用）"


def _dir(topology_id: str) -> Path:
    d = Path("data/vms") / topology_id / "vmware"
    d.mkdir(parents=True, exist_ok=True)
    return d


def vmx_path(topology_id: str, node_id: str) -> Path:
    return _dir(topology_id) / f"{node_id}.vmx"


def vnc_port_for(node_id: str) -> int:
    h = int(hashlib.md5(node_id.encode()).hexdigest(), 16)
    return PORT_BASE + (h % PORT_SPAN)


def vnc_password_for(node_id: str) -> str:
    """VMware 的 VNC 密码最长 8 位，用节点 id 派生，稳定可复现。"""
    return ("sp" + hashlib.md5(node_id.encode()).hexdigest())[:8]


def _vmrun(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([VMRUN, "-T", "ws", *args], capture_output=True, text=True, timeout=timeout, env=_VM_ENV)


def _read_vmx(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        # 中文 Windows 创建的 .vmx 常是 GBK：带全角字符的文件名会变乱码，路径就全错了
        try:
            text = raw.decode("gbk")
        except UnicodeDecodeError:
            pass
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"')
    return out


def _write_vmx(path: Path, cfg: dict[str, str]) -> None:
    lines = ['.encoding = "UTF-8"']
    for k, v in cfg.items():
        if k == ".encoding":
            continue
        lines.append(f'{k} = "{v}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _abs_disk_paths(cfg: dict[str, str], base_dir: Path) -> dict[str, str]:
    """把 .vmx 里的相对磁盘路径改成绝对路径（原目录一个字节都不动）。"""
    out = dict(cfg)
    for k, v in list(cfg.items()):
        if not re.match(r"^(scsi|sata|ide|nvme)\d+:\d+\.fileName$", k):
            continue
        p = Path(v)
        if p.is_absolute():
            out[k] = str(p)
        else:
            out[k] = str((base_dir / v).resolve())
    return out


def _apply_vnc(cfg: dict[str, str], port: int, password: str) -> dict[str, str]:
    out = dict(cfg)
    out["RemoteDisplay.vnc.enabled"] = "TRUE"
    out["RemoteDisplay.vnc.port"] = str(port)
    out["RemoteDisplay.vnc.password"] = password
    # 关掉 VMware 自己的 UI 需求，纯 headless
    out.setdefault("gui.fullScreenAtPowerOn", "FALSE")
    return out


GUEST_BY_EXT = {"win": "windows9-64", "linux": "ubuntu-64", "other": "other-64"}


def build_vmx(node_id: str, cfg: dict[str, Any]) -> dict[str, str]:
    """从零生成一份 .vmx（新建虚拟机 / ISO 装系统用）。"""
    disk = cfg.get("disk_file") or ""
    if not disk:
        raise VmwareError("没有磁盘文件")
    mem = int(cfg.get("memory_mb") or 2048)
    cpus = int(cfg.get("cpus") or cfg.get("cpu") or 2)   # 前端属性面板写的是 cpu，两个都认
    guest = (cfg.get("guest_os") or GUEST_BY_EXT["other"]).strip() or "other-64"
    iso = (cfg.get("iso") or "").strip()

    vmx: dict[str, str] = {
        "config.version": "8",
        "virtualHW.version": "20",
        "memsize": str(mem),
        "numvcpus": str(cpus),
        "displayName": cfg.get("name") or f"shapan-{node_id[:8]}",
        "guestOS": guest,
        "firmware": "bios",
        "ethernet0.present": "TRUE",
        "ethernet0.connectionType": "nat",
        "ethernet0.virtualDev": "e1000",
        "ethernet0.addressType": "generated",
        "ethernet0.startConnected": "TRUE",
        "floppy0.present": "FALSE",
        "tools.syncTime": "FALSE",
        "isolation.tools.hgfs.disable": "TRUE",
    }
    # 磁盘控制器要和原来装系统时一致，否则 Windows 换控制器直接 0x7B 蓝屏。
    # 沙盘里自己装的 Windows 用的是 SATA(AHCI)，从 VMware 迁过来的多半是 LSI Logic。
    controller = (cfg.get("controller") or "sata").strip().lower()
    disk_abs = str(Path(disk).resolve())
    if controller == "sata":
        vmx["sata0.present"] = "TRUE"
        vmx["sata0:0.present"] = "TRUE"
        vmx["sata0:0.fileName"] = disk_abs
        vmx["sata0:0.deviceType"] = "disk"
    elif controller == "ide":
        vmx["ide0:0.present"] = "TRUE"
        vmx["ide0:0.fileName"] = disk_abs
        vmx["ide0:0.deviceType"] = "disk"
    else:
        vmx["scsi0.present"] = "TRUE"
        vmx["scsi0.virtualDev"] = "lsilogic"
        vmx["scsi0:0.present"] = "TRUE"
        vmx["scsi0:0.fileName"] = disk_abs
        vmx["scsi0:0.deviceType"] = "disk"

    if iso and Path(iso).exists():
        vmx["ide1:0.present"] = "TRUE"
        vmx["ide1:0.deviceType"] = "cdrom-image"
        vmx["ide1:0.fileName"] = str(Path(iso).resolve())
        vmx["ide1:0.startConnected"] = "TRUE"
        # 首次启动从光驱引导
        vmx["bios.bootOrder"] = "cdrom,hdd"
    else:
        vmx["bios.bootOrder"] = "hdd"
    return vmx


def import_vmx(source_vmx: Path, node_id: str, cfg: dict[str, Any]) -> dict[str, str]:
    """读一份现成的 .vmx，改磁盘绝对路径 + VNC，返回新配置（不写原文件）。"""
    if not source_vmx.exists():
        raise VmwareError(f"找不到 .vmx：{source_vmx}")
    raw = _read_vmx(source_vmx)
    if not raw:
        raise VmwareError(f"{source_vmx} 不是有效的 .vmx（读不到任何配置）")
    out = _abs_disk_paths(raw, source_vmx.parent)
    # 引用不存在文件的条目要清掉，不然 vmrun 报 "A file was not found"：
    # - 光驱 ISO（Windows 盘符路径在 Linux 下必然不存在）→ 整个移除，不影响启动
    # - 磁盘缺失 → 保留，让 vmrun 报错提示（可能是移动硬盘没插）
    for k in list(out.keys()):
        if not k.endswith(".fileName"):
            continue
        v = out.get(k, "")
        if not v or v == "-1" or Path(v).exists():
            continue
        dev_k = k.replace(".fileName", ".deviceType")
        if out.get(dev_k) == "cdrom-image":
            for suffix in (".fileName", ".present", ".startConnected", ".autodetect"):
                out.pop(k.replace(".fileName", suffix), None)
    # 用户可能在节点上覆盖了内存 / CPU
    if cfg.get("memory_mb"):
        out["memsize"] = str(int(cfg["memory_mb"]))
    cpus = cfg.get("cpus") or cfg.get("cpu")
    if cpus:
        out["numvcpus"] = str(int(cpus))
    out["displayName"] = cfg.get("name") or source_vmx.stem
    # 别让 VMware 去读取原目录的状态文件
    for k in ("nvram", "extendedConfigFile", "checkpoint.vmState", "vmStateFile"):
        out.pop(k, None)
    return out


def prepare(topology_id: str, node_id: str, cfg: dict[str, Any]) -> Path:
    """生成（或更新）沙盘目录下的 .vmx。返回路径。"""
    port = vnc_port_for(node_id)
    pw = vnc_password_for(node_id)

    src = (cfg.get("vmx_source") or "").strip()
    if src:
        base = import_vmx(Path(src).expanduser(), node_id, cfg)
    else:
        base = build_vmx(node_id, cfg)

    final = _apply_vnc(base, port, pw)
    path = vmx_path(topology_id, node_id)
    _write_vmx(path, final)
    return path


def start(topology_id: str, node_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    ok, msg = available()
    if not ok:
        raise VmwareError(msg)

    st = status(topology_id, node_id)
    if st["status"] == "running":
        return st

    path = prepare(topology_id, node_id, cfg)
    p = _vmrun(["start", str(path.resolve()), "nogui"], timeout=180)
    if p.returncode != 0:
        raise VmwareError("vmrun start 失败：" + (p.stderr or p.stdout).strip()[:300])

    # VMware 起 VNC 需要几秒；轮询端口就绪
    import socket

    port = vnc_port_for(node_id)
    deadline = time.time() + 25
    ready = False
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                ready = True
                break
        except OSError:
            time.sleep(0.6)

    return {
        "status": "running",
        "engine": "vmware",
        "vmx": str(path),
        "vnc_port": port,
        "vnc_addr": f"127.0.0.1:{port}",
        "vnc_ready": ready,
        "vnc_password": vnc_password_for(node_id),
    }


def stop(topology_id: str, node_id: str, hard: bool = False) -> dict[str, Any]:
    """幂等停止：本来就没在跑就直接返回。

    注意两个实测坑：
      1) 对已经停掉的 VM 再 vmrun stop，会报 "The virtual machine is not powered on"，
         这种情况不该当异常往上抛；
      2) guest 不响应 ACPI（Whonix 这类）时 soft 会卡很久，所以 soft 超时设短一点，
         超时就转 hard，hard 之后再确认一次状态。
    """
    path = vmx_path(topology_id, node_id)
    if not path.exists():
        return {"status": "stopped"}
    if status(topology_id, node_id)["status"] != "running":
        return {"status": "stopped"}

    target = str(path.resolve())
    if not hard:
        try:
            p = _vmrun(["stop", target, "soft"], timeout=45)
            if p.returncode == 0:
                return {"status": "stopped"}
            msg = (p.stderr or p.stdout or "").strip()
            # 已经不在跑了 → 当成成功
            if "not powered on" in msg or "Powered off" in msg:
                return {"status": "stopped"}
        except subprocess.TimeoutExpired:
            pass   # 客人系统不理 ACPI，下面走 hard

    try:
        p2 = _vmrun(["stop", target, "hard"], timeout=90)
    except subprocess.TimeoutExpired as e:
        raise VmwareError("vmrun stop hard 超时") from e
    if p2.returncode != 0:
        msg = (p2.stderr or p2.stdout or "").strip()
        if "not powered on" in msg or "Powered off" in msg:
            return {"status": "stopped"}
        if status(topology_id, node_id)["status"] == "stopped":
            return {"status": "stopped"}
        raise VmwareError("vmrun stop 失败：" + msg[:300])
    return {"status": "stopped"}


def status(topology_id: str, node_id: str) -> dict[str, Any]:
    path = vmx_path(topology_id, node_id)
    port = vnc_port_for(node_id)
    if not path.exists():
        return {"status": "stopped", "vnc_port": port, "vnc_addr": f"127.0.0.1:{port}"}
    running = False
    try:
        p = _vmrun(["list"], timeout=25)
        if p.returncode == 0:
            target = str(path.resolve())
            for line in (p.stdout or "").splitlines():
                if line.strip() and not line.startswith("Total running"):
                    if str(Path(line.strip()).resolve()) == target:
                        running = True
                        break
    except (OSError, subprocess.SubprocessError):
        running = False
    # 拿 guest 真实 IP（VMware Tools 报告），画布要显示、渗透要看目标
    ip = ""
    if running:
        try:
            p2 = _vmrun(["getGuestIPAddress", str(path)], timeout=30)
            if p2.returncode == 0:
                first = (p2.stdout or "").strip().splitlines()[0].strip()
                if re.match(r"^\d+\.\d+\.\d+\.\d+$", first):
                    ip = first
        except (OSError, subprocess.SubprocessError):
            ip = ""
    return {
        "status": "running" if running else "stopped",
        "engine": "vmware",
        "vmx": str(path),
        "vnc_port": port,
        "vnc_addr": f"127.0.0.1:{port}",
        "vnc_password": vnc_password_for(node_id) if running else "",
        "ip": ip,
    }


def purge(topology_id: str, node_id: str) -> None:
    """删掉这台虚拟机的 .vmx 等沙盘侧文件（不动原始磁盘）。"""
    if status(topology_id, node_id)["status"] == "running":
        try:
            stop(topology_id, node_id, hard=True)
        except VmwareError:
            pass
    d = _dir(topology_id)
    for suffix in (".vmx", ".vmxf", ".nvram", ".vmsd", ".scoreboard", ".vmx.lck"):
        _ = suffix
    for p in d.glob(f"{node_id}*"):
        try:
            if p.is_dir():
                p.rmdir()
            else:
                p.unlink()
        except OSError:
            pass


def list_vms() -> list[dict[str, str]]:
    """列出 VMware 当前运行的虚拟机（诊断用）。"""
    try:
        p = _vmrun(["list"], timeout=25)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in (p.stdout or "").splitlines():
        s = line.strip()
        if not s or s.startswith("Total running"):
            continue
        out.append({"vmx": s})
    return out


def _q(s: str) -> str:
    return shlex.quote(s)
