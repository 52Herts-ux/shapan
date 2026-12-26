"""设备类型目录（M2：接真实 Docker 部署）。

每个设备声明：type / label / category / runtime / image / command / note。
- runtime="container" 用 docker 驱动；runtime="vm" 需要 QEMU（M5），M2 只做占位
- command：容器启动命令（None = 用镜像默认入口）。主机类容器用 sleep infinity
  保持常驻，不然 alpine/ubuntu 起来就退出。
- note：面板副标题上的人话说明（"M3 接真实转发" 这种）

镜像优先选本机已有的；没有的会在启动时按需拉取，失败会明确报"镜像不可用"。
"""
from __future__ import annotations

from .paths import RULES_DIR, NETCLI_FILE

SLEEP = ["sleep", "infinity"]

DEVICE_TYPES = [
    # ---- 网络设备（M2 先占位常驻容器，真实转发/交换在 M3/M6）----
    {"type": "router", "label": "路由器", "category": "网络设备", "runtime": "container",
     "image": "shapan/netdev:latest", "command": SLEEP, "emoji": "🔀",
     "volumes": [f"{NETCLI_FILE}:/netcli.py:ro"],
     "description": "网段间转发节点；控制台是设备 CLI（华为/思科风格）"},
    {"type": "switch", "label": "交换机", "category": "网络设备", "runtime": "container",
     "image": "shapan/netdev:latest", "command": SLEEP, "emoji": "🖧",
     "volumes": [f"{NETCLI_FILE}:/netcli.py:ro"],
     "description": "网段（广播域）；控制台是设备 CLI"},
    {"type": "firewall", "label": "防火墙", "category": "网络设备", "runtime": "container",
     "image": "shapan/netdev:latest", "command": SLEEP, "emoji": "🧱",
     "volumes": [f"{NETCLI_FILE}:/netcli.py:ro"],
     "description": "双网卡网关：默认拦，按 ACL 放行；控制台是设备 CLI"},
    {"type": "security", "label": "安全设备", "category": "安全设备", "runtime": "container",
     "image": "shapan/netdev:latest", "command": SLEEP, "emoji": "🛡️",
     "volumes": [f"{NETCLI_FILE}:/netcli.py:ro"],
     "description": "通用安全网关（默认全拦）：端口/协议级 ACL，串在链路中间真拦"},
    {"type": "waf", "label": "WAF 防护", "category": "安全设备", "runtime": "container",
     "image": "owasp/modsecurity-crs:nginx", "command": None, "emoji": "🧬",
     "description": "ModSecurity + OWASP CRS 反代型 WAF（拦 SQL 注入/XSS）；首次启动要拉镜像"},
    {"type": "ips", "label": "入侵防御", "category": "安全设备", "runtime": "container",
     "image": "jasonish/suricata:latest", "command": SLEEP, "emoji": "🔍",
     "description": "Suricata 检测/防御（网关型 ACL 之外的应用层规则）；首次启动要拉镜像"},

    # ---- 桌面终端 ----
    {"type": "kali", "label": "Kali", "category": "攻击机", "runtime": "container",
     "image": "shapan/kali-desktop:latest", "command": None, "emoji": "🐧", "vnc": 6080,
     "description": "Kali + XFCE 桌面（Xvfb/x11vnc/noVNC）；右键「桌面」看实时画面，控制台可用"},
    {"type": "ubuntu-desktop", "label": "Ubuntu Desktop", "category": "主机", "runtime": "container",
     "image": "shapan/vnc-desktop:latest", "command": None, "emoji": "🐧", "vnc": 6080,
     "description": "带图形桌面的 Linux（Xvfb+openbox+x11vnc+noVNC）；右键「桌面」看实时画面"},
    {"type": "win10", "label": "Windows 10", "category": "主机", "runtime": "vm",
     "image": "", "command": None, "emoji": "🪟",
     "description": "空白 Windows 虚拟机：给个 ISO 装系统，或从设置页导入 VMware/VirtualBox 现成磁盘"},
    # 从「镜像仓库」拉进来的任意镜像；不出现在左侧设备面板（前端 PANEL 是独立清单）
    {"type": "custom-image", "label": "自定义镜像", "category": "导入", "runtime": "container",
     "image": "", "command": None, "emoji": "📦",
     "description": "从镜像仓库添加的容器；镜像名在节点 config.image 里"},
    {"type": "vm-import", "label": "导入虚拟机", "category": "主机", "runtime": "vm",
     "image": "", "command": None, "emoji": "💽",
     "description": "从 VMware .vmdk / VirtualBox .vdi / 已有 .qcow2 导入（设置 → 虚拟机 → 导入本地磁盘）"},

    # ---- 服务器 ----
    {"type": "ubuntu-server", "label": "Ubuntu Server", "category": "主机", "runtime": "container",
     "image": "ubuntu:22.04", "command": SLEEP, "emoji": "🐧",
     "description": "Ubuntu 服务器"},
    {"type": "centos", "label": "CentOS", "category": "主机", "runtime": "container",
     "image": "centos:8.4.2105", "command": SLEEP, "emoji": "🐧",
     "description": "CentOS 8 服务器"},
    {"type": "win-server", "label": "Windows Server", "category": "主机", "runtime": "vm",
     "image": "", "command": None, "emoji": "🪟",
     "description": "Windows Server 虚拟机（M5 QEMU 接入前不可启动）"},

    # ---- 靶场 ----
    {"type": "dvwa", "label": "DVWA", "category": "靶机", "runtime": "container",
     "image": "vulnerables/web-dvwa:latest", "command": None, "emoji": "🎯",
     "description": "Damn Vulnerable Web App；80 端口，admin/password"},
    {"type": "sqlilab", "label": "SQLi-Labs", "category": "靶机", "runtime": "container",
     "image": "acgpiano/sqli-labs:latest", "command": None, "emoji": "🎯",
     "description": "SQL 注入练习靶场；80 端口"},
    {"type": "pikachu", "label": "Pikachu", "category": "靶机", "runtime": "container",
     "image": "area39/pikachu:latest", "command": None, "emoji": "🎯",
     "description": "Pikachu 综合漏洞靶场；80 端口"},
    {"type": "upload-labs", "label": "Upload-Labs", "category": "靶机", "runtime": "container",
     "image": "c0ny1/upload-labs:latest", "command": None, "emoji": "🎯",
     "description": "文件上传漏洞靶场；80 端口"},
    {"type": "xss-labs", "label": "XSS-Labs", "category": "靶机", "runtime": "container",
     "image": "vulfocus/xss-labs:latest", "command": None, "emoji": "🎯",
     "description": "XSS 练习靶场"},
    {"type": "juice-shop", "label": "Juice Shop", "category": "靶机", "runtime": "container",
     "image": "bkimminich/juice-shop:latest", "command": None, "emoji": "🎯",
     "description": "OWASP Juice Shop；3000 端口"},
    {"type": "webgoat", "label": "WebGoat", "category": "靶机", "runtime": "container",
     "image": "webgoat/webgoat:latest", "command": None, "emoji": "🎯",
     "description": "OWASP WebGoat；8080 端口"},
    {"type": "mutillidae", "label": "Mutillidae", "category": "靶机", "runtime": "container",
     "image": "citizenstig/nowasp:latest", "command": None, "emoji": "🎯",
     "description": "Mutillidae 靶场；80 端口"},
    {"type": "metasploitable2", "label": "Metasploitable2", "category": "靶机", "runtime": "container",
     "image": "tleemcjr/metasploitable2:latest", "command": SLEEP, "emoji": "🎯",
     "description": "经典漏洞靶机（容器版）"},

    # ---- 安全设备 ----
    {"type": "suricata", "label": "IDS/IPS (Suricata)", "category": "安全设备", "runtime": "container",
     "image": "jasonish/suricata:latest",
     # 镜像默认 ENTRYPOINT 只是打印用法就退出，restart 策略会让它无限重启；
     # 给它一个常驻的抓包命令（IDS 模式监视 eth0）
     # IPS 模式：从 NFQUEUE 0 取包判定（配合 routing 下发的 iptables NFQUEUE 规则）
     "command": ["suricata", "-c", "/etc/suricata/suricata.yaml", "-q", "0",
                 "-S", "/rules/shapan.rules", "-v"],
     "volumes": [f"{RULES_DIR}:/rules:ro"],
     "caps": ["NET_ADMIN", "NET_RAW"], "emoji": "🛡️",
     "description": "Suricata 流量检测（需要额外权限，M3 接抓包）"},
    {"type": "waf", "label": "WAF (ModSecurity)", "category": "安全设备", "runtime": "container",
     "image": "owasp/modsecurity-crs:nginx", "command": None, "emoji": "🛡️",
     "description": "ModSecurity + CRS；80 端口"},
    {"type": "cowrie", "label": "蜜罐 (Cowrie)", "category": "安全设备", "runtime": "container",
     "image": "cowrie/cowrie:latest", "command": None, "emoji": "🍯",
     "description": "SSH/Telnet 蜜罐；2222 端口"},
]

BY_TYPE = {d["type"]: d for d in DEVICE_TYPES}
