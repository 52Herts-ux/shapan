"""统一路径：项目根目录、数据目录、规则文件、抓包目录等，跨平台（Linux / WSL2 / Windows）。

所有模块都从这里取路径，不要各自 `Path(__file__).resolve().parent.parent` 硬算，
也不要写死 /home/xxx 这种绝对路径（换机器 / 换系统就挂）。
"""
from __future__ import annotations

from pathlib import Path

# 项目根目录 = backend/ 的上一级（backend/paths.py → backend/ → 项目根）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
RULES_DIR = DATA_DIR / "rules"
RULES_FILE = RULES_DIR / "shapan.rules"
# 抓包落盘目录：放项目内而不是 /tmp（Windows 没有 /tmp；WSL2 下 /tmp 会被 Windows 侧扫不到）
PCAP_DIR = DATA_DIR / "pcap"
# 网络设备 CLI 脚本（挂进 router/switch/firewall 容器里跑，见 docker/netdev/netcli.py）
NETCLI_FILE = PROJECT_ROOT / "docker" / "netdev" / "netcli.py"
