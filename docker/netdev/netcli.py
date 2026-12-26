#!/usr/bin/env python3
"""网络设备 CLI 仿真（阶段 1）：华为 VRP / 思科 IOS 双风格。

跑在网关设备容器里（alpine/ubuntu + python3），直接操作容器内的 ip 命令。
命令映射到真实的 ip addr / ip route / ip link，所以配了接口 IP、静态路由是"真生效"的。

特性：
- 双风格（switch-style huawei/cisco 切换）
- 命令缩写识别：唯一前缀匹配即执行，歧义报错（dis ip int br = display ip interface brief）
- tab 补全（容器里若有 readline 则启用）

环境变量：
  NETDEV_STYLE      huawei | cisco（默认 huawei）
  NETDEV_HOSTNAME   设备名（默认 Router）
"""
import os
import re
import subprocess

# tab 补全：容器里有 readline 才启用，没有就降级（不报错）
try:
    import readline
    _HAS_READLINE = True
except ImportError:  # pragma: no cover - alpine 的 python3 可能没编 readline
    readline = None  # type: ignore[assignment]
    _HAS_READLINE = False


def sh(cmd: str) -> str:
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
        return (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return f"(执行失败: {e})\n"


def vtysh(*cmds: str) -> str:
    """调 FRR 的 vtysh 执行配置/查询命令（思科风格语法）。配置直接进路由守护进程，真生效。"""
    args = ["vtysh"]
    for c in cmds:
        args += ["-c", c]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=20)
        return (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001
        return f"(vtysh 执行失败: {e})\n"


def ip_out(cmd: str) -> str:
    return sh(f"ip {cmd}")


# ---- 接口名映射：华为/思科命名 -> 容器实际 eth0/eth1 ----
_HW_IF = re.compile(r"^gigabitethernet(\d+)/0/(\d+)$", re.I)
_CISCO_IF = re.compile(r"^(?:gigabitethernet|fastethernet|ethernet)(\d+)/(\d+)$", re.I)
_LOOPBACK = re.compile(r"^loopback(\d+)$", re.I)


def to_eth(name: str) -> str:
    n = name.strip().lower()
    if n.startswith("eth"):
        return n
    m = _HW_IF.match(n) or _CISCO_IF.match(n)
    if m:
        slot, port = int(m.group(1)), int(m.group(2))
        # +1：eth0 是管理口，业务口从 eth1 起（GE0/0/0 = 第一个业务口 = eth1）
        return f"eth{slot * 2 + port + 1}"
    if _LOOPBACK.match(n):
        return "lo"
    return n


class NetCli:
    # 命令表：每视图一组命令。每项 = (命令词列表, 处理动作)。
    # 缩写匹配：用户每个词都是命令对应词的前缀，且唯一匹配才执行；多匹配报歧义。
    HW_CMDS = {
        "user": [
            (["system-view"], "sysview"),
            (["display", "ip", "interface", "brief"], "show-interfaces"),
            (["display", "current-configuration"], "show-config"),
            (["display", "ip", "routing-table"], "show-routes"),
            (["display", "version"], "show-version"),
            (["ping"], "ping"),
            (["switch-style"], "style"),
            (["quit"], "leave"),
        ],
        "config": [
            (["interface"], "iface"),
            (["ip", "route-static"], "route"),
            (["ospf"], "ospf"),
            (["display", "ip", "interface", "brief"], "show-interfaces"),
            (["display", "current-configuration"], "show-config"),
            (["display", "ip", "routing-table"], "show-routes"),
            (["display", "version"], "show-version"),
            (["ping"], "ping"),
            (["switch-style"], "style"),
            (["quit"], "leave"),
        ],
        "ospf": [
            (["area"], "area"),
            (["network"], "ospf-net"),
            (["display", "this"], "show-this"),
            (["quit"], "leave"),
        ],
        "iface": [
            (["ip", "address"], "setip"),
            (["undo", "ip", "address"], "noip"),
            (["display", "this"], "show-this"),
            (["quit"], "leave"),
        ],
    }
    CISCO_CMDS = {
        "user": [
            (["enable"], "priv"),
            (["ping"], "ping"),
            (["switch-style"], "style"),
            (["quit"], "leave"),
        ],
        "priv": [
            (["configure", "terminal"], "config"),
            (["show", "ip", "interface", "brief"], "show-interfaces"),
            (["show", "running-config"], "show-config"),
            (["show", "ip", "route"], "show-routes"),
            (["show", "version"], "show-version"),
            (["ping"], "ping"),
            (["switch-style"], "style"),
            (["disable"], "disable"),
            (["exit"], "leave"),
            (["quit"], "leave"),
        ],
        "config": [
            (["interface"], "iface"),
            (["ip", "route"], "route"),
            (["router", "ospf"], "ospf"),
            (["show", "ip", "interface", "brief"], "show-interfaces"),
            (["show", "running-config"], "show-config"),
            (["show", "ip", "route"], "show-routes"),
            (["show", "version"], "show-version"),
            (["ping"], "ping"),
            (["switch-style"], "style"),
            (["exit"], "leave"),
        ],
        "router": [
            (["network"], "ospf-net"),
            (["exit"], "leave"),
        ],
        "iface": [
            (["ip", "address"], "setip"),
            (["no", "ip", "address"], "noip"),
            (["show", "this"], "show-this"),
            (["exit"], "leave"),
        ],
    }

    def __init__(self):
        self.style = os.environ.get("NETDEV_STYLE", "huawei").lower()
        self.hostname = os.environ.get("NETDEV_HOSTNAME", "Router")
        self.mode = "user"      # user / priv / config / iface / ospf / router
        self.cur_iface = None   # 当前接口（容器名 eth0）
        self.cur_iface_disp = None
        self.ospf_id = "1"      # OSPF 进程号（华为风格记着显示用）
        self.area = "0"         # 当前 OSPF area
        self.config = []
        self._load_current()
        self._setup_completer()

    # ---- 读取容器当前 IP / 路由 ----
    def _load_current(self):
        self.config = []
        for eth in self._all_eth():
            for m in re.finditer(r"inet\s+([\d.]+)/(\d+)", ip_out(f"addr show {eth}")):
                self.config.append(("iface-ip", eth, m.group(1), m.group(2)))
        for m in re.finditer(r"(\S+)(?:\s+via\s+(\S+))?\s+dev\s+(\S+)", ip_out("route show")):
            dst, gw, dev = m.group(1), m.group(2), m.group(3)
            if dst == "default":
                self.config.append(("route", "0.0.0.0", "0", gw or "", dev))
            elif re.match(r"^\d+\.\d+\.\d+\.\d+", dst):
                self.config.append(("route", dst, "", gw or "", dev))

    def _all_eth(self):
        return re.findall(r"\d+:\s+(\S+):", ip_out("link show"))

    # ---- 提示符 ----
    def prompt(self):
        h = self.hostname
        if self.style == "huawei":
            if self.mode == "user":
                return f"<{h}>"
            if self.mode == "iface":
                return f"[{h}-{self.cur_iface_disp or self.cur_iface}]"
            if self.mode == "ospf":
                return f"[{h}-ospf-{self.ospf_id}]"
            return f"[{h}]"
        if self.mode == "user":
            return f"{h}>"
        if self.mode == "priv":
            return f"{h}#"
        if self.mode == "iface":
            return f"{h}(config-if)#"
        if self.mode == "router":
            return f"{h}(config-router)#"
        return f"{h}(config)#"

    # ---- 当前视图的命令表 ----
    def _cmds(self):
        tbl = self.HW_CMDS if self.style == "huawei" else self.CISCO_CMDS
        return tbl.get(self.mode, [])

    # ---- tab 补全（readline）----
    def _setup_completer(self):
        if not _HAS_READLINE:
            return
        readline.parse_and_bind("tab: complete")

        def completer(text, state):
            line = readline.get_line_buffer()
            beg = readline.get_begidx()
            prefix = line[:beg].split()
            candidates = []
            for cmd_words, _ in self._cmds():
                if len(prefix) > len(cmd_words):
                    continue
                ok = True
                for i, t in enumerate(prefix):
                    if not cmd_words[i].startswith(t.lower()):
                        ok = False
                        break
                if not ok:
                    continue
                if len(prefix) < len(cmd_words):
                    cand = cmd_words[len(prefix)]
                    if cand not in candidates and cand.startswith(text.lower()):
                        candidates.append(cand)
            if state < len(candidates):
                return candidates[state]
            return None

        readline.set_completer(completer)

    # ---- 命令分派 ----
    def run(self, line: str) -> bool:
        line = line.strip()
        if not line:
            return True
        tokens = line.split()
        action, matched = self._match(tokens)
        if action is None:
            if matched > 1:
                print(f"命令不明确，{matched} 条命令都以「{' '.join(tokens)}」开头，请补全")
            else:
                self._unknown(line)
            return True
        self._dispatch(action, tokens)
        return True

    def _match(self, tokens):
        """返回 (动作, 匹配条数)。唯一前缀匹配才返回动作。

        前 min(len(tokens), len(cmd_words)) 个词做前缀匹配：
        - tokens 比命令词少（如 d → display 系列）→ 算匹配，多个则报歧义
        - tokens 比命令词多（如 interface g0/0/0）→ 多余的是参数，不参与匹配
        """
        hit_action = None
        hit_count = 0
        for cmd_words, action in self._cmds():
            n = min(len(tokens), len(cmd_words))
            ok = True
            for i in range(n):
                if not cmd_words[i].startswith(tokens[i].lower()):
                    ok = False
                    break
            if ok:
                hit_action = action
                hit_count += 1
        if hit_count == 1:
            return hit_action, 1
        return None, hit_count

    # ---- 动作执行 ----
    def _dispatch(self, action, tokens):
        if action == "sysview":
            self.mode = "config"
        elif action == "priv":
            self.mode = "priv"
        elif action == "config":
            self.mode = "config"
        elif action == "disable":
            self.mode = "user"
        elif action == "leave":
            self._leave()
        elif action == "style":
            self._switch_style(tokens)
        elif action == "ping":
            if len(tokens) < 2:
                print("用法：ping <IP>")
            else:
                print(sh(f"ping -c 4 -W 2 {tokens[1]}"))
        elif action == "iface":
            if len(tokens) < 2:
                print("用法：interface <接口名>")
                return
            self.cur_iface = to_eth(tokens[1])
            self.cur_iface_disp = tokens[1]
            self.mode = "iface"
        elif action == "route":
            self._add_route(tokens)
        elif action == "setip":
            self._set_ip(tokens)
        elif action == "noip":
            self._no_ip()
        elif action == "show-interfaces":
            self._show_interfaces()
        elif action == "show-config":
            self._show_config()
        elif action == "show-routes":
            self._show_routes()
        elif action == "show-version":
            self._show_version()
        elif action == "show-this":
            self._show_iface()
        elif action == "ospf":
            self.mode = "ospf" if self.style == "huawei" else "router"
            if len(tokens) >= 2:
                self.ospf_id = tokens[1]
            self.area = "0"
        elif action == "area":
            if len(tokens) >= 2:
                self.area = tokens[1].lstrip("0") or "0"
                print(f"进入 OSPF area {self.area}")
            else:
                print("用法：area <区域号>")
        elif action == "ospf-net":
            self._ospf_network(tokens)

    def _leave(self):
        if self.style == "huawei":
            if self.mode in ("iface", "ospf"):
                self.mode, self.cur_iface, self.cur_iface_disp = "config", None, None
            elif self.mode == "config":
                self.mode = "user"
            else:
                print("已在用户视图")
        else:
            if self.mode in ("iface", "router"):
                self.mode, self.cur_iface, self.cur_iface_disp = "config", None, None
            elif self.mode == "config":
                self.mode = "priv"
            elif self.mode == "priv":
                self.mode = "user"
            else:
                print("已在用户模式")

    def _switch_style(self, tokens):
        if len(tokens) >= 2 and tokens[1].lower() in ("huawei", "cisco"):
            self.style = tokens[1].lower()
            print(f"已切换到 {'华为 VRP' if self.style == 'huawei' else '思科 IOS'} 风格")
        else:
            print("用法：switch-style huawei | cisco")

    def _set_ip(self, tokens):
        if not self.cur_iface:
            print("不在接口视图")
            return
        if len(tokens) < 3:
            print("用法：ip address <IP> <掩码|前缀>")
            return
        ip = tokens[2]
        mask = tokens[3] if len(tokens) > 3 else "24"
        prefix = mask if re.match(r"^\d{1,2}$", mask) else self._mask_to_prefix(mask)
        # FRR：interface 视图配 IP（zebra 会真的写到 Linux 接口并更新路由）
        out = vtysh("configure terminal", f"interface {self.cur_iface}", f"ip address {ip}/{prefix}")
        self._load_current()
        if "error" in out.lower() or "failed" in out.lower() or "invalid" in out.lower():
            print(out.strip())
        else:
            print(f"已配置 {self.cur_iface_disp} = {ip}/{prefix}")

    def _no_ip(self):
        if not self.cur_iface:
            print("不在接口视图")
            return
        out = vtysh("configure terminal", f"interface {self.cur_iface}", "no ip address")
        self._load_current()
        if "error" in out.lower() or "failed" in out.lower():
            print(out.strip())
        else:
            print(f"已清除 {self.cur_iface_disp} 的 IP")

    def _add_route(self, tokens):
        if len(tokens) < 5:
            print("用法：ip route[-static] <目的网段> <掩码> <下一跳>")
            return
        dst, mask, gw = tokens[2], tokens[3], tokens[4]
        prefix = mask if re.match(r"^\d{1,2}$", mask) else self._mask_to_prefix(mask)
        # FRR staticd：静态路由真进路由表并参与转发
        out = vtysh("configure terminal", f"ip route {dst}/{prefix} {gw}")
        self._load_current()
        if "error" in out.lower() or "failed" in out.lower():
            print(out.strip())
        else:
            print(f"已配置静态路由 {dst}/{prefix} via {gw}")

    @staticmethod
    def _mask_to_prefix(mask: str) -> str:
        try:
            return str(sum(bin(int(x)).count("1") for x in mask.split(".")))
        except Exception:  # noqa: BLE001
            return "24"

    @staticmethod
    def _wildcard_to_prefix(wc: str) -> str:
        """反掩码 → CIDR 前缀（0.0.0.255 → 24）。"""
        try:
            return str(sum(bin(255 ^ int(x)).count("1") for x in wc.split(".")))
        except Exception:  # noqa: BLE001
            return "24"

    def _ospf_network(self, tokens):
        # 华为：network <网段> <反掩码>（area 之前用 area 命令设过）
        # 思科：network <网段> <反掩码> area <N>
        if len(tokens) < 3:
            print("用法：network <网段> <反掩码> [area <N>]")
            return
        net, wildcard = tokens[1], tokens[2]
        prefix = self._wildcard_to_prefix(wildcard)
        area = self.area
        if self.style == "cisco" and len(tokens) >= 5 and tokens[3].lower() == "area":
            area = tokens[4].lstrip("0") or "0"
        # FRR ospfd：network 真通告进 OSPF，邻居能学到
        out = vtysh("configure terminal", "router ospf", f"network {net}/{prefix} area {area}")
        if "error" in out.lower() or "failed" in out.lower():
            print(out.strip())
        else:
            print(f"已通告 {net}/{prefix} 进 OSPF area {area}")

    # ---- 查看命令 ----
    def _show_interfaces(self):
        out = vtysh("show interface brief")
        print(out if out.strip() else ip_out("addr show"))

    def _show_routes(self):
        out = vtysh("show ip route")
        print(out if out.strip() else ip_out("route show"))

    def _show_config(self):
        out = vtysh("show running-config")
        print(out if out.strip() else f"# {self.hostname} 当前运行配置")

    def _show_version(self):
        style = "华为 VRP" if self.style == "huawei" else "思科 IOS"
        print(f"沙盘网络设备 CLI v1.1（{style} 风格仿真）")

    def _show_iface(self):
        if not self.cur_iface:
            return
        ips = re.findall(r"inet\s+([\d.]+/\d+)", ip_out(f"addr show {self.cur_iface}"))
        print(f"interface {self.cur_iface_disp}")
        for ip in ips:
            print(f"  ip address {ip}")

    def _unknown(self, line: str):
        print(f"无法识别的命令：{line}")
        if self.style == "huawei":
            print("提示：sys 进系统视图；dis ip int br 看接口")
        else:
            print("提示：en 进特权；sh ip int br 看接口")


def main():
    cli = NetCli()
    while True:
        try:
            line = input(cli.prompt())
        except (EOFError, KeyboardInterrupt):
            print()
            break
        try:
            cli.run(line)
        except Exception as e:  # noqa: BLE001
            print(f"命令执行出错：{e}")


if __name__ == "__main__":
    main()
