"""镜像仓库：内置一份常用靶场 / 基础镜像 / 服务镜像清单。

参考同类产品的 /api/image-repo：能看到有哪些镜像可用、本地有没有、
缺的直接拉。比它多一步 —— 拉完可以直接「加入画布」变成一个节点。

清单里的镜像都标了来源和用途；本地已有的会标 existing，不用重复下载。
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from typing import Any

# ---------------------------------------------------------------------------
# 目录。size_mb 是拉下来之后的大致体积（用于给用户预期，不是精确值）。
# ---------------------------------------------------------------------------
CATALOG: list[dict[str, Any]] = [
    # ---- Web 靶场 ----
    {"id": "dvwa", "name": "DVWA", "image": "vulnerables/web-dvwa:latest", "category": "靶场",
     "size_mb": 510, "ports": [80], "login": "admin / password",
     "desc": "Damn Vulnerable Web App：SQL 注入 / XSS / 文件包含 / 命令注入，难度可调"},
    {"id": "sqli-labs", "name": "SQLi-Labs", "image": "acgpiano/sqli-labs:latest", "category": "靶场",
     "size_mb": 460, "ports": [80], "login": "",
     "desc": "65 关 SQL 注入练习（联合/报错/盲注/堆叠/宽字节）"},
    {"id": "pikachu", "name": "Pikachu", "image": "area39/pikachu:latest", "category": "靶场",
     "size_mb": 560, "ports": [80], "login": "",
     "desc": "皮卡丘靶场：SQL/XSS/CSRF/SSRF/反序列化/XXE 一站式"},
    {"id": "upload-labs", "name": "Upload-Labs", "image": "c0ny1/upload-labs:latest", "category": "靶场",
     "size_mb": 480, "ports": [80], "login": "",
     "desc": "文件上传绕过练习（前端校验/MIME/黑名单/条件竞争/.htaccess）"},
    {"id": "juice-shop", "name": "OWASP Juice Shop", "image": "bkimminich/juice-shop:latest", "category": "靶场",
     "size_mb": 950, "ports": [3000], "login": "",
     "desc": "现代 SPA 靶场：JWT / 越权 / 原型链污染 / 业务逻辑，100+ 挑战"},
    {"id": "webgoat", "name": "WebGoat", "image": "webgoat/webgoat:latest", "category": "靶场",
     "size_mb": 620, "ports": [8080, 9090], "login": "guest / guest",
     "desc": "OWASP 官方教学靶场，配套课程与提示"},

    # ---- CVE 复现（vulhub 系列）----
    {"id": "drupal-cve-2018-7600", "name": "Drupal 8.5.0 · CVE-2018-7600", "image": "vulhub/drupal:8.5.0",
     "category": "靶场", "size_mb": 665, "ports": [80], "login": "",
     "desc": "Drupalgeddon2 远程代码执行：/user/register 表单参数注入"},
    {"id": "one-panel-cve-2024-39908", "name": "1Panel 1.10.10 · CVE-2024-39908", "image": "vulhub/1panel:1.10.10",
     "category": "靶场", "size_mb": 768, "ports": [10086, 8080], "login": "",
     "desc": "1Panel 命令注入；面板端口 10086，登录后可用脚本提权验证"},
    {"id": "thinkphp-5023", "name": "ThinkPHP 5.0.23 · RCE", "image": "vulhub/thinkphp:5.0.23",
     "category": "靶场", "size_mb": 320, "ports": [8080], "login": "",
     "desc": "ThinkPHP 5.0.x 远程代码执行（/index.php?s=index/\\think\\app/invokefunction）；"
             "其余 Vulhub 环境多是 docker-compose 现场 build，没有现成镜像，见说明"},

    # ---- 桌面终端 / 服务器 ----
    {"id": "ubuntu-2204", "name": "Ubuntu 22.04", "image": "ubuntu:22.04", "category": "服务器",
     "size_mb": 77, "ports": [], "login": "",
     "desc": "通用 Ubuntu 基础镜像（控制台可用）"},
    {"id": "kali-desktop", "name": "Kali XFCE 桌面", "image": "shapan/kali-desktop:latest", "category": "桌面终端",
     "size_mb": 3400, "ports": [6080], "login": "",
     "desc": "本项目的 Kali 桌面镜像（XFCE + whisker + noVNC），右键「桌面」看实时画面"},
    {"id": "kali-rolling", "name": "Kali Rolling（无桌面）", "image": "kalilinux/kali-rolling:latest",
     "category": "桌面终端", "size_mb": 130, "ports": [], "login": "",
     "desc": "Kali 最小系统，控制台可用；需要图形界面请用上面的桌面版"},
    {"id": "alpine-320", "name": "Alpine 3.20", "image": "alpine:3.20", "category": "服务器",
     "size_mb": 8, "ports": [], "login": "",
     "desc": "极小基础镜像，适合做路由 / 跳板"},
    {"id": "centos-8", "name": "CentOS 8.4", "image": "centos:8.4.2105", "category": "服务器",
     "size_mb": 232, "ports": [], "login": "",
     "desc": "CentOS 8 基础镜像"},
    {"id": "debian-12", "name": "Debian 12", "image": "debian:12", "category": "服务器",
     "size_mb": 120, "ports": [], "login": "",
     "desc": "Debian bookworm 基础镜像"},

    # ---- 服务镜像 ----
    {"id": "nginx", "name": "Nginx", "image": "nginx:latest", "category": "服务器",
     "size_mb": 241, "ports": [80], "login": "",
     "desc": "Web 服务（可挂载站点做测试）"},
    {"id": "tomcat", "name": "Tomcat 9", "image": "tomcat:9-jdk17", "category": "服务器",
     "size_mb": 420, "ports": [8080], "login": "",
     "desc": "Java Web 容器（配 CVE 靶场做验证）"},
    {"id": "mysql", "name": "MySQL 8", "image": "mysql:latest", "category": "服务器",
     "size_mb": 1290, "ports": [3306], "login": "",
     "desc": "MySQL 数据库（默认随机 root 密码，用控制台看）"},
    {"id": "redis-6", "name": "Redis 6", "image": "redis:6-alpine", "category": "服务器",
     "size_mb": 43, "ports": [6379], "login": "",
     "desc": "Redis 6（做未授权访问 / 主从复制 RCE 复现）"},
    {"id": "postgres-16", "name": "PostgreSQL 16", "image": "postgres:16-alpine", "category": "服务器",
     "size_mb": 420, "ports": [5432], "login": "",
     "desc": "PostgreSQL 数据库"},

    # ---- 安全设备 ----
    {"id": "suricata", "name": "IDS/IPS Suricata", "image": "jasonish/suricata:latest", "category": "安全设备",
     "size_mb": 591, "ports": [], "login": "",
     "desc": "入侵检测 / 入侵防御，挂到链路上抓包分析"},
    {"id": "waf", "name": "WAF ModSecurity", "image": "owasp/modsecurity-crs:nginx", "category": "安全设备",
     "size_mb": 380, "ports": [80], "login": "",
     "desc": "OWASP ModSecurity WAF（nginx + CRS 规则）"},
    {"id": "cowrie", "name": "蜜罐 Cowrie", "image": "cowrie/cowrie:latest", "category": "安全设备",
     "size_mb": 620, "ports": [2222], "login": "",
     "desc": "SSH/Telnet 蜜罐，记录攻击者行为"},
]

BY_ID = {item["id"]: item for item in CATALOG}

# 拉取任务：id -> {status, percent, last, started, error}
_pull_tasks: dict[str, dict[str, Any]] = {}
_pull_lock = threading.Lock()


def local_images() -> dict[str, str]:
    """本地已有镜像 -> 体积字符串。"""
    out: dict[str, str] = {}
    try:
        p = subprocess.run(
            ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}\t{{.Size}}"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return out
    for line in (p.stdout or "").splitlines():
        if "\t" not in line:
            continue
        name, _, size = line.partition("\t")
        if name and not name.startswith("<none"):
            out[name.strip()] = size.strip()
    return out


def catalog_with_status() -> list[dict[str, Any]]:
    have = local_images()
    items: list[dict[str, Any]] = []
    for item in CATALOG:
        row = dict(item)
        img = item["image"]
        row["existing"] = img in have
        row["local_size"] = have.get(img, "")
        # 同一个镜像可能以 :latest 以外的 tag 存在，做一次宽松匹配
        if not row["existing"]:
            repo = img.rsplit(":", 1)[0] if ":" in img.rsplit("/", 1)[-1] else img
            for tag, size in have.items():
                if tag.rsplit(":", 1)[0] == repo:
                    row["existing"] = True
                    row["local_size"] = size
                    row["local_ref"] = tag
                    break
        with _pull_lock:
            task = _pull_tasks.get(item["id"])
        if task:
            row["pull"] = {k: task.get(k) for k in ("status", "percent", "last", "error")}
        items.append(row)
    return items


def _parse_progress(line: str) -> tuple[float | None, str]:
    """从 docker pull 的输出里抠进度。

    现代 docker 输出是 "abc123: Downloading [====>  ] 12.3MB/45.6MB"，
    只有部分层有百分比；拿不到就返回 None 让上层保持原值。
    """
    s = line.strip()
    if not s:
        return None, ""
    if "Download complete" in s or "Pull complete" in s:
        return None, s
    # [=====>      ]  3.2MB/12.4MB
    if "/" in s and ("MB/" in s or "kB/" in s or "GB/" in s or "B/" in s):
        tail = s[s.rfind("]") + 1 :].strip() if "]" in s else s
        part = tail.split()[0] if tail.split() else ""
        if "/" in part:
            cur, _, total = part.partition("/")
            for unit in ("GB", "MB", "kB", "B"):
                if cur.endswith(unit) and total.endswith(unit):
                    try:
                        c = float(cur[: -len(unit)])
                        t = float(total[: -len(unit)])
                        if t > 0:
                            return round(c / t * 100, 1), s
                    except ValueError:
                        break
    return None, s


def _run_pull(item_id: str, image: str) -> None:
    task = _pull_tasks[item_id]
    task.update({"status": "pulling", "percent": 0.0, "last": "连接 registry…", "error": ""})
    try:
        proc = subprocess.Popen(
            ["docker", "pull", image],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        )
    except OSError as e:
        task.update({"status": "error", "error": f"启动 docker 失败：{e}"})
        return

    assert proc.stdout is not None
    # docker pull 的进度行用 \r 回车刷新，逐行读拿不到中间态，
    # 所以按块读再按 \r / \n 切开。
    buf = ""
    try:
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            for sep in ("\r", "\n"):
                while sep in buf:
                    line, _, buf = buf.partition(sep)
                    pct, shown = _parse_progress(line)
                    if shown:
                        task["last"] = shown[:160]
                    if pct is not None and pct > task["percent"]:
                        task["percent"] = pct
        rc = proc.wait(timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        proc.kill()
        task.update({"status": "error", "error": str(e)})
        return

    if rc == 0:
        task.update({"status": "done", "percent": 100.0, "last": "拉取完成", "finished": time.time()})
    else:
        task.update({"status": "error", "percent": task.get("percent", 0),
                     "error": (task.get("last") or "docker pull 失败")[:300]})


def start_pull(item_id: str) -> dict[str, Any]:
    item = BY_ID.get(item_id)
    if not item:
        raise KeyError(item_id)
    with _pull_lock:
        cur = _pull_tasks.get(item_id)
        if cur and cur.get("status") == "pulling":
            return dict(cur)
        _pull_tasks[item_id] = {"status": "pulling", "percent": 0.0, "last": "排队中",
                                "error": "", "started": time.time(), "image": item["image"]}
        snapshot = dict(_pull_tasks[item_id])
    threading.Thread(target=_run_pull, args=(item_id, item["image"]), daemon=True).start()
    return snapshot


def pull_status(item_id: str) -> dict[str, Any]:
    with _pull_lock:
        task = _pull_tasks.get(item_id)
    if not task:
        item = BY_ID.get(item_id) or {}
        img = item.get("image", "")
        return {"status": "idle", "percent": 0.0, "existing": bool(img and img in local_images())}
    return dict(task)


def repo_stats() -> dict[str, Any]:
    have = local_images()
    total = len(CATALOG)
    existing = sum(1 for it in CATALOG if it["image"] in have)
    cats: dict[str, int] = {}
    for it in CATALOG:
        cats[it["category"]] = cats.get(it["category"], 0) + 1
    return {
        "total": total,
        "existing": existing,
        "missing": total - existing,
        "categories": cats,
        "local_image_count": len(have),
    }


def to_json() -> str:
    return json.dumps({"stats": repo_stats(), "items": catalog_with_status()}, ensure_ascii=False)


def search_dockerhub(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """搜索 Docker Hub，按下载量（pull_count）降序，效果同 docker search。

    直连优先（走系统 http_proxy/https_proxy 环境变量），失败回退本地 Mihomo 代理。
    返回 [{name, description, stars, pulls, official}]。
    """
    import urllib.parse
    import urllib.request

    q = urllib.parse.quote(query.strip())
    url = (f"https://hub.docker.com/v2/search/repositories/"
           f"?query={q}&page_size={limit}&ordering=-pull_count")
    req = urllib.request.Request(url, headers={"User-Agent": "shapan/1.0"})
    body: bytes | None = None
    try:
        body = urllib.request.urlopen(req, timeout=15).read()
    except OSError:
        proxy = urllib.request.ProxyHandler(
            {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897"})
        opener = urllib.request.build_opener(proxy)
        body = opener.open(req, timeout=20).read()
    data = json.loads(body)
    return [{
        "name": r["repo_name"],
        "description": r.get("short_description") or "",
        "stars": r.get("star_count") or 0,
        "pulls": r.get("pull_count") or 0,
        "official": bool(r.get("is_official")),
    } for r in data.get("results", [])]


def start_pull_by_image(image: str) -> dict[str, Any]:
    """按镜像名后台拉取（docker search 搜出来的动态镜像用，不在预置清单里）。"""
    img_id = "custom:" + image
    with _pull_lock:
        cur = _pull_tasks.get(img_id)
        if cur and cur.get("status") == "pulling":
            return dict(cur)
        _pull_tasks[img_id] = {"status": "pulling", "percent": 0.0, "last": "排队中",
                               "error": "", "started": time.time(), "image": image}
        snapshot = dict(_pull_tasks[img_id])
    threading.Thread(target=_run_pull, args=(img_id, image), daemon=True).start()
    return snapshot


def pull_status_by_image(image: str) -> dict[str, Any]:
    img_id = "custom:" + image
    with _pull_lock:
        task = _pull_tasks.get(img_id)
    if not task:
        return {"status": "idle", "percent": 0.0,
                "existing": bool(image and image in local_images())}
    return dict(task)