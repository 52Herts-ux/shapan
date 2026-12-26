"""扫描本机的 VMware 虚拟机（一键识别 → 加进左栏）。

三个来源：
  1. ~/.vmware/inventory.vmls —— VMware GUI 的「我的计算机」列表
  2. 常见目录（~/Documents/Virtual Machines、~/vmware、~/VM）
  3. 已挂载的外接盘（/run/media/*/**）里 depth<=4 的 *.vmx

只读 .vmx，不改任何文件；磁盘大小靠 stat，不打开磁盘。
"""

from __future__ import annotations

import hashlib
import os
import platform
import subprocess
from pathlib import Path
from typing import Any

VMX_NAME_KEYS = ("displayName",)


class VmScanError(RuntimeError):
    pass


def _read_vmx(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        raw = path.read_bytes()
    except OSError:
        return out
    text = raw.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        # 中文 Windows 创建的 .vmx 常是 GBK：displayName 等中文字段会乱码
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


def _inventory_paths() -> list[Path]:
    inv = Path.home() / ".vmware" / "inventory.vmls"
    out: list[Path] = []
    if not inv.exists():
        return out
    try:
        text = inv.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        if ".config" not in line or "=" not in line:
            continue
        _, _, val = line.partition("=")
        v = val.strip().strip('"')
        if v.lower().endswith(".vmx"):
            out.append(Path(v))
    return out


def _candidate_roots() -> list[Path]:
    home = Path.home()
    roots = [
        home / "Documents" / "Virtual Machines",
        home / "vmware",
        home / "VM",
        home / ".local" / "share" / "vmware",
        Path("/run/media") / os.environ.get("USER", "sthn"),
        Path("/media") / os.environ.get("USER", "sthn"),
        Path("/mnt"),
    ]
    return [r for r in roots if r.exists()]


def _walk_vmx(root: Path, max_depth: int = 4) -> list[Path]:
    out: list[Path] = []
    base_depth = len(root.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            depth = len(Path(dirpath).parts) - base_depth
            if depth >= max_depth:
                dirnames[:] = []
            # 跳过明显无关的大目录，避免扫全盘
            dirnames[:] = [d for d in dirnames
                           if d not in ("Windows", "usr", "proc", "sys", "node_modules", ".git",
                                        "SteamLibrary", "docker", "swapfile", "$RECYCLE.BIN",
                                        "System Volume Information")]
            for fn in filenames:
                if fn.lower().endswith(".vmx"):
                    out.append(Path(dirpath) / fn)
    except OSError:
        pass
    return out


def _running_vmx() -> set[str]:
    """vmrun list 里正在跑的 .vmx（绝对路径）。"""
    try:
        p = subprocess.run(["vmrun", "-T", "ws", "list"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return set()
    out: set[str] = set()
    for line in (p.stdout or "").splitlines():
        s = line.strip()
        if not s or s.startswith("Total running"):
            continue
        try:
            out.add(str(Path(s).resolve()))
        except OSError:
            out.add(s)
    return out


def _disk_info(vmx_path: Path, cfg: dict[str, str]) -> tuple[float, int]:
    """返回 (磁盘总量 GB, 磁盘文件数)。相对路径按 .vmx 所在目录解析。"""
    total = 0
    n = 0
    for k, v in cfg.items():
        if not k.endswith(".fileName"):
            continue
        if not any(k.startswith(p) for p in ("scsi", "sata", "ide", "nvme")):
            continue
        if not v.lower().endswith((".vmdk", ".qcow2", ".raw", ".vdi")):
            continue
        p = Path(v)
        if not p.is_absolute():
            p = vmx_path.parent / v
        if p.exists():
            try:
                total += p.stat().st_size
                n += 1
                # 拆分磁盘（disk-s001.vmdk）和快照链（disk-000001.vmdk）：
                # .vmx 里往往只写最新那片，真实体积要顺着前缀把基础盘和分片一起算
                import re as _re
                stem = p.stem
                base = _re.sub(r"(-s\d{3}|-\d{6})$", "", stem)
                seen = {p.resolve()}
                for part in p.parent.glob(f"{base}*.vmdk"):
                    try:
                        rp = part.resolve()
                    except OSError:
                        continue
                    if rp in seen:
                        continue
                    seen.add(rp)
                    try:
                        total += part.stat().st_size
                    except OSError:
                        pass
            except OSError:
                pass
    return round(total / 1024 / 1024 / 1024, 1), n


def describe(vmx_path: Path, running: set[str]) -> dict[str, Any]:
    cfg = _read_vmx(vmx_path)
    name = cfg.get("displayName") or vmx_path.stem
    guest = cfg.get("guestOS", "")
    mem = cfg.get("memsize", "")
    cpus = cfg.get("numvcpus", "")
    disk_gb, disk_n = _disk_info(vmx_path, cfg)
    encrypted = any("encryption" in k.lower() for k in cfg) or cfg.get("encryption.encrypted") == "TRUE"
    try:
        resolved = str(vmx_path.resolve())
    except OSError:
        resolved = str(vmx_path)
    return {
        "id": hashlib.md5(resolved.encode()).hexdigest()[:12],
        "name": name,
        "path": str(vmx_path),
        "available": vmx_path.exists(),
        "running": resolved in running,
        "guest": guest,
        "memory_mb": int(mem) if str(mem).isdigit() else 0,
        "cpus": int(cpus) if str(cpus).isdigit() else 0,
        "disk_gb": disk_gb,
        "disk_count": disk_n,
        "encrypted": encrypted,
        "mtime": vmx_path.stat().st_mtime if vmx_path.exists() else 0,
    }


def vbox_disk_path(vbox_path: Path) -> Path | None:
    """返回 .vbox 里的第一个 .vdi/.vmdk 磁盘路径（相对路径按 .vbox 目录解析）。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(vbox_path).getroot()
    except Exception:
        return None
    for img in root.iter("Image"):
        loc = img.get("location", "")
        if not loc:
            continue
        p = Path(loc)
        if not p.is_absolute():
            p = vbox_path.parent / loc
        if p.exists():
            return p
    return None


def _describe_vbox(vbox_path: Path, running: set[str]) -> dict[str, Any] | None:
    """解析 VirtualBox 的 .vbox（XML），返回和 describe 一致的字典。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(vbox_path).getroot()
    except Exception:
        return None
    machine = root.find("Machine")
    name = machine.get("name", "") if machine is not None else ""
    if not name:
        name = vbox_path.stem
    # 磁盘（.vdi/.vmdk）路径，相对路径按 .vbox 所在目录解析
    disks: list[Path] = []
    for img in root.iter("Image"):
        loc = img.get("location", "")
        if not loc:
            continue
        p = Path(loc)
        if not p.is_absolute():
            p = vbox_path.parent / loc
        if p.exists():
            disks.append(p)
    disk_gb = round(sum(p.stat().st_size for p in disks) / 1024 / 1024 / 1024, 1)
    guest = ""
    os_el = root.find(".//OSType") if machine is not None else None
    if os_el is not None:
        guest = os_el.get("name", "") or os_el.get("type", "")
    try:
        resolved = str(vbox_path.resolve())
    except OSError:
        resolved = str(vbox_path)
    return {
        "id": hashlib.md5(resolved.encode()).hexdigest()[:12],
        "name": name,
        "path": str(vbox_path),
        "available": vbox_path.exists(),
        "running": resolved in running,
        "guest": guest,
        "memory_mb": 0,
        "cpus": 0,
        "disk_gb": disk_gb,
        "disk_count": len(disks),
        "encrypted": False,
        "mtime": vbox_path.stat().st_mtime if vbox_path.exists() else 0,
        "vbox": True,
    }


def scan_folder(path: str) -> dict[str, Any]:
    """扫描【指定文件夹】下的所有虚拟机（.vmx + .vbox），返回列表。

    供设置页「填文件夹路径 → 自动识别该文件夹下所有虚拟机 → 导入」用。
    只读文件，不改任何东西。
    """
    folder = Path(path).expanduser()
    running = _running_vmx()
    vms: list[dict[str, Any]] = []
    # VMware .vmx
    for vmx in _walk_vmx(folder, max_depth=4):
        try:
            vms.append(describe(vmx, running))
        except OSError:
            continue
    # VirtualBox .vbox
    for vbox in sorted(folder.rglob("*.vbox")):
        try:
            d = _describe_vbox(vbox, running)
        except OSError:
            continue
        if d:
            vms.append(d)
    vms.sort(key=lambda v: (not v["available"], v["name"].lower()))
    return {
        "vms": vms,
        "total": len(vms),
        "available": sum(1 for v in vms if v["available"]),
        "running": sum(1 for v in vms if v["running"]),
    }


def scan() -> dict[str, Any]:
    paths: dict[str, Path] = {}
    for p in _inventory_paths():
        paths.setdefault(str(p), p)
    for root in _candidate_roots():
        for p in _walk_vmx(root):
            paths.setdefault(str(p), p)

    running = _running_vmx()
    vms: list[dict[str, Any]] = []
    for p in paths.values():
        try:
            vms.append(describe(p, running))
        except OSError:
            continue

    # 能用的排前面，然后按名字
    vms.sort(key=lambda v: (not v["available"], not v["running"], v["name"].lower()))
    avail = sum(1 for v in vms if v["available"])
    return {
        "vms": vms,
        "total": len(vms),
        "available": avail,
        "missing": len(vms) - avail,
        "running": sum(1 for v in vms if v["running"]),
        "host": platform.node(),
        "vmware_available": Path("/usr/bin/vmrun").exists(),
    }
