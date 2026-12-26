"""Docker 驱动（M2）：用 docker CLI 实现真实部署，不依赖 docker SDK。

为什么走 CLI：项目 requirements 只有 fastapi+uvicorn，离线环境装不了
docker-py；docker CLI 已是本机依赖，subprocess 调用足够。

约定：
- 每个拓扑一个 bridge 网络：shapan-<拓扑 id>，子网 10.66.X.0/24（X 由 id 哈希）
- 每个节点一个容器：shapan-<拓扑 id>-<节点 id>
- 节点 runtime 状态写在 node.runtime（dict），随拓扑 JSON 一起持久化

失败一律抛 DriverError，消息可直接给用户看。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass

DOCKER_BIN = shutil.which("docker") or "/usr/bin/docker"


class DriverError(RuntimeError):
    pass


@dataclass
class ContainerState:
    status: str = "stopped"      # stopped / starting / running / error
    container: str = ""
    ip: str = ""
    error: str = ""
    cid: str = ""

    def as_dict(self) -> dict:
        return {"status": self.status, "container": self.container, "ip": self.ip, "error": self.error}


def safe_name(raw: str) -> str:
    """docker 名字只允许 [a-zA-Z0-9_.-]，其它字符替换掉。"""
    out = "".join(c if (c.isalnum() or c in "_.-") else "-" for c in raw)
    return out.strip("-")[:60] or "x"


def network_for(topology_id: str) -> tuple[str, str]:
    """返回 (网络名, 子网)。子网由拓扑 id 稳定推导，重启后不变。"""
    h = int(hashlib.md5(topology_id.encode()).hexdigest()[:2], 16)
    octet = 10 + (h % 200)
    return f"shapan-{safe_name(topology_id)}", f"10.66.{octet}.0/24"


class DockerDriver:
    # ---------- 基础调用 ----------

    @staticmethod
    def _run(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([DOCKER_BIN, *args], capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise DriverError("找不到 docker 命令")
        except subprocess.TimeoutExpired:
            raise DriverError(f"docker {' '.join(args[:2])} 超时（{timeout}s）")

    def _json(self, args: list[str], timeout: int = 30):
        p = self._run(args, timeout=timeout)
        if p.returncode != 0:
            raise DriverError((p.stderr or p.stdout).strip() or f"docker {' '.join(args[:2])} 失败")
        try:
            return json.loads(p.stdout)
        except json.JSONDecodeError:
            raise DriverError("docker 返回了非 JSON 输出")

    def _exec(self, args: list[str], timeout: int = 60) -> str:
        p = self._run(args, timeout=timeout)
        if p.returncode != 0:
            raise DriverError((p.stderr or p.stdout).strip() or "docker 命令执行失败")
        return p.stdout.strip()

    # ---------- 能力检测 ----------

    def available(self) -> tuple[bool, str]:
        if not shutil.which("docker"):
            return False, "未安装 docker"
        try:
            p = self._run(["version", "--format", "{{.Server.Version}}"], timeout=8)
        except DriverError as e:
            return False, str(e)
        if p.returncode != 0:
            return False, (p.stderr or "docker 守护进程不可用").strip().splitlines()[-1]
        return True, p.stdout.strip()

    def image_exists(self, image: str) -> bool:
        p = self._run(["image", "inspect", image], timeout=15)
        return p.returncode == 0

    # 国内镜像加速：直连 docker.io 拉不动时按顺序换源，成功后 tag 回原名
    MIRRORS = ("docker.1ms.run", "docker.m.daocloud.io")

    def _pull_raw(self, ref: str, timeout: int) -> None:
        p = self._run(["pull", ref], timeout=timeout)
        if p.returncode != 0:
            tail = (p.stderr or p.stdout).strip().splitlines()[-2:]
            raise DriverError(f"拉取镜像失败 {ref}: {' / '.join(tail)}")

    @staticmethod
    def _official(image: str) -> bool:
        first = image.split("/")[0]
        return "/" not in image or ("." not in first and ":" not in first and first != "localhost")

    def pull(self, image: str, timeout: int = 600) -> None:
        """拉取镜像：先直连，失败后换国内加速源，成功再 tag 回原镜像名。"""
        try:
            self._pull_raw(image, timeout)
            return
        except DriverError as first_err:
            if not self._official(image):
                raise first_err
            errors = [str(first_err)]
            for mirror in self.MIRRORS:
                alt = f"{mirror}/{image}"
                try:
                    self._pull_raw(alt, timeout)
                except DriverError as e:
                    errors.append(str(e))
                    continue
                tag = self._run(["tag", alt, image], timeout=30)
                if tag.returncode == 0:
                    return
                errors.append(f"tag 失败: {(tag.stderr or '').strip()}")
            raise DriverError("；".join(errors))

    # ---------- 网络 ----------

    def ensure_network(self, topology_id: str) -> str:
        name, subnet = network_for(topology_id)
        p = self._run(["network", "inspect", name], timeout=15)
        if p.returncode == 0:
            return name
        p = self._run(["network", "create", "--driver", "bridge", "--subnet", subnet, name], timeout=30)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            # 子网撞车：退化为默认网络，仍可用
            if "overlaps" in err or "pool overlaps" in err:
                p2 = self._run(["network", "create", "--driver", "bridge", name], timeout=30)
                if p2.returncode == 0:
                    return name
                err = (p2.stderr or err).strip()
            raise DriverError(f"创建网络失败: {err}")
        return name

    def network_exists(self, topology_id: str) -> bool:
        name, _ = network_for(topology_id)
        return self._run(["network", "inspect", name], timeout=10).returncode == 0

    # ---------- 容器 ----------

    def container_name(self, topology_id: str, node_id: str) -> str:
        return f"shapan-{safe_name(topology_id)}-{safe_name(node_id)}"

    def state(self, container: str) -> ContainerState:
        p = self._run(["inspect", "--type", "container", "--format",
                       "{{.State.Status}}|{{if .NetworkSettings.Networks}}{{range $k, $v := .NetworkSettings.Networks}}{{$v.IPAddress}},{{end}}{{end}}|{{.Id}}",
                       container], timeout=15)
        if p.returncode != 0:
            return ContainerState(status="stopped", container=container)
        raw = p.stdout.strip()
        status_raw, ip, cid = (raw.split("|") + ["", "", ""])[:3]
        ip = ",".join([x for x in ip.split(",") if x])   # 多网卡：逗号分隔，别粘成一串
        status = {
            "running": "running", "created": "stopped", "exited": "stopped",
            "paused": "stopped", "restarting": "starting", "dead": "error",
        }.get(status_raw, "stopped")
        return ContainerState(status=status, container=container, ip=ip, cid=cid)

    @staticmethod
    def cfg_hash(cfg: dict | None) -> str:
        """配置指纹。混入引擎版本：v2 真二层引擎上线后，v1 创建的容器
        （接的是旧 main/下游段网络）必须整体重建，不能复用。"""
        return hashlib.md5(json.dumps({"engine": "v2", "cfg": cfg or {}},
                                      sort_keys=True, ensure_ascii=False)
                           .encode()).hexdigest()[:12]

    def _container_cfg(self, name: str) -> str | None:
        """容器创建时的配置指纹；None 表示容器不存在。"""
        p = self._run(["inspect", "--format", '{{index .Config.Labels "shapan.cfg"}}', name], timeout=10)
        if p.returncode != 0:
            return None
        v = p.stdout.strip()
        return "" if v in ("<no value>", "") else v

    def start(self, topology_id: str, node_id: str, label: str, image: str,
              command: list[str] | None = None, env: dict[str, str] | None = None,
              ip: str | None = None, cpus: float | None = None,
              memory_mb: int | None = None, cfg: dict | None = None,
              network: str | None = None, routes: list | None = None,
              caps: list[str] | None = None) -> ContainerState:
        """network：指定接哪个 bridge（多网段拓扑里由 routing 传进来）；
        routes：[(cidr, 网关地址)]，只加去其它网段的具体路由，默认路由不动。"""
        name = self.container_name(topology_id, node_id)
        network = network or self.ensure_network(topology_id)

        st = self.state(name)
        if st.status == "running":
            return st
        want = self.cfg_hash(cfg)
        if st.container:
            have = self._container_cfg(name)
            # 配置没变：直接 docker start（快）；变了（镜像/IP/CPU/内存）：删了重建
            if have is not None and have == want:
                p = self._run(["start", name], timeout=60)
                if p.returncode == 0:
                    self._prefer_ipv4(name)
                    # 复用已有容器时也要重设默认路由：容器停机重启后 Docker 会把
                    # 默认路由还原成 bridge 网关（.1），不重设的话跨段流量根本不经过安全设备
                    if routes:
                        for cidr, gw in routes:
                            self.add_route(name, cidr, gw)
                    return self.state(name)
            self._run(["rm", "-f", name], timeout=40)

        args = ["run", "-d", "--name", name, "--network", network,
                # 容器内 DNS 直连公共解析，避开宿主机 Tailscale DNS 偶尔超时的问题
                "--dns", "223.5.5.5", "--dns", "119.29.29.29",
                "--hostname", safe_name(label or node_id)[:40],
                "--label", f"shapan.topology={topology_id}", "--label", f"shapan.node={node_id}",
                "--label", f"shapan.cfg={want}",
                "--restart", "unless-stopped"]
        for cap in (caps or []):
            args += ["--cap-add", str(cap)]     # 抓包/改路由这类设备需要额外能力
        if ip:
            args += ["--ip", str(ip)]
        if cpus:
            args += ["--cpus", str(cpus)]
        if memory_mb:
            args += ["--memory", f"{int(memory_mb)}m"]
        for k, v in (env or {}).items():
            args += ["-e", f"{k}={v}"]
        args.append(image)
        if command:
            args += command
        p = self._run(args, timeout=180)
        if p.returncode != 0:
            raise DriverError((p.stderr or p.stdout).strip() or "容器创建失败")
        self._prefer_ipv4(name)
        if routes:
            for cidr, gw in routes:
                self.add_route(name, cidr, gw)
        return self.state(name)

    @staticmethod
    def restart_container(container: str) -> None:
        """重启容器（改了挂载的规则文件后让进程重载）。"""
        p = DockerDriver._run(["restart", container], timeout=60)
        if p.returncode != 0:
            raise DriverError((p.stderr or p.stdout).strip() or "重启失败")

    @staticmethod
    def add_route(container: str, cidr: str, gateway: str) -> None:
        """给容器加一条去某网段的路由（经网关设备），不动默认路由。"""
        from . import linktools
        try:
            pid = linktools.container_pid(container)
            linktools._tb(["nsenter", "-t", str(pid), "-n", "sh", "-c",
                           f"ip route replace {cidr} via {gateway} 2>/dev/null || true"],
                          timeout=20, check=False)
        except Exception:      # noqa: BLE001 - 加路由失败不该让容器启动整体失败
            pass

    @staticmethod
    def _prefer_ipv4(name: str) -> None:
        """让容器优先解析 IPv4。

        宿主机 DNS 会同时给出 AAAA，容器里没有 IPv6 路由，ping 域名就会一直等超时。
        写 /etc/gai.conf 让 getaddrinfo 把 IPv4 排前面；失败不影响容器启动。
        """
        script = ("[ -f /etc/gai.conf ] || echo '# shapan' > /etc/gai.conf; "
                  "grep -q '^precedence ::ffff:0:0/96' /etc/gai.conf || "
                  "echo 'precedence ::ffff:0:0/96  100' >> /etc/gai.conf; true")
        try:
            DockerDriver._run(["exec", name, "sh", "-c", script], timeout=10)
        except DriverError:
            pass

    def commit(self, topology_id: str, node_id: str, image_tag: str) -> str:
        """把运行中的容器固化成镜像（克隆 / 快照用）。"""
        name = self.container_name(topology_id, node_id)
        p = self._run(["commit", name, image_tag], timeout=300)
        if p.returncode != 0:
            raise DriverError((p.stderr or p.stdout).strip() or "容器 commit 失败")
        return image_tag

    def remove_image(self, image_tag: str) -> None:
        try:
            self._run(["rmi", "-f", image_tag], timeout=60)
        except DriverError:
            pass

    def stop(self, topology_id: str, node_id: str) -> ContainerState:
        name = self.container_name(topology_id, node_id)
        p = self._run(["stop", "-t", "5", name], timeout=40)
        if p.returncode != 0 and "No such container" not in (p.stderr or ""):
            raise DriverError((p.stderr or p.stdout).strip())
        return self.state(name)

    def remove(self, topology_id: str, node_id: str) -> None:
        name = self.container_name(topology_id, node_id)
        self._run(["rm", "-f", name], timeout=40)

    def logs(self, topology_id: str, node_id: str, tail: int = 200) -> str:
        name = self.container_name(topology_id, node_id)
        p = self._run(["logs", "--tail", str(tail), name], timeout=30)
        return (p.stdout or "") + (p.stderr or "")

    def exec_command(self, topology_id: str, node_id: str, cmd: str, timeout: int = 30) -> dict:
        """非交互执行：给控制台窗口用（docker exec sh -lc）。"""
        name = self.container_name(topology_id, node_id)
        # 先试 login shell（拿到镜像 profile 里的 PATH/别名），失败再退回普通 sh
        p = self._run(["exec", name, "sh", "-lc", cmd], timeout=timeout)
        out = _strip_tty_noise(p.stdout)
        err = _strip_tty_noise(p.stderr)
        return {
            "code": p.returncode,
            "out": out,
            "err": err,
        }

    def exec_stream(self, topology_id: str, node_id: str, cmd: str):
        """流式执行（SSH 式控制台）：分配 tty 保证程序逐行输出。

        - `docker exec -t`：容器内程序认为自己是终端，ping 这类程序才会实时刷行
          （不加 -t 时行缓冲，16 秒才吐一次）。
        - 客户端断开（前端 Ctrl+C / 关窗口）时生成器被回收，finally 里杀掉整个进程组，
          不然 ping 会在容器里一直跑。
        - yield 的文本行；结束时额外 yield "\x00EXIT:<code>"，出错 yield "\x00ERR:<msg>"。
        """
        name = self.container_name(topology_id, node_id)
        # 容器内记录 shell PID：客户端断开后靠它把 ping 这类长命令杀干净
        token = hashlib.md5(f"{topology_id}{node_id}{cmd}{os.getpid()}{id(cmd)}".encode()).hexdigest()[:10]
        pidfile = f"/tmp/.shapan-exec-{token}.pid"
        wrapped = f"echo $$ > {pidfile}; {cmd}"
        try:
            proc = subprocess.Popen(
                [DOCKER_BIN, "exec", "-t", name, "sh", "-lc", wrapped],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, start_new_session=True,
            )
        except FileNotFoundError:
            raise DriverError("找不到 docker 命令")
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    yield line
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            yield "\x00EXIT:" + str(proc.returncode if proc.returncode is not None else -1) + "\n"
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            # 杀容器内的子进程（docker exec 客户端死掉不会带走容器里的 ping）
            kill_cmd = (f'P=$(cat {pidfile} 2>/dev/null); '
                        f'[ -n "$P" ] && {{ pkill -P $P 2>/dev/null; kill -9 $P 2>/dev/null; }}; '
                        f'rm -f {pidfile}; true')
            try:
                self._run(["exec", name, "sh", "-c", kill_cmd], timeout=15)
            except DriverError:
                pass

    def list_managed(self) -> list[dict]:
        """本机所有 shapan 管理的容器（孤儿清理用）。"""
        p = self._run(["ps", "-a", "--filter", "label=shapan.topology",
                       "--format", "{{.Names}}|{{.Status}}|{{.Image}}"], timeout=20)
        if p.returncode != 0:
            return []
        rows = []
        for line in p.stdout.strip().splitlines():
            parts = line.split("|")
            if len(parts) == 3:
                rows.append({"name": parts[0], "status": parts[1], "image": parts[2]})
        return rows


driver = DockerDriver()


def _strip_tty_noise(text: str) -> str:
    """去掉镜像 profile 在非 tty 下打印的噪声行。"""
    if not text:
        return text
    noise = ("stdin: is not a tty", "mesg: ttyname failed", "cannot set terminal process group")
    return "".join(line for line in text.splitlines(keepends=True)
                   if not any(n in line for n in noise))
