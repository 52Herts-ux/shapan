# 沙盘（Shapan）— 可视化网络靶场编排平台

> **M1 版本**（已归档）。本文件介绍 M1 版本的全部功能。

一个独立项目：在画布上拖设备、连线，一键部署出**真实可用的网络环境**（容器 / 虚拟机 / 网络设备 / 路由 / IP），对标 同类产品的架构思路，纯原创实现。

不复制任何第三方代码，不做授权/激活机制，开箱即用。

---

## 一、这是什么

沙盘是一个「可视化网络安全实验平台」。你不需要手写 Docker 命令、不用配虚拟机，只需要：

1. 从左侧设备面板把设备拖到画布上
2. 用鼠标在设备之间连线
3. 点「启动」，后端自动创建真实的容器/虚拟机、分配 IP、打通网络

最终得到一套**真实运行的靶场拓扑**——每个节点是一个真的容器或虚拟机，连线是真实的二层网络，能抓包、能断线、能隔离、能看虚拟机桌面。

## 二、核心能力一览

- **拓扑画布**：SVG 画布，拖拽设备、连线、框选、多选、缩放、小地图、吸附对齐
- **设备面板**：分类分组的设备库，支持自定义分类（新增/改名/换图标/删除/显示隐藏），设备可改名/换图标
- **容器部署**：Docker 驱动，每个节点一个真实容器，独立 IP，可进控制台（SSH 式流式执行 + ANSI 颜色）
- **真二层网络**：每个节点独享管理口 + 按连线接业务口，支持多网段、静态 IP
- **连线与抓包**：断线（真实 iptables DROP）、抓包（tcpdump 实时抓、下载 pcap）
- **网络隔离**：一键切换「全通 / 隔离」，只有连线的两端能互通
- **克隆 / 快照 / 模板**：一键复制运行中的环境、快照回滚、结构模板复用
- **桌面终端**：带图形桌面的容器（Kali / Ubuntu Desktop），浏览器里直接看实时画面（noVNC）
- **虚拟机**：QEMU/KVM 从零装系统，或直接导入现成的 VMware / VirtualBox 虚拟机（零拷贝 overlay，不碰原盘）
- **镜像仓库**：内置推荐容器 + Docker Hub 搜索下载，自定义设备一键加入左侧栏
- **Burp 代理中继**：靶场流量一键转发到宿主机的 Burp
- **资源清理**：孤儿容器/网络的扫描与清理

## 三、技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.12+ · FastAPI · uvicorn（端口 **7160**） |
| 前端 | 纯 HTML / CSS / JS（无构建步骤），后端直接 serve |
| 画布 | 原生 SVG 手写 |
| 存储 | JSON 文件（`data/<拓扑id>.json`），原子写入 |
| 容器 | Docker（走 docker CLI，无额外 SDK 依赖） |
| 虚拟机 | QEMU/KVM（qemu-system-x86_64）+ VMware Workstation（vmrun / VNC） |
| 桌面 | Xvfb + x11vnc + noVNC / websockify |

## 四、快速开始

### 一键部署（首次）

```bash
git clone https://github.com/52Herts-ux/shapan.git
cd shapan
./deploy.sh
```

自动完成：建 venv → 装依赖（fastapi + uvicorn）→ 构建工具镜像 → 起服务。

浏览器打开 **http://127.0.0.1:7160**（接口文档 http://127.0.0.1:7160/docs）。

### 已部署过，快速起服务

```bash
./run.sh
```

### 手动部署（等价于 deploy.sh 拆开）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
docker build -t shapan/toolbox:latest -f Dockerfile.toolbox .
./run.sh
```

### 打包到另一台设备

```bash
./pack.sh
```

生成 `sandbox-<时间戳>.tar.gz`（几百 KB，自动排除 .venv / 虚拟机磁盘 / ISO / 抓包 / 快照 / 拓扑数据）。拷到目标机后：

```bash
mkdir sandbox && tar xzf sandbox-xxx.tar.gz -C sandbox
cd sandbox && ./deploy.sh
```

---

## 五、目录结构（逐文件说明）

```
sandbox/
├── README.md                本文件
├── requirements.txt         fastapi + uvicorn
├── run.sh                   启动脚本（0.0.0.0:7160）
├── deploy.sh                一键部署脚本
├── pack.sh                  打包脚本（排除大文件）
├── Dockerfile.toolbox       工具容器镜像（断线/抓包用的特权容器）
│
├── backend/                 后端（Python）
│   ├── main.py              FastAPI 入口 + 静态前端挂载
│   ├── api.py               所有 REST 路由（核心文件）
│   ├── models.py            节点/连线/拓扑 Pydantic 数据模型
│   ├── store.py             JSON 文件持久化（data/<id>.json）
│   ├── devices.py           设备类型目录（每个设备的镜像/端口/描述）
│   ├── paths.py             路径动态计算（项目根 → data/，换机器不坏）
│   ├── driver.py            Docker 驱动（走 docker CLI，无额外依赖）
│   ├── linknet.py           真二层网络：每节点独享管理口 + 业务口 + 网段分配
│   ├── linktools.py         连线工具：断线（nsenter iptables DROP）、抓包（tcpdump）
│   ├── isolation.py         网络隔离：白名单 iptables 规则下发
│   ├── routing.py           路由编排（多网段打通）
│   ├── nettools.py          网络工具：DNS 解析 / 端口探测 / HTTP 探测 / 网段计算
│   ├── attack.py            攻击动作（在容器里跑命令）
│   ├── m4.py                克隆 / 快照 / 模板
│   ├── proxyrelay.py        Burp 代理中继（socat 转发）
│   ├── qemu.py              QEMU/KVM 虚拟机驱动
│   ├── vmware.py            VMware 引擎（vmrun 启动 / VNC / vmx 处理）
│   ├── vmware_inject.py     VMware 磁盘注入/转换（IDE 注入、overlay 零拷贝）
│   ├── vmscan.py            扫描本机 VMware/VirtualBox 虚拟机（含 GBK 编码处理）
│   ├── rdpbridge.py         RDP→VNC 桥（Windows 3389 → Xvfb → x11vnc）
│   ├── imagerepo.py         镜像仓库（Docker Hub 搜索 / 本地镜像 / 拉取）
│   ├── vnc.py               旧 VNC 方案（已停用，代码保留）
│   ├── events.py            事件
│   └── grub/                GRUB 引导相关
│
├── frontend/                前端（纯静态）
│   ├── index.html           页面骨架（含设置页全部结构）
│   ├── app.js               画布逻辑 + 所有交互（核心文件）
│   ├── styles.css           样式（多套主题）
│   ├── brand-icons.js       品牌 SVG 图标（Windows/Ubuntu/Kali/Tux 等）
│   ├── novnc/               noVNC 客户端
│   └── vendor/              第三方库
│
├── docker/                  Docker 镜像构建
│   ├── netdev/              网络设备镜像（router/switch/firewall，FRR + netcli.py）
│   ├── vnc-desktop/         桌面终端镜像（Ubuntu + Xvfb + openbox + x11vnc + noVNC）
│   ├── kali-desktop/        Kali 桌面镜像
│   └── rdp-bridge/          RDP 桥镜像
│
├── data/                    运行时数据
│   ├── <拓扑id>.json        拓扑持久化
│   ├── vms/                 虚拟机磁盘（qcow2 / overlay）
│   ├── isos/                安装 ISO
│   ├── pcap/                抓包文件
│   ├── snapshots/           快照
│   ├── templates/           模板
│   └── rules/               Suricata 规则等
│
└── .venv/                   Python 虚拟环境（部署时自动创建，不入库）
```

---

## 六、核心功能详解

### 6.1 拓扑画布

- **SVG 画布**：拖节点、点选连线、选中删除、保存/加载拓扑
- **中键拖动画布**平移视角；左键框选/点选；滚轮缩放
- **小地图**（200×150）：节点按状态色画方块，视口遮罩，点击跳转
- **拖动吸附** 10px 网格，Alt 自由摆放，与其他节点中心对齐时出虚线辅助线
- **框选/多选**：空白处拖拽框选，多选后整组拖动、Delete 批量删除、Ctrl+A 全选
- **空白处右键**：全选 / 保存拓扑 / 重置视图 / 清空画布

### 6.2 设备面板（左侧栏分类）

- 默认 5 个分类：网络设备 / 桌面终端 / 服务器 / 靶场 / 安全设备
- **分类管理**（设置 → 拓扑显示 → 设备面板显示，或直接左侧栏分类头上右键）：
  - 新增分类（点最后的「＋」）
  - 改图标 / 改名（右键分类 → ✏️ 改名 / 🎨 改图标）
  - 删除分类（右键 → ✕ 删除；内置分类删除 = 隐藏，自定义分类真删）
  - 显示/隐藏（点分类 chip 高亮切换）
- **设备改名/换图标**（右键设备卡片）：改名后的名字、换的图标会跟着拖上画布的新节点走

### 6.3 容器部署（Docker 驱动）

- 每个拓扑一个 bridge 网络 `shapan-<拓扑id>`，子网 10.66.X.0/24（按 id 哈希，重启不变）
- 每个节点一个容器 `shapan-<拓扑id>-<节点id>`，状态/容器名/IP 写回 `node.runtime`
- 右键菜单：启动 / 停止 / 进入控制台 / 克隆 / 删除（删节点连带删容器）
- **控制台**：SSH 式流式执行，`docker exec -t` 分配 tty，实时推流渲染；支持 ANSI 颜色；多窗口多标签（可拆窗/合并/拖动/缩放/透明度）
- 容器启动时写 `/etc/gai.conf` 让 IPv4 优先（避免 DNS AAAA 卡超时）
- 前端每 4s 轮询同步真实状态，节点状态点（绿=运行/黄=启动中/红=错误）

### 6.4 真二层网络

- 每个节点接**独享管理口**（外网出口），画布连线再按线接**业务口**
- 网段按需分配，支持静态 IP；删节点自动清理管理口网络，避免孤儿网段占用

### 6.5 连线与抓包

- **断线**：用特权工具容器 `shapan-toolbox`（`--pid=host --net=host` + SYS_ADMIN/NET_ADMIN 等）`nsenter` 进两端容器的 netns，各加 `OUTPUT/INPUT -d/-s 对端IP DROP`（双向），恢复时删规则
- **抓包**：在该拓扑 bridge 上跑 `tcpdump -U -w /pcap/<link>.pcap 'host A and host B'`，实时落盘，可下载 pcap
- 右键连线菜单：🦈 抓包 / ✂ 断开（🔗 恢复）/ 🌐 设置代理 / 删除
- 节点重启后自动补回 down 链路的 DROP 规则

### 6.6 网络隔离

- 顶栏 `🌐 全通` / `🔒 隔离` 一键切换
- 开启后对每个容器下发 iptables 白名单：只放行网关 + 有连线（state=up）的对端，其余 DROP
- 断开的连线不放行；连线变化保存时自动重下发

### 6.7 克隆 / 快照 / 模板

- **克隆**：右键节点 → 克隆。运行中的容器先 `docker commit`，克隆体直接带原环境（装的工具都在）
- **快照**：把运行中的容器 commit 成 `shapan-snap-<snap>-<node>` + 配置存 JSON，可恢复/删除
- **模板**：只存结构（设备类型/位置/镜像/连线），可从模板一键新建拓扑

### 6.8 桌面终端（noVNC 实时画面）

- 只给桌面类设备（Kali / Ubuntu Desktop / 带桌面的自定义镜像）用
- 镜像内置 Xvfb + x11vnc(5900) + noVNC/websockify(6080)
- 右键节点 → 「🖥 桌面」→ 浮窗看实时画面，键鼠可控
- 自定义容器（镜像搜索加的）如果镜像名带 desktop/kali/vnc/xfce 关键词，也会自动识别为桌面设备走 6080

### 6.9 虚拟机

**两条路**：

1. **QEMU/KVM 从零装**：拖 Windows/Linux 虚拟机设备，配 ISO 装系统（qcow2 磁盘 + KVM 加速 + VNC 画面）
2. **导入现成虚拟机**（推荐）：设置 → 虚拟机，填「虚拟机文件夹」→ 扫描 → 自动列出该文件夹下所有虚拟机 → 点导入

**导入 VMware / VirtualBox 详解**：

- 填一个「存放虚拟机的文件夹」，后端自动扫描该文件夹下所有 `.vmx`（VMware）和 `.vbox`（VirtualBox）
- 也支持「扫描本机虚拟机」（不填路径，全盘扫）
- `.vmx` 走 VMware 引擎直接跑（解析 vmx + 开 VNC，原盘不动）
- `.vbox` 自动解析出里面的 `.vdi` 磁盘走 QEMU（link 模式零拷贝）
- **零拷贝 overlay**：QEMU 用 qcow2 overlay 以原 vmdk 为 backing，读直读原盘、写全进 overlay（几十 MB），**原 vmdk 一个字节不动**，随时能被 VMware 正常打开
- 中文 Windows 建的 vmx 是 GBK 编码，扫描时自动识别回退解码，名字不乱码

### 6.10 镜像仓库（设备镜像）

- **推荐容器**：内置常用镜像，点「下载」拉取
- **镜像搜索**：效果同 `docker search`，按下载量排序；搜到想要的下载后「加入左侧栏」
- **加入左侧栏**：点一下弹分类选择（含自定义分类），选一个分类，镜像以默认名作为新设备加到该分类，可拖上画布

### 6.11 Burp 代理中继

- 右键连线 → 设置代理：在工具容器里起 socat 把 `10.66.X.1:<port>` 转发到宿主 Burp（127.0.0.1:8080）
- 端口按 link id 哈希固定在 6300-6599，两端容器自动带 http_proxy

### 6.12 设置页

| Tab | 内容 |
|---|---|
| 主题 | 8 套主题 + 动态背景 + 背景透明度 |
| 画布背景 | 8 种预设图案 + 自定义图片 + 透明度 |
| 窗口 | 新窗口透明度 / 双击合并 / 终端字号 / 主机资源卡 / 状态栏 |
| 拓扑显示 | 节点显示开关（图标/名称/状态/IP/小地图/缩放）+ 拖拽方式 + 设备面板分类管理 + CLI 风格 |
| 设备镜像 | 镜像搜索 + 推荐容器 |
| 虚拟机 | 文件夹扫描导入 + 扫描本机虚拟机 |
| 资源清理 | 孤儿容器/网络扫描与清理 |
| 日志 | 操作日志（最多 3 天，localStorage 持久化） |

---

## 七、API 接口（部分）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /api/health | 健康检查 |
| GET | /api/devices | 设备类型目录 |
| GET | /api/topologies | 拓扑列表 |
| POST | /api/topologies | 新建拓扑 |
| GET/PUT/DELETE | /api/topologies/{id} | 读/存/删拓扑 |
| POST | /api/topologies/{id}/nodes | 加节点 |
| POST | /api/topologies/{id}/nodes/{nid}/start | 启动节点 |
| POST | /api/topologies/{id}/nodes/{nid}/stop | 停止节点 |
| POST | /api/topologies/{id}/nodes/{nid}/exec/stream | 控制台流式执行 |
| GET | /api/topologies/{id}/nodes/{nid}/desktop | 桌面（noVNC 地址） |
| POST | /api/topologies/{id}/nodes/{nid}/clone | 克隆 |
| POST | /api/topologies/{id}/links | 加连线 |
| POST | /api/topologies/{id}/links/{lid}/state | 断线/恢复 |
| POST | /api/topologies/{id}/links/{lid}/capture/start | 开始抓包 |
| GET | /api/topologies/{id}/links/{lid}/capture/pcap | 下载 pcap |
| POST | /api/topologies/{id}/isolation | 网络隔离开关 |
| GET | /api/image-search | 镜像搜索（Docker Hub） |
| POST | /api/images/pull-bg | 按镜像名后台拉取 |
| GET | /api/vms/scan-folder | 扫描指定文件夹的虚拟机 |
| GET | /api/vmware/vms | 扫描本机所有 VMware 虚拟机 |
| POST | /api/vms/import | 导入虚拟机 |

---

## 八、部署到 Windows（WSL2）

断线/抓包/隔离这些靠 Linux 网络命名空间（nsenter + iptables），Windows 原生跑不了，需走 WSL2。

1. WSL2：管理员 PowerShell 里 `wsl --install`
2. 装 Docker（推荐原生 Docker Engine，不需要 Docker Desktop）：
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER
   sudo service docker start
   ```
3. 项目放 WSL2 自己的文件系统（**不要放 /mnt/c**）：
   ```bash
   git clone https://github.com/52Herts-ux/shapan.git ~/sandbox && cd ~/sandbox
   ./deploy.sh
   ```
4. Windows 浏览器打开 http://127.0.0.1:7160

> 注意：WSL2 里没有 `/dev/kvm`，Windows 虚拟机只能走 VMware 引擎；纯容器设备不受影响。

---

## 九、注意事项

- 路径用 `backend/paths.py` 动态计算，换机器/换用户不会因为绝对路径挂掉
- 移动硬盘上的 VMware 虚拟机走 overlay 只读启动，**不会写原盘**
- 中文 Windows 的 vmx 是 GBK 编码，扫描已自动处理
- 服务端口 7160，多实例会冲突（同一台机器别同时起两个）
