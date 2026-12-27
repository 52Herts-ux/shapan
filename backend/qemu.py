"""M5：QEMU/KVM 虚拟机驱动（Windows 10 / Windows Server 等）。

- 每台虚拟机一块 qcow2 磁盘：data/vms/<topology_id>/<node_id>.qcow2
- 配置里可给 iso 路径：首次启动挂光盘装系统；装完把 iso 清掉就从磁盘引导
- 显示走 VNC（只监听 127.0.0.1:<port>），前端用 noVNC 的 RFB 直接画（复用 /api/ws/vnc 桥）
- 网络用 QEMU user-mode NAT：容器网段进不来，但虚拟机可以出网；
  需要段内互通时把 hostfwd 端口当入口（ssh 等）
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

QEMU_BIN = shutil.which("qemu-system-x86_64") or "qemu-system-x86_64"
QEMU_IMG = shutil.which("qemu-img") or "qemu-img"

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "vms"
VNC_PORT_BASE = 5910
GRUB_DIR = Path(__file__).resolve().parent / "grub"
# UEFI 固件（GPT 分区的 Windows 10/11、Server 2016+ 用 OVMF 启动）
OVMF_CODE = "/usr/share/OVMF/x64/OVMF_CODE.4m.fd"
OVMF_VARS = "/usr/share/OVMF/x64/OVMF_VARS.4m.fd"
# qemu-bridge-helper（setuid root）：把虚拟机网卡接进 docker bridge（沙盘二层）
QEMU_BRIDGE_HELPER = "/usr/lib/qemu/qemu-bridge-helper"


class QemuError(RuntimeError):
    """虚拟机相关错误。"""


def available() -> tuple[bool, str]:
    if not shutil.which("qemu-system-x86_64"):
        return False, "未安装 qemu（qemu-system-x86_64）"
    if not Path("/dev/kvm").exists():
        return True, "qemu 可用，但没有 /dev/kvm（将退化为纯软件模拟，很慢）"
    return True, "qemu + KVM 就绪"


def vnc_display_for(node_id: str) -> int:
    """QEMU 的 -vnc host:N 里 N 是 display 号，实际端口 = 5900 + N。"""
    return (VNC_PORT_BASE - 5900) + int(hashlib.md5(node_id.encode()).hexdigest()[:4], 16) % 90


def vnc_port_for(node_id: str) -> int:
    return 5900 + vnc_display_for(node_id)


def _dir(topology_id: str) -> Path:
    d = DATA_DIR / topology_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def disk_path(topology_id: str, node_id: str) -> Path:
    return _dir(topology_id) / f"{node_id}.qcow2"


def pid_path(topology_id: str, node_id: str) -> Path:
    return _dir(topology_id) / f"{node_id}.pid"


def _ensure_disk(path: Path, size_gb: int) -> None:
    if path.exists():
        return
    p = subprocess.run([QEMU_IMG, "create", "-f", "qcow2", str(path), f"{size_gb}G"],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise QemuError("创建磁盘失败：" + (p.stderr or p.stdout).strip()[:200])


def _pid_alive(pid_file: Path) -> bool:
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
    except (ValueError, OSError):
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def start(topology_id: str, node_id: str, cfg: dict) -> dict:
    """启动虚拟机；cfg 支持 iso / memory_mb / cpus / disk_gb。"""
    ok, msg = available()
    if not ok:
        raise QemuError(msg)

    cfg = cfg or {}
    pid_file = pid_path(topology_id, node_id)
    if _pid_alive(pid_file):
        return {"status": "running", "vnc_port": vnc_port_for(node_id), "pid": int(pid_file.read_text())}

    # 外部磁盘（导入的 VMware vmdk / VirtualBox vdi / 已有 qcow2）优先；
    # 没有就自己造一个空的 qcow2 等着装系统。
    ext_disk = (cfg.get("disk_file") or "").strip()
    vmx_src = (cfg.get("vmx_source") or "").strip()
    boot_grub = False
    uefi = False
    extra_disks: list[Path] = []
    grub_img_name = "grub-full.img"   # 默认 NTLDR（XP/2003）；Vista+ 换 grub-bootmgr.img
    controller_from_vmx: str | None = None
    if ext_disk:
        disk = Path(ext_disk)
        if not disk.exists():
            raise QemuError(f"磁盘文件不存在：{disk}")
        disk_fmt = (cfg.get("disk_format") or "auto").strip() or "auto"
    elif vmx_src:
        # VMware .vmx 导入的 Windows：
        #   - 老系统（MBR + BIOS，Win7/Win2003 等）：convert → 注入 IDE 驱动 → grub 链加载
        #   - 新系统（GPT + UEFI，Win10/11、Server 2016+）：overlay 零拷贝 + OVMF 直接启动
        # 原盘 vmdk 全程只读，写操作都落在本地 overlay 上。
        from . import vmware_inject

        vmx_path = Path(vmx_src).expanduser()
        if not vmx_path.exists():
            raise QemuError(f"vmx 不存在：{vmx_path}")
        try:
            vmdks, _ctrl, firmware, guest_os = vmware_inject.parse_vmx(vmx_path)
        except vmware_inject.InjectError as e:
            # 解析/加密检测失败：转成 QemuError，让 api.py 正常回 400（否则变 500）
            raise QemuError(str(e)) from e
        vmdk = vmdks[0] if vmdks else None
        extra_vmdks = vmdks[1:]           # 附加数据盘（E 盘等），也要挂上
        if not vmdk or not vmdk.exists():
            raise QemuError(f"vmdk 磁盘不存在（移动硬盘没插？）：{vmdk}")
        for ev in extra_vmdks:
            if not ev.exists():
                raise QemuError(f"附加磁盘不存在（移动硬盘没插？）：{ev}")
        disk = _dir(topology_id) / f"{node_id}.qcow2"
        # 附加数据盘也做 overlay（backing 指回原 vmdk，零拷贝），全挂上才不丢盘
        extra_disks: list[Path] = []
        for i, ev in enumerate(extra_vmdks):
            eo = _dir(topology_id) / f"{node_id}-d{i + 1}.qcow2"
            if not eo.exists():
                p = subprocess.run(
                    [QEMU_IMG, "create", "-f", "qcow2", "-F", "vmdk",
                     "-b", str(ev), str(eo)],
                    capture_output=True, text=True, timeout=120,
                )
                if p.returncode != 0:
                    raise QemuError("创建附加盘 overlay 失败：" + (p.stderr or p.stdout).strip()[:200])
            extra_disks.append(eo)
        boot_file = _dir(topology_id) / f"{node_id}.boot"
        uefi = firmware == "efi"
        if uefi:
            # UEFI/GPT：不做 convert/IDE 注入（SATA/NVMe 驱动系统自带），直接建 overlay
            # （backing 指回 vmdk，本地只留写入差异），用 OVMF 固件 + 匹配原控制器启动。
            if not disk.exists():
                p = subprocess.run(
                    [QEMU_IMG, "create", "-f", "qcow2", "-F", "vmdk",
                     "-b", str(vmdk), str(disk)],
                    capture_output=True, text=True, timeout=120,
                )
                if p.returncode != 0:
                    raise QemuError("创建 overlay 失败：" + (p.stderr or p.stdout).strip()[:200])
            disk_fmt = "qcow2"
            controller_from_vmx = _ctrl if _ctrl in ("sata", "nvme", "lsi", "megasas", "ide") else "sata"
            boot_grub = False
        elif guest_os == "windows":
            # 老 Windows（MBR + BIOS，Win7/Win2003 等）：convert → 注入 IDE 驱动 → grub 链加载
            if not disk.exists():
                # 首次启动：convert vmdk → raw 注入 → 转 overlay（只留 system hive 差异）
                try:
                    bootloader = vmware_inject.prepare_overlay(vmdk, disk)
                except vmware_inject.InjectError as e:
                    raise QemuError(str(e)) from e
                boot_file.write_text(bootloader)
            # 引导器类型：首次启动时缓存到 .boot 文件（overlay 的 backing 根目录 pytsk3 读不到）
            if boot_file.exists() and boot_file.read_text().strip() == "bootmgr":
                grub_img_name = "grub-bootmgr.img"
            disk_fmt = "qcow2"
            controller_from_vmx = "ide"   # 注入后统一走 IDE 控制器
            boot_grub = True               # grub 链加载 NTLDR/BOOTMGR（绕开磁盘几何问题）
        else:
            # Linux/其他（麒麟、Ubuntu 等，MBR + BIOS）：不走 IDE 注入那套 Windows 流程，
            # 直接 overlay（backing 指回 vmdk）+ 匹配原控制器（scsi/sata）+ 直接启动，
            # Linux 自己的 GRUB 引导
            if not disk.exists():
                p = subprocess.run(
                    [QEMU_IMG, "create", "-f", "qcow2", "-F", "vmdk",
                     "-b", str(vmdk), str(disk)],
                    capture_output=True, text=True, timeout=120,
                )
                if p.returncode != 0:
                    raise QemuError("创建 overlay 失败：" + (p.stderr or p.stdout).strip()[:200])
            disk_fmt = "qcow2"
            # parse_vmx 已把控制器归一化成 QEMU 控制器名（lsi/megasas/nvme/sata/ide）
            controller_from_vmx = _ctrl if _ctrl in ("sata", "nvme", "lsi", "megasas", "ide") else "sata"
            boot_grub = False
    else:
        disk = disk_path(topology_id, node_id)
        _ensure_disk(disk, int(cfg.get("disk_gb") or 20))
        disk_fmt = "qcow2"

    port = vnc_port_for(node_id)
    display = vnc_display_for(node_id)
    mem = int(cfg.get("memory_mb") or 2048)
    cpus = int(cfg.get("cpus") or cfg.get("cpu") or 2)   # 前端属性面板写的是 cpu，两个都认
    iso = (cfg.get("iso") or "").strip()

    # 芯片组：UEFI(GPT) 用 q35（原生 SATA/NVMe + pflash 支持）；老 Windows 用 pc（i440fx）
    machine = "q35" if uefi else ("pc" if boot_grub else (cfg.get("machine") or "pc").strip())
    # CPU：UEFI 新系统用 host（KVM 直通，性能好）；grub 链加载的老 Windows 默认 qemu64，
    # 避免 NTLDR 被 host 的现代特性（XSAVE 等）卡死引导。
    cpu_model = (cfg.get("cpu_model")
                 or ("host" if uefi else ("qemu64" if boot_grub else ("host" if Path("/dev/kvm").exists() else "max")))).strip()
    args = [
        QEMU_BIN,
        "-name", f"shapan-{node_id[:8]}",
        "-machine", f"{machine},accel=kvm:tcg",
        "-cpu", cpu_model,
        "-m", str(mem),
        "-smp", str(cpus),
    ]
    if uefi:
        # OVMF 固件：CODE 只读 + VARS 每节点一份可写副本（存 UEFI 启动项 / NVRAM）
        if not Path(OVMF_CODE).exists():
            raise QemuError(f"缺 OVMF 固件：{OVMF_CODE}（装 edk2-ovmf 或 ovmf 包）")
        vars_file = _dir(topology_id) / f"{node_id}-VARS.fd"
        if not vars_file.exists():
            shutil.copy(OVMF_VARS, vars_file)
        args += [
            "-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
            "-drive", f"if=pflash,format=raw,file={vars_file}",
        ]

    # 磁盘控制器：从 VMware 迁过来的 Windows 认的是 LSI Logic SCSI，直接换 SATA 会 0x7B 蓝屏，
    # 所以 controller 可配（sata 默认 / lsi / ide）。
    controller = controller_from_vmx or (cfg.get("controller") or "sata").strip().lower()
    drive_opt = f"file={disk},if=none,id=disk0,cache=writeback"
    if disk_fmt != "auto":
        drive_opt = f"file={disk},format={disk_fmt},if=none,id=disk0,cache=writeback"
    else:
        drive_opt = f"file={disk},if=none,id=disk0,cache=writeback"
    if controller == "lsi":
        args += ["-device", "lsi53c895a,id=scsi0",
                 "-drive", drive_opt,
                 "-device", "scsi-hd,drive=disk0,bus=scsi0.0"]
    elif controller == "megasas":
        # VMware 的 lsisas1068 = LSI SAS，QEMU 对应 megasas；Win7 装过它的驱动就能引导
        args += ["-device", "megasas,id=scsi0",
                 "-drive", drive_opt,
                 "-device", "scsi-hd,drive=disk0,bus=scsi0.0"]
    elif controller == "nvme":
        # VMware nvme0 → QEMU nvme（QEMU 5.0+ drive= 直接挂默认 namespace）
        args += ["-drive", drive_opt,
                 "-device", "nvme,drive=disk0,serial=shapan1"]
    elif controller == "ide":
        # IDE 不能用 if=none 那条 drive_opt（那样盘根本没挂上去，会 "not a bootable disk"）
        ide_opt = f"file={disk},if=ide,cache=writeback"
        if disk_fmt != "auto":
            ide_opt = f"file={disk},format={disk_fmt},if=ide,cache=writeback"
        if boot_grub:
            # VMware 迁来的 Windows：grub 作为 hd0 链加载 NTLDR/BOOTMGR，磁盘挂 hd1
            # （grub 的 grub.cfg 里 set root=(hd1,msdos1) + ntldr /ntldr 或 /bootmgr）
            grub_img = GRUB_DIR / grub_img_name
            if not grub_img.exists():
                raise QemuError(f"grub 启动盘缺失：{grub_img}")
            args += ["-drive", f"file={grub_img},format=raw,if=ide",
                     "-drive", ide_opt]
        else:
            args += ["-drive", ide_opt]
    else:
        args += ["-device", "ich9-ahci,id=sata",
                 "-drive", drive_opt,
                 "-device", "ide-hd,drive=disk0,bus=sata.2"]

    # 附加数据盘（E 盘等）：统一挂独立的 SATA 控制器，Windows 自带 AHCI 驱动，
    # 盘符由 Windows 按注册表持久分配（数据不丢，原盘符通常不变）
    if extra_disks:
        args += ["-device", "ich9-ahci,id=sata-extra"]
        for idx, eo in enumerate(extra_disks):
            args += ["-drive", f"file={eo},format=qcow2,if=none,id=edisk{idx},cache=writeback",
                     "-device", f"ide-hd,drive=edisk{idx},bus=sata-extra.{idx}"]

    # link 模式导入的外部磁盘：默认加 -snapshot，写操作走临时覆盖层，
    # 不会污染 VMware/VirtualBox 原来的磁盘（关掉就丢改动，要持久就用 convert 模式）
    if cfg.get("snapshot"):
        args += ["-snapshot"]

    mon_sock = pid_file.with_suffix(".mon")
    # 鼠标：usb-tablet 绝对定位（VNC 点哪就是哪）。VMware 迁来的老 Windows 没有 USB 3.0
    # 驱动，挂在 qemu-xhci 上的 usb-tablet 识别不了会退回 PS/2 相对鼠标（点击漂），
    # 所以老系统用 USB 2.0 的 piix3-usb-uhci；现代系统（kali 等）才用 qemu-xhci。
    usb_ctrl = "piix3-usb-uhci" if boot_grub else "qemu-xhci"
    # 显卡：VMware 迁来的 Windows 已离线注入 QXL 驱动（qxl.sys + 注册表），
    # 用 -vga qxl 上高分辨率（否则标准 VGA 只有 800x600 桌面挤成一团）。
    vga_opt = ["-vga", "qxl"] if boot_grub else []
    # 网络：有网卡清单就接沙盘二层（eth0=管理口，eth1+=业务口，qemu-bridge-helper 接 docker
    # bridge + 指定 MAC 供 dnsmasq 静态绑定），否则退回 user NAT 兜底。
    nics = cfg.get("nics") or []
    net_args = []
    if nics:
        for i, nic in enumerate(nics):
            net_args += ["-netdev", f"bridge,id=n{i},br={nic['br']},helper={QEMU_BRIDGE_HELPER}",
                         "-device", f"e1000,netdev=n{i},mac={nic['mac']}"]
    else:
        net_args += ["-netdev", f"user,id=n1,hostfwd=tcp:127.0.0.1:{port + 200}-:22",
                     "-device", "e1000,netdev=n1"]
    args += [
        *net_args,
        *vga_opt,
        "-device", usb_ctrl,
        "-device", "usb-tablet",
        "-vnc", f"127.0.0.1:{display}",
        "-display", "none",
        "-monitor", f"unix:{mon_sock},server=on,wait=off",
        "-daemonize",
        "-pidfile", str(pid_file),
        "-uuid", hashlib.md5(node_id.encode()).hexdigest()[:8] + "-0000-0000-0000-000000000000",
    ]
    if iso:
        if not Path(iso).exists():
            raise QemuError(f"ISO 不存在：{iso}")
        args += ["-drive", f"file={iso},media=cdrom,readonly=on", "-boot", "order=d,menu=on"]
    else:
        args += ["-boot", "order=c,menu=on"]

    p = subprocess.run(args, capture_output=True, text=True, timeout=90)
    if p.returncode != 0:
        raise QemuError("qemu 启动失败：" + (p.stderr or p.stdout).strip()[:300])

    return {
        "status": "running",
        "vnc_port": port,
        "pid": int(pid_file.read_text()) if pid_file.exists() else 0,
        "disk": str(disk),
        "iso": iso or None,
        "vnc_addr": f"127.0.0.1:{port}",
    }


def stop(topology_id: str, node_id: str) -> dict:
    pid_file = pid_path(topology_id, node_id)
    if not _pid_alive(pid_file):
        pid_file.unlink(missing_ok=True)
        return {"status": "stopped"}
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 15)          # 先温和退出（QEMU 收到 SIGTERM 会正常关盘）
        for _ in range(20):
            import time
            time.sleep(0.2)
            try:
                os.kill(pid, 0)
            except OSError:
                break
        else:
            os.kill(pid, 9)
    except (ValueError, OSError):
        pass
    pid_file.unlink(missing_ok=True)
    return {"status": "stopped"}


def _mon_send(s, cmd: str, pause: float = 0.04) -> None:
    """往 QEMU monitor 敲一条命令（丢掉回显，免得缓冲区堆满）。"""
    import time
    try:
        s.sendall((cmd + "\n").encode())
    except OSError:
        return
    time.sleep(pause)
    try:
        s.recv(65536)
    except OSError:
        pass


def guest_open_terminal(topology_id: str, node_id: str, windows: bool = True) -> dict:
    """给运行中的 QEMU 虚拟机弹一个终端窗口 —— 不用在客机里装东西、也不用账号。

    用 QEMU monitor 的 sendkey 模拟键盘：Windows = Win+R → 输入 cmd → 回车；
    其它系统 = Ctrl+Alt+T（桌面环境通用的开终端快捷键）。配合前端 noVNC「桌面」画面，
    用户在画面上直接打字就行。和 SSH 账号无关 —— 导入任何一台虚拟机都能用同一套。
    """
    import socket
    import time

    sock = pid_path(topology_id, node_id).with_suffix(".mon")
    if not sock.exists():
        raise QemuError("找不到虚拟机 monitor socket：虚拟机可能没在运行")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(str(sock))
    except OSError as e:
        raise QemuError("连不上虚拟机 monitor：" + str(e)) from e
    try:
        try:
            s.recv(65536)
        except OSError:
            pass
        if windows:
            _mon_send(s, "sendkey meta_l-r")
            time.sleep(0.9)           # 等“运行”框弹出来
            for ch in "cmd":
                _mon_send(s, "sendkey " + ch)
            _mon_send(s, "sendkey ret")
        else:
            _mon_send(s, "sendkey ctrl-alt-t")
    finally:
        try:
            s.close()
        except OSError:
            pass
    return {"ok": True, "kind": "cmd" if windows else "terminal"}


_CHAR_KEY = {
    " ": "spc", ".": "dot", "/": "slash", "-": "minus", "\\": "backslash",
    ":": "shift-semicolon", "_": "shift-minus", ",": "comma",
}


def _type_str(s, text: str) -> None:
    """往虚拟机里逐字符敲字符串（QEMU monitor sendkey）。"""
    for ch in text:
        if ch.isalpha() and ch.isupper():
            key = "shift-" + ch.lower()
        else:
            key = _CHAR_KEY.get(ch, ch)
        _mon_send(s, "sendkey " + key)


def guest_renew_dhcp(topology_id: str, node_id: str, windows: bool = True,
                     wait: float = 8.0) -> dict:
    """用虚拟键盘让虚拟机重新 DHCP —— 不用账号、也不用重启虚拟机。

    Windows：Win+R 调出“运行”框 → 输入 `cmd /c ipconfig /renew` → 回车，
    黑窗一闪自己关，租约续完路由表就按新的 DHCP option 121 更新。
    （之前为了刷路由直接重启虚拟机，用户正在 ping 时会莫名其妙看到机器重启。）
    """
    import socket
    import time

    if not windows:
        return {"ok": False, "reason": "只支持 Windows 客机"}
    sock = pid_path(topology_id, node_id).with_suffix(".mon")
    if not sock.exists():
        raise QemuError("找不到虚拟机 monitor socket：虚拟机可能没在运行")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(str(sock))
    except OSError as e:
        raise QemuError("连不上虚拟机 monitor：" + str(e)) from e
    try:
        try:
            s.recv(65536)
        except OSError:
            pass
        _mon_send(s, "sendkey meta_l-r")
        time.sleep(0.9)           # 等“运行”框弹出来
        _type_str(s, "cmd /c ipconfig /renew")
        _mon_send(s, "sendkey ret")
    finally:
        try:
            s.close()
        except OSError:
            pass
    time.sleep(wait)
    return {"ok": True}


def status(topology_id: str, node_id: str) -> dict:
    pid_file = pid_path(topology_id, node_id)
    alive = _pid_alive(pid_file)
    return {
        "status": "running" if alive else "stopped",
        "vnc_port": vnc_port_for(node_id),
        "vnc_addr": f"127.0.0.1:{vnc_port_for(node_id)}" if alive else "",
        "disk": str(disk_path(topology_id, node_id)),
    }


def purge(topology_id: str, node_id: str) -> None:
    stop(topology_id, node_id)
    for p in (disk_path(topology_id, node_id),):
        p.unlink(missing_ok=True)
