"""M3 · 连线工具：链路通断（netns 内 iptables）+ 抓包（bridge 上 tcpdump）。

实现要点：
- 所有需要 root 的网络操作都在一个特权"工具容器" `shapan-toolbox` 里做，
  它用 `--pid=host --net=host` + 必要 caps 跑，不依赖宿主机 sudo。
- 断线：`nsenter -t <容器PID> -n iptables` 进目标容器网络命名空间，
  对端 IP 加 DROP（OUTPUT -d / INPUT -s），双向生效，无需 br_netfilter。
- 抓包：直接在该拓扑 bridge（br-<netid前12位>）上 tcpdump，
  pcap 落到项目 data/pcap/<link>.pcap（跨平台路径，见 paths.py），供前端下载与包列表解析。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from .paths import PCAP_DIR

DOCKER_BIN = shutil.which("docker") or "docker"
TOOLBOX_NAME = "shapan-toolbox"
TOOLBOX_IMAGE = "shapan/toolbox:latest"
HOST_PCAP_DIR = str(PCAP_DIR)
CT_PCAP_DIR = "/pcap"


class LinkToolError(RuntimeError):
    """连线工具相关错误（容器/网络/PID 不可用等）。"""


def _run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([DOCKER_BIN, *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise LinkToolError("找不到 docker 命令")
    except subprocess.TimeoutExpired:
        raise LinkToolError(f"docker {' '.join(args[:2])} 超时（{timeout}s）")


def _safe(link_id: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_") else "-" for c in link_id)[:60] or "link"


# ---------- 工具容器 ----------

def ensure_toolbox() -> None:
    """确保工具容器在跑；没镜像/起不来时抛错。"""
    p = _run(["inspect", "--format", "{{.State.Running}}", TOOLBOX_NAME], timeout=15)
    if p.returncode == 0 and p.stdout.strip() == "true":
        return
    _run(["rm", "-f", TOOLBOX_NAME], timeout=30)
    if _run(["image", "inspect", TOOLBOX_IMAGE], timeout=15).returncode != 0:
        raise LinkToolError(
            "缺少工具镜像 shapan/toolbox:latest（alpine + iptables + tcpdump + util-linux），"
            "请先构建：docker build -t shapan/toolbox:latest ."
        )
    os.makedirs(HOST_PCAP_DIR, exist_ok=True)
    p = _run([
        "run", "-d", "--name", TOOLBOX_NAME,
        "--pid=host", "--net=host",
        "--cap-add", "SYS_ADMIN", "--cap-add", "SYS_PTRACE",
        "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW",
        "--security-opt", "apparmor=unconfined",
        "-v", f"{HOST_PCAP_DIR}:{CT_PCAP_DIR}",
        "--entrypoint", "sleep", TOOLBOX_IMAGE, "infinity",
    ], timeout=90)
    if p.returncode != 0:
        raise LinkToolError("启动工具容器失败：" + (p.stderr or p.stdout).strip())


def _tb(args: list[str], timeout: int = 30, check: bool = True) -> subprocess.CompletedProcess:
    ensure_toolbox()
    p = _run(["exec", TOOLBOX_NAME, *args], timeout=timeout)
    if check and p.returncode != 0:
        raise LinkToolError((p.stderr or p.stdout).strip() or "工具容器执行失败")
    return p


def toolbox_ready() -> bool:
    try:
        ensure_toolbox()
        return True
    except LinkToolError:
        return False


# ---------- 网络/PID 定位 ----------

def container_pid(container: str) -> int:
    p = _run(["inspect", "-f", "{{.State.Pid}}", container], timeout=15)
    if p.returncode != 0:
        raise LinkToolError("容器不存在：" + container)
    try:
        pid = int(p.stdout.strip())
    except ValueError:
        raise LinkToolError("容器 PID 异常：" + p.stdout.strip())
    if pid <= 0:
        raise LinkToolError("容器没在运行：" + container)
    return pid


def bridge_of(network: str) -> str:
    p = _run(["network", "inspect", "-f", "{{.Id}}", network], timeout=15)
    if p.returncode != 0:
        raise LinkToolError("网络不存在：" + network)
    return "br-" + p.stdout.strip()[:12]


# ---------- 链路通断 ----------

def _rule(ch: str, peer_ip: str, drop: bool) -> list[str]:
    body = [ch, "-d" if ch == "OUTPUT" else "-s", peer_ip, "-j", "DROP"]
    return body


def set_blocked(container: str, peer_ip: str, blocked: bool) -> list[str]:
    """在容器 netns 里加/删双向 DROP 规则。返回执行过的规则文本。"""
    pid = container_pid(container)
    done: list[str] = []
    for ch, flag in (("OUTPUT", "-d"), ("INPUT", "-s")):
        base = ["nsenter", "-t", str(pid), "-n", "iptables"]
        spec = [ch, flag, peer_ip, "-j", "DROP"]
        p = _tb([*base, "-C", *spec], check=False)
        exists = p.returncode == 0
        if blocked:
            if not exists:
                _tb([*base, "-I", *spec])
            done.append(f"{'-I' if not exists else '已存在'} {ch} {flag} {peer_ip} DROP")
        else:
            if exists:
                _tb([*base, "-D", *spec])
            done.append(f"{'-D' if exists else '无规则'} {ch} {flag} {peer_ip} DROP")
    return done


def list_rules(container: str) -> list[str]:
    pid = container_pid(container)
    p = _tb(["nsenter", "-t", str(pid), "-n", "iptables", "-S", "INPUT", "OUTPUT"], check=False)
    return [l for l in (p.stdout or "").splitlines() if "DROP" in l]


# ---------- 抓包 ----------

def pcap_path(link_id: str) -> str:
    return os.path.join(HOST_PCAP_DIR, _safe(link_id) + ".pcap")


def start_capture(link_id: str, bridge: str, ip_a: str = "", ip_b: str = "") -> dict:
    """在给定 bridge 上后台抓全部流量，写 <link>.pcap（-U 实时落盘）。

    不过滤 IP：每根线是独立 bridge，桥上只有这根线的流量；而且跨线
    （如 Kali 经路由器访问 DVWA）的包源/目标是第三方的 IP，
    按线两端 IP 过滤会把这些转发流量全丢掉。
    """
    ensure_toolbox()
    os.makedirs(HOST_PCAP_DIR, exist_ok=True)
    name = _safe(link_id) + ".pcap"
    log = _safe(link_id) + ".log"
    _tb(["sh", "-c", f"pkill -f '[t]cpdump .*{name}' >/dev/null 2>&1; rm -f {CT_PCAP_DIR}/{name} {CT_PCAP_DIR}/{log}; true"])
    cmd = (f"tcpdump -i {bridge} -n -s 0 -U -w {CT_PCAP_DIR}/{name} "
           f"> {CT_PCAP_DIR}/{log} 2>&1")
    ensure_toolbox()
    # -d：容器内后台执行，立即返回，tcpdump 持续写盘
    try:
        # 不接管道：nohup 后的 tcpdump 会握着管道让 docker CLI 不返回
        subprocess.run([DOCKER_BIN, "exec", "-d", TOOLBOX_NAME, "sh", "-c", cmd],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
    except subprocess.TimeoutExpired:
        pass
    except FileNotFoundError:
        raise LinkToolError("找不到 docker 命令")
    return {"link": link_id, "bridge": bridge, "filter": "(整根线的全部流量)", "file": pcap_path(link_id), "running": True}


def stop_capture(link_id: str) -> dict:
    name = _safe(link_id) + ".pcap"
    _tb(["sh", "-c", f"pkill -f '[t]cpdump .*{name}' >/dev/null 2>&1; true"], check=False)
    return {"link": link_id, "running": False, "file": pcap_path(link_id)}


def capture_running(link_id: str) -> bool:
    name = _safe(link_id) + ".pcap"
    p = _tb(["sh", "-c", f"pgrep -f '[t]cpdump .*{name}' >/dev/null 2>&1 && echo 1 || echo 0"], check=False)
    return (p.stdout or "").strip() == "1"


_PKT_RE = re.compile(r"^(?:(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d\.\d+)\s+)?(IP6?|ARP|ICMP6?)\s+(\S+)\s*>\s*(\S+):\s*(.*)$")


def _split_hostport(s: str) -> tuple[str, str]:
    """10.66.58.2.54321 -> (10.66.58.2, 54321)；IPv6 原样保留。"""
    if s.count(".") == 4:
        host, _, port = s.rpartition(".")
        if port.isdigit():
            return host, port
    return s, ""


def _split_blocks(text: str) -> list[list[str]]:
    """tcpdump -XX 输出按包切块：每块 = [头部行, hex 行...]。"""
    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in text.splitlines():
        if re.match(r"^\d{4}-\d\d-\d\d", line):
            if cur:
                blocks.append(cur)
            cur = [line]
        elif line.startswith("\t0x") or line.strip().startswith("0x"):
            cur.append(line.strip())
        elif cur and not line.strip():
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return blocks


def _block_ascii(block: list[str], max_len: int = 800) -> str:
    """包 hex 行还原成 ASCII（latin-1），用于识别 HTTP 请求行等应用层内容。"""
    hex_text = "\n".join(block[1:])
    clean = re.sub(r"^0x[0-9a-f]+:\s*", "", hex_text, flags=re.M)
    clean = re.sub(r"[^0-9a-fA-F]", "", clean)
    if not clean:
        return ""
    clean = clean[: max_len * 2]
    if len(clean) % 2:
        clean = clean[:-1]                 # 奇数长度补不成字节，截掉尾巴
    try:
        return bytes.fromhex(clean).decode("latin-1", "replace")
    except ValueError:
        return ""


_APP_PORTS = {
    "80": "HTTP", "8080": "HTTP", "8000": "HTTP",
    "443": "TLS", "8443": "TLS",
    "22": "SSH", "23": "Telnet",
    "53": "DNS",
    "21": "FTP",
    "25": "SMTP",
    "110": "POP3",
    "143": "IMAP",
    "3306": "MySQL", "5432": "PostgreSQL", "6379": "Redis", "27017": "MongoDB",
    "3389": "RDP", "5900": "VNC",
}


def _http_line(ascii_text: str) -> str:
    """从 payload 里找 HTTP 请求行/状态行（Wireshark 信息列风格）。"""
    m = re.search(r"(GET|POST|PUT|DELETE|HEAD|OPTIONS|PATCH)\s+(\S+)\s+(HTTP/\d\.\d)", ascii_text)
    if m:
        return f"{m.group(1)} {m.group(2)} {m.group(3)}"
    m = re.search(r"HTTP/\d\.\d\s+(\d{3})(?:\s+([A-Za-z ]+))?", ascii_text)
    if m:
        return f"HTTP/1.1 {m.group(1)}" + (f" {m.group(2).strip()}" if m.group(2) else "")
    return ""


def _ws_info(info: str, app: str, sp: str, dp: str, ascii_text: str) -> str:
    """Wireshark 信息列风格摘要。"""
    if app == "HTTP":
        # tcpdump -XX 对 80 端口会自动标 "HTTP: GET / HTTP/1.1"，优先用它
        m = re.search(r"HTTP:\s*(.+)$", info)
        if m:
            return m.group(1).strip()[:120]
        line = _http_line(ascii_text)
        if line:
            return line
    if app == "TLS":
        m = re.search(r"Client Hello", ascii_text)
        if m:
            return "Client Hello"
        m = re.search(r"Server Hello", ascii_text)
        if m:
            return "Server Hello"
        return "Application Data"
    if app == "DNS":
        qm = re.search(r"(\S+\.[A-Za-z]{2,})", ascii_text[12:] if len(ascii_text) > 12 else ascii_text)
        return ("Standard query " + (qm.group(1) if qm else ""))[:60] if qm else "Standard query"
    # TCP flags → [SYN] / [SYN, ACK] / [ACK] / [PSH, ACK] ...
    fm = re.search(r"Flags\s*\[([^\]]+)\]", info)
    if fm:
        flags = fm.group(1).strip()      # tcpdump 风格："S."、"P."、"F"、"."（点号=ACK）
        ws = []
        if "S" in flags:
            ws.append("SYN")
        if "A" in flags or "." in flags:
            ws.append("ACK")
        if "P" in flags:
            ws.append("PSH")
        if "F" in flags:
            ws.append("FIN")
        if "R" in flags:
            ws.append("RST")
        if "U" in flags:
            ws.append("URG")
        sm = re.search(r"seq\s+(\d+)", info)
        am = re.search(r"ack\s+(\d+)", info)
        lm = re.search(r"length\s+(\d+)", info)
        parts = [f"[{', '.join(ws)}]"] if ws else []
        if sm:
            parts.append(f"Seq={sm.group(1)}")
        if am and "A" in flags:
            parts.append(f"Ack={am.group(1)}")
        if lm:
            parts.append(f"Len={lm.group(1)}")
        if dp:
            parts.insert(0, f"{sp} → {dp}" if sp else dp)
        return " ".join(parts)
    # 无 flags（ICMP/UDP/ARP）：tcpdump 原始 info 去掉末尾 length
    clean = re.sub(r",?\s*length\s+\d+\s*$", "", info).strip()
    return clean[:100] or info[:100]


def capture_packets(link_id: str, limit: int = 200, bpf: str = "") -> list[dict]:
    """读 pcap 解析成包列表（Wireshark 风格：识别 HTTP/TLS/SSH 等应用协议）。"""
    name = _safe(link_id) + ".pcap"
    args = ["tcpdump", "-r", f"{CT_PCAP_DIR}/{name}", "-n", "-tttt", "-XX"]
    if bpf:
        # BPF 读过滤（和 Wireshark 的 display filter 语法不同，这里用 tcpdump 那套）
        args += [bpf]
    p = _tb(args, timeout=60, check=False)
    text = p.stdout or ""
    if not text and p.returncode != 0:
        return []
    rows: list[dict] = []
    for block in _split_blocks(text):
        if not block:
            continue
        header = block[0].strip()
        m = _PKT_RE.match(header)
        if not m:
            continue
        ts, proto_raw, src, dst, info = m.groups()
        sh, sp = _split_hostport(src)
        dh, dp = _split_hostport(dst)
        ascii_text = _block_ascii(block)
        # 应用层识别：优先 payload 里的 HTTP 行，再按端口
        app = ""
        if "HTTP/" in ascii_text:
            app = "HTTP"
        else:
            app = _APP_PORTS.get(dp or "") or _APP_PORTS.get(sp or "") or ""
        transport = "TCP" if "Flags" in info or (sp or dp) else (proto_raw if proto_raw != "IP" else "")
        if proto_raw in ("ICMP", "ICMP6"):
            transport = proto_raw
        elif "ICMP" in info:
            transport = "ICMP"
        proto = app or transport or proto_raw
        length = ""
        lm = re.search(r"length\s+(\d+)", info)
        if lm:
            length = lm.group(1)
        rows.append({
            "no": len(rows) + 1,
            "time": (ts or "")[11:23] if ts else "",
            "full_ts": ts or "",
            "proto": proto,
            "src": sh, "sport": sp,
            "dst": dh, "dport": dp,
            "len": length,
            "info": _ws_info(info, app, sp, dp, ascii_text)[:140],
        })
    return rows[-limit:]


def capture_packet_detail(link_id: str, idx: int) -> dict:
    """取第 idx 个包（1 起）的十六进制转储 + 粗略分层。

    tcpdump -XX 会打出 "0x0000:  4500 ..." 这种行，一次全量解析再按空行切段，
    比逐包调用便宜（pcap 一般不大）。
    """
    name = _safe(link_id) + ".pcap"
    p = _tb(["tcpdump", "-r", f"{CT_PCAP_DIR}/{name}", "-n", "-tttt", "-XX"], timeout=60, check=False)
    text = p.stdout or ""
    if not text:
        raise LinkToolError("pcap 是空的，先抓一点流量")

    blocks: list[list[str]] = []
    cur: list[str] = []
    for line in text.splitlines():
        if re.match(r"^\d{4}-\d\d-\d\d", line):
            if cur:
                blocks.append(cur)
            cur = [line]
        elif line.startswith("\t0x") or line.strip().startswith("0x"):
            cur.append(line.strip())
        elif cur and not line.strip():
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)

    if idx < 1 or idx > len(blocks):
        raise LinkToolError(f"没有第 {idx} 个包（一共 {len(blocks)} 个）")

    block = blocks[idx - 1]
    header = block[0]
    hexlines = block[1:]
    hex_text = "\n".join(hexlines)
    # 0x0000:  4500 003c ...  -> 连续 hex
    clean = re.sub(r"^0x[0-9a-f]+:\s*", "", hex_text, flags=re.M)
    clean = re.sub(r"[^0-9a-fA-F]", "", clean)
    raw_len = len(clean) // 2 if clean else 0

    layers: list[dict] = [{"name": "Frame", "fields": [
        ["Frame Number", str(idx)],
        ["Captured Length", str(raw_len)],
        ["Summary", header[:200]],
    ]}]

    # tcpdump 两种行格式：
    #   IP : "2026-… IP 10.0.0.1.1234 > 10.0.0.2.80: Flags [S], …"
    #   ARP: "2026-… ARP, Request who-has 10.0.0.2 tell 10.0.0.1, length 28"
    h = header.strip()
    m = re.match(r"^(\S+\s+\S+)\s+(IP6?|ICMP6?),?\s+(\S+)\s*>\s*(\S+):\s*(.*)$", h)
    if m:
        ts, proto, src, dst, info = m.groups()
        sh, sp = _split_hostport(src)
        dh, dp = _split_hostport(dst)
        layers.append({"name": "Internet Protocol", "fields": [
            ["Protocol", proto], ["Source", sh], ["Destination", dh],
            ["Info", info[:200]],
        ]})
        if proto.startswith("IP") and (sp or dp):
            layers.append({"name": "Transport", "fields": [
                ["Source Port", sp or "-"], ["Destination Port", dp or "-"],
                ["Summary", info[:160]],
            ]})
        if raw_len:
            ip_off = 14 if raw_len > 14 else 0     # 以太网头 14 字节
            payload = clean[ip_off * 2:]
            if payload:
                try:
                    ascii_part = bytes.fromhex(payload[:160]).decode("latin-1", "replace")
                    layers.append({"name": "Payload (first 80 bytes)", "fields": [
                        ["ASCII", "".join(c if 32 <= ord(c) < 127 else "." for c in ascii_part)],
                    ]})
                except ValueError:
                    pass
    else:
        m2 = re.match(r"^(\S+\s+\S+)\s+(ARP),?\s+(.*)$", h)
        if m2:
            ts, proto, rest = m2.groups()
            # "Request who-has 10.0.0.2 tell 10.0.0.1, length 28"
            who = re.search(r"who-has (\S+) tell (\S+)", rest)
            layers.append({"name": "Address Resolution Protocol", "fields": [
                ["Protocol", proto],
                ["Kind", rest.split(",")[0].strip() if "," in rest else rest[:40]],
                ["Target IP", who.group(1) if who else "-"],
                ["Sender IP", who.group(2) if who else "-"],
                ["Summary", rest[:200]],
            ]})

    return {
        "no": idx,
        "header": header,
        "hex": hex_text,
        "raw_len": raw_len,
        "layers": layers,
    }


def capture_clear(link_id: str) -> dict:
    """清空抓到的包（停止抓包 → 删文件 → 重新创建空文件）。"""
    was_running = capture_running(link_id)
    if was_running:
        stop_capture(link_id)
    path = pcap_path(link_id)
    try:
        if os.path.exists(path):
            os.unlink(path)
    except OSError as e:
        raise LinkToolError(f"删不掉 pcap：{e}") from e
    # 文件没了，tcpdump -r 会报错，前端拿空列表就好
    return {"cleared": True, "was_running": was_running}


def capture_stats(link_id: str) -> dict:
    name = _safe(link_id) + ".pcap"
    path = pcap_path(link_id)
    size = os.path.getsize(path) if os.path.exists(path) else 0
    p = _tb(["sh", "-c", f"[ -f {CT_PCAP_DIR}/{name} ] && tcpdump -r {CT_PCAP_DIR}/{name} -n -q 2>/dev/null | wc -l || echo 0"],
            check=False)
    try:
        count = int((p.stdout or "0").strip().splitlines()[-1])
    except (ValueError, IndexError):
        count = 0
    return {
        "link": link_id,
        "running": capture_running(link_id),
        "packets": count,
        "bytes": size,
        "file": path,
    }
