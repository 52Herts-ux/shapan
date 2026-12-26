"""网络工具：DNS 查询 / 端口探测 / HTTP 探测 / CIDR 计算。

沙盘右侧「网络」按钮用这几个接口，替代原来"提示 M3 才能用"的占位。
全部走纯 Python 标准库，不依赖 nmap 等外部工具，也不碰宿主网络配置。
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# 端口探测上限，避免误点把整个 1-65535 扫一遍
MAX_PORTS = 512
DEFAULT_TIMEOUT = 1.0
MAX_WORKERS = 128


class NetToolError(Exception):
    pass


def dns_lookup(host: str) -> dict[str, Any]:
    """正向解析（A/AAAA）+ 反向 PTR。"""
    host = (host or "").strip()
    if not host:
        raise NetToolError("host 不能为空")

    addrs: list[dict[str, str]] = []
    seen: set[str] = set()
    t0 = time.time()
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise NetToolError(f"解析失败：{e}") from e
    except OSError as e:
        raise NetToolError(f"解析失败：{e}") from e
    elapsed = round((time.time() - t0) * 1000, 1)

    for info in infos:
        fam, _, _, _, sa = info
        addr = str(sa[0])
        if addr in seen:
            continue
        seen.add(addr)
        fam_name = "IPv6" if fam == socket.AF_INET6 else "IPv4"
        ptr = ""
        try:
            ptr = socket.gethostbyaddr(addr)[0]
        except (socket.herror, socket.gaierror, OSError):
            ptr = ""
        addrs.append({"address": addr, "family": fam_name, "ptr": ptr})

    return {"host": host, "addresses": addrs, "elapsed_ms": elapsed}


def parse_ports(spec: str) -> list[int]:
    """支持 "22,80,443" / "1-1024" / 混合。"""
    ports: list[int] = []
    for chunk in str(spec or "").replace(" ", "").split(","):
        if not chunk:
            continue
        if "-" in chunk:
            a, _, b = chunk.partition("-")
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                continue
            if lo > hi:
                lo, hi = hi, lo
            ports.extend(range(lo, hi + 1))
        else:
            try:
                ports.append(int(chunk))
            except ValueError:
                continue
    ports = [p for p in ports if 0 < p < 65536]
    # 去重保序
    seen: set[int] = set()
    uniq = [p for p in ports if not (p in seen or seen.add(p))]
    return uniq[:MAX_PORTS]


def _probe(host: str, port: int, timeout: float) -> dict[str, Any]:
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"port": port, "open": True, "ms": round((time.time() - t0) * 1000, 1), "error": ""}
    except socket.timeout:
        return {"port": port, "open": False, "ms": round((time.time() - t0) * 1000, 1), "error": "timeout"}
    except OSError as e:
        return {"port": port, "open": False, "ms": round((time.time() - t0) * 1000, 1), "error": str(e)}


def port_probe(host: str, spec: str, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    host = (host or "").strip()
    if not host:
        raise NetToolError("host 不能为空")
    ports = parse_ports(spec)
    if not ports:
        raise NetToolError("端口范围无效（例：22,80,443 或 1-1024）")
    timeout = max(0.2, min(float(timeout or DEFAULT_TIMEOUT), 5.0))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(ports))) as pool:
        results = list(pool.map(lambda p: _probe(host, p, timeout), ports))
    elapsed = round((time.time() - t0) * 1000, 0)

    results.sort(key=lambda r: (not r["open"], r["port"]))
    return {
        "host": host,
        "scanned": len(ports),
        "open": [r for r in results if r["open"]],
        "closed_count": sum(1 for r in results if not r["open"]),
        "all": results,
        "elapsed_ms": elapsed,
        "truncated": len(parse_ports(spec)) > MAX_PORTS,
    }


def http_probe(url: str, timeout: float = 5.0) -> dict[str, Any]:
    """只看状态码和响应头，最多读 8KB body（够看 title / Server）。"""
    url = (url or "").strip()
    if not url:
        raise NetToolError("URL 不能为空")
    if "://" not in url:
        url = "http://" + url

    import urllib.error
    import urllib.request

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(url, headers={"User-Agent": "shapan-net-tool/1.0"}, method="GET")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=max(1.0, min(timeout, 20.0)), context=ctx) as resp:
            raw = resp.read(8192)
            headers = dict(resp.headers.items())
            status = resp.status
            reason = resp.reason
            final_url = resp.geturl()
    except urllib.error.HTTPError as e:
        raw = e.read(8192) if hasattr(e, "read") else b""
        headers = dict(e.headers.items()) if e.headers else {}
        status = e.code
        reason = e.reason
        final_url = url
    except Exception as e:  # noqa: BLE001 - 网络异常种类多，统一回报
        raise NetToolError(f"请求失败：{e}") from e
    elapsed = round((time.time() - t0) * 1000, 0)

    title = ""
    try:
        text = raw.decode("utf-8", "replace")
        low = text.lower()
        i = low.find("<title")
        if i >= 0:
            j = text.find(">", i)
            k = text.find("</title>", j)
            if j > 0 and k > j:
                title = text[j + 1 : k].strip()[:200]
    except Exception:  # noqa: BLE001
        title = ""

    return {
        "url": final_url,
        "status": status,
        "reason": reason,
        "headers": headers,
        "title": title,
        "elapsed_ms": elapsed,
        "server": headers.get("Server", ""),
        "powered_by": headers.get("X-Powered-By", ""),
    }


def cidr_info(cidr: str) -> dict[str, Any]:
    cidr = (cidr or "").strip()
    if not cidr:
        raise NetToolError("请输入网段，例：192.168.1.0/24")
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError as e:
        raise NetToolError(f"网段格式不对：{e}") from e

    hosts = list(net.hosts()) if net.num_addresses > 2 else list(net)
    first = str(hosts[0]) if hosts else ""
    last = str(hosts[-1]) if hosts else ""
    return {
        "cidr": str(net),
        "version": net.version,
        "netmask": str(net.netmask),
        "hostmask": str(net.hostmask),
        "prefixlen": net.prefixlen,
        "num_addresses": net.num_addresses,
        "usable_hosts": max(0, net.num_addresses - 2),
        "first_usable": first,
        "last_usable": last,
        "is_private": net.is_private,
        "broadcast": str(net.broadcast_address) if net.version == 4 else "",
        "sample": [str(h) for h in hosts[:6]],
    }
