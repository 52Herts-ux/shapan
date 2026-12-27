"""VMware vmdk → QEMU 磁盘转换 + IDE 驱动注入。

背景：VMware 装的 Windows 用的是 LSI 53c1030 (lsilogic) 控制器，QEMU 没有对应模拟；
切到 QEMU 的 IDE 控制器会 0x7B 蓝屏（注册表 CriticalDeviceDatabase 里没有 IDE 控制器条目）。
本模块把原盘 vmdk 展开成 raw（只读原盘、写本地副本），然后往 raw 的 system hive 注入
intelide 条目，让 Windows 能用 QEMU 的 PIIX3 IDE 控制器（8086:7010）引导。

安全：全程只读原盘 vmdk，写操作都落在本地 raw 副本上。
"""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

QEMU_IMG = shutil.which("qemu-img") or "qemu-img"
CHNTPW = Path(__file__).resolve().parent / "bin" / "chntpw"

# QEMU PIIX3 IDE 控制器（8086:7010）→ intelide 驱动
IDE_DEVICE_KEY = "pci#ven_8086&dev_7010"
IDE_SERVICE = "intelide"
IDE_CLASS_GUID = "{4D36E96A-E325-11CE-BFC1-08002BE10318}"


class InjectError(RuntimeError):
    """注入相关错误，消息可直接给用户看。"""


def convert_to_raw(vmdk_path: Path, raw_path: Path) -> None:
    """把 vmdk 快照链展开成 raw（只读 vmdk，写本地 raw）。"""
    p = subprocess.run(
        [QEMU_IMG, "convert", "-f", "vmdk", "-O", "raw", str(vmdk_path), str(raw_path)],
        capture_output=True, text=True, timeout=900,
    )
    if p.returncode != 0:
        raise InjectError("vmdk 转 raw 失败：" + (p.stderr or p.stdout).strip()[:300])


def _find_ntfs_offset(raw_path: Path) -> int:
    """解析 MBR，返回第一个 NTFS (0x07) 分区的字节偏移。"""
    with open(raw_path, "rb") as f:
        mbr = f.read(512)
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        raise InjectError("磁盘没有 MBR 引导记录")
    for i in range(4):
        entry = mbr[446 + i * 16 : 446 + i * 16 + 16]
        if entry[4] == 0x07:  # NTFS
            lba = struct.unpack("<I", entry[8:12])[0]
            return lba * 512
    raise InjectError("没找到 NTFS 分区（类型 0x07）")


def _read_hive_and_runs(raw_path: Path, offset: int):
    """用 pytsk3 读 system hive 数据 + 它的 data run 列表。"""
    import pytsk3  # noqa: PLC0415 - 沙盘 venv 里才有

    img = pytsk3.Img_Info(str(raw_path))
    fs = pytsk3.FS_Info(img, offset=offset)
    f = fs.open("/Windows/System32/config/system")
    hive_data = f.read_random(0, f.info.meta.size)
    runs = []
    for attr in f:
        if attr.info.type == 128:  # TSK_FS_ATTR_TYPE_DEFAULT（文件数据）
            for run in attr:
                runs.append((run.addr, run.len))
            break
    return hive_data, runs, fs.info.block_size


def already_injected(hive_path: Path) -> bool:
    """检查 hive 里是否已经有 IDE 控制器条目。"""
    try:
        from Registry import Registry  # noqa: PLC0415

        reg = Registry.Registry(str(hive_path))
        cdd = reg.open("ControlSet001\\Control\\CriticalDeviceDatabase")
        cdd.subkey(IDE_DEVICE_KEY)
        return True
    except Exception:  # noqa: BLE001 - 任何找不到都算没注入
        return False


def inject_ide_driver(raw_path: Path) -> bool:
    """往 raw 磁盘注入 intelide 条目。返回是否真的改动了（幂等，已注入则跳过）。"""
    offset = _find_ntfs_offset(raw_path)
    hive_data, runs, block_size = _read_hive_and_runs(raw_path, offset)

    fd, tmp_name = tempfile.mkstemp(suffix=".hive")
    tmp_hive = Path(tmp_name)
    try:
        with open(fd, "wb") as f:
            f.write(hive_data)

        if already_injected(tmp_hive):
            return False  # 已注入，跳过

        cmds = (
            "cd ControlSet001\\Control\\CriticalDeviceDatabase\n"
            f"nk {IDE_DEVICE_KEY}\n"
            f"cd {IDE_DEVICE_KEY}\n"
            "nv 1 Service\n"
            "ed Service\n"
            f"{IDE_SERVICE}\n"
            "nv 1 ClassGUID\n"
            "ed ClassGUID\n"
            f"{IDE_CLASS_GUID}\n"
            "q\ny\n"
        )
        p = subprocess.run(
            [str(CHNTPW), "-e", str(tmp_hive)],
            input=cmds, capture_output=True, text=True, timeout=60,
        )
        out = p.stdout or ""
        if "OK" not in out and p.returncode != 0:
            raise InjectError("chntpw 注入失败：" + (p.stderr or out).strip()[-300:])

        with open(tmp_hive, "rb") as f:
            new_data = f.read()
        if len(new_data) != len(hive_data):
            raise InjectError(f"hive 大小变了：{len(hive_data)} → {len(new_data)}")

        with open(raw_path, "r+b") as raw:
            pos = 0
            for addr, length in runs:
                seg = new_data[pos : pos + length * block_size]
                raw.seek(addr * block_size + offset)
                raw.write(seg)
                pos += length * block_size
        return True
    finally:
        tmp_hive.unlink(missing_ok=True)


def ensure_ide_injected(raw_path: Path) -> bool:
    """对 raw 磁盘确保已注入 IDE 驱动（幂等）。"""
    if not Path(raw_path).exists():
        raise InjectError(f"raw 磁盘不存在：{raw_path}")
    try:
        return inject_ide_driver(raw_path)
    except Exception as e:  # noqa: BLE001
        raise InjectError(f"IDE 驱动注入失败：{e}") from e


def detect_bootloader(raw_path: Path) -> str:
    """检测 raw 磁盘根目录的引导器：返回 'bootmgr'（Vista+）或 'ntldr'（XP/2003）。"""
    import pytsk3  # noqa: PLC0415

    offset = _find_ntfs_offset(raw_path)
    img = pytsk3.Img_Info(str(raw_path))
    fs = pytsk3.FS_Info(img, offset=offset)
    try:
        d = fs.open_dir("/")
        for entry in d:
            name = entry.info.name.name.decode("utf-8", "replace").lower()
            if name == "bootmgr":
                return "bootmgr"
            if name == "ntldr":
                return "ntldr"
    except Exception:  # noqa: BLE001 - 读不到就按老系统兜底
        pass
    return "ntldr"


def parse_vmx(vmx_path: Path) -> tuple[list[Path], str, str, str]:
    """解析 vmx，返回 (磁盘 vmdk 路径列表[系统盘在前], 控制器类型, firmware, guest_os)。

    一个虚拟机可能有多块磁盘（系统盘 + 数据盘，如 C: 和 E:），要全部挂载，
    否则 Windows 里会丢盘（用户桌面上指向 E 盘的路径就不可用了）。
    控制器类型归一化为 lsilogic / lsisas1068 / buslogic / ide / nvme / sata。
    firmware 返回 'efi' 或 'bios'（决定 QEMU 用 OVMF 还是 MBR+grub 启动）。
    guest_os 返回 'windows' / 'linux' / 'other'（决定是否走 IDE 注入那套 Windows 专用流程）。
    中文 Windows 的 vmx 常是 GBK，先按 UTF-8 解，失败再 GBK。
    """
    raw_bytes = Path(vmx_path).read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("gbk", errors="replace")

    disks: list[Path] = []
    disk_ctrl = "ide"          # 系统盘所在的控制器前缀（从 filename 条目推断）
    controller = "ide"         # virtualDev 条目里的控制器类型（scsi 用来细分 lsi/sas）
    firmware = "bios"
    guest_os = "other"
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip().lower()
        v = v.strip().strip('"')
        if k == "firmware":
            firmware = v.lower()
        if k == "guestos":
            g = v.lower()
            if "win" in g:
                guest_os = "windows"
            elif any(x in g for x in ("linux", "ubuntu", "centos", "kylin", "rhel",
                                      "debian", "fedora", "suse", "oracle", "redhat",
                                      "freebsd", "netbsd", "openbsd", "solaris", "unix")):
                guest_os = "linux"
            else:
                guest_os = "other"
        if k.endswith(".virtualdev"):
            # 只认磁盘控制器条目（scsi0.virtualDev / sata0.virtualDev / nvme0... ），
            # ethernet0/pciBridge 的 virtualDev 是网卡/桥，不能覆盖控制器
            if re.match(r"^(scsi|sata|nvme|ide)\d+$", k[:-len(".virtualdev")]):
                controller = v.lower()
        m = re.match(r"^(scsi|sata|nvme|ide)\d+:\d+\.filename$", k)
        if m and v and v != "-1":
            # 光驱/占位符不是磁盘：ISO、Windows 绝对路径、VMware 的"auto detect"（光驱自动检测）
            if (v.lower().endswith(".iso") or re.match(r"^[a-zA-Z]:[\\/]", v)
                    or v.strip().lower() == "auto detect"):
                continue
            p = Path(vmx_path).parent / v
            if p not in disks:
                disks.append(p)
            if len(disks) == 1:
                disk_ctrl = m.group(1)   # 系统盘（第一个）的控制器：nvme / sata / scsi / ide

    if not disks:
        raise InjectError(f"vmx 里没找到磁盘文件：{vmx_path}")

    # 全盘加密的磁盘 QEMU 读不了（partial 加密一般能读，不拦）
    if any(l.strip().lower().startswith("encryption.") and "full" in l.lower() for l in text.splitlines()):
        raise InjectError("这个虚拟机磁盘是 VMware 全盘加密的，QEMU 读不了；请先在 VMware 里取消加密再导入")

    # 控制器类型：以系统盘实际挂的控制器（disk_ctrl）为准，归一化成 QEMU 的控制器名。
    # VMware → QEMU：lsilogic→lsi、lsisas1068→megasas、buslogic→lsi（QEMU 无 buslogic，用 lsi 近似）
    ctrl = disk_ctrl
    if disk_ctrl == "scsi":
        if "lsisas" in controller:
            ctrl = "megasas"
        elif "buslogic" in controller:
            ctrl = "lsi"
        else:
            ctrl = "lsi"   # lsilogic 默认
    return disks, ctrl, firmware, guest_os


def _system_hive_runs(raw_path: Path):
    """读 system hive 的 data run 列表（物理位置），用于把注入后的 hive 写进 overlay。"""
    import pytsk3  # noqa: PLC0415

    offset = _find_ntfs_offset(raw_path)
    img = pytsk3.Img_Info(str(raw_path))
    fs = pytsk3.FS_Info(img, offset=offset)
    f = fs.open("/Windows/System32/config/system")
    runs = []
    for attr in f:
        if attr.info.type == 128:
            for run in attr:
                runs.append((run.addr, run.len))
            break
    return runs, fs.info.block_size, offset


def prepare_overlay(vmdk_path: Path, overlay_path: Path) -> str:
    """把 VMware vmdk 转成 QEMU overlay：convert → 注入 IDE 驱动 → 把注入后的
    system hive（几 MB）写进 overlay（backing 指回 vmdk）。原盘只读、本地只留
    几 MB 差异，不占大空间。返回引导器类型（'ntldr' / 'bootmgr'）。"""
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    fd, tmp_name = tempfile.mkstemp(suffix=".raw")
    os.close(fd)
    tmp_raw = Path(tmp_name)
    try:
        # 1. vmdk → raw（只读原盘，写本地临时文件）
        convert_to_raw(vmdk_path, tmp_raw)
        # 2. 注入 IDE 驱动（解决 0x7B 蓝屏）
        ensure_ide_injected(tmp_raw)
        # 3. 检测引导器（ntldr / bootmgr）
        bootloader = detect_bootloader(tmp_raw)
        # 4. 提取 system hive 差异 → 写 overlay（backing = vmdk）
        runs, block_size, offset = _system_hive_runs(tmp_raw)
        subprocess.run(
            [QEMU_IMG, "create", "-f", "qcow2", "-F", "vmdk",
             "-b", str(vmdk_path), str(overlay_path)],
            check=True, capture_output=True, text=True, timeout=120,
        )
        with open(tmp_raw, "rb") as raw:
            for addr, length in runs:
                phys = addr * block_size + offset
                size = length * block_size
                raw.seek(phys)
                data = raw.read(size)
                subprocess.run(
                    ["qemu-io", "-f", "qcow2", str(overlay_path),
                     "-c", f"write {phys} {size}"],
                    input=data, capture_output=True, timeout=120,
                )
        return bootloader
    finally:
        tmp_raw.unlink(missing_ok=True)
