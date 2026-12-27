// 沙盘 M2 前端：纯原生 JS + SVG 画布，无构建步骤。
// M2：容器驱动（启动/停止/部署/控制台/IP 展示/状态轮询）
// M1 功能：设备面板点选添加、拖动节点、连线模式点选连线、选中删除、
// 保存/加载拓扑（整拓扑 PUT 回写）。节点/连线的单项增删改走后端 REST API。
// UI 翻新：深色主题 + 闪屏 + 分组设备面板 + 设置 + 工具箱 + 标注 + 缩放 +
// 小地图 + 状态栏 + 节点右键菜单 + 部署弹窗（执行接 M2）。无授权/激活页。
(function () {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const NODE_W = 132, NODE_H = 123;

  const COLORS = {
    '攻击机': '#f87171',
    '靶机': '#fb923c',
    '主机': '#60a5fa',
    '网络设备': '#34d399',
    '安全设备': '#fbbf24',
  };

  // 图标：按用户给的 emoji 映射（按设备类型）；Windows 保留四格窗 SVG。
  // 卡片图标优先用 item.emoji；组头用 group.icon。emoji 本身带色，不额外染色。
  const ICONS = {
    windows: '<svg viewBox="0 0 24 24" fill="none" stroke="#cbd5e1" stroke-width="1.7"><rect x="3.5" y="3.5" width="7.5" height="7.5" rx="0.5"/><rect x="13" y="3.5" width="7.5" height="7.5" rx="0.5"/><rect x="3.5" y="13" width="7.5" height="7.5" rx="0.5"/><rect x="13" y="13" width="7.5" height="7.5" rx="0.5"/></svg>',
  };

  // 品牌图标（{vb, html}）：windows/tux/target/shield 手绘；ubuntu/kali 用品牌真 logo
  const BRAND_ICONS = {
    windows: { vb: 24, html: '<path d="M2.6 4.1 L11 2.9 V11.3 H2.6 Z M12 2.7 L21.4 1.3 V11.3 H12 Z M2.6 12.3 H11 V20.7 L2.6 19.5 Z M12 12.3 H21.4 V22.7 L12 21.3 Z" fill="#38bdf8"/>' },
    tux: { vb: 24, html: '<path d="M12 2.6 C9.3 2.6 7.7 4.7 7.7 7.3 C7.7 9 8.3 10 8.3 11 C8.3 12 7.1 13 6.5 14.6 C5.7 16.6 6.5 18.6 8.1 19.4 C9.5 20.1 14.5 20.1 15.9 19.4 C17.5 18.6 18.3 16.6 17.5 14.6 C16.9 13 15.7 12 15.7 11 C15.7 10 16.3 9 16.3 7.3 C16.3 4.7 14.7 2.6 12 2.6 Z" fill="#0f172a" stroke="#94a3b8" stroke-width=".8"/><ellipse cx="12" cy="15.1" rx="3.5" ry="4.3" fill="#f8fafc"/><circle cx="10.4" cy="7.6" r="1.15" fill="#f8fafc"/><circle cx="13.6" cy="7.6" r="1.15" fill="#f8fafc"/><circle cx="10.5" cy="7.7" r=".55" fill="#0f172a"/><circle cx="13.5" cy="7.7" r=".55" fill="#0f172a"/><path d="M10.6 9.5 L12 10.9 L13.4 9.5 Z" fill="#fbbf24"/>' },
    target: { vb: 24, html: '<circle cx="12" cy="12" r="9" fill="none" stroke="#ef4444" stroke-width="2"/><circle cx="12" cy="12" r="5" fill="none" stroke="#ef4444" stroke-width="1.5"/><circle cx="12" cy="12" r="1.8" fill="#ef4444"/>' },
    shield: { vb: 24, html: '<path d="M12 2.4 L20 5.4 V12 C20 17.2 16.2 21 12 22 C7.8 21 4 17.2 4 12 V5.4 Z" fill="#f59e0b" fill-opacity=".28" stroke="#fbbf24" stroke-width="1.4"/><path d="M8 12.2 L11 15.2 L16 9.6" stroke="#fde68a" stroke-width="1.8" fill="none" stroke-linecap="round"/>' },
  };
  Object.assign(BRAND_ICONS, (window.BRAND_SVG || {}));

  // 所有可用图标：BRAND_ICONS（内置 4 个）+ window.BRAND_SVG（brand-icons.js 里 3 个发行版 logo）
  function allBrandIcons() {
    return { ...(window.BRAND_SVG || {}), ...BRAND_ICONS };
  }

  /// override 形如 "brand:kali" 或 "emoji:🎯"，来自设置里的 itemIcons
  function iconMarkup(type, fallbackEmoji, override) {
    if (override) {
      if (override.startsWith('emoji:')) {
        return '<span class="ico-emoji">' + override.slice(6) + '</span>';
      }
      const key = override.startsWith('brand:') ? override.slice(6) : override;
      const spec = allBrandIcons()[key];
      if (spec) {
        return '<svg viewBox="0 0 ' + spec.vb + ' ' + spec.vb + '" aria-hidden="true">' + spec.html + '</svg>';
      }
    }
    const spec = allBrandIcons()[ICON_KEY[type]] || BRAND_ICONS[ICON_KEY[type]];
    if (spec) return '<svg viewBox="0 0 ' + spec.vb + ' ' + spec.vb + '" aria-hidden="true">' + spec.html + '</svg>';
    return '<span class="ico-emoji">' + (fallbackEmoji || '▣') + '</span>';
  }

  const ICON_KEY = {
    windows10: 'windows', win10: 'windows', 'win-server': 'windows',
    ubuntu: 'ubuntu', 'ubuntu-desktop': 'ubuntu', 'ubuntu-server': 'ubuntu',
    kali: 'kali', centos: 'centos', linux: 'tux', alpine: 'tux',
    dvwa: 'target', sqlilab: 'target', pikachu: 'target', 'upload-labs': 'target',
    'xss-labs': 'target', 'juice-shop': 'target', webgoat: 'target',
    mutillidae: 'target', metasploitable2: 'target',
    suricata: 'shield', waf: 'shield', cowrie: 'shield',
  };
  ICONS.windows10 = ICONS.windows; ICONS['windows-server'] = ICONS.windows;

  // 面板目录（M2：type 全部接了真实 Docker 驱动；虚拟机类型留给 M5）
  const PANEL = [
    { id: 'network', label: '网络设备', icon: '🌐', items: [
      { id: 'router', label: '路由器', sub: '网段间转发', type: 'router', emoji: '🔀' },
      { id: 'switch', label: '交换机', sub: '网段（广播域）', type: 'switch', emoji: '🖧' },
      { id: 'firewall', label: '防火墙', sub: '容器', type: 'firewall', emoji: '🧱' },
    ] },
    { id: 'desktop', label: '桌面终端', icon: '🖥️', items: [
      { id: 'win10', label: 'Windows 10', sub: '虚拟机 · M5', type: 'win10' },
      { id: 'ubuntu-desktop', label: 'Ubuntu Desktop', sub: '容器', type: 'ubuntu-desktop', emoji: '🐧' },
      { id: 'kali', label: 'Kali', sub: '容器', type: 'kali', emoji: '🐧' },
    ] },
    { id: 'server', label: '服务器', icon: '🖥️', items: [
      { id: 'win-server', label: 'Windows Server', sub: '虚拟机 · M5', type: 'win-server' },
      { id: 'ubuntu-server', label: 'Ubuntu Server', sub: '容器', type: 'ubuntu-server', emoji: '🐧' },
      { id: 'centos', label: 'CentOS', sub: '容器', type: 'centos', emoji: '🐧' },
    ] },
    { id: 'range', label: '靶场', icon: '🎯', items: [
      { id: 'dvwa', label: 'DVWA', sub: '容器', type: 'dvwa', emoji: '🎯' },
      { id: 'sqlilab', label: 'SQLi-Labs', sub: '容器', type: 'sqlilab', emoji: '🎯' },
      { id: 'pikachu', label: 'Pikachu', sub: '容器', type: 'pikachu', emoji: '🎯' },
      { id: 'upload-labs', label: 'Upload-Labs', sub: '容器', type: 'upload-labs', emoji: '🎯' },
      { id: 'xss-labs', label: 'XSS-Labs', sub: '容器', type: 'xss-labs', emoji: '🎯' },
      { id: 'juice-shop', label: 'Juice Shop', sub: '容器', type: 'juice-shop', emoji: '🎯' },
      { id: 'webgoat', label: 'WebGoat', sub: '容器', type: 'webgoat', emoji: '🎯' },
      { id: 'mutillidae', label: 'Mutillidae', sub: '容器', type: 'mutillidae', emoji: '🎯' },
      { id: 'metasploitable2', label: 'Metasploitable2', sub: '容器', type: 'metasploitable2', emoji: '🎯' },
    ] },
    { id: 'security', label: '安全设备', icon: '🛡️', items: [
      { id: 'suricata', label: 'IDS/IPS (Suricata)', sub: '容器', type: 'suricata', emoji: '🛡️' },
      { id: 'waf', label: 'WAF (ModSecurity)', sub: '容器', type: 'waf', emoji: '🛡️' },
      { id: 'cowrie', label: '蜜罐 (Cowrie)', sub: '容器', type: 'cowrie', emoji: '🍯' },
    ] },
  ];

  // 首次部署默认隐藏的设备：只留网络设备（路由器/交换机/防火墙）在左侧栏，
  // 其余（主机/靶场/安全设备）都默认隐藏——按用户要求，别的设备镜像大，
  // 首次部署不拉；要的时候在「设置 → 设备镜像」里搜索下载后手动加回左侧栏。
  const DEFAULT_HIDDEN_DEVICES = [
    'win10', 'win-server', 'ubuntu-desktop', 'kali', 'ubuntu-server', 'centos',  // 主机/桌面
    'dvwa', 'sqlilab', 'pikachu', 'upload-labs', 'xss-labs',
    'juice-shop', 'webgoat', 'mutillidae', 'metasploitable2',                    // 靶场（镜像大）
    'suricata', 'waf', 'cowrie',                                                 // 安全设备（镜像大）
  ];

  const THEMES = [
    { id: 'deepsea', name: '深海', desc: '默认 · 青色辉光', colors: ['#04090f', '#22d3ee', '#0e7490'] },
    { id: 'inkgreen', name: '墨绿', desc: '静谧 · 绿色辉光', colors: ['#04100b', '#34d399', '#047857'] },
    { id: 'violet', name: '紫夜', desc: '深紫 · 紫色辉光', colors: ['#0b0714', '#a78bfa', '#6d28d9'] },
    { id: 'ember', name: '烈焰', desc: '暖调 · 橙色辉光', colors: ['#100805', '#fb923c', '#c2410c'] },
    { id: 'inkblue', name: '幽蓝', desc: '深邃 · 蓝色辉光', colors: ['#05070f', '#60a5fa', '#1d4ed8'] },
    { id: 'rose', name: '绯月', desc: '柔粉 · 玫瑰辉光', colors: ['#120608', '#fb7185', '#be123c'] },
    { id: 'gold', name: '流金', desc: '鎏金 · 金色辉光', colors: ['#0d0a04', '#fbbf24', '#b45309'] },
    { id: 'obsidian', name: '曜石', desc: '冷峻 · 银灰辉光', colors: ['#060606', '#e2e8f0', '#64748b'] },
  ];

  // 光标：内置 7 种（常用命名），自定义用 SVG data URI
  const svgCursor = (inner, w, h, hx, hy) =>
    'url("data:image/svg+xml;utf8,' + encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" width="' + (w || 24) + '" height="' + (h || 24) +
      '" viewBox="0 0 24 24">' + inner + '</svg>') + '") ' + (hx || 2) + ' ' + (hy || 2) + ', auto';

  const CURSORS = [
    { id: 'neon', name: '霓虹箭头', desc: '平台默认：青蓝霓虹箭头',
      css: svgCursor('<path d="M2 1 L2 19 L7 14.5 L10.5 22 L13.5 20.5 L10 13.5 L17 13 Z" fill="#38bdf8" stroke="#0c4a6e" stroke-width="1.4" stroke-linejoin="round"/>') },
    { id: 'bullseye', name: '靶心准星', desc: '圆环十字刻度，正中点击', css: 'crosshair' },
    { id: 'terminal', name: '黑客终端', desc: '命令行文本光标', css: 'text' },
    { id: 'dagger', name: '电子匕首', desc: '斜向匕首，渗透主题',
      css: svgCursor('<path d="M3 21 L14 10" stroke="#a5f3fc" stroke-width="2.4" stroke-linecap="round"/><path d="M13 4 L20 11 L16.5 13.5 L11 8 Z" fill="#f8fafc" stroke="#0891b2" stroke-width="1.2"/><path d="M9 15 L5.5 11.5" stroke="#fbbf24" stroke-width="2.2" stroke-linecap="round"/>') },
    { id: 'shield', name: '安全盾牌', desc: '蓝盾 + 对勾，防御主题',
      css: svgCursor('<path d="M12 2 L20 5 V12 C20 17 16 21 12 22 C8 21 4 17 4 12 V5 Z" fill="#1d4ed8" stroke="#93c5fd" stroke-width="1.6"/><path d="M8 12.5 L11 15.5 L16 9.5" stroke="#e0f2fe" stroke-width="2" fill="none" stroke-linecap="round"/>', 24, 24, 4, 2) },
    { id: 'dot', name: '精确圆点', desc: '极简金点，截图标注常用',
      css: svgCursor('<circle cx="12" cy="12" r="7.5" fill="none" stroke="rgba(251,191,36,.6)" stroke-width="1"/><circle cx="12" cy="12" r="3.4" fill="#fbbf24" stroke="#78350f" stroke-width=".8"/>', 24, 24, 12, 12) },
    { id: 'toxic', name: '毒液液滴', desc: '绿色液滴，攻击载荷主题',
      css: svgCursor('<path d="M12 2 C12 2 5 10 5 14 A7 7 0 0 0 19 14 C19 10 12 2 12 2 Z" fill="#65a30d" stroke="#365314" stroke-width="1.4"/><circle cx="9.6" cy="13" r="1.6" fill="#d9f99d"/>', 24, 24, 8, 4) },
  ];

  const CANVAS_BGS = [
    { id: 'dots', label: '点阵', fill: 'url(#pat-dots)', bg: null },
    { id: 'grid', label: '网格', fill: 'url(#pat-grid)', bg: null },
    { id: 'graph', label: '方格纸', fill: 'url(#pat-graph)', bg: null },
    { id: 'slash', label: '斜线', fill: 'url(#pat-slash)', bg: null },
    { id: 'cross', label: '十字', fill: 'url(#pat-cross)', bg: null },
    { id: 'solid', label: '纯色', fill: 'none', bg: null },
    { id: 'gradient', label: '渐变', fill: 'none', bg: 'url(#grad-bg)' },
    { id: 'hex', label: '六边矩阵 · 动态', fill: 'hex', bg: null },
  ];

  const TB_OPS = [
    { id: 'b64e', name: '转换为 Base64', run: (s) => b64encode(s) },
    { id: 'b64d', name: '从 Base64 转换', run: (s) => b64decode(s) },
    { id: 'urle', name: 'URL 编码', run: (s) => encodeURIComponent(s) },
    { id: 'urld', name: 'URL 解码', run: (s) => decodeURIComponent(s) },
    { id: 'hexe', name: '转换为十六进制', run: (s) => hexEncode(s) },
    { id: 'hexd', name: '从十六进制转换', run: (s) => hexDecode(s) },
    { id: 'json', name: 'JSON 格式化', run: (s) => JSON.stringify(JSON.parse(s), null, 2) },
    { id: 'sha256', name: 'SHA-256', run: sha256hex, async: true },
    { id: 'rot13', name: 'ROT13 编解码', run: (s) => s.replace(/[a-zA-Z]/g, (c) => {
      const base = c <= 'Z' ? 65 : 97;
      return String.fromCharCode(((c.charCodeAt(0) - base + 13) % 26) + base);
    }) },
    { id: 'uuid', name: '生成 UUID', run: () => {
      if (crypto.randomUUID) return crypto.randomUUID();
      const h = () => Math.floor((1 + Math.random()) * 0x10000).toString(16).substring(1);
      return h() + h() + '-' + h() + '-4' + h().slice(1) + '-8' + h().slice(1) + '-' + h() + h() + h();
    } },
  ];

  const DEPLOY_STEPS = [
    { id: 'validate', label: '校验拓扑' },
    { id: 'images', label: '检查镜像' },
    { id: 'network', label: '创建网络' },
    { id: 'containers', label: '启动容器' },
    { id: 'connectivity', label: '连通性检查' },
  ];

  // 预置模板（“更多”→ 载入预置模板；设备数与 同类产品界面一致 4/4/7/5/5）。
  // items 里的 panel 是 PANEL 里的设备 id；links 是节点下标对（连线两端）。
  const PRESET_TEMPLATES = [
    { id: 'quick', name: '快速体验（开箱即用）', items: [
      { panel: 'kali', x: 80, y: 90 }, { panel: 'switch', x: 340, y: 90 },
      { panel: 'router', x: 340, y: 260 }, { panel: 'dvwa', x: 600, y: 90 },
    ], links: [[0, 1], [3, 1], [1, 2]] },
    { id: 'basic', name: '基础靶场', items: [
      { panel: 'kali', x: 80, y: 90 }, { panel: 'dvwa', x: 340, y: 90 },
      { panel: 'sqlilab', x: 600, y: 90 }, { panel: 'webgoat', x: 340, y: 260 },
    ], links: [[0, 1], [0, 2], [0, 3]] },
    { id: 'dmz', name: 'DMZ 企业架构', items: [
      { panel: 'router', x: 80, y: 90 }, { panel: 'firewall', x: 340, y: 90 },
      { panel: 'switch', x: 600, y: 90 }, { panel: 'suricata', x: 860, y: 90 },
      { panel: 'ubuntu-server', x: 80, y: 260 }, { panel: 'win-server', x: 340, y: 260 },
      { panel: 'dvwa', x: 600, y: 260 },
    ], links: [[0, 1], [1, 2], [2, 3], [2, 4], [2, 5], [2, 6]] },
    { id: 'office', name: '办公内网', items: [
      { panel: 'router', x: 80, y: 90 }, { panel: 'switch', x: 340, y: 90 },
      { panel: 'win10', x: 600, y: 90 }, { panel: 'ubuntu-desktop', x: 340, y: 260 },
      { panel: 'win-server', x: 600, y: 260 },
    ], links: [[0, 1], [1, 2], [1, 3], [1, 4]] },
    { id: 'attack', name: '综合攻防靶场', items: [
      { panel: 'kali', x: 80, y: 90 }, { panel: 'router', x: 340, y: 90 },
      { panel: 'dvwa', x: 600, y: 90 }, { panel: 'juice-shop', x: 340, y: 260 },
      { panel: 'metasploitable2', x: 600, y: 260 },
    ], links: [[0, 1], [1, 2], [1, 3], [1, 4]] },
  ];

  const $ = (id) => document.getElementById(id);
  const canvas = $('canvas');
  const viewport = $('viewport');
  const linksLayer = $('links-layer');
  const nodesLayer = $('nodes-layer');
  const annoLayer = $('anno-layer');

  let devices = [];
  let topologies = [];
  let topo = null;
  let dirty = false;
  let selected = null;      // {kind: 'node'|'link'|'anno', id}
  let linkMode = false;
  let linkSourceId = null;
  let drag = null;          // {nodeId, dx, dy}
  let dragAnno = null;      // {id, dx, dy}
  let locked = false;
  let annotations = [];     // 仅前端本地，不进后端数据模型
  let zoom = { k: 1, tx: 0, ty: 0 };
  let settings = loadSettings();
  let collapsedGroups = {};
  let ctxNodeId = null;
  let toastTimer = null;
  let guideX = null, guideY = null;   // 拖动时的对齐辅助线（SVG 坐标）
  let linkDrag = null;                // 从连接点拖出连线 {fromId,x1,y1,x2,y2}
  let linkMenuId = null;              // 右键连线时的连线 id
  const proxyLinks = {};              // linkId -> {running, port} 代理中继状态（右键菜单/连线样式用）
  let pan = null;                     // 中键平移 {x,y,tx,ty}
  let marquee = null;                 // 框选矩形 {x1,y1,x2,y2}
  let multiSel = new Set();           // 框选/多选中的节点 id
  let ctxMulti = null;                // 右键时的批量选中 id 列表（多选右键 → 批量操作）

  // 辅助线层（在连线层之下）
  const guideLayer = document.createElementNS(SVG_NS, 'g');
  linksLayer.parentNode.insertBefore(guideLayer, linksLayer);

  // ---------- 设置持久化 ----------
  function defaultSettings() {
    return {
      theme: 'deepsea', canvasBg: 'hex', canvasOpacity: 30,
      canvasBaseOpacity: 100, canvasPatternOpacity: 100, bgImage: '',
      dynBg: true, cursor: 'neon',
      floatOpacity: 96, mergeWindow: true, toolboxFont: 13,
      showHostStats: true, hostCardOpacity: 45,
      showIcon: true, showName: true, showStatus: true, showIp: true,
      showMinimap: true, showControls: true,
      dragMode: 'native',
      netdevStyle: 'huawei',   // 网络设备控制台 CLI 风格：huawei（VRP/eNSP）| cisco（IOS）
      vmIso: '', vmMem: 2048, vmCpus: 2, vmDisk: 20,
      hiddenGroups: [], hiddenDevices: [], imageOverrides: {}, itemIcons: {}, itemNames: {},
      customDevices: [],   // 从镜像搜索/推荐容器下载后加进左侧栏的自定义容器 [{id,name,image,group}]
      groupMeta: {},       // 分类图标/名字覆盖 { [groupId]: {icon, label} }
      customGroups: [],    // 自定义分类 [{id, label, icon}]
    };
  }
  function loadSettings() {
    try {
      const raw = localStorage.getItem('shapan-settings');
      if (raw) return Object.assign(defaultSettings(), JSON.parse(raw));
    } catch (e) { /* 忽略损坏的设置 */ }
    // 首次部署：默认隐藏大镜像设备（靶场/安全设备/虚拟机占位），只留基础设备；拖到画布启动时才拉镜像
    const d = defaultSettings();
    d.hiddenDevices = DEFAULT_HIDDEN_DEVICES.slice();
    return d;
  }
  function saveSettings() {
    try { localStorage.setItem('shapan-settings', JSON.stringify(settings)); } catch (e) { /* 忽略 */ }
  }
  function applySettings() {
    document.body.dataset.theme = settings.theme;
    document.documentElement.style.setProperty('--float-opacity', settings.floatOpacity / 100);
    document.documentElement.style.setProperty('--toolbox-font', settings.toolboxFont + 'px');
    document.documentElement.style.setProperty('--host-card-opacity', settings.hostCardOpacity / 100);
    $('host-stats').style.display = settings.showHostStats ? '' : 'none';
    applyCursor();
    applyCanvasBg();
    renderThemeList();
    renderCanvasBgList();
    renderTopoDisplayList();
    renderCursorList();
    // 小地图 / 缩放控件显隐
    const mm = $('minimap');
    if (mm) mm.classList.toggle('hidden', !settings.showMinimap);
    const bo = $('btn-minimap-open');
    if (bo) bo.classList.toggle('hidden', settings.showMinimap);
    document.querySelectorAll('.zoom-controls').forEach((elx) => { elx.style.display = settings.showControls ? '' : 'none'; });
    const setVal = (id, val, suf) => {
      const elx = $(id);
      if (!elx) return;
      elx.value = val;
      const out = $(id + '-val');
      if (out) out.textContent = val + (suf || '%');
    };
    setVal('canvas-opacity', settings.canvasOpacity);
    setVal('canvas-base-opacity', settings.canvasBaseOpacity);
    setVal('canvas-pattern-opacity', settings.canvasPatternOpacity);
    setVal('float-opacity', settings.floatOpacity);
    setVal('toolbox-font', settings.toolboxFont, 'px');
    setVal('host-card-opacity', settings.hostCardOpacity);
    const oc = (id, v) => { const e = $(id); if (e) e.checked = v; };
    oc('opt-dyn-bg', settings.dynBg);
    oc('opt-host-stats', settings.showHostStats);
    oc('opt-merge-window', settings.mergeWindow);
    oc('opt-show-icon', settings.showIcon);
    oc('opt-show-name', settings.showName);
    oc('opt-show-status', settings.showStatus);
    oc('opt-show-ip', settings.showIp);
    oc('opt-show-minimap', settings.showMinimap);
    oc('opt-show-controls', settings.showControls);
    document.querySelectorAll('input[name=dragmode]').forEach((r2) => { r2.checked = r2.value === settings.dragMode; });
    document.querySelectorAll('input[name=netcli-style]').forEach((r2) => { r2.checked = r2.value === settings.netdevStyle; });
    renderBgPreview();
  }
  function applyCursor() {
    const c = CURSORS.find((x) => x.id === settings.cursor) || CURSORS[0];
    document.documentElement.style.setProperty('--app-cursor', c.css);
  }
  function renderBgPreview() {
    const box = $('bg-preview');
    if (!box) return;
    const preset = CANVAS_BGS.find((p) => p.id === settings.canvasBg) || CANVAS_BGS[0];
    if (settings.bgImage) {
      box.style.backgroundImage = 'url(' + settings.bgImage + ')';
      box.style.backgroundSize = 'cover';
      box.style.backgroundPosition = 'center';
      box.style.opacity = (settings.canvasBaseOpacity / 100) + '';
      return;
    }
    box.style.opacity = '1';
    box.style.backgroundImage = preset.fill === 'none' ? 'none'
      : preset.fill === 'hex' ? 'radial-gradient(circle at 30% 30%, rgba(34,211,238,.35) 1px, transparent 1.8px),radial-gradient(circle at 70% 70%, rgba(34,211,238,.25) 1px, transparent 1.8px),radial-gradient(circle at 30% 75%, rgba(245,158,11,.3) 1px, transparent 1.8px)'
      : 'radial-gradient(var(--pat) 1.2px, transparent 1.3px)';
    box.style.backgroundSize = preset.fill === 'hex' ? '12px 12px' : '14px 14px';
    box.style.backgroundColor = 'var(--canvas-bg)';
    box.style.filter = 'opacity(' + (settings.canvasPatternOpacity / 100) + ')';
  }
  function applyCanvasBg() {
    const preset = CANVAS_BGS.find((p) => p.id === settings.canvasBg) || CANVAS_BGS[0];
    const bgRect = $('canvas-bg');
    const gridRect = $('grid-rect');
    const hexLayer = $('hex-layer');
    const wrap = $('canvas-wrap');
    if (settings.bgImage && settings.canvasBg === 'image') {
      wrap.style.backgroundImage = 'url("' + settings.bgImage + '")';
      wrap.style.backgroundSize = 'cover';
      wrap.style.backgroundPosition = 'center';
      wrap.style.backgroundRepeat = 'no-repeat';
      wrap.style.opacity = '1';
      bgRect.style.fill = 'transparent';
      bgRect.style.opacity = (settings.canvasBaseOpacity / 100) + '';
      gridRect.setAttribute('fill', 'none');
      gridRect.style.opacity = '0';
      if (canvasHex) canvasHex.stop();
      hexLayer.classList.add('hidden');
      return;
    }
    wrap.style.backgroundImage = '';
    if (preset.id === 'hex') {
      bgRect.style.fill = 'transparent';
      gridRect.setAttribute('fill', 'none');
      hexLayer.classList.remove('hidden');
      hexLayer.style.opacity = settings.canvasOpacity / 100;
      ensureCanvasHex().start();
      return;
    }
    if (canvasHex) canvasHex.stop();
    hexLayer.classList.add('hidden');
    if (preset.bg) {
      bgRect.style.fill = preset.bg;
      gridRect.setAttribute('fill', 'none');
    } else {
      bgRect.style.fill = 'var(--canvas-bg)';
      gridRect.setAttribute('fill', preset.fill);
    }
    gridRect.style.opacity = (settings.canvasOpacity / 100) * (settings.canvasBaseOpacity / 100);
    bgRect.style.opacity = (settings.canvasBaseOpacity / 100) + '';
  }

  // ---------- 通用工具 ----------
  function api(path, options) {
    return fetch(path, Object.assign(
      { headers: { 'Content-Type': 'application/json' } }, options || {}))
      .then(async (res) => {
        const text = await res.text();
        let data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) { /* 非 JSON */ }
        if (!res.ok) {
          const msg = (data && data.detail) || ('请求失败 ' + res.status);
          throw new Error(msg);
        }
        return data;
      });
  }
  function uid() {
    return (crypto.randomUUID ? crypto.randomUUID() : 'id-' + Date.now() + '-' + Math.random()).replace(/-/g, '').slice(0, 12);
  }
  function setStatus(text, isDirty) {
    const el = $('node-status');
    const cnt = { stopped: 0, starting: 0, stopping: 0, running: 0, error: 0 };
    (topo ? topo.nodes : []).forEach((n) => {
      const s = (n.runtime && n.runtime.status) || 'stopped';
      cnt[s] = (cnt[s] || 0) + 1;
    });
    el.innerHTML = '节点状态： 停止 <b>' + cnt.stopped + '</b> · 启动中 <b>' + cnt.starting + '</b> · 停止中 <b>' + cnt.stopping +
      '</b> · 运行 <b>' + cnt.running + '</b> · 错误 <b>' + cnt.error +
      '</b>&nbsp;&nbsp;日志：' + escapeHtml(text);
    el.classList.toggle('dirty', !!isDirty);
  }
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function markDirty() {
    dirty = true;
    setStatus('有未保存的更改', true);
  }
  function svgPoint(evt) {
    const pt = canvas.createSVGPoint();
    pt.x = evt.clientX; pt.y = evt.clientY;
    return pt.matrixTransform(viewport.getScreenCTM().inverse());
  }
  function el(tag, attrs) {
    const n = document.createElementNS(SVG_NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }
  // ---------- 主题化确认/输入弹窗（替换原生 confirm/prompt） ----------
  // 原生 confirm 是浏览器自己的白框，跟深色主题完全两张皮，所以自己画一套。
  function uiDialog(opts) {
    return new Promise((resolve) => {
      const el = document.createElement('div');
      el.className = 'ui-dlg-mask';
      el.innerHTML = ''
        + '<div class="ui-dlg">'
        + '  <div class="ui-dlg-title">' + escapeHtml(opts.title || '确认') + '</div>'
        + '  <div class="ui-dlg-msg">' + escapeHtml(opts.message || '').replace(/\n/g, '<br>') + '</div>'
        + (opts.input
          ? '  <input class="ui-dlg-input" value="' + escapeHtml(opts.defaultValue || '') + '" spellcheck="false">'
          : '')
        + '  <div class="ui-dlg-foot">'
        + '    <button class="ui-dlg-cancel">' + escapeHtml(opts.cancelText || '取消') + '</button>'
        + '    <button class="ui-dlg-ok' + (opts.danger ? ' danger' : '') + '">' + escapeHtml(opts.okText || '确定') + '</button>'
        + '  </div>'
        + '</div>';
      document.body.appendChild(el);
      const input = el.querySelector('.ui-dlg-input');
      let closed = false;
      const done = (v) => {
        if (closed) return;
        closed = true;
        document.removeEventListener('keydown', onKey, true);
        el.remove();
        resolve(v);
      };
      const onKey = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); done(null); }
        else if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); done(opts.input ? input.value : true); }
      };
      document.addEventListener('keydown', onKey, true);
      el.querySelector('.ui-dlg-ok').addEventListener('click', () => done(opts.input ? input.value : true));
      el.querySelector('.ui-dlg-cancel').addEventListener('click', () => done(null));
      el.addEventListener('pointerdown', (e) => { if (e.target === el) done(null); });
      setTimeout(() => {
        if (input) { input.focus(); input.select(); }
        else el.querySelector('.ui-dlg-ok').focus();
      }, 30);
    });
  }
  function uiConfirm(message, opts) {
    const o = opts || {};
    return uiDialog({ title: o.title || '确认', message, okText: o.okText || '确定', danger: o.danger })
      .then((v) => v === true);
  }
  function uiPrompt(message, defaultValue, opts) {
    const o = opts || {};
    return uiDialog({ title: o.title || '请输入', message, input: true, defaultValue })
      .then((v) => (v === true ? defaultValue : v));
  }

  function hideToast() {
    clearTimeout(toastTimer);
    $('toast').classList.add('hidden');
  }
  function armToastHide(ms) {
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, ms);
  }
  function showToast(text, ms) {
    const t = $('toast');
    $('toast-text').textContent = text;
    t.classList.remove('hidden');
    armToastHide(ms || 8000);
  }
  // 鼠标悬停时保留，移开后 3 秒消失；点 ✕ 立即关闭
  $('toast').addEventListener('mouseenter', () => clearTimeout(toastTimer));
  $('toast').addEventListener('mouseleave', () => armToastHide(3000));
  $('toast-close').addEventListener('click', hideToast);

  // ---------- 六边形矩阵动态背景（自写；Canvas 2D + requestAnimationFrame） ----------
  // 每个六边形有独立呼吸相位；少量格子随机亮起/熄灭；两团光缓慢漂移。
  // 帧率节流到 ~30fps；颜色跟随当前主题的 --accent / --accent2。
  function hexToRgb(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec((hex || '').trim());
    if (!m) return [34, 211, 238];
    const n = parseInt(m[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  function themeColors() {
    const cs = getComputedStyle(document.body);
    return {
      accent: (cs.getPropertyValue('--accent') || '#22d3ee').trim() || '#22d3ee',
      accent2: (cs.getPropertyValue('--accent2') || '#f59e0b').trim() || '#f59e0b',
    };
  }
  function createHexField(cv, opts) {
    const o = Object.assign({ size: 30, dots: false, density: 0.05 }, opts || {});
    const ctx = cv.getContext('2d');
    let cells = [], dots = [], W = 0, H = 0;
    let raf = null, running = false, last = 0, t = 0;
    let rgb = [34, 211, 238], rgb2 = [245, 158, 11];
    function build() {
      const dpr = Math.min(1.5, window.devicePixelRatio || 1);
      W = cv.clientWidth; H = cv.clientHeight;
      if (!W || !H) { W = 0; H = 0; return; }
      cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const size = o.size, w = Math.sqrt(3) * size, h = size * 1.5;
      cells = [];
      const cols = Math.ceil(W / w) + 2, rows = Math.ceil(H / h) + 2;
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          cells.push({
            x: c * w + (r % 2 ? w / 2 : 0), y: r * h,
            phase: Math.random() * 6.28,
            litNow: 0, target: Math.random() < o.density ? 1 : 0,
          });
        }
      }
      dots = [];
      if (o.dots) {
        for (let i = 0; i < 24; i++) {
          dots.push({ x: Math.random() * W, y: Math.random() * H, r: 1 + Math.random() * 2, v: 0.1 + Math.random() * 0.25, p: Math.random() * 6.28 });
        }
      }
    }
    function hexPath(x, y, s) {
      ctx.beginPath();
      for (let k = 0; k < 6; k++) {
        const a = Math.PI / 3 * k + Math.PI / 6;
        const px = x + s * 0.92 * Math.cos(a), py = y + s * 0.92 * Math.sin(a);
        if (k === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.closePath();
    }
    function frame(now) {
      if (!running) return;
      raf = requestAnimationFrame(frame);
      if (now - last < 33) return; // ~30fps 节流
      last = now;
      t += 0.033;
      if (!W || !H) build();
      if (!W || !H) return;
      ctx.clearRect(0, 0, W, H);
      const gx1 = W * (0.22 + 0.08 * Math.sin(t * 0.11)), gy1 = H * (0.3 + 0.06 * Math.cos(t * 0.09));
      const gx2 = W * (0.85 + 0.06 * Math.cos(t * 0.07)), gy2 = H * (0.8 + 0.05 * Math.sin(t * 0.08));
      let g = ctx.createRadialGradient(gx1, gy1, 0, gx1, gy1, W * 0.45);
      g.addColorStop(0, 'rgba(' + rgb.join(',') + ',0.28)');
      g.addColorStop(1, 'rgba(' + rgb.join(',') + ',0)');
      ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
      g = ctx.createRadialGradient(gx2, gy2, 0, gx2, gy2, W * 0.4);
      g.addColorStop(0, 'rgba(' + rgb2.join(',') + ',0.18)');
      g.addColorStop(1, 'rgba(' + rgb2.join(',') + ',0)');
      ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
      const size = o.size;
      for (let i = 0; i < cells.length; i++) {
        const c = cells[i];
        if (Math.random() < 0.002) c.target = c.target ? 0 : 1; // 随机亮起 / 熄灭
        c.litNow += (c.target - c.litNow) * 0.06;
        const breathe = 0.05 + 0.05 * Math.sin(t * 0.7 + c.phase);
        const alpha = Math.min(0.55, breathe + c.litNow * 0.5);
        if (c.litNow > 0.03) {
          hexPath(c.x, c.y, size);
          ctx.fillStyle = 'rgba(' + rgb.join(',') + ',' + (0.04 + 0.1 * c.litNow).toFixed(3) + ')';
          ctx.fill();
        }
        hexPath(c.x, c.y, size);
        ctx.strokeStyle = 'rgba(' + rgb.join(',') + ',' + alpha.toFixed(3) + ')';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      dots.forEach((d) => {
        d.y -= d.v;
        if (d.y < -4) { d.y = H + 4; d.x = Math.random() * W; }
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r, 0, 6.29);
        ctx.fillStyle = 'rgba(180,230,250,' + (0.25 + 0.35 * Math.abs(Math.sin(t + d.p))).toFixed(3) + ')';
        ctx.fill();
      });
    }
    return {
      start() {
        if (running) return;
        running = true; last = 0;
        build();
        raf = requestAnimationFrame(frame);
      },
      stop() {
        running = false;
        if (raf) cancelAnimationFrame(raf);
        raf = null;
      },
      resize() { if (running) build(); },
      setColors(accent, accent2) { rgb = hexToRgb(accent); rgb2 = hexToRgb(accent2); },
    };
  }
  function refreshHexColors(engine) {
    if (!engine) return;
    const c = themeColors();
    engine.setColors(c.accent, c.accent2);
  }

  // 画布六边矩阵层（设置 → 画布背景 → 六边矩阵 时启用）
  let canvasHex = null;
  function ensureCanvasHex() {
    if (!canvasHex) canvasHex = createHexField($('hex-layer'), { size: 15, dots: true, density: 0.035 });
    refreshHexColors(canvasHex);
    return canvasHex;
  }

  // ---------- 辅助线 / 框选 ----------
  function drawGuides() {
    guideLayer.innerHTML = '';
    if (guideX != null) {
      guideLayer.appendChild(el('line', {
        x1: guideX, y1: -8000, x2: guideX, y2: 8000,
        stroke: 'var(--accent)', 'stroke-width': 1, 'stroke-dasharray': '4 5', opacity: .65,
      }));
    }
    if (guideY != null) {
      guideLayer.appendChild(el('line', {
        x1: -8000, y1: guideY, x2: 8000, y2: guideY,
        stroke: 'var(--accent)', 'stroke-width': 1, 'stroke-dasharray': '4 5', opacity: .65,
      }));
    }
    if (linkDrag) {
      guideLayer.appendChild(el('line', {
        x1: linkDrag.x1, y1: linkDrag.y1, x2: linkDrag.x2, y2: linkDrag.y2,
        stroke: 'var(--accent)', 'stroke-width': 2, 'stroke-dasharray': '6 4', opacity: .9,
      }));
      guideLayer.appendChild(el('circle', { cx: linkDrag.x2, cy: linkDrag.y2, r: 4, fill: 'var(--accent)' }));
    }
    if (marquee) {
      const x = Math.min(marquee.x1, marquee.x2), y = Math.min(marquee.y1, marquee.y2);
      const w = Math.abs(marquee.x2 - marquee.x1), h = Math.abs(marquee.y2 - marquee.y1);
      guideLayer.appendChild(el('rect', {
        x: x, y: y, width: w, height: h, rx: 4,
        fill: 'var(--accent-soft)', stroke: 'var(--accent)', 'stroke-width': 1, 'stroke-dasharray': '5 4',
      }));
    }
  }

  // ---------- 渲染 ----------

  // 节点四条边的中点 + 出线方向
  function nodeAnchors(n) {
    const cx = n.x + NODE_W / 2, cy = n.y + NODE_H / 2;
    return [
      { x: cx, y: n.y, dir: 'up' },
      { x: cx, y: n.y + NODE_H, dir: 'down' },
      { x: n.x, y: cy, dir: 'left' },
      { x: n.x + NODE_W, y: cy, dir: 'right' },
    ];
  }

  function anchorCtrl(pt, off) {
    if (pt.dir === 'left') return { x: pt.x - off, y: pt.y };
    if (pt.dir === 'right') return { x: pt.x + off, y: pt.y };
    if (pt.dir === 'up') return { x: pt.x, y: pt.y - off };
    return { x: pt.x, y: pt.y + off };
  }

  /// 两个节点之间最短的一对锚点 + 对应三次贝塞尔
  function linkPathBetween(a, b) {
    const A = nodeAnchors(a), B = nodeAnchors(b);
    let best = null;
    for (const sa of A) {
      for (const tb of B) {
        const dx = Math.abs(tb.x - sa.x), dy = Math.abs(tb.y - sa.y);
        // 水平出线略占优：避免两个左右并排的节点被连成上下绕
        const horizontal = (sa.dir === 'left' || sa.dir === 'right')
          && (tb.dir === 'left' || tb.dir === 'right');
        const score = dx + dy + (horizontal ? 0 : 18);
        if (!best || score < best.score) best = { sa, tb, score, dx, dy };
      }
    }
    const { sa, tb } = best;
    const off = Math.max(36, Math.min(170, (best.dx + best.dy) * 0.42));
    const c1 = anchorCtrl(sa, off);
    const c2 = anchorCtrl(tb, off);
    return 'M' + sa.x + ',' + sa.y
      + ' C' + c1.x + ',' + c1.y + ' ' + c2.x + ',' + c2.y + ' ' + tb.x + ',' + tb.y;
  }

  function render() {
    updateClearCount();
    linksLayer.innerHTML = '';
    nodesLayer.innerHTML = '';
    annoLayer.innerHTML = '';
    drawGuides();
    $('empty-hint').style.display = (!topo || topo.nodes.length === 0) ? 'block' : 'none';
    if (topo) {
      const byId = {};
      topo.nodes.forEach((n) => { byId[n.id] = n; });

      topo.links.forEach((l) => {
        const a = byId[l.source], b = byId[l.target];
        if (!a || !b) return;
        // 连最近的一对锚点：四边中点两两比，取曼哈顿距离最小的一组，
        // 这样竖排的两个容器连上下边、横排的连左右边，拖动时线会跟着换边
        const d = linkPathBetween(a, b);
        linksLayer.appendChild(el('path', {
          d: d,
          'class': 'link' + (l.state === 'down' ? ' down' : '') +
            (proxyLinks[l.id] && proxyLinks[l.id].running ? ' proxy' : '') +
            (selected && selected.kind === 'link' && selected.id === l.id ? ' selected' : ''),
          'pointer-events': 'none',
        }));
        // 透明加宽命中层：2px 的线太难点
        const hit = el('path', {
          d: d,
          fill: 'none', stroke: 'transparent', 'stroke-width': 16, 'pointer-events': 'stroke',
          style: 'cursor:pointer',
        });
        hit.addEventListener('pointerdown', (e) => {
          e.stopPropagation();
          selected = { kind: 'link', id: l.id };
          linkSourceId = null;
          render();
        });
        hit.addEventListener('contextmenu', (e) => {
          e.preventDefault();
          e.stopPropagation();
          selected = { kind: 'link', id: l.id };
          linkMenuId = l.id;
          render();
          const menu = $('link-menu');
          menu.classList.remove('hidden');
          menu.style.left = Math.min(e.clientX, window.innerWidth - 210) + 'px';
          menu.style.top = Math.min(e.clientY, window.innerHeight - 130) + 'px';
          const anyRunning = topo && topo.nodes.some((n) => n.runtime && n.runtime.status === 'running');
          menu.querySelector('[data-lact="capture"]').disabled = !anyRunning;
          const proxyBtn = menu.querySelector('[data-lact="proxy"]');
          if (proxyBtn) {
            const known = proxyLinks[l.id];
            proxyBtn.textContent = known && known.running
              ? '🟢 代理中继运行中（端口 ' + known.port + '）· 点击停止'
              : '🌐 设置代理（Burp 中继）';
            proxyBtn.disabled = !anyRunning;
            if (topo && topo.id) {
              api('/api/topologies/' + topo.id + '/links/' + l.id + '/proxy').then((st) => {
                proxyLinks[l.id] = { running: !!st.running, port: st.port };
                proxyBtn.textContent = st.running
                  ? '🟢 代理中继运行中（端口 ' + st.port + '）· 点击停止'
                  : '🌐 设置代理（Burp 中继）';
                render();
              }).catch(() => {});
            }
          }
          const cutBtn = menu.querySelector('[data-lact="cut"]');
          const isDown = l.state === 'down';
          cutBtn.textContent = isDown ? '🔗 恢复连线' : '✂ 断开连线';
          cutBtn.disabled = !anyRunning;
          cutBtn.dataset.mode = isDown ? 'up' : 'down';
        });
        linksLayer.appendChild(hit);
      });

      topo.nodes.forEach((n) => {
        const g = el('g', {
          'class': 'node' + (locked ? ' locked' : '') +
            (selected && selected.kind === 'node' && selected.id === n.id ? ' selected' : '') +
            (multiSel.has(n.id) ? ' multi' : '') +
            (linkSourceId === n.id ? ' link-source' : ''),
          transform: 'translate(' + n.x + ',' + n.y + ')',
          'data-id': n.id,
          'data-st': (n.runtime && n.runtime.status) || 'stopped',
        });
        const dev = devices.find((d) => d.type === n.type) || {};
        const rt = n.runtime || {};
        const st = rt.status || 'stopped';
        const stColor = { running: '#22c55e', starting: '#fbbf24', stopping: '#fbbf24', error: '#f87171' }[st] || '#64748b';
        // 卡片：132×123 / radius 12 / 1px 状态色描边 / 深色半透明底（自定规格）
        g.appendChild(el('rect', {
          width: NODE_W, height: NODE_H, rx: 12, 'class': 'node-card',
          stroke: st === 'stopped' ? 'rgba(34,211,238,.26)' : stColor,
        }));
        // 图标：44px 圆（先看用户给这个 type 换过图标没）
        if (settings.showIcon) {
          // 老节点没有 config.iconKey（导入功能之前建的），按 label 再猜一次
          const ov = (n.config || {}).iconKey
            || (settings.itemIcons || {})[n.type]
            || (n.type === 'vm-import' ? vmIconFor(n.label) : '');
          let key = ICON_KEY[n.type];
          let spec = key && allBrandIcons()[key];
          let ovEmoji = '';
          if (ov) {
            if (ov.startsWith('emoji:')) { ovEmoji = ov.slice(6); spec = null; key = ''; }
            else { key = ov.replace('brand:', ''); spec = allBrandIcons()[key]; }
          }
          // Kali / Ubuntu 的官方 logo 自带圆底，不再套一层深色圆
          if (!(key === 'kali' || key === 'ubuntu')) {
            g.appendChild(el('circle', { cx: NODE_W / 2, cy: 32, r: 22, 'class': 'node-ico-bg' }));
          }
          if (spec) {
            const extra = { tux: 1.3, kali: 1.55, ubuntu: 1.5, centos: 1.3, target: 1.04 }[key] || 1;
            const size = 26 * extra;
            const gi = el('g', {
              transform: 'translate(' + (NODE_W / 2 - size / 2) + ',' + (32 - size / 2) + ') scale(' + (size / spec.vb) + ')',
              'class': 'node-brand',
            });
            gi.innerHTML = spec.html;
            g.appendChild(gi);
          } else {
            const ico = el('text', {
              x: NODE_W / 2, y: 32, 'text-anchor': 'middle', 'dominant-baseline': 'central',
              'class': 'node-ico',
            });
            ico.textContent = ovEmoji || dev.emoji || '▣';
            g.appendChild(ico);
          }
        }
        // 名称
        if (settings.showName) {
          const labelText = el('text', { x: NODE_W / 2, y: settings.showIcon ? 72 : 40, 'text-anchor': 'middle', 'class': 'node-name' });
          labelText.textContent = n.label || n.id;
          g.appendChild(labelText);
        }
        // 状态行：● 运行中（整体居中）
        if (settings.showStatus) {
          const stText = { running: '运行中', starting: '启动中…', stopping: '停止中…', error: '错误', stopped: '已停止' }[st] || '已停止';
          const stWidth = stText.length * 11;
          const dotCx = NODE_W / 2 - 5 - stWidth / 2;
          const stY = settings.showIcon ? 86 : (settings.showName ? 62 : 34);
          g.appendChild(el('circle', { cx: dotCx, cy: stY, r: 4, fill: stColor }));
          const stLabel = el('text', { x: dotCx + 9, y: stY + 4, 'class': 'node-state', style: 'fill:' + stColor });
          stLabel.textContent = stText;
          g.appendChild(stLabel);
        }
        // IP 徽章：优先显示业务口（画布连线的 IP，可互通）；管理口 IP 只进悬浮提示
        const ifaces = rt.interfaces || [];
        const busIps = ifaces.map((i) => i.ip).filter(Boolean);
        const mgmtIp = String(rt.ip || '').split(',')[0];
        const firstIp = busIps.length ? busIps[0] : mgmtIp;
        const info = settings.showIp ? (rt.note || firstIp) : '';
        if (info) {
          const txt = info.length > 17 ? info.slice(0, 16) + '…' : info;
          const boxW = Math.min(NODE_W - 10, 10 + txt.length * 6.2);
          g.appendChild(el('rect', {
            x: (NODE_W - boxW) / 2, y: 98, width: boxW, height: 17, rx: 5, 'class': 'node-ipbox',
          }));
          const ipText = el('text', {
            x: NODE_W / 2, y: 110, 'text-anchor': 'middle', 'class': 'node-ip',
            style: rt.note ? 'fill:#fbbf24' : '',
          });
          ipText.textContent = txt;
          const tip = document.createElementNS(SVG_NS, 'title');
          tip.textContent = busIps.length ? ('业务口: ' + busIps.join(', ') + '  |  管理口: ' + mgmtIp) : info;
          g.appendChild(tip);
          g.appendChild(ipText);
        }
        // 四向连接点（hover / 选中时显示）
        [['l', 0, NODE_H / 2], ['r', NODE_W, NODE_H / 2], ['t', NODE_W / 2, 0], ['b', NODE_W / 2, NODE_H]].forEach(([pos, hx, hy]) => {
          const handle = el('circle', { cx: hx, cy: hy, r: 5.5, 'class': 'node-handle', 'data-pos': pos });
          handle.addEventListener('pointerdown', (e) => onHandleDown(e, n, pos));
          g.appendChild(handle);
        });
        if (st === 'error' && rt.error) {
          const tip = document.createElementNS(SVG_NS, 'title');
          tip.textContent = rt.error;
          g.appendChild(tip);
        }
        g.addEventListener('pointerdown', (e) => onNodePointerDown(e, n));
        g.addEventListener('contextmenu', (e) => onNodeContextMenu(e, n));
        g.addEventListener('dblclick', (e) => { e.stopPropagation(); openInspector(n.id); });
        nodesLayer.appendChild(g);
      });
    }

    annotations.forEach((a) => renderAnno(a));
    updateTopbarActions();
    renderOfflineButton();
    renderMinimap();
    setStatus(dirty ? '有未保存的更改' : (topo ? '已加载：' + topo.name : '未加载拓扑'), dirty);
  }

  function renderOfflineButton() {
    // 一键断网/联网：查询全局外网开关状态，更新按钮文案
    const btn = $('btn-offline');
    if (!btn) return;
    api('/api/offline').then((d) => updateOfflineBtn(d.enabled)).catch(() => updateOfflineBtn(false));
  }

  function updateOfflineBtn(offline) {
    const btn = $('btn-offline');
    if (!btn) return;
    btn.textContent = offline ? '📴 断网' : '🌐 联网';
    btn.title = offline ? '当前断网中，点击恢复外网访问'
      : '一键断网：所有节点不能访问外网，只能在画布内互相通信';
  }

  $('btn-offline')?.addEventListener('click', async () => {
    const btn = $('btn-offline');
    const offline = (btn.textContent || '').includes('断网');
    try {
      const d = await api('/api/offline', { method: 'POST', body: JSON.stringify({ enabled: !offline }) });
      updateOfflineBtn(d.enabled);
      showToast(d.enabled ? '已断网：节点不能访问外网，只能在画布内互通' : '已联网：节点恢复外网访问');
    } catch (e) {
      showToast('切换失败：' + e.message, 5000);
    }
  });

  function updateTopbarActions() {
    const nodes = topo ? topo.nodes : [];
    const anyRunning = nodes.some((n) => (n.runtime || {}).status === 'running');
    const anyStarting = nodes.some((n) => (n.runtime || {}).status === 'starting');
    const stopBtn = $('btn-stop');
    if (stopBtn) {
      stopBtn.disabled = !(anyRunning || anyStarting);
      stopBtn.title = anyRunning ? '停止全部容器' : '当前没有运行中的容器';
    }
    const deployBtn = $('btn-deploy');
    if (deployBtn) deployBtn.disabled = !topo;
  }

  function renderAnno(a) {
    const g = el('g', {
      'class': 'anno' + (selected && selected.kind === 'anno' && selected.id === a.id ? ' selected' : ''),
      transform: 'translate(' + a.x + ',' + a.y + ')',
      'data-id': a.id,
    });
    const stroke = selected && selected.kind === 'anno' && selected.id === a.id ? 'var(--accent)' : '#7d93a5';
    if (a.kind === 'text') {
      // 透明底板：文字本身笔画太细，不铺一层的话右键很难点中
      g.appendChild(el('rect', {
        x: -4, y: -2, width: Math.max(a.w || 120, 80), height: 24,
        rx: 4, fill: 'transparent', stroke: 'transparent',
      }));
      const t = el('text', { x: 4, y: 16 });
      t.textContent = a.text;
      g.appendChild(t);
    } else if (a.kind === 'circle') {
      g.appendChild(el('circle', { cx: a.w / 2, cy: a.h / 2, r: Math.min(a.w, a.h) / 2, stroke: stroke, 'stroke-width': 2, 'stroke-dasharray': a.kind === 'dashed' ? '6 4' : 'none' }));
    } else {
      g.appendChild(el('rect', {
        width: a.w, height: a.h, rx: 6, stroke: stroke, 'stroke-width': 2,
        'stroke-dasharray': a.kind === 'dashed' ? '7 5' : 'none',
      }));
    }
    g.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      e.stopPropagation();
      openAnnoMenu(a.id, e);
    });
    g.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;   // 右键不拦：要让事件冒到画布，由画布决定弹哪个菜单
      e.stopPropagation();
      if (locked) return;
      selected = { kind: 'anno', id: a.id };
      const p = svgPoint(e);
      dragAnno = { id: a.id, dx: p.x - a.x, dy: p.y - a.y };
      canvas.setPointerCapture(e.pointerId);
      render();
    });
    annoLayer.appendChild(g);
  }

  // ---------- 小地图 ----------
  function renderMinimap() {
    const svg = $('minimap-svg');
    svg.innerHTML = '';
    if (!topo || !topo.nodes.length) return;
    const W = Number(svg.getAttribute('width')) || 200;
    const H = Number(svg.getAttribute('height')) || 150;
    const k = zoom.k;
    const vx = -zoom.tx / k, vy = -zoom.ty / k;
    const vw = (canvas.clientWidth || 900) / k, vh = (canvas.clientHeight || 600) / k;

    // 视口 + 节点包围盒取并集（同类产品的缩放就是这么算的）
    let minX = vx, minY = vy, maxX = vx + vw, maxY = vy + vh;
    topo.nodes.forEach((n) => {
      minX = Math.min(minX, n.x); minY = Math.min(minY, n.y);
      maxX = Math.max(maxX, n.x + NODE_W); maxY = Math.max(maxY, n.y + NODE_H);
    });
    const spanX = Math.max(1, maxX - minX), spanY = Math.max(1, maxY - minY);
    minX -= spanX * 0.06; maxX += spanX * 0.06;
    minY -= spanY * 0.06; maxY += spanY * 0.06;

    const s = Math.min(W / (maxX - minX), H / (maxY - minY));
    const ox = (W - (maxX - minX) * s) / 2 - minX * s;
    const oy = (H - (maxY - minY) * s) / 2 - minY * s;
    const px = (x) => x * s + ox;
    const py = (y) => y * s + oy;

    const byId = {};
    topo.nodes.forEach((n) => { byId[n.id] = n; });
    topo.nodes.forEach((n) => {
      const st = (n.runtime || {}).status || 'stopped';
      const fill = { running: '#22c55e', starting: '#fbbf24', error: '#f87171' }[st] || '#64748b';
      svg.appendChild(el('rect', {
        x: px(n.x), y: py(n.y), width: Math.max(2, NODE_W * s), height: Math.max(2, NODE_H * s),
        rx: 3, fill: fill, stroke: 'transparent', 'stroke-width': 2, 'shape-rendering': 'crispEdges',
      }));
    });
    // 视口遮罩：整块薄雾 + 视口挖洞（fill-rule evenodd，同 同类产品的 minimap-mask）
    svg.appendChild(el('path', {
      d: 'M0 0h' + W + 'v' + H + 'h' + (-W) + 'z M' + px(vx) + ' ' + py(vy) +
         'h' + (vw * s) + 'v' + (vh * s) + 'h' + (-vw * s) + 'z',
      'fill-rule': 'evenodd',
      fill: 'rgba(165, 243, 252, .06)',
    }));
    svg.onclick = (e) => {
      const r = svg.getBoundingClientRect();
      const wx = (e.clientX - r.left - ox) / s;
      const wy = (e.clientY - r.top - oy) / s;
      zoom.tx = (canvas.clientWidth || 900) / 2 - wx * k;
      zoom.ty = (canvas.clientHeight || 600) / 2 - wy * k;
      applyZoom();
    };
  }

  // ---------- 交互：拖动 / 点选 / 右键菜单 ----------
  function onNodePointerDown(e, node) {
    e.stopPropagation();
    hideCtxMenu();
    if (e.button === 2) return;   // 右键交给 contextmenu，别开始拖拽（也避免重建 DOM）
    if (linkMode) {
      if (!linkSourceId) {
        linkSourceId = node.id;
        selected = { kind: 'node', id: node.id };
        render();
      } else if (linkSourceId !== node.id) {
        addLink(linkSourceId, node.id);
        linkSourceId = null;
      } else {
        linkSourceId = null;
        render();
      }
      return;
    }
    if (!multiSel.has(node.id)) multiSel = new Set();
    selected = { kind: 'node', id: node.id };
    if (locked) { render(); return; }
    const p = svgPoint(e);
    drag = {
      nodeId: node.id,
      dx: p.x - node.x,
      dy: p.y - node.y,
      orig: { x: node.x, y: node.y },
      moved: false,
      group: multiSel.size > 1
        ? topo.nodes.filter((n) => multiSel.has(n.id)).map((n) => ({ node: n, x: n.x, y: n.y }))
        : null,
    };
    canvas.setPointerCapture(e.pointerId);
    render();
  }

  function onHandleDown(e, node, pos) {
    e.stopPropagation();
    e.preventDefault();
    if (locked) return;
    const ox = pos === 'l' ? 0 : pos === 'r' ? NODE_W : NODE_W / 2;
    const oy = pos === 't' ? 0 : pos === 'b' ? NODE_H : NODE_H / 2;
    linkDrag = { fromId: node.id, x1: node.x + ox, y1: node.y + oy, x2: node.x + ox, y2: node.y + oy };
    hideCtxMenu();
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
    render();
  }
  function finishLinkDrag() {
    if (!linkDrag) return;
    const { fromId, x2, y2 } = linkDrag;
    linkDrag = null;
    if (topo) {
      const target = topo.nodes.find((n) =>
        n.id !== fromId && x2 >= n.x - 10 && x2 <= n.x + NODE_W + 10 &&
        y2 >= n.y - 10 && y2 <= n.y + NODE_H + 10);
      if (target) addLink(fromId, target.id);
    }
    render();
  }

  function onNodeContextMenu(e, node) {
    e.preventDefault();
    e.stopPropagation();
    // 多选右键：右键点在已框选的节点上 → 对整个选择集做批量操作
    const multi = multiSel.size > 1 && multiSel.has(node.id);
    if (multi) {
      ctxMulti = [...multiSel];
      selected = null;            // 多选时不弹单个属性面板
    } else {
      ctxMulti = null;
      selected = { kind: 'node', id: node.id };
      multiSel = new Set();      // 右键单个节点：清掉残留多选，只针对它
    }
    ctxNodeId = node.id;
    render();
    const menu = $('ctx-menu');
    menu.classList.remove('hidden');
    const st = (node.runtime || {}).status || 'stopped';
    const running = st === 'running';
    const starting = st === 'starting' || st === 'stopping';
    const startBtn = menu.querySelector('[data-act="start"]');
    const stopBtn = menu.querySelector('[data-act="stop"]');
    // 启动中/停止中都不让重复点启动；
    // 但"启动中"要留个停止口子——vmrun start 有时候会卡几十秒甚至超时，
    // 不给按钮就只能等，体验很差
    const stopping = st === 'stopping';
    if (startBtn) startBtn.disabled = running || starting || stopping;
    if (stopBtn) stopBtn.disabled = stopping || (!running && !(st === 'starting'));
    const ctxDev = devices.find((d) => d.type === node.type) || {};
    const consoleBtn = menu.querySelector('[data-act="console"]');
    if (consoleBtn) {
      // 虚拟机也能开控制终端（走 SSH）：没配账号时按钮仍在，点开才提示去属性栏填
      consoleBtn.style.display = '';
      consoleBtn.disabled = !running;
    }
    const engBtn = menu.querySelector('[data-act="engine"]');
    if (engBtn) {
      // 已统一走 QEMU 引擎，不再提供 VMware ⇄ QEMU 切换
      engBtn.style.display = 'none';
    }
    // 策略配置只在网络/安全设备上出现，服务器、桌面、靶场、蜜罐这些不该有
    const POLICY_TYPES = new Set(['router', 'switch', 'firewall', 'security', 'suricata', 'ips', 'ids', 'waf']);
    const polBtn = menu.querySelector('[data-act="policy"]');
    if (polBtn) {
      polBtn.style.display = POLICY_TYPES.has(node.type) ? '' : 'none';
      polBtn.textContent = node.type === 'waf' ? '🛡 Web 防护配置'
        : (node.type === 'suricata' || node.type === 'ips' || node.type === 'ids') ? '🛡 IPS 规则'
        : '🛡 策略配置（ACL）';
    }
    // 模式切换只在网络设备（路由/交换/防火墙）上出现
    const modeBtn = menu.querySelector('[data-act="mode"]');
    if (modeBtn) {
      const isNetdev = ['router', 'switch', 'firewall', 'security'].includes(node.type);
      modeBtn.style.display = isNetdev ? '' : 'none';
      if (isNetdev) {
        const cur = ((node.config || {}).netdev_mode) || 'expert';
        modeBtn.textContent = cur === 'simple' ? '🔧 切换为专家模式' : '🔧 切换为普通模式';
        modeBtn.title = cur === 'simple' ? '当前：普通模式（连线即互通）。切换后 IP/路由需自己配'
          : '当前：专家模式（自己配 IP/路由）。切换后连线自动互通，起装饰作用';
      }
    }
    const atkBtn = menu.querySelector('[data-act="attack"]');
    if (atkBtn) {
      // 攻击动作要在容器里跑命令，虚拟机没有 docker 容器 → 只在容器类设备上出现
      const isVm = ctxDev.runtime === 'vm';
      atkBtn.style.display = isVm ? 'none' : '';
      atkBtn.disabled = !running;
    }
    const vncBtn = menu.querySelector('[data-act="vnc"]');
    if (vncBtn) {
      const dev = ctxDev;
      const hasDesktop = !!(dev.vnc || dev.runtime === 'vm'
        || (node.type === 'custom-image' && /(desktop|kali|vnc|xfce|novnc)/i.test(((node.config || {}).image) || '')));   // 桌面容器 + 虚拟机 + 桌面类自定义镜像
      vncBtn.style.display = hasDesktop ? '' : 'none';
      vncBtn.disabled = !running;
    }
    // 多选右键：只留「删除/启动/停止」批量操作，其它单个操作（控制台/桌面/攻击/策略/引擎/克隆）隐藏，文案带数量
    const cloneBtn = menu.querySelector('[data-act="clone"]');
    const delBtn = menu.querySelector('[data-act="delete"]');
    if (multi) {
      const n = ctxMulti.length;
      [consoleBtn, vncBtn, atkBtn, polBtn, modeBtn, engBtn, cloneBtn].forEach((b) => { if (b) b.style.display = 'none'; });
      if (delBtn) delBtn.textContent = '删除所选 ' + n + ' 个节点';
      if (startBtn) {
        startBtn.textContent = '启动所选 ' + n + ' 个节点';
        const nodes = ctxMulti.map(nodeOf).filter(Boolean);
        startBtn.disabled = nodes.every((x) => (x.runtime || {}).status === 'running');
      }
      if (stopBtn) {
        stopBtn.textContent = '停止所选 ' + n + ' 个节点';
        const nodes = ctxMulti.map(nodeOf).filter(Boolean);
        stopBtn.disabled = nodes.every((x) => { const s = (x.runtime || {}).status || 'stopped'; return s !== 'running' && s !== 'starting'; });
      }
    } else {
      if (startBtn) startBtn.textContent = '启动';
      if (stopBtn) stopBtn.textContent = '停止';
      if (delBtn) delBtn.textContent = '删除设备';
      if (cloneBtn) cloneBtn.style.display = '';   // clone 前面没按类型设过，批量藏了要恢复
    }
    const x = Math.min(e.clientX, window.innerWidth - 180);
    const y = Math.min(e.clientY, window.innerHeight - 170);
    menu.style.left = x + 'px';
    menu.style.top = y + 'px';
  }
  function hideCtxMenu() { $('ctx-menu').classList.add('hidden'); ctxNodeId = null; ctxMulti = null; }
  document.addEventListener('pointerdown', (e) => {
    if (!$('ctx-menu').classList.contains('hidden') && !e.target.closest('#ctx-menu')) hideCtxMenu();
  });
  $('ctx-menu').addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn || !ctxNodeId) return;
    const act = btn.dataset.act;
    const id = ctxNodeId;
    const multiIds = ctxMulti ? [...ctxMulti] : null;   // 先取批量 id（hideCtxMenu 会清掉）
    const node = topo && topo.nodes.find((n) => n.id === id);
    hideCtxMenu();
    // 批量操作：删除/启动/停止 对整个选择集执行
    if (multiIds && multiIds.length) {
      if (act === 'delete') {
        for (const nid of multiIds) await removeNode(nid);
        showToast('已删除 ' + multiIds.length + ' 个节点');
        saveTopology().catch(() => {});   // 兜底同步后端（无容器的节点 removeNode 不触发后端 DELETE）
        return;
      }
      if (act === 'start') { for (const nid of multiIds) await startNode(nid); return; }
      if (act === 'stop') { for (const nid of multiIds) await stopNode(nid); return; }
      return;   // 其它单个操作在批量模式下已隐藏，理论上不会走到
    }
    if (!node) return;
    if (act === 'delete') { removeNode(id); return; }
    if (act === 'start') startNode(id);
    if (act === 'stop') stopNode(id);
    if (act === 'console') openConsole(id);
    if (act === 'vnc') openVncWindow(id);
    if (act === 'attack') openAttack(id);
    if (act === 'policy') { openPolicyConfig(id); return; }
    if (act === 'mode') { switchNodeMode(id); return; }
    if (act === 'engine') switchVmEngine(id);
    if (act === 'clone') cloneNode(id);
  });

  // ---------- 运行时操作（M2 容器驱动） ----------
  function nodeOf(id) { return topo ? topo.nodes.find((n) => n.id === id) : null; }
  // 调试出口（排查浮窗问题用，无副作用）
  window.__dbg = get => (get === 'topo' ? topo : get === 'openVnc' ? openVncWindow : null);

  async function startNode(id) {
    if (!topo) return;
    if (dirty) await saveTopology();   // 新拖的节点后端还没有，先落盘
    const node = nodeOf(id);
    if (!node) return;
    if ((node.runtime || {}).status === 'running') { showToast('已经在运行了'); return; }
    // 虚拟机：把设置里的默认 ISO / 内存 / CPU / 磁盘并进节点配置
    const dev = devices.find((d) => d.type === node.type) || {};
    if (dev.runtime === 'vm') {
      node.config = Object.assign({
        iso: settings.vmIso || '',
        memory_mb: settings.vmMem || 2048,
        cpus: settings.vmCpus || 2,
        disk_gb: settings.vmDisk || 20,
      }, node.config || {});
      await api('/api/topologies/' + topo.id, {
        method: 'PUT',
        body: JSON.stringify({ name: topo.name, nodes: topo.nodes, links: topo.links, isolation: !!topo.isolation }),
      });
      dirty = false;
    }
    node.runtime = { ...node.runtime, status: 'starting', error: '' };
    render();
    setStatus('正在启动 ' + (node.label || node.type) + '…');
    try {
      const res = await api('/api/topologies/' + topo.id + '/nodes/' + id + '/start', { method: 'POST' });
      node.runtime = res;
      if (res.status === 'running') {
        const where = res.vnc_addr ? ('VNC ' + res.vnc_addr) : (res.ip || '无 IP');
        logAction('启动 ' + (node.label || node.type) + '（' + where + '）', 'ok');
        setStatus((node.label || node.type) + ' 已启动 · ' + where);
        showToast((node.label || node.type) + ' 已启动 ' + (res.vnc_addr ? '（点右键「桌面」看画面）' : res.ip || ''));
      } else {
        setStatus('启动失败：' + (res.error || '未知错误'));
        showToast('启动失败：' + (res.error || '未知错误'));
      }
      ensurePolling();
    } catch (err) {
      node.runtime = { status: 'error', ip: '', error: err.message };
      setStatus('启动失败：' + err.message);
      showToast('启动失败：' + err.message);
    }
    render();
  }

  async function stopNode(id) {
    if (!topo) return;
    if (dirty) await saveTopology();
    const node = nodeOf(id);
    if (!node) return;
    // 立即标成"停止中"：vmrun stop 可能要十几秒（等客人系统 ACPI 关机），
    // 不立刻给反馈用户会以为点没生效；启动中的节点也允许在这里强停
    node.runtime = { ...node.runtime, status: 'stopping', error: '' };
    render();
    setStatus('正在停止 ' + (node.label || node.type) + '…');
    try {
      const res = await api('/api/topologies/' + topo.id + '/nodes/' + id + '/stop', { method: 'POST' });
      node.runtime = res;
      logAction('停止 ' + (node.label || node.type));
      setStatus((node.label || node.type) + ' 已停止');
    } catch (err) {
      showToast('停止失败：' + err.message);
    }
    render();
  }

  async function cloneNode(id) {
    if (!topo || !topo.id) return;
    const src = nodeOf(id);
    if (!src) return;
    if (dirty) await saveTopology();
    const running = (src.runtime || {}).status === 'running';
    if (running) showToast('正在把容器固化成镜像（可能需要几秒）…');
    try {
      const res = await api('/api/topologies/' + topo.id + '/nodes/' + id + '/clone', { method: 'POST' });
      const fresh = await api('/api/topologies/' + topo.id + '?sync=1');
      topo = fresh;
      render();
      refreshTopoList();
      showToast(running
        ? '已克隆：' + res.node.label + '（带原容器的环境，点启动即可）'
        : '已克隆：' + res.node.label);
      logAction('克隆设备 ' + (src.label || src.type) + ' → ' + res.node.label);
    } catch (e) {
      showToast('克隆失败：' + e.message);
    }
  }

  async function removeNode(id) {
    if (!topo) return;
    const node = nodeOf(id);
    // 无条件通知后端删除：虚拟机节点没有 container，只删本地的话后端还留着，
    // 下次拖新设备触发重新加载，删掉的节点就全冒回来了（批量删除有 saveTopology 兜底，
    // 单个删除没有，所以只有单个删除会复活）
    try { await api('/api/topologies/' + topo.id + '/nodes/' + id, { method: 'DELETE' }); }
    catch (err) { /* 后端没有这个节点也照删本地 */ }
    logAction('删除设备 ' + ((node && (node.label || node.type)) || id));
    topo.nodes = topo.nodes.filter((n) => n.id !== id);
    topo.links = topo.links.filter((l) => l.source !== id && l.target !== id);
    if (selected && selected.id === id) selected = null;
    render();
    saveTopology().catch(() => {});
  }

  // ---------- 节点属性面板 ----------
  let inspectorId = null;
  function setInspectorOpen(open) {
    $('inspector').classList.toggle('hidden', !open);
    document.body.classList.toggle('insp-open', open);
  }
  async function openInspector(id) {
    if (!topo) return;
    inspectorId = id;
    setInspectorOpen(true);
    $('insp-sub').textContent = '读取中…';
    try {
      const d = await api('/api/topologies/' + topo.id + '/nodes/' + id + '/detail');
      fillInspector(d);
    } catch (err) {
      // 还没保存到后端的新节点：用本地数据兜底，避免点一下就要等保存
      if (inspectorId !== id) return;
      const node = nodeOf(id);
      if (!node) { setInspectorOpen(false); inspectorId = null; return; }
      const dev = devices.find((x) => x.type === node.type) || {};
      const rt = node.runtime || {};
      fillInspector({
        id: node.id, label: node.label, type: node.type, type_label: dev.label || node.type,
        category: dev.category || '', runtime_kind: dev.runtime || 'container',
        image: node.image || dev.image || '', status: rt.status || 'stopped',
        container: rt.container || '', ip: rt.ip || '',
        subnet: '（保存后分配）', gateway: '—', cpu: 1, memory_mb: 512, nics: 1,
        error: rt.error || '', description: dev.description || '',
      });
      $('insp-sub').textContent = (dev.category || '') + ' · 未保存';
    }
  }
  // ---------- 属性面板「详细信息」 ----------
  const GW_TYPES = new Set(['router', 'switch', 'firewall', 'security']);

  async function renderInspectorDetail(d) {
    const box = $('insp-detail-box');
    const body = $('insp-detail-body');
    const tag = $('insp-detail-tag');
    body.innerHTML = '';
    tag.className = 'insp-sec-tag';
    tag.textContent = '';

    if (GW_TYPES.has(d.type)) {
      tag.textContent = '网络设备';
      tag.classList.add('ok');
      box.classList.remove('hidden');
      body.innerHTML = '<div class="insp-empty">读取中…</div>';
      try {
        const a = await api('/api/topologies/' + topo.id + '/nodes/' + d.id + '/acl');
        if (inspectorId !== d.id) return;      // 期间点了别的设备就别覆盖了
        const ports = a.ports || [];
        const acl = a.acl || [];
        const def = a.default_action || 'deny';
        let html = '<div style="font-size:11.5px;color:var(--text-faint);margin:2px 0 4px">接口</div>';
        html += ports.length
          ? ports.map((p) => '<div class="insp-if-row"><span class="insp-if-name">'
              + escapeHtml(p.name || '') + '</span><span>' + escapeHtml(p.ip || '')
              + '</span><span class="insp-if-seg">' + escapeHtml(p.segment || '') + '</span></div>').join('')
          : '<div class="insp-empty">未分配（启动后自动生成）</div>';
        html += '<div class="insp-acl-head">默认动作 '
          + '<span class="insp-acl-badge ' + (def === 'allow' ? 'allow' : 'deny') + '">'
          + (def === 'allow' ? '放行' : '拒绝') + '</span><span>' + acl.length + ' 条规则</span></div>';
        html += acl.length
          ? acl.map((r) => {
              const act = String(r.action || 'deny').toLowerCase() === 'allow' ? 'allow' : 'deny';
              const port = r.port ? ':' + r.port : '';
              return '<div class="insp-rule"><span class="r-act ' + act + '">'
                + (act === 'allow' ? '允许' : '拒绝') + '</span><span class="r-body">'
                + escapeHtml(String(r.src || 'any')) + ' → ' + escapeHtml(String(r.dst || 'any')) + ' '
                + escapeHtml(String(r.proto || 'any')) + escapeHtml(port) + '</span></div>';
            }).join('')
          : '<div class="insp-empty">没有规则，全按默认动作处理</div>';
        html += '<div class="insp-actions"><button id="insp-open-policy">🛡 配置策略</button></div>';
        body.innerHTML = html;
        const pb = $('insp-open-policy');
        if (pb) pb.addEventListener('click', () => openPolicyConfig(d.id));
      } catch (e) {
        body.innerHTML = '<div class="insp-empty">读不到策略：' + escapeHtml(e.message) + '</div>';
      }
      return;
    }

    // 普通容器 / 虚拟机：给出运行细节，省得每次都要去翻容器
    const rt = (nodeOf(d.id) || {}).runtime || {};
    const rows = [];
    if (d.container) rows.push(['容器', d.container]);
    if (rt.summary) rows.push(['接口', rt.summary]);
    if (rt.engine) rows.push(['引擎', String(rt.engine).toUpperCase()]);
    if (rt.vnc_port) rows.push(['VNC 端口', String(rt.vnc_port)]);
    if (rt.pid) rows.push(['进程 PID', String(rt.pid)]);
    if (rt.disk_format) rows.push(['磁盘格式', String(rt.disk_format)]);
    if (d.status === 'running' && (d.container || rt.engine)) {
      tag.textContent = '运行中';
      tag.classList.add('ok');
    } else if (d.status === 'error') {
      tag.textContent = '异常';
      tag.classList.add('warn');
    }
    if (!rows.length) {
      box.classList.add('hidden');
      return;
    }
    box.classList.remove('hidden');
    body.innerHTML = rows.map(([k, v]) =>
      '<div class="insp-kv"><span>' + escapeHtml(k) + '</span><b>' + escapeHtml(String(v)) + '</b></div>').join('');
  }

  function fillInspector(d) {
    const dev = devices.find((x) => x.type === d.type) || {};
    // 图标要跟画布卡片同一套解析：节点自己的 iconKey → 按设备的自定义 → 虚拟机按名称猜
    const selfNode = nodeOf(d.id) || {};
    const iconOv = (selfNode.config || {}).iconKey
      || (settings.itemIcons || {})[d.type]
      || (d.type === 'vm-import' ? vmIconFor(d.label) : '');
    $('insp-ico').innerHTML = iconMarkup(d.type, dev.emoji, iconOv);
    $('insp-label').value = d.label || '';
    $('insp-sub').textContent = (d.category || '') + ' · ' +
      (d.runtime_kind === 'vm' ? '虚拟机（M5）' : '容器');
    $('insp-id').textContent = d.id;
    $('insp-type').textContent = d.type_label || d.type;
    const stMap = { running: '运行中', starting: '启动中', error: '错误', stopped: '已停止' };
    $('insp-status').textContent = stMap[d.status] || d.status;
    $('insp-image').value = d.image || '';
    $('insp-container').textContent = d.container || '—';
    // 业务口 IP 为主（画布连线，可互通）；管理口单独一行说明
    $('insp-ip').value = (d.ip || '').split(',').filter(Boolean).join(' · ');
    $('insp-subnet').textContent = d.subnet || '—';
    $('insp-gateway').textContent = d.gateway || '—';
    const mgmtEl = $('insp-mgmt');
    if (mgmtEl) mgmtEl.textContent = d.mgmt_ip ? (d.mgmt_ip + '（外网出口）') : '—';
    // 网关设备的网卡数由实际接口决定（双网卡），不让手改
    const isGw = GW_TYPES.has(d.type);
    $('insp-nics').value = isGw ? String(((nodeOf(d.id) || {}).runtime || {}).segments ? ((nodeOf(d.id) || {}).runtime || {}).segments.length : 2) : String(d.nics || 1);
    $('insp-nics').disabled = isGw;
    $('insp-cpu').value = String(d.cpu || 1);
    $('insp-mem').value = String(d.memory_mb || 512);
    // 虚拟机没有容器，控制台只能走 SSH（Windows 需要先在系统里开 OpenSSH Server）
    const sshBox = $('insp-ssh-box');
    if (d.runtime_kind === 'vm') {
      sshBox.classList.remove('hidden');
      const nc = (nodeOf(d.id) || {}).config || {};
      $('insp-ssh-user').value = nc.ssh_user || '';
      $('insp-ssh-pass').value = nc.ssh_pass || '';
      $('insp-ssh-port').value = nc.ssh_port ? String(nc.ssh_port) : '';
    } else {
      sshBox.classList.add('hidden');
    }
    $('insp-desc').textContent = d.description || '';
    const err = $('insp-err');
    if (d.error) { err.classList.remove('hidden'); err.textContent = d.error; } else { err.classList.add('hidden'); }
    $('insp-start').disabled = d.status === 'running';
    $('insp-stop').disabled = d.status !== 'running';
    $('insp-detail-box').classList.add('hidden');
    renderInspectorDetail(d).catch(() => {});
  }
  $('insp-close').addEventListener('click', () => {
    setInspectorOpen(false);
    inspectorId = null;
  });
  $('insp-start').addEventListener('click', async () => {
    if (!inspectorId) return;
    await startNode(inspectorId);
    if (inspectorId) openInspector(inspectorId);
  });
  $('insp-stop').addEventListener('click', async () => {
    if (!inspectorId) return;
    await stopNode(inspectorId);
    if (inspectorId) openInspector(inspectorId);
  });
  $('insp-console').addEventListener('click', () => { if (inspectorId) openConsole(inspectorId); });
  $('insp-del').addEventListener('click', async () => {
    if (!inspectorId) return;
    const id = inspectorId;
    setInspectorOpen(false);
    inspectorId = null;
    await removeNode(id);
  });
  async function saveInspectorFields() {
    const node = nodeOf(inspectorId);
    if (!node || !topo) return;
    const label = $('insp-label').value.trim();
    if (label) node.label = label;
    const image = $('insp-image').value.trim();
    if (image) node.image = image;
    const cfg = Object.assign({}, node.config || {});
    cfg.cpu = Math.max(1, parseInt($('insp-cpu').value, 10) || 1);
    cfg.memory_mb = Math.max(128, parseInt($('insp-mem').value, 10) || 512);
    cfg.nics = Math.max(1, parseInt($('insp-nics').value, 10) || 1);
    cfg.ip = $('insp-ip').value.trim();
    if (!$('insp-ssh-box').classList.contains('hidden')) {
      const u = $('insp-ssh-user').value.trim();
      const p = $('insp-ssh-pass').value;
      const po = parseInt($('insp-ssh-port').value, 10);
      if (u) cfg.ssh_user = u; else delete cfg.ssh_user;
      if (p) cfg.ssh_pass = p; else delete cfg.ssh_pass;
      if (po) cfg.ssh_port = po; else delete cfg.ssh_port;
    }
    node.config = cfg;
    markDirty();
    await saveTopology();
    render();
    showToast('已保存：镜像 / IP / CPU / 内存 / 网卡数量改动需重启该容器生效');
  }
  ['insp-label', 'insp-image', 'insp-ip', 'insp-nics', 'insp-cpu', 'insp-mem',
   'insp-ssh-user', 'insp-ssh-pass', 'insp-ssh-port'].forEach((id) => {
    $(id).addEventListener('change', saveInspectorFields);
  });

  // ---------- 控制台：多窗口 + 多标签（可拆分/合并） ----------
  const consoleWins = [];   // [{id, el, tabs, active, z}]
  let winSeq = 1;
  let zTop = 4000;   // 要高于 CSS 里写死的 3200/3400，否则第一次置顶反而会"降级"
  /// 所有浮窗（控制台 / 桌面 / 抓包 / 详情）共用一套层级计数。
  /// 以前各处写死 3400 / 3500，控制台最多到 3000+，于是永远被它们压住。
  function raiseWin(el) {
    if (!el) return;
    el.style.zIndex = String(++zTop);
  }

  function findTab(nodeId) {
    for (const w of consoleWins) {
      const t = w.tabs.find((x) => x.nodeId === nodeId);
      if (t) return t;
    }
    return null;
  }
  function winOfTab(tab) {
    return consoleWins.find((w) => w.tabs.includes(tab)) || null;
  }
  function topWin() {
    const visible = consoleWins.filter((w) => w.el.isConnected && !w.el.classList.contains('hidden'));
    if (!visible.length) return null;
    return visible.reduce((a, b) => (Number(b.el.style.zIndex) >= Number(a.el.style.zIndex) ? b : a));
  }

  function makeWinEl() {
    const el = document.createElement('div');
    el.className = 'float-console';
    el.innerHTML = ''
      + '<div class="fc-head">'
      + '  <span class="fc-ico">&gt;_</span>'
      + '  <div class="fc-tabs"></div>'
      + '  <span class="fc-spacer"></span>'
      + '  <div class="fc-actions">'
      + '    <button class="fc-btn fc-op" title="调整透明度">◐</button>'
      + '    <button class="fc-btn fc-min" title="最小化">—</button>'
      + '    <button class="fc-btn fc-max" title="最大化">□</button>'
      + '    <button class="fc-btn fc-close" title="关闭窗口（含全部标签）">×</button>'
      + '  </div>'
      + '</div>'
      + '<div class="fc-body">'
      + '  <div class="term">'
      + '    <div class="term-x-wrap"></div>'
      + '    <pre class="console-out" style="display:none"></pre>'
      + '    <div class="term-line" style="display:none"><span class="term-prompt">root@host:~#</span><textarea rows="1" spellcheck="false" autocomplete="off"></textarea></div>'
      + '  </div>'
      + '  <div class="fc-foot">'
      + '    <button class="btn-ghost fc-logs">看容器日志</button>'
      + '    <button class="btn-ghost fc-clear">清屏</button>'
      + '  </div>'
      + '</div>'
      + '<div class="fc-resize" title="拖动调整大小"></div>';
    return el;
  }

  function createConsoleWindow(opts) {
    const o = opts || {};
    const el = makeWinEl();
    $('console-layer').appendChild(el);
    const win = {
      id: 'w' + (winSeq++),
      el: el,
      tabs: [],
      active: null,
      z: ++zTop,
    };
    consoleWins.push(win);
    el.style.zIndex = String(win.z);
    const w = o.w || Math.min(660, Math.max(360, window.innerWidth - 180));
    const h = o.h || Math.min(400, Math.max(200, window.innerHeight - 190));
    el.style.width = w + 'px';
    el.style.height = h + 'px';
    el.style.left = Math.max(8, Math.min(window.innerWidth - 160, o.x != null ? o.x : window.innerWidth - w - 60)) + 'px';
    el.style.top = Math.max(48, Math.min(window.innerHeight - 60, o.y != null ? o.y : window.innerHeight - h - 70)) + 'px';
    el.style.bottom = 'auto';
    bindWinEvents(win);
    return win;
  }

  function destroyConsoleWindow(win) {
    const i = consoleWins.indexOf(win);
    if (i >= 0) consoleWins.splice(i, 1);
    win.tabs.length = 0;
    win.active = null;
    if (win.el && win.el.parentNode) win.el.parentNode.removeChild(win.el);
  }

  function showWin(win) {
    win.el.classList.remove('hidden');
    win.el.style.zIndex = String(++zTop);
    win.z = zTop;
  }

  function renderWindow(win) {
    if (!win || !win.el) return;
    const tabsBox = win.el.querySelector('.fc-tabs');
    tabsBox.innerHTML = '';
    win.tabs.forEach((t) => {
      const tab = document.createElement('div');
      tab.className = 'fc-tab' + (win.active && win.active.nodeId === t.nodeId ? ' active' : '');
      tab.title = t.label + (t.container ? '（' + t.container + '）' : '') + ' — 拖动可拆分/合并';
      const nm = document.createElement('span');
      nm.className = 'tname';
      nm.textContent = t.label;
      const x = document.createElement('span');
      x.className = 'tx';
      x.textContent = '×';
      x.title = '关闭这个标签';
      x.addEventListener('click', (ev) => { ev.stopPropagation(); closeTab(win, t); });
      tab.appendChild(nm);
      tab.appendChild(x);
      tab.addEventListener('pointerdown', (ev) => startTabDrag(ev, win, t, tab));
      tabsBox.appendChild(tab);
    });
    // 每个标签一个独立的 xterm 容器，切标签只切显示
    win.tabs.forEach((t) => {
      if (t.txEl) t.txEl.style.display = (t === win.active ? '' : 'none');
    });
    if (win.active) {
      const tm = ensureTerm(win, win.active);
      setTimeout(() => {
        try { win.active.txFit.fit(); } catch (e) { /* 容器还没布局好 */ }
        if (tm) tm.focus();
      }, 40);
    }
  }

  // ---------- 真实终端（xterm.js + PTY WebSocket） ----------
  function ensureTerm(win, tab) {
    if (tab.tm) return tab.tm;
    if (!window.Terminal) {
      const box = win.el.querySelector('.console-out');
      if (box) {
        box.style.display = '';
        box.textContent = '终端组件没加载成功（/vendor/xterm/xterm.js）';
      }
      return null;
    }
    const wrap = win.el.querySelector('.term-x-wrap');
    const box = document.createElement('div');
    box.className = 'term-x';
    wrap.appendChild(box);
    tab.txEl = box;

    const tm = new window.Terminal({
      cursorBlink: true,
      fontSize: 12.5,
      fontFamily: 'ui-monospace, "JetBrains Mono", Menlo, Consolas, monospace',
      scrollback: 5000,
      theme: {
        background: 'rgba(0,0,0,0)', foreground: '#cbd5e1',
        cursor: '#22d3ee', selectionBackground: 'rgba(34,211,238,.28)',
        black: '#0b1220', red: '#f87171', green: '#4ade80', yellow: '#fbbf24',
        blue: '#60a5fa', magenta: '#c084fc', cyan: '#22d3ee', white: '#e2e8f0',
      },
    });
    let fit = null;
    if (window.FitAddon && window.FitAddon.FitAddon) {
      fit = new window.FitAddon.FitAddon();
      tm.loadAddon(fit);
    }
    tm.open(box);
    tab.tm = tm;
    tab.txFit = fit;

    connectTerm(tab);

    tm.onData((d) => {
      if (tab.txWs && tab.txWs.readyState === 1) tab.txWs.send(d);
    });
    if (fit) {
      tm.onResize(({ cols, rows }) => {
        if (tab.txWs && tab.txWs.readyState === 1) {
          tab.txWs.send(JSON.stringify({ resize: true, cols, rows }));
        }
      });
    }
    return tm;
  }

  function connectTerm(tab) {
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    const ws = new WebSocket(proto + location.host + '/api/ws/term/' + topo.id + '/' + tab.nodeId + '?style=' + (settings.netdevStyle || 'huawei'));
    ws.binaryType = 'arraybuffer';
    tab.txWs = ws;
    ws.onopen = () => {
      tab.tm.write('\x1b[32m[已连接 ' + tab.label + ']\x1b[0m\r\n');
      if (tab.txFit) { try { tab.txFit.fit(); } catch (e) { /* 忽略 */ } }
      if (tab.tm && tab.tm.cols) {
        ws.send(JSON.stringify({ resize: true, cols: tab.tm.cols, rows: tab.tm.rows }));
      }
    };
    ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') tab.tm.write(ev.data);
      else tab.tm.write(new Uint8Array(ev.data));
    };
    ws.onclose = () => {
      if (tab.tm) tab.tm.write('\r\n\x1b[33m[连接已断开，点标签重开]\x1b[0m\r\n');
    };
    ws.onerror = () => { /* onclose 会跟着触发 */ };
  }

  function activateTab(win, tab) {
    win.active = tab;
    renderWindow(win);
    showWin(win);
    const ta = win.el.querySelector('.term textarea');
    if (ta) setTimeout(() => ta.focus(), 50);
  }

  function closeTab(win, tab) {
    const i = win.tabs.indexOf(tab);
    if (i < 0) return;
    // 关标签要收掉 PTY 会话，否则容器里的 shell 会一直挂着
    try { if (tab.txWs) tab.txWs.close(); } catch (e) { /* 忽略 */ }
    try { if (tab.tm) tab.tm.dispose(); } catch (e) { /* 忽略 */ }
    try { if (tab.txEl && tab.txEl.parentNode) tab.txEl.parentNode.removeChild(tab.txEl); } catch (e) { /* 忽略 */ }
    tab.tm = null; tab.txWs = null; tab.txEl = null;
    win.tabs.splice(i, 1);
    if (!win.tabs.length) { destroyConsoleWindow(win); return; }
    if (win.active === tab) win.active = win.tabs[Math.min(i, win.tabs.length - 1)];
    renderWindow(win);
  }

  async function openConsole(id) {
    if (!topo) return;
    const node = nodeOf(id);
    if (!node) return;
    const rt = node.runtime || {};
    if (rt.status !== 'running') { showToast('节点没在运行，先右键启动'); return; }
    // 虚拟机没有 docker 容器：
    //  - 配了 SSH 账号 → 走 SSH 终端（xterm.js）
    //  - 没配账号 → 走「虚拟键盘」：打开桌面画面 + 在虚拟机里弹出终端窗口
    //    （Windows 弹 cmd、其它系统弹终端），不用客机里装东西、也不用建账号
    const devDef = devices.find((d) => d.type === node.type) || {};
    if (devDef.runtime === 'vm' && !((node.config || {}).ssh_user)) {
      await openVncWindow(id);
      try {
        await api('/api/topologies/' + topo.id + '/nodes/' + id + '/guest-terminal', { method: 'POST' });
        showToast('已打开桌面画面并在虚拟机里弹出终端窗口 —— 直接在画面上打字（要 xterm 终端可在右侧属性填 SSH 账号）', 7000);
      } catch (e) {
        showToast('打开虚拟机终端失败：' + e.message, 5000);
      }
      return;
    }
    let tab = findTab(id);
    if (tab) {
      const win = winOfTab(tab);
      activateTab(win, tab);
      return;
    }
    const label = node.label || node.type;
    tab = {
      nodeId: id,
      label: label,
      container: rt.container || '',
      output: '（已连接到 ' + label + ' 控制台…）\n[已连接到容器 ' + (rt.container || '') + ']\n',
    };
    let win = topWin();
    if (!win) win = createConsoleWindow({});
    win.tabs.push(tab);
    win.active = tab;
    renderWindow(win);
    showWin(win);
    logAction('打开控制台 ' + label);
  }

  async function runCmdIn(win) {
    const ta = win.el.querySelector('.term textarea');
    const cmd = ta.value.trim();
    if (!cmd || !win.active || !topo) return;
    const tab = win.active;
    if (tab.busy) { showToast('上一条命令还在跑（Ctrl+C 中断）'); return; }
    tab.output += (tab.output.endsWith('\n') ? '' : '\n') + '$ ' + cmd + '\n';
    ta.value = '';
    ta.style.height = '19px';
    tab.busy = true;
    tab.abort = new AbortController();
    renderWindow(win);

    let lastPaint = 0;
    const paint = () => { if (win.active === tab) renderWindow(win); };
    const push = (text) => {
      tab.output += text;
      const t = Date.now();
      if (t - lastPaint > 90) { lastPaint = t; paint(); }
    };
    const handleLine = (raw) => {
      const line = raw.replace(/\r/g, '');
      if (line.startsWith('\x00EXIT:')) { tab.exitCode = line.slice(6); return; }
      if (line.startsWith('\x00ERR:')) { tab.output += '错误：' + line.slice(5) + '\n'; return; }
      push(line + '\n');
    };

    try {
      const res = await fetch('/api/topologies/' + topo.id + '/nodes/' + tab.nodeId + '/exec/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cmd: cmd }),
        signal: tab.abort.signal,
      });
      if (!res.ok) {
        let msg = await res.text();
        try { msg = JSON.parse(msg).detail || msg; } catch (e) { /* 保持原文 */ }
        tab.output += '错误：' + msg + '\n';
      } else {
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = '';
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          const lines = buf.split('\n');
          buf = lines.pop();
          lines.forEach(handleLine);
        }
        if (buf) handleLine(buf);
      }
    } catch (err) {
      tab.output += err.name === 'AbortError' ? '^C 已中断\n' : '错误：' + err.message + '\n';
    } finally {
      tab.busy = false;
      tab.abort = null;
      paint();
      const box = win.el.querySelector('.term');
      if (box) box.scrollTop = box.scrollHeight;
    }
  }

  // ----- 标签拖动：拖到画布拆窗，拖到别的窗口标签栏合并 -----
  let tabDrag = null;
  function startTabDrag(ev, win, tab, tabEl) {
    if (ev.button !== 0) return;
    if (ev.target.closest('.tx')) return;
    ev.preventDefault();
    tabDrag = {
      win: win, tab: tab, el: tabEl,
      x0: ev.clientX, y0: ev.clientY,
      moved: false, ghost: null,
    };
  }
  document.addEventListener('pointermove', (e) => {
    if (!tabDrag) return;
    const dx = e.clientX - tabDrag.x0;
    const dy = e.clientY - tabDrag.y0;
    if (!tabDrag.moved && Math.hypot(dx, dy) < 6) return;
    if (!tabDrag.moved) {
      tabDrag.moved = true;
      const g = document.createElement('div');
      g.className = 'fc-tab fc-tab-ghost';
      g.textContent = tabDrag.tab.label;
      document.body.appendChild(g);
      tabDrag.ghost = g;
      tabDrag.el.classList.add('dragging');
    }
    tabDrag.ghost.style.left = (e.clientX + 10) + 'px';
    tabDrag.ghost.style.top = (e.clientY - 12) + 'px';
    // 高亮目标窗口标签栏
    const under = document.elementFromPoint(e.clientX, e.clientY);
    const overWinEl = under ? under.closest('.float-console') : null;
    document.querySelectorAll('.float-console .fc-tabs').forEach((b) => b.classList.remove('drop-target'));
    if (overWinEl && tabDrag.win.el !== overWinEl) {
      const tb = overWinEl.querySelector('.fc-tabs');
      if (tb) tb.classList.add('drop-target');
    }
  });
  document.addEventListener('pointerup', (e) => {
    if (!tabDrag) return;
    const drag = tabDrag;
    tabDrag = null;
    if (drag.ghost && drag.ghost.parentNode) drag.ghost.parentNode.removeChild(drag.ghost);
    drag.el.classList.remove('dragging');
    document.querySelectorAll('.float-console .fc-tabs').forEach((b) => b.classList.remove('drop-target'));
    if (!drag.moved) { activateTab(drag.win, drag.tab); return; }

    const under = document.elementFromPoint(e.clientX, e.clientY);
    const overWinEl = under ? under.closest('.float-console') : null;
    const targetWin = overWinEl ? consoleWins.find((w) => w.el === overWinEl) : null;

    if (targetWin && targetWin !== drag.win) {
      // 合并到目标窗口
      const i = drag.win.tabs.indexOf(drag.tab);
      if (i >= 0) drag.win.tabs.splice(i, 1);
      if (drag.win.active === drag.tab) drag.win.active = drag.win.tabs[0] || null;
      targetWin.tabs.push(drag.tab);
      targetWin.active = drag.tab;
      renderWindow(targetWin);
      showWin(targetWin);
      if (!drag.win.tabs.length) destroyConsoleWindow(drag.win);
      else renderWindow(drag.win);
      return;
    }
    if (targetWin === drag.win) return;

    // 拖到画布：拆成新窗口
    const i = drag.win.tabs.indexOf(drag.tab);
    if (i >= 0) drag.win.tabs.splice(i, 1);
    if (drag.win.active === drag.tab) drag.win.active = drag.win.tabs[0] || null;
    const nw = createConsoleWindow({ x: e.clientX - 60, y: e.clientY - 16 });
    nw.tabs.push(drag.tab);
    nw.active = drag.tab;
    renderWindow(nw);
    showWin(nw);
    if (!drag.win.tabs.length) destroyConsoleWindow(drag.win);
    else renderWindow(drag.win);
  });

  function bindWinEvents(win) {
    const el = win.el;
    const head = el.querySelector('.fc-head');
    const ta = el.querySelector('.term textarea');
    const term = el.querySelector('.term');

    el.addEventListener('pointerdown', () => { win.el.style.zIndex = String(++zTop); win.z = zTop; });

    // 拖动窗口
    let moveDrag = null;
    head.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button') || e.target.closest('.fc-tab')) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      moveDrag = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      showWin(win);
    });
    document.addEventListener('pointermove', (e) => {
      if (!moveDrag) return;
      el.style.left = Math.min(window.innerWidth - 130, Math.max(0, e.clientX - moveDrag.dx)) + 'px';
      el.style.top = Math.min(window.innerHeight - 44, Math.max(0, e.clientY - moveDrag.dy)) + 'px';
    });
    document.addEventListener('pointerup', () => { moveDrag = null; });

    // 缩放窗口
    let sizeDrag = null;
    const rz = el.querySelector('.fc-resize');
    rz.addEventListener('pointerdown', (e) => {
      e.stopPropagation();
      const r = el.getBoundingClientRect();
      sizeDrag = { x: e.clientX, y: e.clientY, w: r.width, h: r.height };
    });
    document.addEventListener('pointermove', (e) => {
      if (!sizeDrag) return;
      el.style.width = Math.max(340, sizeDrag.w + (e.clientX - sizeDrag.x)) + 'px';
      el.style.height = Math.max(170, sizeDrag.h + (e.clientY - sizeDrag.y)) + 'px';
      // 拖边框时让 xterm 跟着重算行列
      if (win.active && win.active.txFit) { try { win.active.txFit.fit(); } catch (err) { /* 忽略 */ } }
    });
    document.addEventListener('pointerup', () => { sizeDrag = null; });

    // 终端输入
    ta.addEventListener('keydown', (e) => {
      if (e.ctrlKey && (e.key === 'c' || e.key === 'C')) {
        const tab = win.active;
        if (tab && tab.busy && tab.abort) {
          e.preventDefault();
          const nodeId = tab.nodeId;
          tab.abort.abort();
          // 连接断开不一定能及时回收后端进程，补一刀：清掉容器里的这条命令
          if (topo) {
            api('/api/topologies/' + topo.id + '/nodes/' + nodeId + '/exec/kill', { method: 'POST' })
              .catch(() => {});
          }
        }
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runCmdIn(win); }
    });
    ta.addEventListener('input', () => {
      ta.style.height = 'auto';
      ta.style.height = Math.min(120, ta.scrollHeight) + 'px';
    });
    term.addEventListener('click', () => ta.focus());

    // 窗口按钮
    const levels = [1, 0.88, 0.75, 0.6];
    el.dataset.opl = '0';
    el.querySelector('.fc-op').addEventListener('click', () => {
      let li = (Number(el.dataset.opl) + 1) % levels.length;
      el.dataset.opl = String(li);
      el.style.opacity = String(levels[li]);
      showToast('控制台透明度 ' + Math.round(levels[li] * 100) + '%');
    });
    el.querySelector('.fc-min').addEventListener('click', () => el.classList.toggle('min'));
    el.querySelector('.fc-max').addEventListener('click', () => el.classList.toggle('max'));
    el.querySelector('.fc-close').addEventListener('click', () => destroyConsoleWindow(win));
    el.querySelector('.fc-clear').addEventListener('click', () => {
      if (win.active && win.active.tm) { win.active.tm.clear(); return; }
      if (win.active) { win.active.output = ''; renderWindow(win); }
    });
    el.querySelector('.fc-logs').addEventListener('click', async () => {
      if (!win.active || !topo) return;
      const tab = win.active;
      if (!tab.container) { showToast('虚拟机没有容器日志（看桌面或控制终端）'); return; }
      try {
        const res = await api('/api/topologies/' + topo.id + '/nodes/' + tab.nodeId + '/logs?tail=80');
        tab.output += '\n--- 容器日志 ---\n' + (res.logs || '(空)') + '\n';
        if (win.active === tab) renderWindow(win);
      } catch (err) { showToast('读取日志失败：' + err.message); }
    });
  }


  // ---------- 状态轮询（有运行中的节点时才跑） ----------
  let pollTimer = null;
  function ensurePolling() {
    if (pollTimer) return;
    pollTimer = setInterval(async () => {
      if (!topo || document.hidden) return;
      const live = topo.nodes.some((n) => n.runtime && (n.runtime.status === 'running' || n.runtime.status === 'starting'));
      if (!live) return;
      try {
        const fresh = await api('/api/topologies/' + topo.id + '?sync=1');
        let changed = false;
        topo.nodes.forEach((n) => {
          const f = fresh.nodes.find((x) => x.id === n.id);
          if (f && JSON.stringify(f.runtime || {}) !== JSON.stringify(n.runtime || {})) {
            n.runtime = f.runtime;
            changed = true;
          }
        });
        if (changed) render();
      } catch (err) { /* 轮询失败静默 */ }
    }, 4000);
  }

  // ---------- 主机资源 ----------
  async function refreshHostStats() {
    try {
      const h = await api('/api/host');
      const memUsed = Math.round(h.mem_used_mb / 1024 * 10) / 10;
      $('host-stats').textContent = 'CPU ' + (h.cpu_percent != null ? h.cpu_percent + '%' : '—') +
        ' · 内存 ' + memUsed + '/' + Math.round(h.mem_total_mb / 1024) +
        ' GB · 硬盘 ' + h.disk_used_gb + '/' + h.disk_total_gb + ' GB';
    } catch (err) { /* 忽略 */ }
  }

  // 空白处右键：全选 / 保存 / 重置视图 / 清空
  canvas.addEventListener('contextmenu', (e) => {
    if (e.target.closest('.node') || e.target.closest('.anno')) return;
    e.preventDefault();
    const menu = $('canvas-menu');
    menu.classList.remove('hidden');
    menu.style.left = Math.min(e.clientX, window.innerWidth - 200) + 'px';
    menu.style.top = Math.min(e.clientY, window.innerHeight - 175) + 'px';
  });
  $('canvas-menu').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-cact]');
    if (!btn) return;
    $('canvas-menu').classList.add('hidden');
    const act = btn.dataset.cact;
    if (act === 'selectall' && topo) {
      multiSel = new Set(topo.nodes.map((n) => n.id));
      selected = null;
      setStatus('已全选 ' + multiSel.size + ' 个节点');
      render();
    }
    if (act === 'save') saveTopology();
    if (act === 'fit') { zoom = { k: 1, tx: 0, ty: 0 }; applyZoom(); }
    if (act === 'clear') clearCanvas();
  });
  document.addEventListener('pointerdown', (e) => {
    const m = $('canvas-menu');
    if (m && !m.classList.contains('hidden') && !e.target.closest('#canvas-menu')) m.classList.add('hidden');
    const lm = $('link-menu');
    if (lm && !lm.classList.contains('hidden') && !e.target.closest('#link-menu')) lm.classList.add('hidden');
  });
  $('link-menu').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-lact]');
    if (!btn || !linkMenuId || !topo) return;
    const act = btn.dataset.lact;
    const id = linkMenuId;
    $('link-menu').classList.add('hidden');
    if (act === 'delete') {
      topo.links = topo.links.filter((l) => l.id !== id);
      if (selected && selected.kind === 'link' && selected.id === id) selected = null;
      if (topo.id) api('/api/topologies/' + topo.id + '/links/' + id, { method: 'DELETE' }).catch(() => {});
      render();
      showToast('连线已删除');
    }
    if (act === 'capture') openCaptureWindow(id);
    if (act === 'cut') setLinkState(id, btn.dataset.mode || 'down');
    if (act === 'proxy') setupLinkProxy(id);
  });

  // ---------- M3：链路通断 + 抓包窗口 ----------
  async function setupLinkProxy(linkId) {
    if (!topo || !topo.id) return;
    let st = {};
    try { st = await api('/api/topologies/' + topo.id + '/links/' + linkId + '/proxy'); } catch (e) { /* 忽略 */ }
    if (st.running) {
      if (!(await uiConfirm('这条连线的代理中继正在运行（端口 ' + st.port + '），要停止吗？', { title: '停止代理中继' }))) return;
      try {
        await api('/api/topologies/' + topo.id + '/links/' + linkId + '/proxy', { method: 'DELETE' });
        proxyLinks[linkId] = { running: false, port: st.port };
        render();
        showToast('代理中继已停止，容器里的 http_proxy 也清掉了');
      } catch (e) { showToast('停止失败：' + e.message); }
      return;
    }
    const target = await uiPrompt('把这条连线的流量中继到哪个 TCP 地址？（宿主上的 Burp 默认 127.0.0.1:8080）', '127.0.0.1:8080', { title: '设置代理中继' });
    if (!target) return;
    try {
      const res = await api('/api/topologies/' + topo.id + '/links/' + linkId + '/proxy', {
        method: 'POST', body: JSON.stringify({ target }),
      });
      if (res.target_reachable === false) {
        showToast('⚠ ' + target + ' 连不上，容器里的 apt/HTTP 会失败；先把 Burp 开起来或点「停止代理」', 6000);
        logAction('代理中继已设但目标不可达：' + target, 'warn');
      } else {
        showToast('中继就绪：' + res.relay + ' → ' + target + '（新开 shell 自动带 http_proxy；Firefox 重启后也走中继）', 6000);
      }
      proxyLinks[linkId] = { running: true, port: res.port };
      render();
      logAction('连线代理 ' + res.relay + ' → ' + target);
    } catch (e) {
      showToast('设置失败：' + e.message);
    }
  }

  async function setLinkState(linkId, want) {
    if (!topo || !topo.id) return;
    try {
      const res = await api('/api/topologies/' + topo.id + '/links/' + linkId + '/state', {
        method: 'POST', body: JSON.stringify({ state: want }),
      });
      const link = topo.links.find((l) => l.id === linkId);
      if (link) link.state = res.state;
      render();
      showToast(want === 'down' ? '连线已断开（' + (res.rules || []).length + ' 条 iptables 规则）' : '连线已恢复');
      logAction('链路 ' + linkId + '：' + res.state);
    } catch (e) {
      showToast('操作失败：' + e.message);
    }
  }

  // ---------- M4：克隆 / 快照 / 模板的弹窗 ----------
  // ---------------- 切换虚拟机引擎（右键 → ⚙） ----------------
  async function switchVmEngine(id) {
    const node = nodeOf(id);
    if (!node) return;
    const rt = node.runtime || {};
    if (rt.status === 'running') { showToast('先停下来再切引擎'); return; }
    const cur = rt.engine || 'qemu';
    const target = cur === 'vmware' ? 'qemu' : 'vmware';
    const switchOk = await uiConfirm(
      `把「${node.label}」从 ${cur.toUpperCase()} 切换到 ${target.toUpperCase()}？\n\n`
      + (target === 'vmware' && rt.disk_format && !['vmdk', 'vpc', 'raw', 'vmx'].includes(rt.disk_format)
        ? '当前磁盘是 ' + rt.disk_format + '，需要先转换成 vmdk（后台执行，大磁盘要几分钟）。'
        : '不需要转换磁盘，马上生效。'),
      { title: '切换虚拟机引擎' },
    );
    if (!switchOk) return;

    showToast('正在切换引擎…', 4000);
    try {
      const r = await fetch(`/api/topologies/${topo.id}/nodes/${id}/switch-engine`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ engine: target, keep_old: true }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      if (d.status === 'ready') {
        showToast(`已切换到 ${target.toUpperCase()}`);
        await loadTopology(topo.id);
        render();
        return;
      }
      // 转换中：轮询
      const timer = setInterval(async () => {
        const r2 = await fetch(`/api/topologies/${topo.id}/nodes/${id}/switch-engine`);
        const s = await r2.json();
        showToast(`转换中 ${Math.round(s.percent || 0)}% · ${(s.last || '').slice(0, 40)}`, 3000);
        if (s.status === 'done' || s.status === 'error') {
          clearInterval(timer);
          showToast(s.status === 'done' ? `已切换到 ${target.toUpperCase()}（磁盘已转成 vmdk）` : ('切换失败：' + s.last), 6000);
          await loadTopology(topo.id);
          render();
        }
      }, 2500);
    } catch (e) {
      showToast('切换失败：' + e.message, 6000);
    }
  }

  // ---------------- 攻击动作（右键 → ⚔ 攻击动作） ----------------
  let atkState = { nodeId: '', actions: [], sel: '', target: '' };

  function atkRender(modal) {
    const list = modal.querySelector('.atk-list');
    const cats = [...new Set(atkState.actions.map((a) => a.category))];
    const missing = atkState.actions.filter((a) => !a.ready).length;
    modal.querySelector('.atk-install').style.display = missing ? '' : 'none';
    list.innerHTML = cats.map((cat) => {
      const rows = atkState.actions.filter((a) => a.category === cat).map((a) => {
        const badge = a.danger === 'high' ? '<span class="atk-danger">高危</span>'
          : (a.danger === 'medium' ? '<span class="atk-mid">中</span>' : '');
        const miss = a.ready ? '' : ` <span class="atk-danger">缺 ${a.missing.join('/')}</span>`;
        return `<div class="atk-item${a.id === atkState.sel ? ' sel' : ''}${a.ready ? '' : ' miss'}" data-id="${a.id}">`
          + `<div class="atk-name">${a.name}${badge}${miss}</div>`
          + `<div class="atk-desc">${a.desc || ''}</div>`
          + `<button class="atk-run" data-run="${a.id}"${a.ready ? '' : ' disabled'}>执行</button>`
          + '</div>';
      }).join('');
      return `<div class="atk-cat">${cat}</div>` + rows;
    }).join('');

    list.querySelectorAll('.atk-item').forEach((el) => {
      el.addEventListener('click', () => { atkState.sel = el.dataset.id; atkRender(modal); });
    });
    list.querySelectorAll('.atk-run').forEach((b) => {
      b.addEventListener('click', (e) => {
        e.stopPropagation();
        atkState.sel = b.dataset.run;
        atkRun(modal, b.dataset.run);
      });
    });
  }

  async function atkRun(modal, actionId) {
    const target = (modal.querySelector('.atk-target').value || '').trim();
    if (!target) { showToast('先填目标 IP'); return; }
    const pre = modal.querySelector('.atk-out pre');
    const head = modal.querySelector('.atk-out-head');
    const a = atkState.actions.find((x) => x.id === actionId) || {};
    pre.textContent = `> ${a.name}  →  ${target}\n（执行中，长命令可能要等几十秒）`;
    head.textContent = a.name + ' · ' + target;
    try {
      const r = await fetch(`/api/topologies/${topo.id}/attack/run`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ node_id: atkState.nodeId, action_id: actionId, target }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      pre.textContent = `$ ${d.cmd}\n\n${d.output || '(无输出)'}\n\n[退出码 ${d.exit_code} · ${d.elapsed_ms}ms]`;
      head.textContent = `${d.name} · ${d.target} · ${d.exit_code === 0 ? '成功' : '退出码 ' + d.exit_code}`;
    } catch (e) {
      pre.textContent = `$ ${a.cmd || ''}\n\n[失败] ${e.message}`;
    }
  }

  // ---------- 网络视图：按网段列出设备和地址 ----------
  const GW_TYPES_SET = new Set(['router', 'switch', 'firewall', 'security']);

  async function renderNetview() {
    const box = $('netview-content');
    if (!box) return;
    if (!topo || !topo.id) { box.innerHTML = '<div class="nv-empty">先打开一个拓扑</div>'; return; }
    box.innerHTML = '<div class="nv-empty">读取中…</div>';
    try {
      const d = await api('/api/topologies/' + topo.id + '/segments');
      const segs = d.segments || [];
      if (!segs.length) { box.innerHTML = '<div class="nv-empty">没有网段信息</div>'; return; }
      // 每个节点归到自己的段；网关设备在两段都出现（它本来就两头挂）
      const groups = {};
      segs.forEach((s) => { groups[s.name] = { seg: s, nodes: [] }; });
      topo.nodes.forEach((n) => {
        const cfg = n.config || {};
        const own = cfg.segment || 'main';
        if (GW_TYPES_SET.has(n.type)) {
          const rt = n.runtime || {};
          const ports = rt.ports || [];
          const seen = new Set();
          ports.forEach((p) => {
            const sn = p.segment || 'main';
            if (groups[sn] && !seen.has(sn)) {
              seen.add(sn);
              groups[sn].nodes.push({ node: n, ip: p.ip, gw: true });
            }
          });
          if (!ports.length && groups[own]) groups[own].nodes.push({ node: n, ip: rt.ip, gw: true });
        } else if (groups[own]) {
          const rt = n.runtime || {};
          groups[own].nodes.push({ node: n, ip: String(rt.ip || cfg.ip || '').split(',')[0], gw: false });
        }
      });

      let html = '';
      segs.forEach((s) => {
        const g = groups[s.name];
        if (!g) return;
        html += '<div class="nv-seg">';
        html += '<div class="nv-seg-head"><span class="nv-cidr">' + escapeHtml(s.cidr) + '</span>'
          + '<span class="nv-name">' + escapeHtml(s.name) + ' · 网关 ' + escapeHtml(s.gateway_ip || '') + '</span></div>';
        if (!g.nodes.length) {
          html += '<div class="nv-empty">（空）</div>';
        } else {
          g.nodes.forEach((it) => {
            const st = ((it.node.runtime || {}).status) || 'stopped';
            html += '<div class="nv-node' + (it.gw ? ' is-gw' : '') + '" data-nid="' + it.node.id + '">'
              + '<span class="nv-dot ' + st + '"></span>'
              + '<span class="nv-label">' + escapeHtml(it.node.label || it.node.type) + '</span>'
              + '<span class="nv-ip">' + escapeHtml(it.ip || '') + '</span></div>';
          });
        }
        html += '</div>';
      });
      box.innerHTML = html || '<div class="nv-empty">暂无可显示的设备</div>';
    } catch (e) {
      box.innerHTML = '<div class="nv-empty">读取失败：' + escapeHtml(e.message) + '</div>';
    }
  }

  // ---------- 安全态势：每台网关拦了多少、放了多少 ----------
  let nvTab = 'net';

  async function renderSecurity() {
    const box = $('netview-content');
    if (!box) return;
    if (!topo || !topo.id) { box.innerHTML = '<div class="nv-empty">先打开一个拓扑</div>'; return; }
    box.innerHTML = '<div class="nv-empty">读取中…</div>';
    try {
      const d = await api('/api/topologies/' + topo.id + '/security');
      const devs = d.devices || [];
      if (!devs.length) {
        box.innerHTML = '<div class="nv-empty">拓扑里没有网络设备（路由器/防火墙/交换机）</div>';
        return;
      }
      const td = d.total_dropped || 0;
      const ta = d.total_allowed || 0;
      let html = '<div class="sec-sum">'
        + '<div class="sec-card deny"><div class="sc-num">' + td + '</div><div class="sc-lbl">累计拦截（包）</div></div>'
        + '<div class="sec-card allow"><div class="sc-num">' + ta + '</div><div class="sc-lbl">累计放行（包）</div></div>'
        + '</div>';
      devs.forEach((v) => {
        const def = v.default_action === 'allow' ? 'allow' : 'deny';
        const badge = !v.running
          ? '<span class="sec-badge off">未运行</span>'
          : '<span class="sec-badge ' + def + '">' + (def === 'allow' ? '默认放行' : '默认拒绝') + '</span>';
        const total = (v.dropped || 0) + (v.allowed || 0);
        const dPct = total ? Math.round((v.dropped / total) * 100) : 0;
        html += '<div class="sec-dev">'
          + '<div class="sec-dev-head"><span class="sd-name">' + escapeHtml(v.label) + '</span>' + badge + '</div>'
          + '<div class="sec-stat"><span>拦截 ' + (v.dropped || 0) + '</span><span>放行 ' + (v.allowed || 0)
          + '</span><span>' + (v.rules || 0) + ' 条规则</span></div>';
        if (total) {
          html += '<div class="sec-bar"><i class="b-deny" style="width:' + dPct + '%"></i>'
            + '<i class="b-allow" style="width:' + (100 - dPct) + '%"></i></div>';
        }
        if (v.error) html += '<div class="sec-stat" style="color:#f87171">' + escapeHtml(v.error) + '</div>';
        html += '</div>';
      });
      if (d.isolation) {
        html += '<div class="nv-empty" style="margin-top:8px">v2 真二层引擎：连线即真实二层域，没连线的设备天然不通</div>';
      }
      box.innerHTML = html;
    } catch (e) {
      box.innerHTML = '<div class="nv-empty">读取失败：' + escapeHtml(e.message) + '</div>';
    }
  }

  // ---------- 事件流 ----------
  async function renderEvents() {
    const box = $('netview-content');
    if (!box) return;
    if (!topo || !topo.id) { box.innerHTML = '<div class="nv-empty">先打开一个拓扑</div>'; return; }
    box.innerHTML = '<div class="nv-empty">读取中…</div>';
    try {
      const d = await api('/api/topologies/' + topo.id + '/events?limit=120');
      const list = d.events || [];
      if (!list.length) {
        box.innerHTML = '<div class="nv-empty">还没有事件。启动设备、改策略、连线都会记在这里。</div>';
        return;
      }
      box.innerHTML = list.map((ev) => {
        const t = new Date(ev.ts * 1000);
        const hh = String(t.getHours()).padStart(2, '0');
        const mm = String(t.getMinutes()).padStart(2, '0');
        const ss = String(t.getSeconds()).padStart(2, '0');
        return '<div class="ev-item"><span class="ev-dot ' + (ev.level || 'info') + '"></span>'
          + '<span class="ev-time">' + hh + ':' + mm + ':' + ss + '</span>'
          + '<span class="ev-text ' + (ev.level === 'error' ? 'error' : '') + '">'
          + escapeHtml(ev.text) + '</span></div>';
      }).join('');
    } catch (e) {
      box.innerHTML = '<div class="nv-empty">读取失败：' + escapeHtml(e.message) + '</div>';
    }
  }

  // ---------- 段间连通矩阵 ----------
  async function renderMatrix() {
    const box = $('netview-content');
    if (!box) return;
    if (!topo || !topo.id) { box.innerHTML = '<div class="nv-empty">先打开一个拓扑</div>'; return; }
    box.innerHTML = '<div class="nv-empty">读取中…</div>';
    try {
      const d = await api('/api/topologies/' + topo.id + '/matrix');
      const segs = d.segments || [];
      const cells = d.cells || [];
      if (segs.length < 2) {
        box.innerHTML = '<div class="nv-empty">只有一个网段，没有"段间"可言。加一台路由器/防火墙就会分段。</div>';
        return;
      }
      const idx = {};
      cells.forEach((c) => { idx[c.from + '>' + c.to] = c; });
      let html = '<div class="mx-wrap"><table class="mx-table"><tr><th>源 \\ 目的</th>';
      segs.forEach((s) => { html += '<th>' + escapeHtml(s.name) + '</th>'; });
      html += '</tr>';
      segs.forEach((row) => {
        html += '<tr><th>' + escapeHtml(row.name) + '</th>';
        segs.forEach((col) => {
          const c = idx[row.name + '>' + col.name] || { state: 'none', label: '?' };
          const tip = c.via ? ('经 ' + c.via) : c.label;
          html += '<td class="mx-cell ' + c.state + '" title="' + escapeHtml(tip) + '">'
            + (c.state === 'self' ? '—' : (c.state === 'allow' ? '通' : (c.state === 'deny' ? '不通' : '无')))
            + '</td>';
        });
        html += '</tr>';
      });
      html += '</table></div>';
      html += '<div class="nv-empty" style="margin-top:8px">鼠标停在格子上能看到经过哪台设备。规则改了以后点 ⟳ 刷新。</div>';
      box.innerHTML = html;
    } catch (e) {
      box.innerHTML = '<div class="nv-empty">读取失败：' + escapeHtml(e.message) + '</div>';
    }
  }

  function nvRender() {
    if (nvTab === 'sec') renderSecurity();
    else if (nvTab === 'events') renderEvents();
    else if (nvTab === 'matrix') renderMatrix();
    else renderNetview();
  }

  function initNetview() {
    const panel = $('netview');
    if (!panel) return;
    $('netview-toggle').addEventListener('click', () => {
      panel.classList.remove('collapsed');
      nvRender();
    });
    document.querySelectorAll('.nv-tab').forEach((b) => {
      b.addEventListener('click', () => {
        nvTab = b.dataset.nv;
        document.querySelectorAll('.nv-tab').forEach((x) => x.classList.toggle('active', x === b));
        nvRender();
      });
    });
    $('netview-close').addEventListener('click', () => panel.classList.add('collapsed'));
    $('netview-refresh').addEventListener('click', nvRender);
    $('netview-content').addEventListener('click', (e) => {
      const row = e.target.closest('.nv-node');
      if (!row) return;
      const nid = row.getAttribute('data-nid');
      const n = nodeOf(nid);
      if (!n) return;
      selected = { kind: 'node', id: nid };
      render();
      // 把该节点挪到视口中间
      try {
        const r = canvas.getBoundingClientRect();
        zoom.tx = r.width / 2 - (n.x + NODE_W / 2) * zoom.k;
        zoom.ty = r.height / 2 - (n.y + NODE_H / 2) * zoom.k;
        applyZoom();
      } catch (err) { /* 居中失败不影响选中 */ }
    });
  }

  // ---------- 网络设备策略配置（ACL） ----------
  let policyNodeId = null;

  function policyRowHtml(r) {
    const act = (r.action || 'deny').toLowerCase();
    const proto = (r.proto || 'any').toLowerCase();
    const opts = (v, list) => list.map((x) => `<option value="${x}"${x === v ? ' selected' : ''}>${x}</option>`).join('');
    return '<tr>'
      + '<td class="p-idx"></td>'
      + `<td><select class="p-act">${opts(act === 'allow' ? 'allow' : 'deny', ['allow', 'deny'])}</select></td>`
      + `<td><input class="p-src" value="${escapeHtml(r.src || 'any')}"></td>`
      + `<td><input class="p-dst" value="${escapeHtml(r.dst || 'any')}"></td>`
      + `<td><select class="p-proto">${opts(proto, ['any', 'tcp', 'udp', 'icmp'])}</select></td>`
      + `<td><input class="p-port" value="${r.port == null ? '' : escapeHtml(String(r.port))}" placeholder="—"></td>`
      + '<td><button class="p-del" title="删除">✕</button></td>'
      + '</tr>';
  }

  function policyRefreshIdx() {
    document.querySelectorAll('#policy-tbody tr').forEach((tr, i) => {
      const c = tr.querySelector('.p-idx');
      if (c) c.textContent = String(i + 1);
    });
  }

  let ipsNodeId = null;
  async function openIpsRules(node) {
    ipsNodeId = node.id;
    const box = $('ips-modal');
    $('ips-title').textContent = 'IPS 规则 · ' + (node.label || node.type);
    $('ips-rules').value = '读取中…';
    box.classList.remove('hidden');
    try {
      const d = await api('/api/topologies/' + topo.id + '/nodes/' + node.id + '/rules');
      $('ips-rules').value = d.rules || '';
    } catch (e) {
      $('ips-rules').value = '# 读取失败：' + e.message + '\n';
    }
  }

  async function switchNodeMode(id) {
    if (!topo) return;
    const node = nodeOf(id);
    if (!node) return;
    const cur = ((node.config || {}).netdev_mode) || 'expert';
    const want = cur === 'simple' ? 'expert' : 'simple';
    const desc = want === 'simple'
      ? '普通模式：连线自动互通，不用配 IP/路由（装饰用）'
      : '专家模式：接口 IP、路由、OSPF 都要自己配';
    if (!(await uiConfirm('把「' + (node.label || node.type) + '」切换为' + desc + '？', { title: '切换设备模式' }))) return;
    try {
      await api('/api/topologies/' + topo.id + '/nodes/' + id + '/mode', {
        method: 'POST', body: JSON.stringify({ mode: want }),
      });
      node.config = Object.assign({}, node.config || {}, { netdev_mode: want });
      showToast('已切换：' + (node.label || node.type) + ' → ' + (want === 'simple' ? '普通模式' : '专家模式'));
      render();
    } catch (e) { showToast('切换失败：' + e.message); }
  }

  async function openPolicyConfig(nodeId) {
    const node = nodeOf(nodeId);
    if (!node || !topo) return;
    // IPS 类和防火墙/路由器类策略完全不同，分流
    if (node.type === 'suricata' || node.type === 'ips' || node.type === 'ids') {
      openIpsRules(node);
      return;
    }
    if (node.type === 'waf') {
      showToast('WAF（ModSecurity）当前用内置 OWASP CRS 规则，暂无独立配置界面');
      return;
    }
    policyNodeId = nodeId;
    $('policy-title').textContent = '策略配置 · ' + (node.label || node.type);
    try {
      const d = await api('/api/topologies/' + topo.id + '/nodes/' + nodeId + '/acl');
      $('policy-default').value = d.default_action || 'deny';
      const segs = (d.ports || []).map((p) => (p.name || '') + ' → ' + (p.segment || '') + ' ' + (p.ip || '')).join('   ');
      $('policy-seg-info').textContent = segs;
      $('policy-tbody').innerHTML = (d.acl || []).map(policyRowHtml).join('');
      policyRefreshIdx();
      $('policy-live-out').textContent = d.live_rules || '';
      $('policy-live-out').classList.add('hidden');
      $('policy-modal').classList.remove('hidden');
    } catch (e) {
      showToast('读取策略失败：' + e.message);
    }
  }

  function policyCollect() {
    const acl = [];
    document.querySelectorAll('#policy-tbody tr').forEach((tr) => {
      const rule = {
        action: tr.querySelector('.p-act').value,
        src: (tr.querySelector('.p-src').value || 'any').trim(),
        dst: (tr.querySelector('.p-dst').value || 'any').trim(),
        proto: tr.querySelector('.p-proto').value,
      };
      const port = (tr.querySelector('.p-port').value || '').trim();
      if (port) rule.port = parseInt(port, 10) || port;
      acl.push(rule);
    });
    return acl;
  }

  async function openAttack(nodeId) {
    if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
    atkState = { nodeId, actions: [], sel: '', target: '' };
    const el = document.createElement('div');
    el.className = 'atk-float';        // 原来是全屏遮罩模态，被浮窗一整片盖住；改成可拖动浮窗
    el.innerHTML = '<div class="modal-box atk-box">'
      + '  <div class="modal-head atk-head"><span class="m4-title">攻击动作</span>'
      + '    <button class="icon-btn atk-close" title="关闭">✕</button></div>'
      + '  <div class="atk-bar"><label>目标</label>'
      + '    <input class="atk-target" placeholder="靶机 IP，例：10.66.58.2">'
      + '    <button class="atk-install" style="display:none">装齐渗透工具</button></div>'
      + '  <div class="atk-body">'
      + '    <div class="atk-list"><div class="m4-empty">读取中…</div></div>'
      + '    <div class="atk-out"><div class="atk-out-head">未执行</div><pre>选一个动作，填好目标，点「执行」。</pre></div>'
      + '  </div>'
      + '</div>';
    document.body.appendChild(el);
    raiseWin(el);
    el.addEventListener('pointerdown', () => raiseWin(el), true);
    el.querySelector('.atk-close').addEventListener('click', () => el.remove());
    // 初始位置：屏幕偏上居中，别贴着边
    el.style.left = Math.max(16, Math.round((window.innerWidth - Math.min(960, window.innerWidth * 0.92)) / 2)) + 'px';
    el.style.top = Math.max(60, Math.round(window.innerHeight * 0.12)) + 'px';
    // 拖标题栏移动
    (() => {
      const head = el.querySelector('.atk-head');
      let mv = null;
      head.addEventListener('pointerdown', (e) => {
        if (e.target.closest('button') || e.target.closest('input')) return;
        e.preventDefault();
        const r = el.getBoundingClientRect();
        mv = { dx: e.clientX - r.left, dy: e.clientY - r.top };
        try { head.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
      });
      document.addEventListener('pointermove', (e) => {
        if (!mv) return;
        el.style.left = Math.min(window.innerWidth - 160, Math.max(0, e.clientX - mv.dx)) + 'px';
        el.style.top = Math.min(window.innerHeight - 50, Math.max(0, e.clientY - mv.dy)) + 'px';
      });
      document.addEventListener('pointerup', () => { mv = null; });
    })();

    // 目标默认填当前拓扑里别的、正在运行的容器的业务口 IP（排除自己）
    const others = (topo.nodes || []).filter((n) => n.id !== nodeId && n.runtime)
      .map((n) => {
        const ifaces = (n.runtime.interfaces || []);
        const bus = ifaces.map((i) => i.ip).find((ip) => String(ip || '').startsWith('10.66.'));
        return { node: n, ip: bus || ((n.runtime.ip || '').split(',')[0]) };
      })
      .filter((x) => x.ip && String(x.ip).startsWith('10.66.'));
    if (others.length) {
      el.querySelector('.atk-target').value = others[0].ip;
    }

    el.querySelector('.atk-install').addEventListener('click', async () => {
      const btn = el.querySelector('.atk-install');
      btn.disabled = true;
      btn.textContent = '装工具中…（可能要几分钟）';
      try {
        await fetch(`/api/topologies/${topo.id}/attack/install-tools`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ node_id: nodeId }),
        });
        const timer = setInterval(async () => {
          const r = await fetch(`/api/topologies/${topo.id}/attack/install-tools?node_id=${nodeId}`);
          const d = await r.json();
          btn.textContent = d.status === 'done' ? '装好了' : `装工具中…${d.last || ''}`.slice(0, 40);
          if (d.status === 'done' || d.status === 'error') {
            clearInterval(timer);
            btn.disabled = false;
            showToast(d.status === 'done' ? '工具装好了' : ('装工具失败：' + d.last), 6000);
            await atkLoad(el);
          }
        }, 2500);
      } catch (e) { showToast('装工具失败：' + e.message); btn.disabled = false; }
    });

    await atkLoad(el);
  }

  async function atkLoad(modal) {
    try {
      const r = await fetch(`/api/topologies/${topo.id}/nodes/${atkState.nodeId}/attack/actions`);
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      atkState.actions = d.actions || [];
      modal.querySelector('.m4-title').textContent = `攻击动作 · ${d.label}`
        + (d.running ? ` · 缺 ${atkState.actions.filter((a) => !a.ready).length} 个工具` : ' · 未运行');
      atkRender(modal);
    } catch (e) {
      modal.querySelector('.atk-list').innerHTML = '<div class="m4-empty">读取失败：' + e.message + '</div>';
    }
  }

  // ---------------- 镜像仓库（更多 → 📦 镜像仓库） ----------------
  let repoItems = [];
  let repoFilter = '全部';

  function repoCardHtml(it) {
    const chips = [];
    if (it.existing) chips.push('<span class="repo-chip on">本地已有</span>');
    const pulling = it.pull && it.pull.status === 'pulling';
    if (pulling) chips.push('<span class="repo-chip busy">拉取中 ' + Math.round(it.pull.percent || 0) + '%</span>');
    if (it.pull && it.pull.status === 'error') chips.push('<span class="repo-chip">拉取失败</span>');

    const acts = [];
    if (it.existing) {
      acts.push(`<button class="repo-add primary" data-id="${it.id}">加入画布</button>`);
    } else if (pulling) {
      acts.push(`<div class="repo-prog"><i style="width:${Math.round(it.pull.percent || 0)}%"></i></div>`);
    } else {
      acts.push(`<button class="repo-pull primary" data-id="${it.id}">拉取</button>`);
    }
    if (it.local_size) acts.push(`<span class="repo-note">本地 ${it.local_size}</span>`);
    if (pulling && it.pull.last) acts.push(`<span class="repo-note">${(it.pull.last || '').slice(0, 60)}</span>`);

    return '<div class="repo-card">'
      + `<div class="repo-head"><span class="repo-name">${it.name}</span>${chips.join('')}`
      + `<span class="repo-chip">${it.category}</span></div>`
      + `<div class="repo-img">${it.image}</div>`
      + `<div class="repo-meta">约 ${it.size_mb}MB`
      + (it.ports && it.ports.length ? ' · 端口 ' + it.ports.join('/') : '')
      + (it.login ? ' · 登录 ' + it.login : '') + '</div>'
      + `<div class="repo-desc">${it.desc || ''}</div>`
      + `<div class="repo-actions">${acts.join('')}</div>`
      + '</div>';
  }

  function repoRender() {
    const el = document.querySelector('.repo-modal');
    if (!el) return;
    const list = el.querySelector('.repo-list');
    const cats = ['全部', ...new Set(repoItems.map((i) => i.category))];
    el.querySelector('.repo-tabs').innerHTML = cats
      .map((c) => `<button class="repo-tab${c === repoFilter ? ' active' : ''}" data-cat="${c}">${c}</button>`).join('');
    const shown = repoFilter === '全部' ? repoItems : repoItems.filter((i) => i.category === repoFilter);
    list.innerHTML = shown.map(repoCardHtml).join('') || '<div class="m4-empty">没有匹配的镜像</div>';

    el.querySelectorAll('.repo-tab').forEach((b) => {
      b.addEventListener('click', () => { repoFilter = b.dataset.cat; repoRender(); });
    });
    el.querySelectorAll('.repo-pull').forEach((b) => {
      b.addEventListener('click', async () => {
        b.disabled = true;
        try {
          await fetch('/api/image-repo/' + b.dataset.id + '/pull', { method: 'POST' });
          const it = repoItems.find((x) => x.id === b.dataset.id);
          if (it) it.pull = { status: 'pulling', percent: 0, last: '已提交，开始拉取…' };
          repoRender();
          repoPoll();
        } catch (e) { showToast('拉取失败：' + e.message); b.disabled = false; }
      });
    });
    el.querySelectorAll('.repo-add').forEach((b) => {
      b.addEventListener('click', async () => {
        if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
        b.disabled = true;
        try {
          const r = await fetch('/api/image-repo/' + b.dataset.id + '/add-node', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ topology_id: topo.id }),
          });
          const d = await r.json();
          if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
          showToast('已加入画布：' + d.label + '（右键启动）', 4500);
          await loadTopology(topo.id);
          render();
        } catch (e) { showToast('加入失败：' + e.message, 5000); }
        finally { b.disabled = false; }
      });
    });
  }

  let repoPollTimer = null;
  async function repoPoll() {
    clearTimeout(repoPollTimer);
    const busy = repoItems.filter((i) => i.pull && i.pull.status === 'pulling');
    if (!busy.length) return;
    for (const it of busy) {
      try {
        const r = await fetch('/api/image-repo/' + it.id + '/pull');
        const d = await r.json();
        it.pull = d;
        if (d.status === 'done') {
          it.existing = true;
          showToast('镜像拉取完成：' + it.image, 4000);
        }
      } catch (e) { /* 忽略单次失败 */ }
    }
    repoRender();
    if (repoItems.some((i) => i.pull && i.pull.status === 'pulling')) {
      repoPollTimer = setTimeout(repoPoll, 1800);
    }
  }

  async function openImageRepo() {
    const el = document.createElement('div');
    el.className = 'modal repo-modal';
    el.innerHTML = '<div class="modal-box repo-box">'
      + '  <div class="modal-head"><span class="m4-title">镜像仓库</span>'
      + '    <button class="icon-btn repo-close" title="关闭">✕</button></div>'
      + '  <div class="repo-tabs"></div>'
      + '  <div class="repo-list"><div class="m4-empty">读取中…</div></div>'
      + '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', (e) => { if (e.target === el || e.target.closest('.repo-close')) el.remove(); });
    try {
      const r = await fetch('/api/image-repo');
      const d = await r.json();
      repoItems = d.items || [];
      el.querySelector('.m4-title').textContent = `镜像仓库 · ${d.stats.total} 个（本地 ${d.stats.existing}）`;
      repoRender();
      repoPoll();
    } catch (e) {
      el.querySelector('.repo-list').innerHTML = '<div class="m4-empty">读取失败：' + e.message + '</div>';
    }
  }

  // ---------------- 左栏图标自定义 ----------------
  const ICON_EMOJIS = ['🐧','🪟','🎯','🛡️','🔀','🖧','🧱','💽','📦','🍯','🌐','🔍','⚔️','🕵️',
    '🖥️','☁️','🐳','⚙️','🔐','🗄️','📡','🖨️','🧪','🦈','💀','🌩️','🧅','🔒','🗡️','🏴',
    '🐲','🦎','🐍','🦂','🕸️','🔎','🧭','📶','🔌','💾','🖲️','🧰','🔧','🪝','🎣','🧲'];

  function openIconPicker(itemId, label, current) {
    const brands = allBrandIcons();
    const el = document.createElement('div');
    el.className = 'modal icon-modal';
    el.innerHTML = '<div class="modal-box icon-box">'
      + '  <div class="modal-head"><span class="m4-title">换图标 · ' + escapeHtml(label || itemId) + '</span>'
      + '    <button class="icon-btn icon-close" title="关闭">✕</button></div>'
      + '  <div class="icon-tabs">'
      + '    <button class="icon-tab active" data-t="brand">品牌图标</button>'
      + '    <button class="icon-tab" data-t="emoji">Emoji</button>'
      + '  </div>'
      + '  <div class="icon-body">'
      + '    <div class="icon-pane" data-pane="brand">'
      +      Object.keys(brands).map((k) => `<button class="icon-cell" data-val="brand:${k}" title="${k}">`
             + `<svg viewBox="0 0 ${brands[k].vb} ${brands[k].vb}">${brands[k].html}</svg></button>`).join('')
      + '    </div>'
      + '    <div class="icon-pane hidden" data-pane="emoji">'
      +      ICON_EMOJIS.map((e) => `<button class="icon-cell emoji" data-val="emoji:${e}">${e}</button>`).join('')
      + '    </div>'
      + '  </div>'
      + '  <div class="icon-foot">'
      + '    <button class="icon-reset">恢复默认图标</button>'
      + '    <span class="muted small">右键左栏任意设备就能再换</span>'
      + '  </div>'
      + '</div>';
    document.body.appendChild(el);

    const apply = (val) => {
      settings.itemIcons = settings.itemIcons || {};
      if (val) settings.itemIcons[itemId] = val;
      else delete settings.itemIcons[itemId];
      saveSettings();
      renderPalette();
      render();      // 画布上的同类节点也跟着换
      el.remove();
      showToast(val ? ('已换图标：' + label) : ('已恢复默认：' + label));
    };

    el.querySelectorAll('.icon-tab').forEach((b) => {
      b.addEventListener('click', () => {
        el.querySelectorAll('.icon-tab').forEach((x) => x.classList.toggle('active', x === b));
        el.querySelectorAll('.icon-pane').forEach((p) => p.classList.toggle('hidden', p.dataset.pane !== b.dataset.t));
      });
    });
    el.querySelectorAll('.icon-cell').forEach((b) => {
      b.addEventListener('click', () => apply(b.dataset.val));
    });
    el.querySelector('.icon-reset').addEventListener('click', () => apply(''));
    el.addEventListener('click', (e) => { if (e.target === el || e.target.closest('.icon-close')) el.remove(); });
  }

  // ---------------- VMware 虚拟机库（设置 → 虚拟机） ----------------
  let vmScanCache = [];
  let vmFolderCache = [];

  function vmPanelHas(vmId) {
    return (settings.vmPanel || []).some((v) => v.id === vmId);
  }

  function renderVmScanList() {
    const box = $('vm-scan-list');
    if (!box) return;
    if (!vmScanCache.length) {
      box.innerHTML = '<div class="m4-empty" style="padding:14px">点上面「扫描本机虚拟机」</div>';
      return;
    }
    const groups = [
      ['desktop', '桌面终端'], ['server', '服务器'], ['range', '靶场'],
      ['network', '网络设备'], ['security', '安全设备'],
    ];
    box.innerHTML = vmScanCache.map((v) => {
      const added = vmPanelHas(v.id);
      const opts = groups.map(([gid, glabel]) => {
        const cur = (settings.vmPanel || []).find((x) => x.id === v.id);
        const sel = cur && (cur.group || 'desktop') === gid ? ' selected' : '';
        return `<option value="${gid}"${sel}>${glabel}</option>`;
      }).join('');
      return `<div class="vm-scan-row${v.available ? '' : ' miss'}">`
        + `<div class="vm-scan-main"><div class="vm-scan-name">${escapeHtml(v.name)}`
        + (v.encrypted ? ' 🔒' : '') + (v.running ? ' <span style="color:var(--ok)">运行中</span>' : '')
        + `</div><div class="vm-scan-meta">${escapeHtml(v.guest || '')} · ${v.memory_mb}M / ${v.cpus}c`
        + (v.disk_gb ? ` · ${v.disk_gb}G` : '') + ` · ${escapeHtml(v.path)}</div></div>`
        + `<select class="vm-scan-group" data-vm="${v.id}">${opts}</select>`
        + `<button class="vm-scan-add${added ? ' on' : ''}" data-vm="${v.id}">${added ? '已在左栏' : '加到左栏'}</button>`
        + '</div>';
    }).join('');

    box.querySelectorAll('.vm-scan-add').forEach((b) => {
      b.addEventListener('click', () => {
        const id = b.dataset.vm;
        const vm = vmScanCache.find((x) => x.id === id);
        if (!vm) return;
        settings.vmPanel = Array.isArray(settings.vmPanel) ? settings.vmPanel : [];
        const i = settings.vmPanel.findIndex((x) => x.id === id);
        if (i >= 0) {
          settings.vmPanel.splice(i, 1);
          showToast('已从左栏移除「' + vm.name + '」');
        } else {
          const sel = box.querySelector(`.vm-scan-group[data-vm="${id}"]`);
          settings.vmPanel.push({
            id: vm.id, name: vm.name, path: vm.path, guest: vm.guest,
            memory_mb: vm.memory_mb, cpus: vm.cpus, disk_gb: vm.disk_gb,
            group: sel ? sel.value : 'desktop',
          });
          // 清掉可能残留的隐藏标记，否则加回来了左栏也看不到
          settings.hiddenDevices = (settings.hiddenDevices || []).filter((x) => x !== 'vm:' + id);
          showToast('已加入左栏「' + (vm.name) + '」');
        }
        saveSettings();
        renderVmScanList();
        renderPalette();
      });
    });
    box.querySelectorAll('.vm-scan-group').forEach((s) => {
      s.addEventListener('change', () => {
        const vm = (settings.vmPanel || []).find((x) => x.id === s.dataset.vm);
        if (vm) { vm.group = s.value; saveSettings(); renderPalette(); }
      });
    });
  }

  async function scanVmwareVms() {
    const btn = $('vm-scan-btn');
    const st = $('vm-scan-status');
    if (btn) btn.disabled = true;
    if (st) st.textContent = '扫描中（会看一眼挂载的外接盘）…';
    try {
      const r = await fetch('/api/vmware/vms');
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      vmScanCache = d.vms || [];
      if (st) st.textContent = `找到 ${d.total} 台（可用 ${d.available}，运行中 ${d.running}）`;
      renderVmScanList();
    } catch (e) {
      if (st) st.textContent = '扫描失败：' + e.message;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ---------------- 设置页：从文件夹导入虚拟机（VMware / VirtualBox） ----------------
  async function scanVmFolder() {
    const input = $('vm-folder-path');
    const btn = $('vm-folder-scan-btn');
    const list = $('vm-folder-list');
    const path = (input.value || '').trim();
    if (!path) { showToast('先填文件夹路径'); input.focus(); return; }
    btn.disabled = true;
    list.innerHTML = '<div class="m4-empty" style="padding:14px">扫描中…</div>';
    try {
      const r = await fetch('/api/vms/scan-folder?path=' + encodeURIComponent(path));
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      vmFolderCache = d.vms || [];
      renderVmFolderList();
    } catch (e) {
      list.innerHTML = '<div class="m4-empty" style="padding:14px">扫描失败：' + escapeHtml(e.message) + '</div>';
    } finally {
      btn.disabled = false;
    }
  }

  function renderVmFolderList() {
    const box = $('vm-folder-list');
    if (!box) return;
    if (!vmFolderCache.length) {
      box.innerHTML = '<div class="m4-empty" style="padding:14px">这个文件夹里没找到虚拟机</div>';
      return;
    }
    box.innerHTML = vmFolderCache.map((v) => {
      const kind = v.vbox ? 'VirtualBox' : 'VMware';
      return `<div class="vm-scan-row${v.available ? '' : ' miss'}">`
        + `<div class="vm-scan-main"><div class="vm-scan-name">${escapeHtml(v.name)}</div>`
        + `<div class="vm-scan-meta">${kind} · ${escapeHtml(v.guest || '')} · ${v.disk_gb}G</div></div>`
        + `<button class="vm-scan-add" data-path="${escapeHtml(v.path)}">导入</button>`
        + `</div>`;
    }).join('');
    box.querySelectorAll('.vm-scan-add').forEach((b) => {
      b.addEventListener('click', () => importVmFromFolder(b.dataset.path, b));
    });
  }

  async function importVmFromFolder(path, btn) {
    if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
    btn.disabled = true;
    btn.textContent = '导入中…';
    try {
      const r = await fetch('/api/vms/import', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, topology_id: topo.id, mode: 'link', engine: 'auto' }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      btn.textContent = '已导入';
      showToast('已导入虚拟机：' + d.label, 5000);
      await loadTopology(topo.id);
      render();
    } catch (e) {
      btn.textContent = '导入';
      showToast('导入失败：' + (e && e.message ? e.message : String(e)), 6000);
    } finally {
      btn.disabled = false;
    }
  }

  // ---------------- 右侧「网络」工具浮窗 ----------------
  // 取代原来那句 "M3 接入" 的占位：DNS 解析 / 端口探测 / HTTP 探测 / 网段计算
  const NET_TABS = [
    { id: 'dns', name: 'DNS 解析' },
    { id: 'ports', name: '端口探测' },
    { id: 'http', name: 'HTTP 探测' },
    { id: 'cidr', name: '网段计算' },
  ];

  function netFormHtml(tab) {
    if (tab === 'dns') {
      return '<div class="net-form"><input class="net-in" placeholder="域名或 IP，例：10.66.58.4 或 kali.org">'
        + '<button class="net-run">解析</button></div>'
        + '<div class="net-hint">正向 A/AAAA + 反查 PTR。沙盘内的容器 IP 也能查（走宿主解析）。</div>';
    }
    if (tab === 'ports') {
      return '<div class="net-form"><input class="net-in" placeholder="目标，例：10.66.58.4">'
        + '<input class="net-ports" value="22,80,443,3306,6379,8080" placeholder="端口，例：22,80,443 或 1-1024">'
        + '<button class="net-run">探测</button></div>'
        + '<div class="net-hint">TCP connect 探测，单端口超时 1s，最多 512 个端口。</div>';
    }
    if (tab === 'http') {
      return '<div class="net-form"><input class="net-in" placeholder="URL，例：http://10.66.58.2/">'
        + '<button class="net-run">请求</button></div>'
        + '<div class="net-hint">只看状态码 / 响应头 / &lt;title&gt;，最多读 8KB，不执行 JS。</div>';
    }
    return '<div class="net-form"><input class="net-in" placeholder="网段，例：192.168.1.0/24">'
      + '<button class="net-run">计算</button></div>'
      + '<div class="net-hint">掩码、可用主机数、首尾地址、广播地址。</div>';
  }

  function netKv(pairs) {
    return '<div class="net-kv">' + pairs.map(([k, v]) => `<span class="k">${k}</span><span class="v">${v}</span>`).join('') + '</div>';
  }

  async function netRun(tab, box) {
    const out = box.querySelector('.net-out');
    const btn = box.querySelector('.net-run');
    const val = (box.querySelector('.net-in') || {}).value || '';
    out.innerHTML = '<div class="net-hint">查询中…</div>';
    btn.disabled = true;
    try {
      if (tab === 'dns') {
        const r = await fetch('/api/tools/dns?host=' + encodeURIComponent(val.trim()));
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        out.innerHTML = netKv([['主机', d.host], ['耗时', d.elapsed_ms + ' ms']])
          + '<div class="net-table-wrap" style="margin-top:8px">'
          + '<table class="net-table"><thead><tr><th>地址</th><th>类型</th><th>反查</th></tr></thead><tbody>'
          + d.addresses.map((a) => `<tr><td>${a.address}</td><td>${a.family}</td><td class="net-bad">${a.ptr || '—'}</td></tr>`).join('')
          + '</tbody></table></div>';
      } else if (tab === 'ports') {
        const ports = (box.querySelector('.net-ports') || {}).value || '';
        const r = await fetch('/api/tools/ports?host=' + encodeURIComponent(val.trim()) + '&ports=' + encodeURIComponent(ports));
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        const openRows = d.open.map((p) => `<tr><td class="net-ok">${p.port}</td><td class="net-ok">开放</td><td>${p.ms} ms</td></tr>`).join('');
        out.innerHTML = netKv([['目标', d.host], ['扫描', d.scanned + ' 个端口'],
          ['开放', `<span class="${d.open.length ? 'net-ok' : 'net-bad'}">${d.open.length}</span>`], ['耗时', d.elapsed_ms + ' ms']])
          + (openRows
            ? '<div style="margin-top:8px"><table class="net-table"><thead><tr><th>端口</th><th>状态</th><th>延迟</th></tr></thead><tbody>' + openRows + '</tbody></table></div>'
            : '<div class="net-hint" style="margin-top:8px">没有开放端口。</div>');
      } else if (tab === 'http') {
        const r = await fetch('/api/tools/http?url=' + encodeURIComponent(val.trim()));
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        const hdr = Object.entries(d.headers).map(([k, v]) => `<span class="k">${k}</span><span class="v">${v}</span>`).join('');
        out.innerHTML = netKv([['URL', d.url], ['状态', `<span class="${d.status < 400 ? 'net-ok' : 'net-err'}">${d.status} ${d.reason || ''}</span>`],
          ['标题', d.title || '—'], ['Server', d.server || '—'], ['X-Powered-By', d.powered_by || '—'], ['耗时', d.elapsed_ms + ' ms']])
          + '<div style="margin-top:10px"><div class="net-hint" style="margin-bottom:4px">响应头</div><div class="net-kv">' + hdr + '</div></div>';
      } else {
        const r = await fetch('/api/tools/cidr?cidr=' + encodeURIComponent(val.trim()));
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        out.innerHTML = netKv([['网段', d.cidr], ['掩码', d.netmask], ['反掩码', d.hostmask],
          ['前缀', '/' + d.prefixlen], ['地址总数', d.num_addresses], ['可用主机', d.usable_hosts],
          ['首个可用', d.first_usable || '—'], ['最后可用', d.last_usable || '—'],
          ['广播', d.broadcast || '—'], ['私有地址', d.is_private ? '是' : '否'],
          ['示例', d.sample.join(', ')]]);
      }
    } catch (e) {
      out.innerHTML = '<div class="net-err">' + (e && e.message ? e.message : String(e)) + '</div>';
    } finally {
      btn.disabled = false;
    }
  }

  function openNetTools(startTab) {
    let tab = startTab || 'dns';
    const el = document.createElement('div');
    el.className = 'modal net-modal';
    el.innerHTML = '<div class="modal-box net-box">'
      + '  <div class="modal-head"><span class="m4-title">网络工具</span>'
      + '    <button class="icon-btn net-close" title="关闭">✕</button></div>'
      + '  <div class="net-tabs">' + NET_TABS.map((t) => `<button class="net-tab" data-tab="${t.id}">${t.name}</button>`).join('') + '</div>'
      + '  <div class="net-body"><div class="net-pane"></div><div class="net-out"></div></div>'
      + '</div>';
    document.body.appendChild(el);

    const pane = el.querySelector('.net-pane');
    const render = () => {
      el.querySelectorAll('.net-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
      pane.innerHTML = netFormHtml(tab);
      el.querySelector('.net-out').innerHTML = '';
      const input = pane.querySelector('.net-in');
      pane.querySelector('.net-run').addEventListener('click', () => netRun(tab, pane.parentElement));
      if (input) {
        input.focus();
        input.addEventListener('keydown', (e) => { if (e.key === 'Enter') netRun(tab, pane.parentElement); });
      }
      el.querySelectorAll('.net-ports').forEach((pin) => {
        pin.addEventListener('keydown', (e) => { if (e.key === 'Enter') netRun(tab, pane.parentElement); });
      });
    };
    el.querySelectorAll('.net-tab').forEach((b) => b.addEventListener('click', () => { tab = b.dataset.tab; render(); }));
    el.addEventListener('click', (e) => { if (e.target === el || e.target.closest('.net-close')) el.remove(); });
    render();
  }

  function m4Modal(title, subtitle) {
    const el = document.createElement('div');
    el.className = 'modal m4-modal';
    el.innerHTML = ''
      + '<div class="modal-box m4-box">'
      + '  <div class="modal-head"><span class="m4-title"></span>'
      + '    <button class="icon-btn m4-close" title="关闭">✕</button></div>'
      + '  <div class="m4-sub"></div>'
      + '  <div class="m4-list"></div>'
      + '</div>';
    el.querySelector('.m4-title').textContent = title;
    el.querySelector('.m4-sub').textContent = subtitle || '';
    el.addEventListener('click', (e) => {
      if (e.target === el || e.target.closest('.m4-close')) el.remove();
    });
    document.body.appendChild(el);
    return el;
  }

  async function createSnapshot() {
    if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
    if (dirty) await saveTopology();
    const running = (topo.nodes || []).filter((n) => (n.runtime || {}).status === 'running').length;
    const name = await uiPrompt('快照名称（会把当前 ' + running + ' 个运行中的容器固化成镜像）',
      '快照 ' + new Date().toLocaleString(), { title: '新建快照' });
    if (name === null) return;
    showToast('正在创建快照…' + (running ? '（' + running + ' 个容器）' : ''));
    try {
      const snap = await api('/api/topologies/' + topo.id + '/snapshots', {
        method: 'POST', body: JSON.stringify({ name }),
      });
      const withImg = (snap.nodes || []).filter((n) => n.snapshot_image).length;
      showToast('快照已创建：' + snap.name + '（' + withImg + ' 个容器镜像）');
      logAction('创建快照 ' + snap.name);
    } catch (e) {
      showToast('创建快照失败：' + e.message);
    }
  }

  async function openSnapshotManager() {
    if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
    const el = m4Modal('快照管理', '恢复会用快照镜像重建当时的运行现场的容器');
    const list = el.querySelector('.m4-list');
    const esc = capEsc;

    async function reload() {
      list.innerHTML = '<div class="m4-empty">读取中…</div>';
      try {
        const res = await api('/api/topologies/' + topo.id + '/snapshots');
        const items = res.items || [];
        if (!items.length) {
          list.innerHTML = '<div class="m4-empty">还没有快照。用「更多 → 创建快照」先建一个。</div>';
          return;
        }
        list.innerHTML = items.map((it) => ''
          + '<div class="m4-row">'
          + '  <div class="m4-main">'
          + '    <div class="m4-name">' + esc(it.name) + '</div>'
          + '    <div class="m4-sub2">' + it.node_count + ' 个节点 · ' + it.with_image
          + ' 个带镜像 · ' + new Date(it.created_at).toLocaleString() + '</div>'
          + '  </div>'
          + '  <button class="btn-ghost" data-act="restore" data-id="' + it.id + '">恢复</button>'
          + '  <button class="btn-ghost danger" data-act="del" data-id="' + it.id + '">删除</button>'
          + '</div>').join('');
      } catch (e) {
        list.innerHTML = '<div class="m4-empty">读取失败：' + esc(e.message) + '</div>';
      }
    }

    list.addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const id = btn.dataset.id;
      if (btn.dataset.act === 'restore') {
        if (!(await uiConfirm('恢复这个快照会停掉并重建相关容器，继续？', { title: '恢复快照' }))) return;
        btn.disabled = true;
        btn.textContent = '恢复中…';
        try {
          const res = await api('/api/topologies/' + topo.id + '/snapshots/' + id + '/restore', { method: 'POST' });
          const ok = (res.restored || []).filter((r) => r.ok).length;
          showToast('已恢复 ' + ok + ' 个节点（点启动容器）');
          el.remove();
          topo = await api('/api/topologies/' + topo.id + '?sync=1');
          render();
        } catch (err) {
          showToast('恢复失败：' + err.message);
          btn.disabled = false;
          btn.textContent = '恢复';
        }
      }
      if (btn.dataset.act === 'del') {
        if (!(await uiConfirm('删除快照会一并删掉它的镜像，继续？', { title: '删除快照', danger: true, okText: '删除' }))) return;
        try {
          await api('/api/topologies/' + topo.id + '/snapshots/' + id, { method: 'DELETE' });
          showToast('快照已删除');
          reload();
        } catch (err) { showToast('删除失败：' + err.message); }
      }
    });

    reload();
  }

  async function saveAsTemplate() {
    if (!topo || !topo.id) { showToast('先打开一个拓扑'); return; }
    if (dirty) await saveTopology();
    const name = await uiPrompt('模板名称', (topo.name || '未命名拓扑') + ' 模板', { title: '另存为模板' });
    if (name === null) return;
    try {
      const tpl = await api('/api/topologies/' + topo.id + '/templates', {
        method: 'POST', body: JSON.stringify({ name }),
      });
      showToast('已存为模板：' + tpl.name + '（' + (tpl.nodes || []).length + ' 个节点）');
      logAction('存为模板 ' + tpl.name);
    } catch (e) {
      showToast('保存模板失败：' + e.message);
    }
  }

  async function openTemplateManager() {
    const el = m4Modal('我的模板', '从模板新建拓扑；模板只存结构，不含容器运行状态');
    const list = el.querySelector('.m4-list');
    const esc = capEsc;

    async function reload() {
      list.innerHTML = '<div class="m4-empty">读取中…</div>';
      try {
        const res = await api('/api/templates');
        const items = res.items || [];
        if (!items.length) {
          list.innerHTML = '<div class="m4-empty">还没有自定义模板。用「更多 → 存为我的模板」保存当前拓扑。</div>';
          return;
        }
        list.innerHTML = items.map((it) => ''
          + '<div class="m4-row">'
          + '  <div class="m4-main">'
          + '    <div class="m4-name">' + esc(it.name) + '</div>'
          + '    <div class="m4-sub2">' + it.node_count + ' 个节点 · ' + it.link_count + ' 条连线 · '
          + new Date(it.created_at).toLocaleString() + '</div>'
          + '  </div>'
          + '  <button class="btn-ghost" data-act="use" data-id="' + it.id + '" data-name="' + esc(it.name) + '">新建拓扑</button>'
          + '  <button class="btn-ghost danger" data-act="del" data-id="' + it.id + '">删除</button>'
          + '</div>').join('');
      } catch (e) {
        list.innerHTML = '<div class="m4-empty">读取失败：' + esc(e.message) + '</div>';
      }
    }

    list.addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-act]');
      if (!btn) return;
      const id = btn.dataset.id;
      if (btn.dataset.act === 'use') {
        try {
          const created = await api('/api/topologies/from-template/' + id, {
            method: 'POST', body: JSON.stringify({ name: (btn.dataset.name || '模板') + ' · 新建' }),
          });
          el.remove();
          await loadTopology(created.id);
          refreshTopoList();
          showToast('已从模板创建拓扑：' + created.name);
        } catch (err) { showToast('创建失败：' + err.message); }
      }
      if (btn.dataset.act === 'del') {
        if (!(await uiConfirm('删除这个模板？', { title: '删除模板', danger: true, okText: '删除' }))) return;
        try {
          await api('/api/templates/' + id, { method: 'DELETE' });
          showToast('模板已删除');
          reload();
        } catch (err) { showToast('删除失败：' + err.message); }
      }
    });

    reload();
  }

  const ANSI_FG = {
    30: '#3b4252', 31: '#fb7185', 32: '#34d399', 33: '#fbbf24',
    34: '#60a5fa', 35: '#c084fc', 36: '#22d3ee', 37: '#e2e8f0',
    90: '#64748b', 91: '#fda4af', 92: '#6ee7b7', 93: '#fcd34d',
    94: '#93c5fd', 95: '#d8b4fe', 96: '#67e8f9', 97: '#f8fafc',
  };

  // 把带 ANSI 转义的控制台输出转成 HTML（保留基本颜色/粗体，其余序列丢弃）
  function ansiToHtml(text) {
    const esc = String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    let html = '';
    let style = { color: null, bold: false, dim: false };
    const parts = esc.split(/(\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07]*\x07)/);
    for (const part of parts) {
      if (!part) continue;
      if (part.startsWith('\x1b[')) {
        const m = part.match(/^\x1b\[([0-9;]*)m$/);
        if (!m) continue;                                  // 光标/清屏等序列直接丢掉
        const codes = (m[1] || '0').split(';').map((c) => Number(c || 0));
        for (const c of codes) {
          if (c === 0) style = { color: null, bold: false, dim: false };
          else if (c === 1) style.bold = true;
          else if (c === 2) style.dim = true;
          else if (c === 22) { style.bold = false; style.dim = false; }
          else if (c === 39) style.color = null;
          else if (ANSI_FG[c]) style.color = ANSI_FG[c];
        }
        continue;
      }
      if (part.startsWith('\x1b]')) continue;             // OSC 序列
      if (!style.color && !style.bold && !style.dim) { html += part; continue; }
      const css = (style.color ? 'color:' + style.color + ';' : '')
        + (style.bold ? 'font-weight:700;' : '')
        + (style.dim ? 'opacity:.72;' : '');
      html += '<span style="' + css + '">' + part + '</span>';
    }
    return html;
  }

  // ---------- 桌面终端浮窗：noVNC RFB 直连 canvas（后端 WS 桥） ----------
  const vncWins = {};
  const vncState = {};   // nodeId -> {rfb, el}

  function waitRfbReady(timeout = 6000) {
    if (window.RFB) return Promise.resolve(true);
    return new Promise((resolve) => {
      const t = setTimeout(() => resolve(false), timeout);
      window.addEventListener('novnc-ready', () => { clearTimeout(t); resolve(true); }, { once: true });
    });
  }

  async function openVncWindow(nodeId) {
    if (!topo || !topo.id) return;
    const node = nodeOf(nodeId);
    if (!node) return;
    const rt = node.runtime || {};
    // VMware 引擎的桌面走 RDP→VNC 桥（后端把 vnc_addr 换成桥的 x11vnc），
    // 和 QEMU 同一条 noVNC 画布链路；桥没就绪时给出明确提示
    if (rt.engine === 'vmware') {
      try {
        const r = await fetch(`/api/topologies/${topo.id}/nodes/${nodeId}/desktop-open`, { method: 'POST' });
        const d = await r.json().catch(() => ({}));
        if (!d.ok) {
          showToast('桌面暂不可用：' + (d.msg || 'RDP 桥还没就绪'), 6000);
          return;
        }
      } catch (e) {
        showToast('桌面暂不可用：' + e.message, 6000);
        return;
      }
    }
    const old = vncWins[nodeId];
    if (old && old.el.isConnected) {
      old.el.classList.remove('hidden');
      raiseWin(old.el);
      return;
    }

    const el = document.createElement('div');
    el.className = 'vnc-win';
    el.innerHTML = ''
      + '<div class="vnc-head">'
      + '  <span class="vnc-ico">🖥</span>'
      + '  <span class="vnc-title"></span>'
      + '  <span class="vnc-pill">连接中…</span>'
      + '  <span class="fc-spacer"></span>'
      + '  <button class="fc-btn vnc-adapt" title="适应窗口（缩放画面）">⤢</button>'
      + '  <button class="fc-btn vnc-cad" title="发送 Ctrl+Alt+Del">⌨</button>'
      + '  <button class="fc-btn vnc-clip" title="把本机剪贴板发到桌面">📋</button>'
      + '  <button class="fc-btn vnc-reload" title="重新连接">⟳</button>'
      + '  <button class="fc-btn vnc-max" title="最大化">□</button>'
      + '  <button class="fc-btn fc-close" title="关闭窗口">×</button>'
      + '</div>'
      + '<div class="vnc-body">'
      + '  <div class="vnc-canvas"></div>'
      + '  <div class="vnc-wait">正在连接桌面…</div>'
      + '</div>'
      + '<div class="fc-resize"></div>';
    $('console-layer').appendChild(el);
    raiseWin(el);
    el.style.left = Math.max(12, window.innerWidth - 900) + 'px';
    el.style.top = Math.max(64, window.innerHeight - 600) + 'px';

    const titleEl = el.querySelector('.vnc-title');
    const pill = el.querySelector('.vnc-pill');
    const wait = el.querySelector('.vnc-wait');
    const screenBox = el.querySelector('.vnc-canvas');   // noVNC 会自己在这个容器里建 canvas
    titleEl.textContent = '桌面 · ' + (node.label || node.type);

    const ok = await waitRfbReady();
    if (!ok) {
      pill.textContent = '不可用';
      pill.className = 'vnc-pill bad';
      wait.textContent = 'noVNC 客户端没加载成功（检查 /novnc/boot.js）';
      vncWins[nodeId] = { el: el };
      return;
    }

    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    // 后端 router 挂在 /api 下，WS 端点也跟着带前缀
    const wsUrl = proto + location.host + '/api/ws/vnc/' + topo.id + '/' + nodeId;

    // VMware 引擎的 VNC 带密码（RFB security type 2），容器里的 x11vnc 是空密码
    let vncPassword = '';
    try {
      const vr = await fetch(`/api/topologies/${topo.id}/nodes/${nodeId}/vnc`);
      if (vr.ok) {
        const vd = await vr.json();
        vncPassword = vd.password || '';
      }
    } catch (e) { /* 拿不到就当空密码 */ }

    let rfb = null;
    function connect() {
      try {
        rfb = new window.RFB(screenBox, wsUrl, { shared: true, credentials: { password: vncPassword } });
      } catch (e) {
        pill.textContent = '连接失败';
        pill.className = 'vnc-pill bad';
        wait.style.display = 'block';
        wait.textContent = e.message;
        return;
      }
      rfb.scaleViewport = true;      // 默认适应窗口
      rfb.resizeSession = false;
      rfb.background = 'rgba(4, 16, 12, 1)';

      rfb.addEventListener('connect', () => {
        wait.style.display = 'none';
        pill.textContent = '已连接';
        pill.className = 'vnc-pill live';
        logAction('桌面已连接：' + (node.label || node.type));
      });
      rfb.addEventListener('disconnect', (e) => {
        pill.textContent = '已断开';
        pill.className = 'vnc-pill bad';
        wait.style.display = 'block';
        wait.textContent = '连接断开' + (e.detail && e.detail.clean === false ? '（异常）' : '') + '，点 ⟳ 重连';
      });
      rfb.addEventListener('desktopname', (ev) => {
        if (ev.detail && ev.detail.name) titleEl.textContent = '桌面 · ' + ev.detail.name;
      });
    }

    connect();
    vncState[nodeId] = { get rfb() { return rfb; }, el: el };

    el.querySelector('.vnc-reload').addEventListener('click', () => {
      try { if (rfb) rfb.disconnect(); } catch (e) { /* 忽略 */ }
      wait.style.display = 'block';
      wait.textContent = '重新连接中…';
      pill.textContent = '连接中…';
      pill.className = 'vnc-pill';
      setTimeout(connect, 200);
    });
    el.querySelector('.vnc-adapt').addEventListener('click', () => {
      if (!rfb) return;
      rfb.scaleViewport = !rfb.scaleViewport;
      showToast(rfb.scaleViewport ? '画面已适应窗口' : '画面改为原始分辨率（拖窗口看滚动条）');
      el.querySelector('.vnc-adapt').classList.toggle('on', !!rfb.scaleViewport);
    });
    el.querySelector('.vnc-cad').addEventListener('click', () => {
      if (rfb) { rfb.sendCtrlAltDel(); showToast('已发送 Ctrl+Alt+Del'); }
    });
    el.querySelector('.vnc-clip').addEventListener('click', async () => {
      if (!rfb) return;
      try {
        const text = await navigator.clipboard.readText();
        rfb.clipboardPasteFrom(text);
        showToast('已把剪贴板内容发送到桌面（' + text.length + ' 字符）');
      } catch (e) {
        showToast('读不到剪贴板：' + e.message);
      }
    });
    el.querySelector('.vnc-max').addEventListener('click', () => {
      el.classList.toggle('max');
      el.querySelector('.vnc-max').textContent = el.classList.contains('max') ? '❐' : '□';
    });
    el.querySelector('.fc-close').addEventListener('click', () => {
      try { if (rfb) rfb.disconnect(); } catch (e) { /* 忽略 */ }
      el.remove();
      delete vncWins[nodeId];
      delete vncState[nodeId];
    });

    el.addEventListener('pointerdown', () => raiseWin(el), true);
    const bar = el.querySelector('.vnc-head');
    let mv = null;
    bar.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button')) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      mv = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      raiseWin(el);
    });
    document.addEventListener('pointermove', (e) => {
      if (!mv) return;
      el.style.left = Math.min(window.innerWidth - 150, Math.max(0, e.clientX - mv.dx)) + 'px';
      el.style.top = Math.min(window.innerHeight - 40, Math.max(0, e.clientY - mv.dy)) + 'px';
    });
    document.addEventListener('pointerup', () => { mv = null; });

    // 右下角拖拽改尺寸（noVNC 会自动按窗口大小缩放画面）
    const rz = el.querySelector('.fc-resize');
    let sizeDrag = null;
    rz.addEventListener('pointerdown', (e) => {
      e.stopPropagation();
      e.preventDefault();
      const r = el.getBoundingClientRect();
      sizeDrag = { x: e.clientX, y: e.clientY, w: r.width, h: r.height };
      el.classList.remove('max');
      el.querySelector('.vnc-max').textContent = '□';
    });
    document.addEventListener('pointermove', (e) => {
      if (!sizeDrag) return;
      el.style.width = Math.max(420, sizeDrag.w + (e.clientX - sizeDrag.x)) + 'px';
      el.style.height = Math.max(300, sizeDrag.h + (e.clientY - sizeDrag.y)) + 'px';
    });
    document.addEventListener('pointerup', () => { sizeDrag = null; });

    vncWins[nodeId] = { el: el };
  }


  let capWin = null;

  function capEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function openCaptureWindow(linkId) {
    if (!topo || !topo.id) return;
    const link = topo.links.find((l) => l.id === linkId);
    if (!link) return;
    if (capWin) { clearInterval(capWin.timer); capWin.el.remove(); capWin = null; }

    const na = topo.nodes.find((n) => n.id === link.source) || {};
    const nb = topo.nodes.find((n) => n.id === link.target) || {};
    const title = (na.label || '?') + '  ⇄  ' + (nb.label || '?');

    const el = document.createElement('div');
    el.className = 'cap-win';
    el.innerHTML =
      '<div class="cap-head">'
      + '  <span class="cap-ico">🦈</span>'
      + `  <span class="cap-title">${escapeHtml(title)}</span>`
      + '  <span class="cap-pill">—</span>'
      + '  <span class="fc-spacer"></span>'
      + '  <button class="fc-btn cap-max" title="最大化">□</button>'
      + '  <button class="fc-btn fc-close" title="关闭">×</button>'
      + '</div>'
      + '<div class="cap-bar">'
      + '  <span class="cap-lbl">过滤</span>'
      + '  <input class="cap-filter" placeholder="BPF 过滤：tcp port 80 / host 10.66.58.2 / icmp / udp">'
      + '  <button class="cap-apply">应用</button>'
      + '</div>'
      + '<div class="cap-bar">'
      + '  <button class="cap-btn cap-toggle">▶ 开始抓包</button>'
      + '  <button class="cap-btn cap-dl">⤓ 下载 pcap</button>'
      + '  <button class="cap-btn cap-clear">🗑 清空</button>'
      + '  <button class="cap-btn cap-ws">📂 用 Wireshark 打开</button>'
      + '</div>'
      + '<div class="cap-status"><span class="cap-state">未抓包</span><span class="cap-file">—</span></div>'
      + '<div class="cap-body">'
      + '  <div class="cap-list-wrap">'
      + '    <table class="cap-table"><thead><tr>'
      + '      <th>No.</th><th>时间</th><th>协议</th><th>源</th><th>目的</th><th>长度</th><th>信息</th>'
      + '    </tr></thead><tbody></tbody></table>'
      + '  </div>'
      + '  <div class="cap-split hidden" title="拖动调整详情宽度"></div>'
      + '  <div class="cap-detail hidden">'
      + '    <div class="cap-detail-head"><span class="cap-detail-title">包详情</span>'
      + '      <button class="cap-detail-close" title="收起">✕</button></div>'
      + '    <div class="cap-detail-body">'
      + '      <div class="cap-layers"></div>'
      + '      <div class="cap-hex-wrap"><div class="cap-hex-title">十六进制</div><pre class="cap-hex"></pre></div>'
      + '    </div>'
      + '  </div>'
      + '</div>'
      + '<div class="fc-resize"></div>';
    $('console-layer').appendChild(el);
    raiseWin(el);
    el.style.left = Math.max(12, window.innerWidth - 980) + 'px';
    el.style.top = Math.max(60, window.innerHeight - 640) + 'px';
    el.style.width = 'min(940px, 94vw)';
    el.style.height = 'min(620px, 84vh)';

    const pill = el.querySelector('.cap-pill');
    const stateEl = el.querySelector('.cap-state');
    const fileEl = el.querySelector('.cap-file');
    const tbody = el.querySelector('tbody');
    const detail = el.querySelector('.cap-detail');
    const layersBox = el.querySelector('.cap-layers');
    const hexBox = el.querySelector('.cap-hex');
    const toggleBtn = el.querySelector('.cap-toggle');
    const filterEl = el.querySelector('.cap-filter');

    let running = false;
    let bpf = '';
    let lastRows = [];
    let selectedNo = 0;

    // ---- 拖动 / 缩放 ----
    const bar = el.querySelector('.cap-head');
    let mv = null;
    bar.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button')) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      mv = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      raiseWin(el);
    });
    document.addEventListener('pointermove', (e) => {
      if (!mv) return;
      el.style.left = Math.min(window.innerWidth - 140, Math.max(0, e.clientX - mv.dx)) + 'px';
      el.style.top = Math.min(window.innerHeight - 40, Math.max(0, e.clientY - mv.dy)) + 'px';
    });
    document.addEventListener('pointerup', () => { mv = null; });

    // 点窗口任何地方都要抬到最上层——只认标题栏的话，
    // 点表格/详情时窗口还在别人底下，看着像是点不动
    el.addEventListener('pointerdown', () => raiseWin(el), true);

    // 右下角拖拽改窗口尺寸（表格/详情靠 flex 自动重排）
    const capRz = el.querySelector('.fc-resize');
    let capSz = null;
    if (capRz) {
      capRz.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (el.classList.contains('max')) return;   // 最大化状态下拖角落先不处理
        const r = el.getBoundingClientRect();
        capSz = { x: e.clientX, y: e.clientY, w: r.width, h: r.height };
        raiseWin(el);
        capRz.setPointerCapture(e.pointerId);
      });
      document.addEventListener('pointermove', (e) => {
        if (!capSz) return;
        el.style.width = Math.max(520, capSz.w + (e.clientX - capSz.x)) + 'px';
        el.style.height = Math.max(320, capSz.h + (e.clientY - capSz.y)) + 'px';
      });
      document.addEventListener('pointerup', () => { capSz = null; });
    }

    // 列表 / 详情之间的分隔条：拖动改详情宽度
    const splitEl = el.querySelector('.cap-split');
    let capSplit = null;
    if (splitEl) {
      splitEl.addEventListener('pointerdown', (e) => {
        e.stopPropagation();
        e.preventDefault();
        const r = detail.getBoundingClientRect();
        capSplit = { x: e.clientX, w: r.width };
        splitEl.classList.add('dragging');
        splitEl.setPointerCapture(e.pointerId);
      });
      document.addEventListener('pointermove', (e) => {
        if (!capSplit) return;
        const bodyW = el.querySelector('.cap-body').getBoundingClientRect().width;
        let w = capSplit.w - (e.clientX - capSplit.x);
        w = Math.max(220, Math.min(w, bodyW - 200));   // 两边都留出至少 200px
        detail.style.width = w + 'px';
        detail.style.minWidth = '0';
      });
      document.addEventListener('pointerup', () => {
        if (capSplit) { capSplit = null; splitEl.classList.remove('dragging'); }
      });
    }

    const rz = el.querySelector('.fc-resize');
    let sizeDrag = null;
    rz.addEventListener('pointerdown', (e) => {
      e.stopPropagation(); e.preventDefault();
      const r = el.getBoundingClientRect();
      sizeDrag = { x: e.clientX, y: e.clientY, w: r.width, h: r.height };
      el.classList.remove('max');
      el.querySelector('.cap-max').textContent = '□';
    });
    document.addEventListener('pointermove', (e) => {
      if (!sizeDrag) return;
      el.style.width = Math.max(520, sizeDrag.w + (e.clientX - sizeDrag.x)) + 'px';
      el.style.height = Math.max(320, sizeDrag.h + (e.clientY - sizeDrag.y)) + 'px';
    });
    document.addEventListener('pointerup', () => { sizeDrag = null; });

    el.querySelector('.fc-close').addEventListener('click', () => {
      clearInterval(capWin.timer); el.remove(); capWin = null;
    });
    el.querySelector('.cap-max').addEventListener('click', () => {
      const on = el.classList.toggle('max');
      if (on) {
        el.style.left = '8px'; el.style.top = '56px';
        el.style.width = (window.innerWidth - 16) + 'px';
        el.style.height = (window.innerHeight - 64) + 'px';
        el.querySelector('.cap-max').textContent = '❐';
      } else {
        el.style.width = 'min(940px, 94vw)'; el.style.height = 'min(620px, 84vh)';
        el.querySelector('.cap-max').textContent = '□';
      }
    });

    // ---- 数据 ----
    function rowHtml(p) {
      const src = p.sport ? `${p.src}:${p.sport}` : p.src;
      const dst = p.dport ? `${p.dst}:${p.dport}` : p.dst;
      const cls = p.no === selectedNo ? ' class="sel"' : '';
      return `<tr data-no="${p.no}"${cls}>`
        + `<td>${p.no}</td><td>${p.time || ''}</td><td>${p.proto || ''}</td>`
        + `<td>${escapeHtml(src || '')}</td><td>${escapeHtml(dst || '')}</td>`
        + `<td>${p.len || ''}</td><td class="cap-info">${escapeHtml(p.info || '')}</td></tr>`;
    }

    function renderRows(rows) {
      lastRows = rows;
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="cap-empty">还没有抓到包</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(rowHtml).join('');
      tbody.querySelectorAll('tr[data-no]').forEach((tr) => {
        tr.addEventListener('click', () => {
          selectedNo = Number(tr.dataset.no);
          tbody.querySelectorAll('tr').forEach((x) => x.classList.remove('sel'));
          tr.classList.add('sel');
        });
        tr.addEventListener('dblclick', () => openDetail(Number(tr.dataset.no)));
      });
    }

    async function openDetail(no) {
      detail.classList.remove('hidden');
      el.querySelector('.cap-split').classList.remove('hidden');
      layersBox.innerHTML = '<div class="cap-hint">读取中…</div>';
      hexBox.textContent = '';
      try {
        const r = await fetch(`/api/topologies/${topo.id}/links/${linkId}/capture/packet/${no}`);
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        el.querySelector('.cap-detail-title').textContent = '包 #' + d.no + ' · ' + (d.raw_len || 0) + ' 字节';
        layersBox.innerHTML = d.layers.map((L) => '<div class="cap-layer">'
          + '<div class="cap-layer-name">' + escapeHtml(L.name) + '</div>'
          + '<div class="cap-layer-fields">'
          + L.fields.map(([k, v]) => `<div class="cap-f"><span class="cap-fk">${escapeHtml(k)}</span>`
              + `<span class="cap-fv">${escapeHtml(String(v))}</span></div>`).join('')
          + '</div></div>').join('');
        hexBox.textContent = d.hex || '(空)';
      } catch (e) {
        layersBox.innerHTML = '<div class="cap-err">' + escapeHtml(e.message) + '</div>';
      }
    }

    el.querySelector('.cap-detail-close').addEventListener('click', () => {
      detail.classList.add('hidden');
      el.querySelector('.cap-split').classList.add('hidden');
    });

    function updateToggle(on) {
      running = on;
      toggleBtn.textContent = on ? '■ 停止抓包' : '▶ 开始抓包';
      toggleBtn.classList.toggle('on', on);
      stateEl.textContent = on ? '抓包中' : '已停止';
      stateEl.className = 'cap-state' + (on ? ' on' : '');
      pill.textContent = on ? '抓包中' : '已停止';
      pill.className = 'cap-pill' + (on ? ' on' : '');
    }

    async function poll() {
      try {
        const q = bpf ? '?bpf=' + encodeURIComponent(bpf) : '';
        const r = await fetch(`/api/topologies/${topo.id}/links/${linkId}/capture${q}`);
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        updateToggle(!!d.running);
        const kb = ((d.bytes || 0) / 1024).toFixed(1);
        const fname = (d.file || '').split('/').pop() || '—';
        fileEl.textContent = `${d.packets || 0} 包 · ${kb} KB · ${fname}`;
        renderRows(d.packets_detail || []);
      } catch (e) {
        // 静默：轮询失败不刷屏
      }
    }

    toggleBtn.addEventListener('click', async () => {
      toggleBtn.disabled = true;
      try {
        const path = running ? 'stop' : 'start';
        const r = await fetch(`/api/topologies/${topo.id}/links/${linkId}/capture/${path}`, { method: 'POST' });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        updateToggle(!running);
        showToast(running ? '已开始抓包' : '已停止抓包');
        await poll();
      } catch (e) {
        showToast('操作失败：' + e.message, 5000);
      } finally { toggleBtn.disabled = false; }
    });

    el.querySelector('.cap-apply').addEventListener('click', () => { bpf = filterEl.value.trim(); poll(); });
    filterEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') { bpf = filterEl.value.trim(); poll(); } });

    el.querySelector('.cap-dl').addEventListener('click', () => {
      window.open(`/api/topologies/${topo.id}/links/${linkId}/capture/pcap`, '_blank');
    });

    el.querySelector('.cap-clear').addEventListener('click', async () => {
      if (!(await uiConfirm('清空已经抓到的数据包？', { title: '清空抓包', danger: true, okText: '清空' }))) return;
      try {
        const r = await fetch(`/api/topologies/${topo.id}/links/${linkId}/capture/clear`, { method: 'POST' });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        showToast('已清空');
        detail.classList.add('hidden');
        el.querySelector('.cap-split').classList.add('hidden');
        await poll();
      } catch (e) { showToast('清空失败：' + e.message, 5000); }
    });

    el.querySelector('.cap-ws').addEventListener('click', async () => {
      try {
        const r = await fetch(`/api/topologies/${topo.id}/links/${linkId}/capture/open-wireshark`, { method: 'POST' });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
        showToast('已用 Wireshark 打开：' + d.path, 5000);
      } catch (e) { showToast('打开失败：' + e.message, 6000); }
    });

    capWin = { el: el, linkId: linkId, timer: null };
    capWin.timer = setInterval(poll, 1800);
    poll();
  }

  canvas.addEventListener('mousedown', (e) => {
    if (e.button === 1) e.preventDefault();
  });
  canvas.addEventListener('pointermove', (e) => {
    if (annoDraw) { updateAnnoDraw(e); return; }
    if (pan) {
      zoom.tx = pan.tx + (e.clientX - pan.x);
      zoom.ty = pan.ty + (e.clientY - pan.y);
      applyZoom();
      return;
    }
    if (linkDrag) {
      const p = svgPoint(e);
      linkDrag.x2 = p.x;
      linkDrag.y2 = p.y;
      render();
      return;
    }
    if (drag && topo) {
      const p = svgPoint(e);
      const node = topo.nodes.find((n) => n.id === drag.nodeId);
      if (!node) return;
      drag.moved = true;
      let nx = p.x - drag.dx, ny = p.y - drag.dy;
      if (e.altKey) {          // 默认自由拖动；按住 Alt 才吸附 10px 网格
        nx = Math.round(nx / 10) * 10;
        ny = Math.round(ny / 10) * 10;
      }
      node.x = Math.round(nx);
      node.y = Math.round(ny);
      if (drag.group) {
        const ddx = node.x - drag.orig.x, ddy = node.y - drag.orig.y;
        drag.group.forEach((g) => { g.node.x = g.x + ddx; g.node.y = g.y + ddy; });
      }
      // 对齐辅助线：其它节点中心 4px 内出现虚线
      guideX = guideY = null;
      topo.nodes.forEach((o) => {
        if (o.id === node.id) return;
        if (Math.abs((o.x + NODE_W / 2) - (node.x + NODE_W / 2)) < 6) guideX = o.x + NODE_W / 2;
        if (Math.abs((o.y + NODE_H / 2) - (node.y + NODE_H / 2)) < 6) guideY = o.y + NODE_H / 2;
      });
      render();
      return;
    }
    if (marquee) {
      const p = svgPoint(e);
      marquee.x2 = p.x;
      marquee.y2 = p.y;
      render();
      return;
    }
    if (dragAnno) {
      const p = svgPoint(e);
      const a = annotations.find((x) => x.id === dragAnno.id);
      if (!a) return;
      a.x = Math.round(p.x - dragAnno.dx);
      a.y = Math.round(p.y - dragAnno.dy);
      render();
    }
  });
  function finishPointer() {
    if (annoDraw) { finishAnnoDraw(); return; }
    if (pan) {
      pan = null;
      canvas.style.cursor = '';
      return;
    }
    if (linkDrag) { finishLinkDrag(); return; }
    if (drag) {
      const moved = drag.moved;
      const id = drag.nodeId;
      drag = null;
      guideX = guideY = null;
      if (moved) markDirty();
      render();
      if (!moved) openInspector(id);   // 只点击（没拖）才开右侧栏
    }
    if (dragAnno) { dragAnno = null; }
    if (marquee) {
      const m = marquee;
      marquee = null;
      const x1 = Math.min(m.x1, m.x2), y1 = Math.min(m.y1, m.y2);
      const x2 = Math.max(m.x1, m.x2), y2 = Math.max(m.y1, m.y2);
      multiSel = new Set();
      if (topo && (x2 - x1 > 6 || y2 - y1 > 6)) {
        topo.nodes.forEach((n) => {
          if (n.x < x2 && n.x + NODE_W > x1 && n.y < y2 && n.y + NODE_H > y1) multiSel.add(n.id);
        });
        if (multiSel.size === 1) selected = { kind: 'node', id: [...multiSel][0] };
        if (multiSel.size) setStatus('已框选 ' + multiSel.size + ' 个节点，Delete 删除 / 拖动任一节点可整体移动');
      }
      render();
    }
  }
  canvas.addEventListener('pointerup', finishPointer);
  document.addEventListener('pointerup', finishPointer);
  window.addEventListener('pointerup', finishPointer);
  canvas.addEventListener('pointercancel', finishPointer);
  canvas.addEventListener('pointerdown', (e) => {
    if (e.button === 2) {
      // 右键：先看有没有点在标注上。不依赖 contextmenu 事件——
      // 实测（Xwayland + CDP）contextmenu 的 target 常常是 svg 而不是标注元素
      const hitEl = document.elementFromPoint(e.clientX, e.clientY);
      const annoEl = hitEl && hitEl.closest ? hitEl.closest('.anno') : null;
      if (annoEl) {
        e.preventDefault();
        e.stopPropagation();
        openAnnoMenu(annoEl.getAttribute('data-id'), e);
        return;
      }
      return;   // 其它情况交给 contextmenu（画布/节点/连线各有处理）
    }
    if (e.button === 1) {         // 中键：平移画布
      e.preventDefault();
      pan = { x: e.clientX, y: e.clientY, tx: zoom.tx, ty: zoom.ty };
      try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
      canvas.style.cursor = 'grabbing';
      return;
    }
    const cm = $('canvas-menu');
    if (cm) cm.classList.add('hidden');
    setInspectorOpen(false);
    inspectorId = null;
    if (linkMode) return;
    // 标注绘制模式：在画布任意位置按下就开始画（文字是点一下）
    if (annoTool && e.button === 0) {
      e.preventDefault();
      if (startAnnoDraw(e)) return;
    }
    selected = null;
    multiSel = new Set();
    const p = svgPoint(e);
    marquee = { x1: p.x, y1: p.y, x2: p.x, y2: p.y };
    try { canvas.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
    render();
  });
  document.addEventListener('keydown', (e) => {
    const inField = document.activeElement && (document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'TEXTAREA');
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a' && !inField) {
      if (!topo) return;
      e.preventDefault();
      multiSel = new Set(topo.nodes.map((n) => n.id));
      selected = null;
      setStatus('已全选 ' + multiSel.size + ' 个节点');
      render();
      return;
    }
    if (e.key === 'Delete' || e.key === 'Backspace') {
      if (document.activeElement && (document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'TEXTAREA')) return;
      deleteSelected();
    }
    if (e.key === 'Escape') { setLinkMode(false); selected = null; hideCtxMenu(); closeAllOverlays(); render(); }
  });

  function addLink(source, target) {
    if (!topo) return;
    const dup = topo.links.some((l) =>
      (l.source === source && l.target === target) ||
      (l.source === target && l.target === source));
    if (dup) { showToast('这两个节点之间已有连线'); linkSourceId = null; render(); return; }
    topo.links.push({ id: uid(), source, target });
    markDirty();
    render();
    // 拉完线立刻落盘：后端按新连线插线（真插网卡），只改本地数组的话
    // 容器网卡根本不会接上，ping 照样不通
    saveTopology()
      .then(() => showToast('已连线，两端网卡已接上（真实二层互通）'))
      .catch(() => showToast('连线只存在本地，保存失败了'));
  }

  function deleteSelected() {
    if (!topo) return;
    if (multiSel.size) {
      const ids = [...multiSel];
      multiSel = new Set();
      ids.forEach((id) => { removeNode(id); });
      showToast('已删除 ' + ids.length + ' 个节点');
      return;
    }
    if (!selected) return;
    if (selected.kind === 'node') {
      removeNode(selected.id);
      return;
    } else if (selected.kind === 'link') {
      topo.links = topo.links.filter((l) => l.id !== selected.id);
      setTimeout(() => { saveTopology().catch(() => {}); }, 0);   // 白名单要跟着收回
    } else if (selected.kind === 'anno') {
      annotations = annotations.filter((a) => a.id !== selected.id);
    }
    selected = null;
    markDirty();
    render();
  }

  function setLinkMode(on) {
    linkMode = on;
    linkSourceId = null;
    $('btn-link-mode').classList.toggle('active', on);
    $('btn-link-mode').textContent = on ? '⤡ 连线中…' : '⤡ 连线';
    canvas.classList.toggle('linking', on);
  }

  // ---------- 标注（仅前端本地，不保存到后端） ----------
  // 交互：点按钮进入"绘制模式"（按钮高亮、光标变十字），然后在画布上自己拖出位置；
  // 文字是点一下出输入框。不再"点按钮就在中间生成一个再挪"。
  let annoTool = null;      // 'text' | 'dashed' | 'solid' | 'circle' | null
  let annoDraw = null;      // 正在拖的临时框 {kind, x0,y0,x1,y1}

  const ANNO_LABEL = { text: '文字', dashed: '虚线框', solid: '实线框', circle: '圆形' };

  function setAnnoTool(t) {
    annoTool = (annoTool === t) ? null : t;
    document.querySelectorAll('[data-anno]').forEach((b) => {
      b.classList.toggle('active', b.dataset.anno === annoTool);
    });
    canvas.style.cursor = annoTool ? 'crosshair' : '';
    canvas.classList.toggle('anno-draw', !!annoTool);
    // 点完按钮浏览器会给它 focus 高亮，跟"工具已取消"的视觉冲突，主动 blur
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    if (annoTool) {
      showToast(annoTool === 'text'
        ? '点一下画布，就会出现文字输入框（Esc 取消）'
        : ('在画布上按住并拖出' + ANNO_LABEL[annoTool] + '（Esc 取消）'), 4500);
    }
  }

  function startAnnoDraw(ev) {
    if (!topo) { showToast('先新建或打开一个拓扑'); setAnnoTool(null); return true; }
    const p = svgPoint(ev);

    if (annoTool === 'text') {
      // 文字：点哪就在哪出输入框
      const a = { id: uid(), kind: 'text', x: Math.round(p.x), y: Math.round(p.y - 8),
        w: 160, h: 24, text: '' };
      openAnnoTextEditor(a, true);
      setAnnoTool(null);
      return true;
    }
    annoDraw = { kind: annoTool, x0: p.x, y0: p.y, x1: p.x, y1: p.y };
    try { canvas.setPointerCapture(ev.pointerId); } catch (err) { /* 忽略 */ }
    return true;
  }

  function updateAnnoDraw(ev) {
    if (!annoDraw) return;
    const p = svgPoint(ev);
    annoDraw.x1 = p.x;
    annoDraw.y1 = p.y;
    renderAnnoPreview();
  }

  function finishAnnoDraw() {
    if (!annoDraw) return;
    const { kind, x0, y0, x1, y1 } = annoDraw;
    const x = Math.round(Math.min(x0, x1)), y = Math.round(Math.min(y0, y1));
    const w = Math.round(Math.abs(x1 - x0)), h = Math.round(Math.abs(y1 - y0));
    annoDraw = null;
    if (w < 16 || h < 16) {       // 拖太小当误触
      renderAnnoPreview();
      showToast('拖太小了，再拖一次');
      return;
    }
    annotations.push({ id: uid(), kind, x, y, w, h, text: '' });
    selected = { kind: 'anno', id: annotations[annotations.length - 1].id };
    setAnnoTool(null);
    render();
  }

  function renderAnnoPreview() {
    const old = annoLayer.querySelector('.anno-preview');
    if (old) old.remove();
    if (!annoDraw) return;
    const { kind, x0, y0, x1, y1 } = annoDraw;
    const x = Math.min(x0, x1), y = Math.min(y0, y1);
    const w = Math.abs(x1 - x0), h = Math.abs(y1 - y0);
    let shape;
    if (kind === 'circle') {
      shape = el('ellipse', { cx: x + w / 2, cy: y + h / 2, rx: w / 2, ry: h / 2 });
    } else {
      shape = el('rect', { x: x, y: y, width: w, height: h, rx: 6 });
    }
    shape.setAttribute('fill', 'rgba(34,211,238,.08)');
    shape.setAttribute('stroke', '#22d3ee');
    shape.setAttribute('stroke-width', '1.5');
    if (kind === 'dashed') shape.setAttribute('stroke-dasharray', '6 4');
    shape.setAttribute('class', 'anno-preview');
    shape.setAttribute('pointer-events', 'none');
    annoLayer.appendChild(shape);
  }

  /// 文字标注的原位输入框（点在画布上就直接打字，回车提交）
  function openAnnoTextEditor(a, isNew) {
    const g = el('g', { 'class': 'anno-text-editor' });
    const fo = document.createElementNS('http://www.w3.org/2000/svg', 'foreignObject');
    fo.setAttribute('x', String(a.x));
    fo.setAttribute('y', String(a.y - 4));
    fo.setAttribute('width', '260');
    fo.setAttribute('height', '40');
    const box = document.createElement('div');
    box.setAttribute('xmlns', 'http://www.w3.org/1999/xhtml');
    const input = document.createElement('input');
    input.className = 'anno-input';
    input.value = a.text || '';
    input.placeholder = '输入文字，回车确认';
    box.appendChild(input);
    fo.appendChild(box);
    g.appendChild(fo);
    annoLayer.appendChild(g);

    const commit = (keep) => {
      const v = input.value.trim();
      g.remove();
      if (!keep) { render(); return; }
      if (!v) {
        if (isNew) { render(); return; }   // 新建但空 → 丢掉
        render();
        return;
      }
      a.text = v;
      if (!annotations.some((x) => x.id === a.id)) annotations.push(a);
      selected = { kind: 'anno', id: a.id };
      setAnnoTool(null);
      render();
    };
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') { e.preventDefault(); commit(true); }
      if (e.key === 'Escape') { e.preventDefault(); commit(false); }
    });
    input.addEventListener('blur', () => commit(true));
    setTimeout(() => { input.focus(); input.select(); }, 30);
  }

  // ---------- 标注右键菜单 ----------
  let annoMenuId = null;

  function openAnnoMenu(id, ev) {
    const a = annotations.find((x) => x.id === id);
    if (!a) return;
    annoMenuId = id;
    selected = { kind: 'anno', id };
    render();
    const menu = $('anno-menu');
    const editBtn = menu.querySelector('[data-aact="edit"]');
    if (editBtn) editBtn.style.display = a.kind === 'text' ? '' : 'none';
    menu.querySelectorAll('[data-aact^="style-"]').forEach((b) => {
      b.classList.toggle('active-style', b.dataset.aact === 'style-' + a.kind);
    });
    menu.classList.remove('hidden');
    menu.style.left = Math.min(ev.clientX, window.innerWidth - 200) + 'px';
    menu.style.top = Math.min(ev.clientY, window.innerHeight - 260) + 'px';
  }

  function selectAnno(id) {
    selected = { kind: 'anno', id };
    render();
  }

  function annoMenuClick(e) {
    const btn = e.target.closest('button[data-aact]');
    if (!btn || !annoMenuId) return;
    const act = btn.dataset.aact;
    const idx = annotations.findIndex((x) => x.id === annoMenuId);
    if (idx < 0) { $('anno-menu').classList.add('hidden'); return; }
    const a = annotations[idx];
    $('anno-menu').classList.add('hidden');

    if (act === 'edit') {
      if (a.kind !== 'text') { showToast('只有文字标注能编辑内容'); return; }
      openAnnoTextEditor(a, false);
      return;
    }
    if (act === 'delete') {
      annotations.splice(idx, 1);
      selected = null;
      render();
      showToast('已删除标注');
      return;
    }
    if (act === 'dup') {
      const copy = { ...a, id: uid(), x: a.x + 20, y: a.y + 20 };
      annotations.push(copy);
      selected = { kind: 'anno', id: copy.id };
      render();
      showToast('已复制标注');
      return;
    }
    if (act === 'front') {
      annotations.splice(idx, 1);
      annotations.push(a);
      render();
      return;
    }
    if (act === 'back') {
      annotations.splice(idx, 1);
      annotations.unshift(a);
      render();
      return;
    }
    if (act.startsWith('style-')) {
      const kind = act.slice(6);
      if (a.kind === 'text' && kind !== 'text' && (!a.w || a.w < 60)) {
        a.w = 180; a.h = 70;      // 文字转框时给个能看的默认尺寸
      }
      a.kind = kind;
      if (kind === 'circle' && Math.abs(a.w - a.h) > 8) {
        const d = Math.max(a.w, a.h);
        a.w = d; a.h = d;
      }
      render();
      return;
    }
  }

  document.querySelectorAll('[data-anno]').forEach((b) => {
    b.addEventListener('click', () => {
      if (!topo) { showToast('先新建或打开一个拓扑'); return; }
      setAnnoTool(b.dataset.anno);
    });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && annoTool) {
      annoDraw = null;
      renderAnnoPreview();
      setAnnoTool(null);
    }
  });
  $('btn-anno-del').addEventListener('click', deleteSelected);
  $('anno-menu').addEventListener('click', annoMenuClick);

  // ---- 策略配置面板的事件 ----
  initNetview();

  $('ips-close').addEventListener('click', () => $('ips-modal').classList.add('hidden'));
  $('ips-save').addEventListener('click', async () => {
    if (!ipsNodeId || !topo) return;
    const btn = $('ips-save');
    btn.disabled = true; btn.textContent = '保存中…';
    try {
      await api('/api/topologies/' + topo.id + '/nodes/' + ipsNodeId + '/rules', {
        method: 'POST', body: JSON.stringify({ rules: $('ips-rules').value }),
      });
      showToast('规则已保存并重载');
    } catch (e) { showToast('保存失败：' + e.message); }
    finally { btn.disabled = false; btn.textContent = '保存并重载'; }
  });

  $('policy-close').addEventListener('click', () => $('policy-modal').classList.add('hidden'));
  $('policy-add').addEventListener('click', () => {
    const tb = $('policy-tbody');
    tb.insertAdjacentHTML('beforeend', policyRowHtml({ action: 'allow', src: 'any', dst: 'any', proto: 'any' }));
    policyRefreshIdx();
  });
  $('policy-tbody').addEventListener('click', (e) => {
    if (e.target.closest('.p-del')) {
      e.target.closest('tr').remove();
      policyRefreshIdx();
    }
  });
  $('policy-live').addEventListener('click', async () => {
    const out = $('policy-live-out');
    if (!policyNodeId) return;
    try {
      const d = await api('/api/topologies/' + topo.id + '/nodes/' + policyNodeId + '/acl');
      out.textContent = d.live_rules || '（设备没在运行，或读不到规则）';
      out.classList.remove('hidden');
    } catch (err) {
      out.textContent = '读取失败：' + err.message;
      out.classList.remove('hidden');
    }
  });
  $('policy-save').addEventListener('click', async () => {
    if (!policyNodeId || !topo) return;
    const btn = $('policy-save');
    btn.disabled = true;
    btn.textContent = '下发中…';
    try {
      const r = await api('/api/topologies/' + topo.id + '/nodes/' + policyNodeId + '/acl', {
        method: 'POST',
        body: JSON.stringify({ acl: policyCollect(), default_action: $('policy-default').value }),
      });
      showToast(r.apply_error ? ('已保存，但下发失败：' + r.apply_error) : '策略已下发，' + (r.rules || 0) + ' 条规则生效');
    } catch (e) {
      showToast('保存失败：' + e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = '应用';
    }
  });
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('#anno-menu')) $('anno-menu').classList.add('hidden');
  });
  function setLocked(on) {
    locked = on;
    $('btn-lock').classList.toggle('active', on);
    $('btn-unlock').classList.toggle('active', on);
    const lockBtn = $('btn-zoom-lock');
    lockBtn.classList.toggle('active', on);
    lockBtn.textContent = on ? '🔒' : '🔓';
    $('btn-lock').disabled = on;
    $('btn-unlock').disabled = !on;
    lockBtn.title = on ? '当前布局已锁定（点击解锁）' : '布局可拖动（点击锁定）';
    showToast(on ? '画布已锁定：节点不可拖动' : '画布已解锁');
    render();
  }
  $('btn-lock').addEventListener('click', () => setLocked(true));
  $('btn-unlock').addEventListener('click', () => setLocked(false));
  $('btn-zoom-lock').addEventListener('click', () => setLocked(!locked));
  function updateClearCount() {
    const el = $('clear-count');
    if (el) el.textContent = topo ? (topo.nodes.length + topo.links.length) : 0;
  }
  async function clearCanvas() {
    if (!topo) return;
    if (!(await uiConfirm('确定清空当前拓扑的全部节点与连线吗？（需点保存才写进服务器）', { title: '清空画布', danger: true, okText: '清空' }))) return;
    topo.nodes = [];
    topo.links = [];
    annotations = [];
    selected = null;
    markDirty();
    render();
  }
  $('btn-clear').addEventListener('click', clearCanvas);
  const ANNO_FONT_SIZES = [13, 16, 20];
  let annoFontIdx = 0;
  $('btn-font').addEventListener('click', () => {
    annoFontIdx = (annoFontIdx + 1) % ANNO_FONT_SIZES.length;
    const size = ANNO_FONT_SIZES[annoFontIdx];
    document.documentElement.style.setProperty('--anno-font', size + 'px');
    $('btn-font').title = '标注字体大小：' + size + 'px（点击切换）';
    showToast('标注字体：' + size + 'px');
  });
  $('btn-toolbar-close').addEventListener('click', () => {
    $('canvas-toolbar').classList.add('hidden');
    $('btn-toolbar-open').classList.remove('hidden');
  });
  $('btn-toolbar-open').addEventListener('click', () => {
    $('canvas-toolbar').classList.remove('hidden');
    $('btn-toolbar-open').classList.add('hidden');
  });

  // ---------- 缩放 ----------
  function applyZoom() {
    viewport.setAttribute('transform', 'translate(' + zoom.tx + ',' + zoom.ty + ') scale(' + zoom.k + ')');
    if (typeof renderMinimap === 'function') renderMinimap();   // 缩略图跟着缩放/平移走
  }
  function zoomBy(factor, cx, cy) {
    const rect = canvas.getBoundingClientRect();
    const px = (cx !== undefined ? cx : rect.left + rect.width / 2) - rect.left;
    const py = (cy !== undefined ? cy : rect.top + rect.height / 2) - rect.top;
    const oldK = zoom.k;
    const newK = Math.min(3, Math.max(0.25, oldK * factor));
    const scale = newK / oldK;
    zoom.tx = px - (px - zoom.tx) * scale;
    zoom.ty = py - (py - zoom.ty) * scale;
    zoom.k = newK;
    applyZoom();
  }
  $('btn-zoom-in').addEventListener('click', () => zoomBy(1.25));
  $('btn-zoom-out').addEventListener('click', () => zoomBy(0.8));
  $('btn-zoom-full').addEventListener('click', () => {
    const w = $('canvas-wrap');
    if (document.fullscreenElement) document.exitFullscreen();
    else if (w.requestFullscreen) w.requestFullscreen().catch(() => showToast('浏览器不允许全屏'));
  });
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 1.1 : 0.9, e.clientX, e.clientY);
  }, { passive: false });
  $('btn-minimap-close').addEventListener('click', () => {
    $('minimap').classList.add('hidden');
    $('btn-minimap-open').classList.remove('hidden');
  });
  $('btn-minimap-open').addEventListener('click', () => {
    $('minimap').classList.remove('hidden');
    $('btn-minimap-open').classList.add('hidden');
  });

  // ---------- 设备面板（五组两列卡片，参考同类产品 截图） ----------
  // 按 guestOS 猜一个合适的内置品牌图标，让拖上画布的虚拟机不是清一色 💽
  function vmIconFor(guest) {
    const g = (guest || '').toLowerCase();
    if (g.includes('win')) return 'brand:windows';
    if (g.includes('kali')) return 'brand:kali';
    if (g.includes('ubuntu')) return 'brand:ubuntu';
    if (g.includes('centos') || g.includes('rhel') || g.includes('rocky') || g.includes('alma')) return 'brand:centos';
    if (g.includes('debian') || g.includes('linux') || g.includes('other')) return 'brand:tux';
    if (g.includes('solaris') || g.includes('freebsd')) return 'brand:tux';
    return 'emoji:💽';
  }

  // 全部分类 = 内置 PANEL + 自定义分类，应用 groupMeta 的图标/名字覆盖
  function allGroups() {
    const builtin = PANEL.map((g) => {
      const meta = (settings.groupMeta || {})[g.id] || {};
      return { ...g, icon: meta.icon || g.icon, label: meta.label || g.label };
    });
    const custom = Array.isArray(settings.customGroups) ? settings.customGroups : [];
    return builtin.concat(custom.map((cg) => {
      const meta = (settings.groupMeta || {})[cg.id] || {};
      return { id: cg.id, label: meta.label || cg.label, icon: meta.icon || cg.icon || '📁', items: [] };
    }));
  }

  // 左栏分组 = 全部分类 + 用户加进来的虚拟机/自定义容器
  function panelGroups() {
    const vm = Array.isArray(settings.vmPanel) ? settings.vmPanel : [];
    const custom = Array.isArray(settings.customDevices) ? settings.customDevices : [];
    return allGroups().map((g) => {
      const mine = [];
      vm.filter((v) => (v.group || 'desktop') === g.id).forEach((v) => {
        mine.push({
          id: 'vm:' + v.id,
          label: v.name,
          sub: 'VMware · ' + (v.disk_gb ? v.disk_gb + 'G' : (v.guest || '虚拟机')),
          type: 'vm-import',
          emoji: '💽',
          iconKey: vmIconFor(v.guest),
          vmx: v.path,
          vmMeta: v,
        });
      });
      custom.filter((c) => c.group === g.id).forEach((c) => {
        mine.push({
          id: 'custom:' + c.id,
          label: c.name,
          sub: '容器',
          type: 'custom-image',
          emoji: '📦',
          customImage: c.image,
        });
      });
      if (!mine.length) return g;
      return { ...g, items: [...g.items, ...mine] };
    });
  }

  function renamePaletteItem(it) {
    const cur = (settings.itemNames || {})[it.id] || it.label;
    const el = document.createElement('div');
    el.className = 'modal rename-modal';
    el.innerHTML = '<div class="modal-box rename-box">'
      + '<div class="modal-head"><span class="m4-title">改名 · ' + escapeHtml(it.label) + '</span>'
      + '<button class="icon-btn rename-close">✕</button></div>'
      + '<div class="rename-body"><input class="insp-input" id="rename-input" value="' + escapeHtml(cur) + '" spellcheck="false" autocomplete="off"></div>'
      + '<div class="rename-foot"><button class="btn-primary" id="rename-ok">保存</button><button class="btn-ghost" id="rename-cancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', (e) => { if (e.target === el) el.remove(); });
    el.querySelector('.rename-close').addEventListener('click', () => el.remove());
    el.querySelector('#rename-cancel').addEventListener('click', () => el.remove());
    el.querySelector('#rename-ok').addEventListener('click', () => {
      const name = el.querySelector('#rename-input').value.trim();
      settings.itemNames = settings.itemNames || {};
      if (name && name !== it.label) settings.itemNames[it.id] = name;
      else delete settings.itemNames[it.id];
      saveSettings();
      renderPalette();
      el.remove();
      showToast('已改名：' + (name || it.label), 3000);
    });
    el.querySelector('#rename-input').select();
    el.querySelector('#rename-input').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') el.querySelector('#rename-ok').click();
    });
  }

  function renderPalette() {
    const box = $('palette');
    box.innerHTML = '';
    panelGroups().forEach((g) => {
      if (settings.hiddenGroups.includes(g.id)) return;
      const items = g.items.filter((it) => !settings.hiddenDevices.includes(it.id));
      const wrap = document.createElement('div');
      wrap.className = 'palette-group';
      const head = document.createElement('button');
      head.className = 'grp-head';
      head.innerHTML = '<span class="grp-chev">' + (collapsedGroups[g.id] ? '▸' : '▾') + '</span>' +
        '<span class="grp-icon">' + (g.icon || '') + '</span>' +
        '<span class="grp-label">' + g.label + '</span>' +
        '<span class="grp-count">' + items.length + '</span>';
      head.addEventListener('click', () => {
        collapsedGroups[g.id] = !collapsedGroups[g.id];
        renderPalette();
      });
      head.title = '点击折叠/展开；右键编辑或删除分类';
      head.addEventListener('contextmenu', (e) => { showGroupContextMenu(g, e); });
      wrap.appendChild(head);
      if (!collapsedGroups[g.id]) {
        const grid = document.createElement('div');
        grid.className = 'grp-items';
        if (!items.length) {
          grid.innerHTML = '<div class="grp-empty">本组设备已全部隐藏（设置 → 拓扑显示可恢复）</div>';
        }
        items.forEach((it) => {
          const card = document.createElement('div');
          card.className = 'dev-card' + (it.placeholder ? ' placeholder' : '');
          card.draggable = true;
          card.title = '拖到画布上添加；双击卡片加到画布中央';
          card.innerHTML =
            '<span class="dev-icon">' + iconMarkup(it.type, it.emoji,
              (settings.itemIcons || {})[it.id] || it.iconKey || '') + '</span>' +
            '<span class="dev-body"><span class="dev-name">' + escapeHtml((settings.itemNames || {})[it.id] || it.label) + '</span>' +
            '<span class="dev-sub">' + escapeHtml(it.sub) + '</span></span>' +
            '<button class="dev-x" title="从面板隐藏（设置 → 拓扑显示可恢复）">✕</button>' +
            '<span class="dev-dot" title="' + (it.placeholder ? '占位类型' : '后端已有该类型') + '"></span>';
          card.addEventListener('dblclick', () => addNode(it));
          card.addEventListener('contextmenu', (e) => {
            e.preventDefault();
            e.stopPropagation();
            // 弹小菜单：换图标 / 改名
            const menu = document.createElement('div');
            menu.className = 'palette-menu';
            menu.innerHTML = '<button data-act="icon">🎨 换图标</button><button data-act="rename">✏️ 改名</button>';
            document.body.appendChild(menu);
            menu.style.left = Math.min(e.clientX, window.innerWidth - 140) + 'px';
            menu.style.top = Math.min(e.clientY, window.innerHeight - 80) + 'px';
            const close = () => menu.remove();
            menu.querySelector('[data-act=icon]').addEventListener('click', () => { close(); openIconPicker(it.id, it.label, (settings.itemIcons || {})[it.id]); });
            menu.querySelector('[data-act=rename]').addEventListener('click', () => { close(); renamePaletteItem(it); });
            setTimeout(() => document.addEventListener('click', close, { once: true }), 0);
          });
          // 原生 HTML5 拖拽（浏览器自带拖影，体验好）。
          // drop 失败（部分浏览器插件会拦）时用 dragend 兜底：按松手位置加节点
          card.addEventListener('dragstart', (e) => {
            e.dataTransfer.setData('text/shapan-device', it.id);
            e.dataTransfer.setData('text/plain', it.id);
            e.dataTransfer.effectAllowed = 'copy';
            pendingPaletteDrag = it;
          });
          card.addEventListener('dragend', (e) => {
            if (!pendingPaletteDrag) return;
            const it2 = pendingPaletteDrag;
            pendingPaletteDrag = null;
            const canvasWrap = $('canvas-wrap');
            const r = canvasWrap.getBoundingClientRect();
            if (e.clientX >= r.left && e.clientX <= r.right
              && e.clientY >= r.top && e.clientY <= r.bottom) {
              const p = svgPoint(e);
              addNodeAt(it2, p.x - NODE_W / 2, p.y - NODE_H / 2);
            }
          });
          card.querySelector('.dev-x').addEventListener('click', (e) => {
            e.stopPropagation();
            if (it.id.indexOf('custom:') === 0) {
              // 自定义容器设备：直接从 customDevices 移除
              const cid = it.id.slice(7);
              settings.customDevices = (settings.customDevices || []).filter((x) => x.id !== cid);
              settings.hiddenDevices = (settings.hiddenDevices || []).filter((x) => x !== it.id);
              saveSettings();
              renderPalette();
              showToast('已移除「' + it.label + '」');
              return;
            }
            if (it.id.indexOf('vm:') === 0) {
              // 左栏虚拟机：从 vmPanel 真移除（只隐藏的话设置页还显示「已在左栏」，
              // 重新加回来又被 hiddenDevices 挡住，永远看不到）
              const vid = it.id.slice(3);
              // 叉掉卡片 = 彻底移除：画布上还挂着这个 .vmx 的节点也一并删掉，
              // 否则用户以为删了，下次拖别的设备重新加载，老节点又冒出来
              if (it.vmx && topo) {
                (topo.nodes || []).slice()
                  .filter((n) => ((n.runtime || {}).vmx_source || '') === it.vmx)
                  .forEach((n) => { removeNode(n.id); });
              }
              settings.vmPanel = (settings.vmPanel || []).filter((x) => x.id !== vid);
              settings.hiddenDevices = (settings.hiddenDevices || []).filter((x) => x !== it.id);
              saveSettings();
              renderPalette();
              renderVmScanList();
              showToast('已从左栏移除「' + it.label + '」');
              return;
            }
            if (!settings.hiddenDevices.includes(it.id)) settings.hiddenDevices.push(it.id);
            saveSettings();
            renderPalette();
            renderTopoDisplayList();
            showToast('已隐藏「' + it.label + '」，可在设置 → 拓扑显示中恢复');
          });
          grid.appendChild(card);
        });
        wrap.appendChild(grid);
      }
      box.appendChild(wrap);
    });
  }

  function backendLabel(type) {
    const d = devices.find((x) => x.type === type);
    return d ? d.label : type;
  }

  // 左栏里的 VMware 虚拟机：真正跑的是它自己的 .vmx（零转换），所以走 import 接口
  let vmImportChain = Promise.resolve();
  function importVmToCanvas(entry, x, y) {
    vmImportChain = vmImportChain.then(() => importVmToCanvasNow(entry, x, y)).catch(() => {});
    return vmImportChain;
  }
  async function importVmToCanvasNow(entry, x, y) {
    if (!topo) { showToast('拓扑还在加载，请稍等'); return; }
    // 画布上有没保存的本地节点（刚拖的容器）时先落盘：
    // 导入完成后会重新加载拓扑覆盖本地，未保存的节点会被直接清掉
    if (dirty) await saveTopology();
    const v = entry.vmMeta || {};
    showToast('正在挂入「' + entry.label + '」…', 4000);
    try {
      const r = await fetch('/api/vms/import', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          path: entry.vmx, topology_id: topo.id,
          name: entry.label, mode: 'link', engine: 'auto',
          memory_mb: v.memory_mb || 2048, cpus: v.cpus || 2,
          icon: (settings.itemIcons || {})[entry.id] || entry.iconKey || vmIconFor(v.guest),
        }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || ('HTTP ' + r.status));
      // 节点是后端新建的，本地 topo 里还没有：先重新加载拿到节点，
      // 再把落点坐标写回去保存（之前直接在本地找，找不到，位置就丢了，
      // 节点出现在后端默认位置，和松手位置对不上）
      await loadTopology(topo.id);
      const node = (topo.nodes || []).find((n) => n.id === d.node_id);
      if (node) { node.x = Math.round(x); node.y = Math.round(y); markDirty(); await saveTopology(); }
      render();
      showToast('已加入画布：' + d.label + '（右键启动）', 5000);
    } catch (e) {
      showToast('挂入失败：' + e.message, 6000);
    }
  }

  function addNodeAt(entry, x, y) {
    if (!topo) { showToast('拓扑还在加载，请稍等'); return; }
    if (entry.vmx) { importVmToCanvas(entry, x, y); return; }
    const backend = devices.find((d) => d.type === entry.type) || { type: entry.type, label: entry.label, image: '' };
    // 用户改过的设备名/图标（左侧栏右键改名/换图标）要跟着进画布
    const dispName = (settings.itemNames || {})[entry.id] || entry.label;
    const dispIcon = (settings.itemIcons || {})[entry.id] || '';
    const n = topo.nodes.filter((x) => x.label && x.label.indexOf(dispName + '-') === 0).length + 1;
    // 自定义容器（镜像搜索/推荐容器加进来的）：镜像存在 entry.customImage 里
    const img = entry.customImage
      || (settings.imageOverrides && settings.imageOverrides[backend.type])
      || backend.image || '';
    topo.nodes.push({
      id: uid(), type: backend.type,
      label: dispName + '-' + n,
      x: Math.round(x), y: Math.round(y),
      image: img,
      config: Object.assign(entry.customImage ? { image: entry.customImage } : {},
        dispIcon ? { iconKey: dispIcon } : {}),
      runtime: { status: 'stopped', container: '', ip: '', error: '' },
    });
    if (entry.placeholder) showToast('「' + dispName + '」暂用 ' + backend.label + ' 占位，M2 接入真实类型');
    markDirty();
    render();
  }

  function addNode(entry) {
    if (!topo) { showToast('拓扑还在加载，请稍等'); return; }
    if (entry.vmx) {
      const rect = canvas.getBoundingClientRect();
      const c = svgPoint({ clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2 });
      importVmToCanvas(entry, c.x, c.y);
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const c = svgPoint({ clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2 });
    addNodeAt(entry,
      c.x - NODE_W / 2 + (Math.random() * 80 - 40),
      c.y - NODE_H / 2 + (Math.random() * 80 - 40));
  }

  // ---------- 拖拽加设备：侧边卡片拖到画布上，松开在落点生成节点 ----------
  let pendingPaletteDrag = null;   // 原生 drag 进行中的设备（drop 失败时 dragend 兜底）
  function findPanelItem(id) {
    return panelGroups().flatMap((g) => g.items).find((x) => x.id === id) || null;
  }
  $('canvas-wrap').addEventListener('dragover', (e) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    $('canvas-wrap').classList.add('drag-over');
  });
  $('canvas-wrap').addEventListener('dragleave', (e) => {
    if (e.target === $('canvas-wrap') || !$('canvas-wrap').contains(e.relatedTarget)) {
      $('canvas-wrap').classList.remove('drag-over');
    }
  });
  $('canvas-wrap').addEventListener('drop', (e) => {
    e.preventDefault();
    $('canvas-wrap').classList.remove('drag-over');
    // 不在这里加节点：drop 事件的 clientX/Y 在部分浏览器（尤其 Wayland 下的 Firefox）
    // 会返回不准的坐标，导致节点位置和松手位置对不上。统一交给 dragend 兜底，
    // 用最终松手坐标（dragend 的 clientX/Y 更可靠）来 addNodeAt。
  });

  // ---------- 拓扑列表 / 加载 / 保存 ----------
  function renderTopoList() {
    const ul = $('topo-list');
    ul.innerHTML = '';
    if (!topologies.length) {
      ul.innerHTML = '<li><small>暂无保存的拓扑</small></li>';
      return;
    }
    topologies.forEach((t) => {
      const li = document.createElement('li');
      li.textContent = t.name;
      if (topo && t.id === topo.id) li.classList.add('active');
      const small = document.createElement('small');
      small.textContent = t.node_count + ' 节点 · ' + t.link_count + ' 连线';
      li.appendChild(small);
      li.addEventListener('click', () => loadTopology(t.id));
      ul.appendChild(li);
    });
  }

  async function refreshTopoList() {
    try {
      topologies = await api('/api/topologies');
      renderTopoList();
    } catch (e) { setStatus('加载拓扑列表失败：' + e.message, false); }
  }

  async function loadTopology(id) {
    try {
      topo = await api('/api/topologies/' + id);
      dirty = false;
      selected = null;
      annotations = [];
      $('topo-name').value = topo.name;
      setStatus('已加载：' + topo.name, false);
      render();
      renderTopoList();
    } catch (e) { showToast('加载失败：' + e.message); }
  }

  async function saveTopology() {
    if (!topo) { showToast('没有可保存的拓扑'); return; }
    topo.name = $('topo-name').value.trim() || topo.name;
    try {
      topo = await api('/api/topologies/' + topo.id, {
        method: 'PUT',
        body: JSON.stringify({ name: topo.name, nodes: topo.nodes, links: topo.links, isolation: !!topo.isolation }),
      });
      dirty = false;
      setStatus('已保存 ' + new Date().toLocaleTimeString(), false);
      render();
      refreshTopoList();
    } catch (e) { showToast('保存失败：' + e.message); }
  }

  async function newCanvas() {
    const name = await uiPrompt('新画布名称（空白拓扑）', '未命名拓扑', { title: '新建画布' });
    if (name === null) return;   // 取消
    const n = (name || '').trim() || '未命名拓扑';
    try {
      const created = await api('/api/topologies', { method: 'POST', body: JSON.stringify({ name: n }) });
      await refreshTopoList();
      await loadTopology(created.id);
      showToast('已新建画布：' + n);
    } catch (e) { showToast('新建失败：' + e.message); }
  }

  // ---------- 隐式拓扑：打开即有“未命名拓扑”，不用新建 ----------
  async function ensureImplicitTopo() {
    try {
      const list = await api('/api/topologies');
      topologies = list;
      renderTopoList();
      if (list.length) {
        // 优先打开名为“未命名拓扑”的，否则打开最近更新的
        let pick = list.find((t) => t.name === '未命名拓扑');
        if (!pick) {
          pick = list.slice().sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')))[0];
        }
        await loadTopology(pick.id);
        return;
      }
      const created = await api('/api/topologies', {
        method: 'POST', body: JSON.stringify({ name: '未命名拓扑' }),
      });
      topo = created;
      dirty = false;
      selected = null;
      annotations = [];
      $('topo-name').value = topo.name;
      setStatus('已创建：' + topo.name, false);
      render();
      refreshTopoList();
    } catch (e) { setStatus('加载拓扑失败：' + e.message, false); }
  }

  // ---------- 预置模板：点后直接载入画布 ----------
  function loadPreset(id) {
    const tpl = PRESET_TEMPLATES.find((t) => t.id === id);
    if (!tpl) return;
    if (!topo) { showToast('拓扑还在加载，请稍等'); return; }
    const nodes = [];
    const idMap = [];
    tpl.items.forEach((it) => {
      const entry = findPanelItem(it.panel);
      if (!entry) return;
      const backend = devices.find((d) => d.type === entry.type) || { type: entry.type, label: entry.label, image: '' };
      const n = nodes.filter((x) => x.label.indexOf(entry.label + '-') === 0).length + 1;
      const nodeId = uid();
      idMap.push(nodeId);
      nodes.push({
        id: nodeId, type: backend.type,
        label: entry.label + '-' + n,
        x: it.x, y: it.y, image: backend.image || '', config: {},
      });
    });
    const links = (tpl.links || [])
      .filter(([a, b]) => idMap[a] && idMap[b])
      .map(([a, b]) => ({ id: uid(), source: idMap[a], target: idMap[b] }));
    topo.nodes = nodes;
    topo.links = links;
    annotations = [];
    selected = null;
    markDirty();
    render();
    showToast('已载入模板「' + tpl.name + '」（' + nodes.length + ' 个设备）');
  }

  // ---------- 导入模板：读 JSON 文件载入当前拓扑 ----------
  async function importTemplateFile(file) {
    try {
      const data = JSON.parse(await file.text());
      if (!data || !Array.isArray(data.nodes)) throw new Error('文件里没有 nodes 数组');
      if (!topo) { showToast('拓扑还在加载，请稍等'); return; }
      const nodes = data.nodes
        .filter((n) => n && typeof n.type === 'string')
        .map((n) => ({
          id: (typeof n.id === 'string' && n.id) || uid(),
          type: n.type,
          label: String(n.label || n.type),
          x: +n.x || 0, y: +n.y || 0,
          image: String(n.image || ''),
          config: (n.config && typeof n.config === 'object') ? n.config : {},
        }));
      const ids = new Set(nodes.map((n) => n.id));
      const links = Array.isArray(data.links)
        ? data.links
          .filter((l) => l && ids.has(l.source) && ids.has(l.target))
          .map((l) => ({ id: (typeof l.id === 'string' && l.id) || uid(), source: l.source, target: l.target }))
        : [];
      topo.nodes = nodes;
      topo.links = links;
      if (typeof data.name === 'string' && data.name.trim()) {
        topo.name = data.name.trim();
        $('topo-name').value = topo.name;
      }
      annotations = [];
      selected = null;
      markDirty();
      render();
      showToast('已导入模板：' + nodes.length + ' 个节点');
    } catch (e) { showToast('导入失败：' + e.message); }
  }

  // ---------- 多拓扑管理弹窗 ----------
  function openTopoManage() {
    $('more-menu').classList.add('hidden');
    renderTopoManageList();
    $('topo-manage-modal').classList.remove('hidden');
  }
  function renderTopoManageList() {
    const ul = $('topo-manage-list');
    ul.innerHTML = '';
    if (!topologies.length) {
      ul.innerHTML = '<li class="manage-empty">暂无保存的拓扑</li>';
      return;
    }
    topologies.forEach((t) => {
      const li = document.createElement('li');
      li.className = 'manage-row' + (topo && t.id === topo.id ? ' active' : '');
      const nameEl = document.createElement('span');
      nameEl.className = 'manage-name';
      nameEl.textContent = t.name;
      const meta = document.createElement('span');
      meta.className = 'manage-meta';
      meta.textContent = t.node_count + ' 节点 · ' + t.link_count + ' 连线';
      const loadBtn = document.createElement('button');
      loadBtn.className = 'btn-ghost';
      loadBtn.textContent = '打开';
      loadBtn.addEventListener('click', async () => {
        $('topo-manage-modal').classList.add('hidden');
        await loadTopology(t.id);
      });
      const delBtn = document.createElement('button');
      delBtn.className = 'btn-ghost danger-text';
      delBtn.textContent = '删除';
      delBtn.addEventListener('click', async () => {
        if (!(await uiConfirm('确定删除拓扑「' + t.name + '」吗？', { title: '删除拓扑', danger: true, okText: '删除' }))) return;
        try {
          await api('/api/topologies/' + t.id, { method: 'DELETE' });
          if (topo && topo.id === t.id) {
            topo = null; selected = null; annotations = [];
            $('topo-name').value = '';
            render();
          }
          await refreshTopoList();
          renderTopoManageList();
          if (!topo) await ensureImplicitTopo();
        } catch (e) { showToast('删除失败：' + e.message); }
      });
      li.appendChild(nameEl);
      li.appendChild(meta);
      li.appendChild(loadBtn);
      li.appendChild(delBtn);
      ul.appendChild(li);
    });
  }
  $('btn-topo-manage-close').addEventListener('click', () => $('topo-manage-modal').classList.add('hidden'));
  $('btn-topo-manage-done').addEventListener('click', () => $('topo-manage-modal').classList.add('hidden'));

  // ---------- 顶栏按钮 / “更多”菜单 ----------
  function closeMoreMenu() { $('more-menu').classList.add('hidden'); }
  $('btn-save').addEventListener('click', () => { closeMoreMenu(); saveTopology(); });
  $('btn-new-canvas').addEventListener('click', () => { closeMoreMenu(); newCanvas(); });
  $('btn-manage-topos').addEventListener('click', openTopoManage);
  $('btn-save-template').addEventListener('click', () => { closeMoreMenu(); saveAsTemplate(); });
  $('btn-my-templates').addEventListener('click', () => { closeMoreMenu(); openTemplateManager(); });
  $('btn-snap-create').addEventListener('click', () => { closeMoreMenu(); createSnapshot(); });
  $('btn-snap-manage').addEventListener('click', () => { closeMoreMenu(); openSnapshotManager(); });
  $('btn-menu-clear').addEventListener('click', () => { closeMoreMenu(); clearCanvas(); });
  document.querySelectorAll('#more-menu [data-preset]').forEach((b) => {
    b.addEventListener('click', () => { closeMoreMenu(); loadPreset(b.dataset.preset); });
  });
  $('btn-import').addEventListener('click', () => { closeMoreMenu(); $('import-file').click(); });
  $('import-file').addEventListener('change', (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (file) importTemplateFile(file);
  });
  $('btn-link-mode').addEventListener('click', () => setLinkMode(!linkMode));
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Delete' && e.key !== 'Backspace') return;
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    if (splash.classList.contains('hidden')) { e.preventDefault(); deleteSelected(); }
  });
  $('topo-name').addEventListener('input', () => { if (topo) markDirty(); });
  window.addEventListener('beforeunload', (e) => {
    if (dirty) { e.preventDefault(); e.returnValue = ''; }
  });

  // 更多菜单
  $('btn-more').addEventListener('click', (e) => {
    e.stopPropagation();
    $('more-menu').classList.toggle('hidden');
  });
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('.menu-wrap')) $('more-menu').classList.add('hidden');
  });
  $('btn-image-repo').addEventListener('click', () => {
    $('more-menu').classList.add('hidden');
    openImageRepo();
  });
  $('btn-export').addEventListener('click', () => {
    $('more-menu').classList.add('hidden');
    if (!topo) { showToast('没有可导出的拓扑'); return; }
    const blob = new Blob([JSON.stringify(topo, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (topo.name || 'topology') + '.json';
    a.click();
    URL.revokeObjectURL(a.href);
  });

  // 面板收起 / 展开（顶栏的面板按钮已撤下，收起改走面板内 « 按钮）
  function setPanelCollapsed(collapsed) {
    $('sidebar').classList.toggle('hidden', collapsed);
    $('btn-expand-panel').classList.toggle('hidden', !collapsed);
  }
  $('btn-collapse-panel').addEventListener('click', () => setPanelCollapsed(true));
  $('btn-expand-panel').addEventListener('click', () => setPanelCollapsed(false));

  // 显示 / 关于
  $('btn-display').addEventListener('click', () => {
    const hidden = $('minimap').classList.toggle('hidden');
    $('btn-minimap-open').classList.toggle('hidden', !hidden);
    $('btn-display').classList.toggle('active', !hidden);
  });
  $('btn-info').addEventListener('click', () => {
    showToast('沙盘 Shapan · 可视化网络靶场编排（M2：容器部署）', 4000);
  });

  // 右侧工具条：工具箱 + 编解码 / 解密 / 解析 / 网络 / 生成
  function openToolboxWithOp(opId) {
    const op = TB_OPS.find((o) => o.id === opId);
    if (op) { tbOp = op; renderTbOps(''); runToolbox(); }
    $('toolbox').classList.remove('hidden');
    raiseWin($('toolbox'));
  }
  // 右侧工具栏已经去掉，工具箱改从「··· 更多」进
  const tbEntry = $('btn-toolbox');
  if (tbEntry) {
    tbEntry.addEventListener('click', () => {
      $('toolbox').classList.toggle('hidden');
      if (!$('toolbox').classList.contains('hidden')) raiseWin($('toolbox'));
      const mm = $('more-menu');
      if (mm) mm.classList.add('hidden');
    });
  }
  // 工具箱改成可拖动浮窗：点哪都置顶，拖标题栏能满屏挪
  (() => {
    const box = $('toolbox');
    if (!box) return;
    box.addEventListener('pointerdown', () => raiseWin(box), true);
    const head = box.querySelector('.toolbox-head');
    if (!head) return;
    let mv = null;
    head.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button')) return;
      e.preventDefault();
      const r = box.getBoundingClientRect();
      // 第一次拖的时候把 right/bottom 锚点换成 left/top，之后才能自由移动
      box.style.left = r.left + 'px';
      box.style.top = r.top + 'px';
      box.style.width = r.width + 'px';
      box.style.height = r.height + 'px';
      box.style.right = 'auto';
      box.style.bottom = 'auto';
      box.classList.add('floating');   // 脱离右侧贴边形态后四角都圆
      mv = { dx: e.clientX - r.left, dy: e.clientY - r.top };
      try { head.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
    });
    document.addEventListener('pointermove', (e) => {
      if (!mv) return;
      box.style.left = Math.min(window.innerWidth - 180, Math.max(0, e.clientX - mv.dx)) + 'px';
      box.style.top = Math.min(window.innerHeight - 60, Math.max(0, e.clientY - mv.dy)) + 'px';
    });
    document.addEventListener('pointerup', () => { mv = null; });
  })();

  $('btn-toolbox-close').addEventListener('click', () => {
    $('toolbox').classList.add('hidden');
  });
  function closeAllOverlays() {
    $('toolbox').classList.add('hidden');
    $('settings-modal').classList.add('hidden');
    $('deploy-modal').classList.add('hidden');
    $('topo-manage-modal').classList.add('hidden');
    $('more-menu').classList.add('hidden');
  }

  // ---------- 部署弹窗（流程按 RE 报告驱动流水线；执行接 M2） ----------
  function renderDeploySteps(states) {
    const ol = $('deploy-steps');
    ol.innerHTML = '';
    DEPLOY_STEPS.forEach((s) => {
      const raw = states[s.id];
      const st = raw && raw.state ? raw.state : (raw || 'pending');
      const detail = raw && raw.detail ? raw.detail : '';
      const li = document.createElement('li');
      li.className = st === 'done' ? 'done' : st === 'error' ? 'error' : st === 'waiting' ? 'waiting' : st === 'running' ? 'running' : '';
      const label = { pending: '等待', running: '执行中…', done: '✓ 已完成', error: '✕ 失败', waiting: '待接入' }[st] || '等待';
      li.innerHTML = '<span class="step-dot"></span><span>' + s.label +
        (detail ? '<em class="step-detail">' + escapeHtml(detail) + '</em>' : '') +
        '</span><span class="step-state">' + label + '</span>';
      ol.appendChild(li);
    });
  }
  function openDeploy() {
    if (!topo) { showToast('先新建或打开一个拓扑'); return; }
    $('deploy-summary').textContent = '拓扑「' + topo.name + '」：' + topo.nodes.length + ' 个节点 · ' + topo.links.length + ' 条连线';
    renderDeploySteps({});
    $('deploy-modal').classList.remove('hidden');
  }
  $('btn-deploy').addEventListener('click', openDeploy);
  $('btn-deploy-close').addEventListener('click', () => $('deploy-modal').classList.add('hidden'));
  $('btn-deploy-done').addEventListener('click', () => $('deploy-modal').classList.add('hidden'));
  $('btn-deploy-run').addEventListener('click', async () => {
    if (!topo) return;
    const btn = $('btn-deploy-run');
    const states = { validate: { state: 'running' } };
    DEPLOY_STEPS.forEach((s) => { if (!states[s.id]) states[s.id] = 'pending'; });
    renderDeploySteps(states);
    if (!topo.nodes.length) {
      renderDeploySteps({ validate: { state: 'error', detail: '拓扑里还没有节点' } });
      showToast('校验失败：拓扑里还没有节点');
      return;
    }
    btn.disabled = true;
    try {
      await saveTopology();
      const res = await api('/api/topologies/' + topo.id + '/deploy', { method: 'POST' });
      const map = {};
      (res.steps || []).forEach((s) => { map[s.id] = { state: s.state, detail: s.detail }; });
      renderDeploySteps(map);
      if (res.nodes) {
        res.nodes.forEach((n) => {
          const local = topo.nodes.find((x) => x.id === n.id);
          if (local) { local.runtime = { status: n.status, container: n.container, ip: n.ip, error: n.error }; }
        });
      }
      render();
      ensurePolling();
      const running = (res.nodes || []).filter((n) => n.status === 'running').length;
      logAction('部署拓扑「' + topo.name + '」：' + running + ' 台运行中', 'ok');
      setStatus('部署完成：' + running + ' 台运行中');
      showToast(running ? '部署完成，' + running + ' 台已运行' : '部署结束，见步骤详情');
    } catch (err) {
      renderDeploySteps({ validate: { state: 'error', detail: err.message } });
      showToast('部署失败：' + err.message);
    } finally {
      btn.disabled = false;
    }
  });
  $('btn-stop').addEventListener('click', async () => {
    if (!topo) return;
    if (!topo.nodes.some((n) => n.runtime && n.runtime.container)) { showToast('这个拓扑还没有部署过容器'); return; }
    if (!(await uiConfirm('停止「' + topo.name + '」里所有容器？', { title: '全部停止', danger: true, okText: '停止' }))) return;
    try {
      const res = await api('/api/topologies/' + topo.id + '/stop-all', { method: 'POST' });
      showToast('已停止 ' + res.stopped + ' 台');
      const fresh = await api('/api/topologies/' + topo.id + '?sync=1');
      topo.nodes = fresh.nodes;
      render();
      setStatus('已停止全部容器');
    } catch (err) { showToast('停止失败：' + err.message); }
  });

  // ---------- 设置弹窗 ----------
  function renderThemeList() {
    const box = $('theme-list');
    box.innerHTML = '';
    THEMES.forEach((t) => {
      const b = document.createElement('button');
      b.className = 'theme-card' + (settings.theme === t.id ? ' active' : '');
      b.innerHTML = '<span class="swatches">' + t.colors.map((c) => '<i style="background:' + c + '"></i>').join('') + '</span><b>' + t.name + '</b><span>' + t.desc + '</span>';
      b.addEventListener('click', () => {
        settings.theme = t.id;
        saveSettings();
        applySettings();
      });
      box.appendChild(b);
    });
  }
  function renderCursorList() {
    const box = $('cursor-list');
    if (!box) return;
    box.innerHTML = '';
    CURSORS.forEach((c) => {
      const b = document.createElement('button');
      b.className = 'cursor-card' + (settings.cursor === c.id ? ' active' : '');
      b.innerHTML = '<b>' + c.name + '</b><span>' + c.desc + '</span>';
      b.addEventListener('click', () => {
        settings.cursor = c.id;
        saveSettings();
        applyCursor();
        renderCursorList();
      });
      box.appendChild(b);
    });
  }

  function renderCanvasBgList() {
    const box = $('canvas-bg-list');
    box.innerHTML = '';
    CANVAS_BGS.forEach((p) => {
      const b = document.createElement('button');
      b.className = 'bg-preset' + (settings.canvasBg === p.id ? ' active' : '');
      const preview = p.bg ? 'background:radial-gradient(circle at 50% 40%, var(--grad-c1), var(--grad-c2))'
        : p.fill === 'hex' ? 'background-color:#04101c;background-image:radial-gradient(circle at 30% 30%, rgba(34,211,238,.35) 1px, transparent 1.8px),radial-gradient(circle at 70% 70%, rgba(34,211,238,.25) 1px, transparent 1.8px),radial-gradient(circle at 30% 75%, rgba(245,158,11,.3) 1px, transparent 1.8px);background-size:12px 12px'
        : p.fill === 'none' ? 'background:var(--canvas-bg)'
        : p.fill === 'url(#pat-dots)' ? 'background-image:radial-gradient(var(--pat) 1.2px, transparent 1.3px);background-size:14px 14px'
        : p.fill === 'url(#pat-grid)' ? 'background-image:linear-gradient(var(--pat) 1px, transparent 1px),linear-gradient(90deg, var(--pat) 1px, transparent 1px);background-size:14px 14px'
        : p.fill === 'url(#pat-graph)' ? 'background-image:linear-gradient(var(--pat) 1px, transparent 1px),linear-gradient(90deg, var(--pat) 1px, transparent 1px),linear-gradient(var(--pat-fine) 1px, transparent 1px),linear-gradient(90deg, var(--pat-fine) 1px, transparent 1px);background-size:14px 14px,14px 14px,4px 4px,4px 4px'
        : p.fill === 'url(#pat-slash)' ? 'background-image:repeating-linear-gradient(45deg, var(--pat) 0 1px, transparent 1px 9px)'
        : 'background-image:linear-gradient(var(--pat) 1px, transparent 1px),linear-gradient(90deg, var(--pat) 1px, transparent 1px);background-size:12px 12px;background-position:center';
      b.innerHTML = '<div class="preview" style="' + preview + '"></div><span>' + p.label + '</span>';
      b.addEventListener('click', () => {
        settings.canvasBg = p.id;
        saveSettings();
        applySettings();
      });
      box.appendChild(b);
    });
  }
  function isBuiltinGroup(id) {
    return PANEL.some((g) => g.id === id);
  }
  function setGroupMeta(gid, field, val) {
    const meta = settings.groupMeta || {};
    const cur = meta[gid] || {};
    meta[gid] = { icon: cur.icon, label: cur.label, [field]: val };
    settings.groupMeta = meta;
    saveSettings();
    renderPalette();
  }
  function renameGroup(g) {
    const el = document.createElement('div');
    el.className = 'modal rename-modal';
    el.innerHTML = '<div class="modal-box rename-box">'
      + '<div class="modal-head"><span class="m4-title">分类改名 · ' + escapeHtml(g.label) + '</span>'
      + '<button class="icon-btn rename-close">✕</button></div>'
      + '<div class="rename-body"><input class="insp-input" id="rename-input" value="' + escapeHtml(g.label) + '" spellcheck="false" autocomplete="off"></div>'
      + '<div class="rename-foot"><button class="btn-primary" id="rename-ok">保存</button><button class="btn-ghost" id="rename-cancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', (e) => { if (e.target === el) el.remove(); });
    el.querySelector('.rename-close').addEventListener('click', () => el.remove());
    el.querySelector('#rename-cancel').addEventListener('click', () => el.remove());
    el.querySelector('#rename-ok').addEventListener('click', () => {
      const name = el.querySelector('#rename-input').value.trim();
      setGroupMeta(g.id, 'label', name || g.label);
      renderTopoDisplayList();
      el.remove();
      showToast('分类已改名：' + (name || g.label), 3000);
    });
    el.querySelector('#rename-input').select();
    el.querySelector('#rename-input').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') el.querySelector('#rename-ok').click();
    });
  }
  function changeGroupIcon(g) {
    const el = document.createElement('div');
    el.className = 'modal rename-modal';
    el.innerHTML = '<div class="modal-box rename-box">'
      + '<div class="modal-head"><span class="m4-title">分类图标 · ' + escapeHtml(g.label) + '</span>'
      + '<button class="icon-btn rename-close">✕</button></div>'
      + '<div class="rename-body"><input class="insp-input" id="rename-input" value="' + escapeHtml(g.icon) + '" spellcheck="false" autocomplete="off" maxlength="4" placeholder="输入 emoji，如 🌐 🎯"></div>'
      + '<div class="rename-foot"><button class="btn-primary" id="rename-ok">保存</button><button class="btn-ghost" id="rename-cancel">取消</button></div>'
      + '</div>';
    document.body.appendChild(el);
    el.addEventListener('click', (e) => { if (e.target === el) el.remove(); });
    el.querySelector('.rename-close').addEventListener('click', () => el.remove());
    el.querySelector('#rename-cancel').addEventListener('click', () => el.remove());
    el.querySelector('#rename-ok').addEventListener('click', () => {
      const icon = el.querySelector('#rename-input').value.trim();
      setGroupMeta(g.id, 'icon', icon || g.icon);
      renderTopoDisplayList();
      el.remove();
    });
    el.querySelector('#rename-input').select();
    el.querySelector('#rename-input').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') el.querySelector('#rename-ok').click();
    });
  }
  function showGroupContextMenu(g, e) {
    e.preventDefault();
    e.stopPropagation();
    const menu = document.createElement('div');
    menu.className = 'palette-menu';
    menu.innerHTML = '<button data-act="rename">✏️ 改名</button>'
      + '<button data-act="icon">🎨 改图标</button>'
      + '<button data-act="del">✕ 删除</button>';
    document.body.appendChild(menu);
    menu.style.left = Math.min(e.clientX, window.innerWidth - 140) + 'px';
    menu.style.top = Math.min(e.clientY, window.innerHeight - 110) + 'px';
    const close = () => { menu.remove(); document.removeEventListener('mousedown', onDocDown, true); };
    const onDocDown = (ev) => { if (!menu.contains(ev.target)) close(); };
    menu.querySelector('[data-act=rename]').addEventListener('click', () => { close(); renameGroup(g); });
    menu.querySelector('[data-act=icon]').addEventListener('click', () => { close(); changeGroupIcon(g); });
    menu.querySelector('[data-act=del]').addEventListener('click', () => {
      close();
      if (isBuiltinGroup(g.id)) {
        if (!settings.hiddenGroups.includes(g.id)) settings.hiddenGroups.push(g.id);
        showToast('已隐藏「' + g.label + '」（内置分类删除即隐藏）');
      } else {
        settings.customGroups = (settings.customGroups || []).filter((x) => x.id !== g.id);
        showToast('已删除分类「' + g.label + '」');
      }
      saveSettings();
      renderPalette();
      renderTopoDisplayList();
    });
    document.addEventListener('mousedown', onDocDown, true);
  }
  function renderTopoDisplayList() {
    const box = $('topo-display-list');
    box.innerHTML = '';
    allGroups().forEach((g) => {
      const hidden = settings.hiddenGroups.includes(g.id);
      const c = document.createElement('button');
      c.className = 'chip' + (hidden ? ' off' : '');
      c.textContent = (g.icon || '') + ' ' + g.label;
      c.title = hidden ? '点击显示这个分类（右键编辑/删除）' : '点击隐藏这个分类（右键编辑/删除）';
      c.addEventListener('click', () => {
        if (hidden) settings.hiddenGroups = settings.hiddenGroups.filter((x) => x !== g.id);
        else settings.hiddenGroups.push(g.id);
        saveSettings();
        renderPalette();
        renderTopoDisplayList();
      });
      c.addEventListener('contextmenu', (e) => { showGroupContextMenu(g, e); });
      box.appendChild(c);
    });
    const addBtn = document.createElement('button');
    addBtn.className = 'chip add-chip';
    addBtn.textContent = '＋';
    addBtn.title = '新增分类';
    addBtn.addEventListener('click', () => {
      const cg = { id: 'cg-' + uid(), label: '新分类', icon: '📁' };
      settings.customGroups = (settings.customGroups || []).concat([cg]);
      saveSettings();
      renderPalette();
      renderTopoDisplayList();
      renameGroup({ id: cg.id, label: '新分类', icon: '📁' });
    });
    box.appendChild(addBtn);
  }
  async function renderVmSettings() {
    const folderScanBtn = $('vm-folder-scan-btn');
    if (folderScanBtn && !folderScanBtn.dataset.bound) {
      folderScanBtn.dataset.bound = '1';
      folderScanBtn.addEventListener('click', scanVmFolder);
    }
    const scanBtn = $('vm-scan-btn');
    if (scanBtn && !scanBtn.dataset.bound) {
      scanBtn.dataset.bound = '1';
      scanBtn.addEventListener('click', scanVmwareVms);
    }
    if ($('vm-scan-list') && vmScanCache.length) renderVmScanList();
  }

  function openSettings(tab) {
    const t = tab || 'theme';
    document.querySelectorAll('.set-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === t));
    document.querySelectorAll('.settings-page').forEach((p) => p.classList.toggle('hidden', p.dataset.page !== t));
    $('settings-modal').classList.remove('hidden');
    if (t === 'canvas') renderBgPreview();
    if (t === 'images') { renderRecommended(); }
    if (t === 'logs') renderLogs();
    if (t === 'vm') renderVmSettings();
  }
  $('btn-settings').addEventListener('click', () => openSettings('theme'));
  $('btn-settings-close').addEventListener('click', () => $('settings-modal').classList.add('hidden'));
  $('btn-settings-done').addEventListener('click', () => $('settings-modal').classList.add('hidden'));
  document.querySelectorAll('.set-tab').forEach((b) => {
    b.addEventListener('click', () => openSettings(b.dataset.tab));
  });

  // ---------- 设置：通用滑块 / 复选框 ----------
  const bindRange = (id, key, after) => {
    const elx = $(id);
    if (!elx) return;
    elx.addEventListener('input', (e) => {
      settings[key] = +e.target.value;
      const out = $(id + '-val');
      if (out) out.textContent = +e.target.value + (id === 'toolbox-font' ? 'px' : '%');
      saveSettings();
      if (after) after();
    });
  };
  bindRange('canvas-opacity', 'canvasOpacity', applyCanvasBg);
  bindRange('canvas-base-opacity', 'canvasBaseOpacity', applyCanvasBg);
  bindRange('canvas-pattern-opacity', 'canvasPatternOpacity', applyCanvasBg);
  bindRange('float-opacity', 'floatOpacity', applySettings);
  bindRange('toolbox-font', 'toolboxFont', applySettings);
  bindRange('host-card-opacity', 'hostCardOpacity', applySettings);

  const bindCheck = (id, key, after) => {
    const elx = $(id);
    if (!elx) return;
    elx.addEventListener('change', (e) => {
      settings[key] = e.target.checked;
      saveSettings();
      if (after) after();
    });
  };
  bindCheck('opt-dyn-bg', 'dynBg', () => { applyCanvasBg(); });
  bindCheck('opt-host-stats', 'showHostStats', () => { applySettings(); refreshHostStats(); });
  bindCheck('opt-merge-window', 'mergeWindow');
  bindCheck('opt-show-icon', 'showIcon', render);
  bindCheck('opt-show-name', 'showName', render);
  bindCheck('opt-show-status', 'showStatus', render);
  bindCheck('opt-show-ip', 'showIp', render);
  bindCheck('opt-show-minimap', 'showMinimap', applySettings);
  bindCheck('opt-show-controls', 'showControls', applySettings);
  document.querySelectorAll('input[name=dragmode]').forEach((r2) => {
    r2.addEventListener('change', () => {
      settings.dragMode = r2.value;
      saveSettings();
      showToast('拖拽方式：' + (r2.value === 'native' ? 'HTML5 原生' : '自绘'));
    });
  });
  document.querySelectorAll('input[name=netcli-style]').forEach((r2) => {
    r2.addEventListener('change', () => {
      settings.netdevStyle = r2.value;
      saveSettings();
      showToast('网络设备 CLI：' + (r2.value === 'huawei' ? '华为 VRP（eNSP 同款）' : '思科 IOS') + '，新开的控制台生效');
    });
  });

  // 画布自定义背景图
  $('bg-image').addEventListener('change', (e) => {
    const f = e.target.files && e.target.files[0];
    if (!f) return;
    if (f.size > 4 * 1024 * 1024) { showToast('图片太大（>4MB），换小一点的'); return; }
    const fr = new FileReader();
    fr.onload = () => {
      settings.bgImage = String(fr.result);
      settings.canvasBg = 'image';
      saveSettings();
      applyCanvasBg();
      renderBgPreview();
      showToast('已应用自定义画布背景');
    };
    fr.readAsDataURL(f);
  });
  $('btn-bg-clear').addEventListener('click', () => {
    settings.bgImage = '';
    settings.canvasBg = 'hex';
    saveSettings();
    applyCanvasBg();
    renderBgPreview();
    renderCanvasBgList();
    showToast('已清除自定义背景');
  });

  // ---------- 设置：镜像搜索（效果同 docker search，按下载量排序） ----------
  function fmtCount(n) {
    if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
    return String(n);
  }

  function searchResultHtml(r) {
    const official = r.official ? '<span class="repo-chip on">官方</span>' : '';
    const local = r.existing ? '<span class="repo-chip on">已在本机</span>' : '';
    const btn = r.existing
      ? '<button class="repo-add primary" data-img="' + escapeHtml(r.name) + '">加入左侧栏</button>'
      : '<button class="repo-pull primary" data-img="' + escapeHtml(r.name) + '">拉取</button>';
    return '<div class="repo-card">'
      + '<div class="repo-head"><span class="repo-name">' + escapeHtml(r.name) + '</span>' + official + local
      + '<span class="repo-chip">⬇ ' + fmtCount(r.pulls) + '</span>'
      + '<span class="repo-chip">★ ' + fmtCount(r.stars) + '</span></div>'
      + '<div class="repo-desc">' + escapeHtml(r.description || '') + '</div>'
      + '<div class="repo-actions">' + btn + '</div></div>';
  }

  function imageSearchAddToPalette(img, btn) {
    const card = btn.closest('.repo-card');
    if (!card) return;
    let chooser = card.querySelector('.palette-chooser');
    if (chooser) { chooser.remove(); return; }
    chooser = document.createElement('div');
    chooser.className = 'palette-chooser';
    const tip = document.createElement('p');
    tip.className = 'muted';
    tip.style.margin = '4px 0';
    tip.textContent = '选择加到左侧栏的哪个分类：';
    chooser.appendChild(tip);
    const name = img.split('/').pop().split(':')[0];
    allGroups().forEach((g) => {
      const c = document.createElement('button');
      c.className = 'chip';
      c.textContent = (g.icon || '') + ' ' + g.label;
      c.addEventListener('click', () => {
        settings.customDevices = settings.customDevices || [];
        if (!settings.customDevices.find((x) => x.image === img)) {
          settings.customDevices.push({ id: uid(), name: name, image: img, group: g.id });
        }
        saveSettings();
        renderPalette();
        chooser.remove();
        btn.textContent = '已加入 ' + g.label;
        btn.disabled = true;
        showToast('已加入左侧栏「' + g.label + '」：' + name, 4000);
      });
      chooser.appendChild(c);
    });
    card.appendChild(chooser);
  }

  async function imageSearch(query) {
    const box = $('image-search-results');
    if (!box) return;
    box.innerHTML = '<p class="muted">搜索中…</p>';
    let results = [];
    try {
      const d = await api('/api/image-search?q=' + encodeURIComponent(query));
      results = d.results || [];
    } catch (e) {
      box.innerHTML = '<p class="muted">搜索失败：' + escapeHtml(e.message) + '</p>';
      return;
    }
    if (!results.length) { box.innerHTML = '<p class="muted">没有结果</p>'; return; }
    box.innerHTML = results.map(searchResultHtml).join('');
    // 本地已有的镜像：直接「加入左侧栏」
    box.querySelectorAll('.repo-add').forEach((b) => {
      b.addEventListener('click', () => imageSearchAddToPalette(b.dataset.img, b));
    });
    box.querySelectorAll('.repo-pull').forEach((b) => {
      b.addEventListener('click', async () => {
        const img = b.dataset.img;
        b.disabled = true;
        b.textContent = '拉取中…';
        try {
          await api('/api/images/pull-bg', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ image: img }),
          });
        } catch (e) {
          b.textContent = '拉取'; b.disabled = false;
          showToast('拉取失败：' + e.message, 5000);
          return;
        }
        let attempts = 0;
        const poll = async () => {
          let st;
          try { st = await api('/api/images/pull-bg?image=' + encodeURIComponent(img)); }
          catch (e) { b.textContent = '拉取'; b.disabled = false; return; }
          if (st.status === 'pulling') {
            b.textContent = '拉取中 ' + Math.round(st.percent || 0) + '%';
            setTimeout(poll, 1800);
          } else if (st.status === 'done') {
            b.textContent = '加入左侧栏';
            b.className = 'repo-add primary';
            b.disabled = false;
            b.onclick = () => imageSearchAddToPalette(img, b);
            showToast('镜像拉取完成：' + img, 4000);
          } else if (st.status === 'error') {
            b.textContent = '拉取失败，重试'; b.disabled = false;
            showToast('拉取失败：' + (st.error || img), 5000);
          } else if (st.status === 'idle') {
            if (st.existing) {
              b.textContent = '加入左侧栏';
              b.className = 'repo-add primary';
              b.disabled = false;
              b.onclick = () => imageSearchAddToPalette(img, b);
              showToast('镜像已在本地：' + img, 4000);
            } else if (attempts < 4) {
              attempts++;
              b.textContent = '拉取中…';
              setTimeout(poll, 1500);
            } else {
              b.textContent = '拉取'; b.disabled = false;
            }
          } else {
            b.textContent = '拉取'; b.disabled = false;
          }
        };
        setTimeout(poll, 1200);
      });
    });
  }

  $('btn-image-search').addEventListener('click', () => {
    const q = $('image-search-input').value.trim();
    if (q) imageSearch(q); else showToast('输入要搜索的镜像名');
  });
  $('image-search-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      const q = e.target.value.trim();
      if (q) imageSearch(q);
    }
  });
  $('image-search-input').addEventListener('input', () => {
    if (!$('image-search-input').value.trim()) {
      const box = $('image-search-results');
      if (box) box.innerHTML = '';
    }
  });

  // ---------- 设置：推荐容器 ----------
  let recItems = [];
  let recFilter = '全部';

  function recCardHtml(it) {
    const chips = [];
    if (it.existing) chips.push('<span class="repo-chip on">本地已有</span>');
    const pulling = it.pull && it.pull.status === 'pulling';
    if (pulling) chips.push('<span class="repo-chip busy">拉取中 ' + Math.round(it.pull.percent || 0) + '%</span>');
    if (it.pull && it.pull.status === 'error') chips.push('<span class="repo-chip">拉取失败</span>');
    const acts = [];
    if (it.existing) {
      acts.push('<button class="repo-add primary" data-id="' + it.id + '">加入左侧栏</button>');
    } else if (pulling) {
      acts.push('<div class="repo-prog"><i style="width:' + Math.round(it.pull.percent || 0) + '%"></i></div>');
    } else {
      acts.push('<button class="repo-pull primary" data-id="' + it.id + '">下载</button>');
    }
    return '<div class="repo-card">'
      + '<div class="repo-head"><span class="repo-name">' + escapeHtml(it.name) + '</span>' + chips.join('')
      + '<span class="repo-chip">' + escapeHtml(it.category) + '</span></div>'
      + '<div class="repo-img">' + escapeHtml(it.image) + '</div>'
      + '<div class="repo-meta">约 ' + it.size_mb + 'MB'
      + (it.ports && it.ports.length ? ' · 端口 ' + it.ports.join('/') : '')
      + (it.login ? ' · 登录 ' + escapeHtml(it.login) : '') + '</div>'
      + '<div class="repo-desc">' + escapeHtml(it.desc || '') + '</div>'
      + '<div class="repo-actions">' + acts.join('') + '</div>'
      + '</div>';
  }

  function recRender() {
    const tabs = $('recommended-tabs');
    const list = $('recommended-list');
    if (!tabs || !list) return;
    const cats = ['全部', ...new Set(recItems.map((i) => i.category))];
    tabs.innerHTML = cats.map((c) => '<button class="repo-tab' + (c === recFilter ? ' active' : '') + '" data-cat="' + escapeHtml(c) + '">' + escapeHtml(c) + '</button>').join('');
    const shown = recFilter === '全部' ? recItems : recItems.filter((i) => i.category === recFilter);
    list.innerHTML = shown.map(recCardHtml).join('') || '<p class="muted">没有匹配的镜像</p>';
    tabs.querySelectorAll('.repo-tab').forEach((b) => {
      b.addEventListener('click', () => { recFilter = b.dataset.cat; recRender(); });
    });
    list.querySelectorAll('.repo-pull').forEach((b) => {
      b.addEventListener('click', async () => {
        b.disabled = true;
        try {
          await api('/api/image-repo/' + b.dataset.id + '/pull', { method: 'POST' });
          const it = recItems.find((x) => x.id === b.dataset.id);
          if (it) it.pull = { status: 'pulling', percent: 0, last: '已提交，开始拉取…' };
          recRender();
          recPoll();
        } catch (e) { showToast('拉取失败：' + e.message, 5000); b.disabled = false; }
      });
    });
    list.querySelectorAll('.repo-add').forEach((b) => {
      b.addEventListener('click', () => {
        const it = recItems.find((x) => x.id === b.dataset.id);
        if (it) imageSearchAddToPalette(it.image, b);
      });
    });
  }

  let recPollTimer = null;
  async function recPoll() {
    clearTimeout(recPollTimer);
    const busy = recItems.filter((i) => i.pull && i.pull.status === 'pulling');
    if (!busy.length) return;
    for (const it of busy) {
      try {
        const d = await api('/api/image-repo/' + it.id + '/pull');
        it.pull = d;
        if (d.status === 'done') { it.existing = true; showToast('镜像拉取完成：' + it.image, 4000); }
      } catch (e) { /* 忽略单次失败 */ }
    }
    recRender();
    if (recItems.some((i) => i.pull && i.pull.status === 'pulling')) {
      recPollTimer = setTimeout(recPoll, 1800);
    }
  }

  async function renderRecommended() {
    const list = $('recommended-list');
    if (!list) return;
    try {
      const d = await api('/api/image-repo');
      recItems = d.items || [];
      recRender();
      recPoll();
    } catch (e) {
      list.innerHTML = '<p class="muted">读取失败：' + escapeHtml(e.message) + '</p>';
    }
  }

  // ---------- 设置：运行模式 ----------
  // 运行模式页已移除（2026-12-09 按用户要求），保留后端健康检查供顶栏徽章使用
  async function refreshModeInfo() {
    try {
      const h = await api('/api/runtime/health');
      logAction('后端健康检查：' + (h.docker ? 'Docker ' + h.version : 'Docker 不可用'));
    } catch (e) { /* 忽略 */ }
  }

  // ---------- 设置：资源清理 ----------
  $('btn-cleanup-scan').addEventListener('click', async () => {
    const out = $('cleanup-out');
    out.textContent = '扫描中…';
    try {
      const r = await api('/api/cleanup/scan');
      const lines = [];
      lines.push('孤儿容器 ' + (r.containers || []).length + ' 个');
      (r.containers || []).forEach((c) => lines.push('  ' + c));
      lines.push('孤儿网络 ' + (r.networks || []).length + ' 个');
      (r.networks || []).forEach((n) => lines.push('  ' + n));
      out.textContent = lines.join('\n');
    } catch (e) { out.textContent = '扫描失败：' + e.message; }
  });
  $('btn-cleanup-run').addEventListener('click', async () => {
    const out = $('cleanup-out');
    out.textContent = '清理中…';
    try {
      const r = await api('/api/cleanup/run', { method: 'POST' });
      out.textContent = '已删除容器 ' + r.removed_containers + ' 个、网络 ' + r.removed_networks + ' 个';
      logAction('资源清理：容器 ' + r.removed_containers + ' / 网络 ' + r.removed_networks);
    } catch (e) { out.textContent = '清理失败：' + e.message; }
  });

  // ---------- 设置：日志 ----------
  const LOG_KEY = 'shapan-logs';
  function readLogs() {
    try {
      const raw = JSON.parse(localStorage.getItem(LOG_KEY) || '[]');
      const cut = Date.now() - 3 * 24 * 3600 * 1000;
      return raw.filter((x) => x.t >= cut).slice(-300);
    } catch (e) { return []; }
  }
  function logAction(text, level) {
    const logs = readLogs();
    logs.push({ t: Date.now(), text: text, level: level || 'info' });
    try { localStorage.setItem(LOG_KEY, JSON.stringify(logs.slice(-300))); } catch (e) { /* 忽略 */ }
  }
  function renderLogs() {
    const out = $('logs-out');
    if (!out) return;
    const logs = readLogs();
    out.textContent = logs.length ? logs.slice().reverse().map((l) => {
      const d = new Date(l.t);
      const p2 = (n) => String(n).padStart(2, '0');
      return '[' + p2(d.getHours()) + ':' + p2(d.getMinutes()) + '] ' + l.text;
    }).join('\n') : '暂无操作日志，去画布上做点操作吧';
  }
  $('btn-logs-clear').addEventListener('click', () => {
    localStorage.removeItem(LOG_KEY);
    renderLogs();
  });
  $('canvas-opacity').addEventListener('input', (e) => {
    settings.canvasOpacity = +e.target.value;
    $('canvas-opacity-val').textContent = settings.canvasOpacity + '%';
    saveSettings();
    applyCanvasBg();
  });
  $('float-opacity').addEventListener('input', (e) => {
    settings.floatOpacity = +e.target.value;
    $('float-opacity-val').textContent = settings.floatOpacity + '%';
    saveSettings();
    applySettings();
  });
  $('toolbox-font').addEventListener('input', (e) => {
    settings.toolboxFont = +e.target.value;
    $('toolbox-font-val').textContent = settings.toolboxFont + 'px';
    saveSettings();
    applySettings();
  });
  $('opt-host-stats').addEventListener('change', (e) => {
    settings.showHostStats = e.target.checked;
    saveSettings();
    applySettings();
  });

  // ---------- 工具箱 ----------
  let tbOp = TB_OPS[0];
  function b64encode(s) {
    const bytes = new TextEncoder().encode(s);
    let bin = '';
    bytes.forEach((b) => { bin += String.fromCharCode(b); });
    return btoa(bin);
  }
  function b64decode(s) {
    const bin = atob(s.replace(/\s/g, ''));
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder().decode(bytes);
  }
  function hexEncode(s) {
    return Array.from(new TextEncoder().encode(s)).map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  function hexDecode(s) {
    const h = s.replace(/\s/g, '');
    if (!/^[0-9a-fA-F]*$/.test(h) || h.length % 2) throw new Error('十六进制格式不对（须为偶数位 0-9a-f）');
    const bytes = new Uint8Array(h.length / 2);
    for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(h.slice(i * 2, i * 2 + 2), 16);
    return new TextDecoder().decode(bytes);
  }
  async function sha256hex(s) {
    const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
    return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  function renderTbOps(filter) {
    const ul = $('tb-op-list');
    ul.innerHTML = '';
    TB_OPS.filter((o) => !filter || o.name.includes(filter)).forEach((o) => {
      const li = document.createElement('li');
      li.textContent = o.name;
      if (tbOp.id === o.id) li.classList.add('active');
      li.addEventListener('click', () => { tbOp = o; renderTbOps($('tb-search').value.trim()); runToolbox(); });
      ul.appendChild(li);
    });
  }
  async function runToolbox() {
    const input = $('tb-input').value;
    const t0 = performance.now();
    try {
      const out = await tbOp.run(input);
      $('tb-output').value = out;
      $('tb-meta').textContent = '输入 ' + input.length + ' 字符 · 输出 ' + String(out).length + ' 字符 · ' + Math.round(performance.now() - t0) + 'ms';
    } catch (e) {
      $('tb-output').value = '';
      $('tb-meta').textContent = '出错：' + e.message;
    }
  }
  $('tb-search').addEventListener('input', (e) => renderTbOps(e.target.value.trim()));
  $('tb-input').addEventListener('input', () => { if ($('tb-auto').checked) runToolbox(); });
  $('tb-run').addEventListener('click', runToolbox);
  $('tb-copy').addEventListener('click', () => {
    const out = $('tb-output');
    out.select();
    document.execCommand('copy');
    showToast('已复制结果');
  });
  $('tb-clear-io').addEventListener('click', () => {
    $('tb-input').value = '';
    $('tb-output').value = '';
    $('tb-meta').textContent = '';
  });

  // ---------- 启动闪屏 ----------
  const splash = $('splash');
  let splashTimer = null;
  let splashNet = null;

  // ===== 开屏动画：网络拓扑构建（节点漂移 + 近邻连线 + 数据包流动）=====
  // 主题：画布模拟真实网络——节点像路由/主机，线是链路，光点是沿链路跑的数据包
  function createNetField(canvas) {
    const ctx = canvas.getContext('2d');
    const N = 22;
    const nodes = [];
    const packets = [];
    let raf = null, running = false, last = 0;
    const colors = { a: [34, 211, 238], b: [251, 191, 36] };
    function rgb(c, alpha) { return `rgba(${c[0]},${c[1]},${c[2]},${alpha})`; }
    function resize() {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth || window.innerWidth;
      const h = canvas.clientHeight || window.innerHeight;
      canvas.width = w * dpr; canvas.height = h * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return [w, h];
    }
    function seed() {
      nodes.length = 0; packets.length = 0;
      for (let i = 0; i < N; i++) {
        nodes.push({
          x: 0.08 + Math.random() * 0.84, y: 0.1 + Math.random() * 0.8,
          vx: (Math.random() - 0.5) * 0.00035, vy: (Math.random() - 0.5) * 0.00035,
          r: 1.8 + Math.random() * 3.2,
          core: i === 0, pulse: Math.random() * Math.PI * 2,
        });
      }
      nodes[0].x = 0.5; nodes[0].y = 0.5; nodes[0].r = 5.5;
    }
    function links(w, h) {
      const out = [];
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const dx = (nodes[i].x - nodes[j].x) * w, dy = (nodes[i].y - nodes[j].y) * h;
          const d = Math.hypot(dx, dy);
          const max = nodes[i].core || nodes[j].core ? 260 : 150;
          if (d < max) out.push([i, j, d / max]);
        }
      }
      return out;
    }
    function loop(ts) {
      if (!running) return;
      const dt = Math.min(60, ts - last || 16); last = ts;
      const [w, h] = resize();
      // 漂移
      for (const n of nodes) {
        if (n.core) continue;
        n.x += n.vx * dt; n.y += n.vy * dt;
        if (n.x < 0.05 || n.x > 0.95) n.vx *= -1;
        if (n.y < 0.08 || n.y > 0.92) n.vy *= -1;
      }
      ctx.clearRect(0, 0, w, h);
      const ls = links(w, h);
      // 连线（近的亮、远的淡）
      for (const [i, j, t] of ls) {
        ctx.strokeStyle = rgb(colors.a, 0.05 + (1 - t) * 0.22);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(nodes[i].x * w, nodes[i].y * h);
        ctx.lineTo(nodes[j].x * w, nodes[j].y * h);
        ctx.stroke();
      }
      // 数据包：沿连线流动
      for (const [i, j, t] of ls) {
        let p = packets.find((p) => p.i === i && p.j === j);
        if (!p && Math.random() < 0.004) { packets.push({ i, j, t: 0, sp: 0.0035 + Math.random() * 0.005 }); }
      }
      for (let k = packets.length - 1; k >= 0; k--) {
        const p = packets[k];
        const line = ls.find(([i, j]) => i === p.i && j === p.j);
        if (!line) { packets.splice(k, 1); continue; }
        p.t += p.sp * dt;
        if (p.t >= 1) packets.splice(k, 1);
        else {
          const a = nodes[p.i], b = nodes[p.j];
          const x = (a.x + (b.x - a.x) * p.t) * w;
          const y = (a.y + (b.y - a.y) * p.t) * h;
          ctx.fillStyle = rgb(colors.b, 0.95);
          ctx.beginPath(); ctx.arc(x, y, 2.2, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = rgb(colors.b, 0.25);
          ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI * 2); ctx.fill();
        }
      }
      // 节点（呼吸光晕）
      for (const n of nodes) {
        n.pulse += 0.02;
        const breathe = 0.75 + 0.25 * Math.sin(n.pulse);
        const c = n.core ? colors.b : colors.a;
        ctx.fillStyle = rgb(c, 0.12 * breathe);
        ctx.beginPath(); ctx.arc(n.x * w, n.y * h, n.r * 3.2, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = rgb(c, 0.85);
        ctx.beginPath(); ctx.arc(n.x * w, n.y * h, n.r, 0, Math.PI * 2); ctx.fill();
      }
      raf = requestAnimationFrame(loop);
    }
    return {
      setColors(a, b) { colors.a = a; colors.b = b; },
      resize() { resize(); },
      start() {
        seed();
        if (!running) { running = true; raf = requestAnimationFrame(loop); }
      },
      stop() { running = false; if (raf) cancelAnimationFrame(raf); },
    };
  }
  function drawSplashNet() {
    if (!splashNet) splashNet = createNetField($('splash-bg'));
    const cs = getComputedStyle(document.body);
    splashNet.setColors(
      (cs.getPropertyValue('--accent') || '#22d3ee').trim(),
      (cs.getPropertyValue('--accent2') || '#fbbf24').trim()
    );
    splashNet.resize();
    splashNet.start();
  }
  function enterApp() {
    if (splash.classList.contains('hidden')) return;
    clearInterval(splashTimer);
    if (splashNet) splashNet.stop();
    splash.classList.add('hidden');
    $('app').classList.remove('hidden');
  }
  function initSplash() {
    drawSplashNet();
    splash.addEventListener('pointerdown', () => enterApp());
    document.addEventListener('keydown', (e) => {
      if (!splash.classList.contains('hidden')) enterApp();
    });
    window.addEventListener('resize', () => {
      if (!splash.classList.contains('hidden')) drawSplashNet();
    });
  }

  // ---------- 启动 ----------
  applySettings();
  renderTbOps('');
  initSplash();
  applyZoom();
  function sizeMinimapToViewport() {
    const svg = $('minimap-svg');
    if (!svg) return;
    const w = Math.max(150, Math.min(280, Math.round(window.innerWidth * 0.155)));
    const h = Math.round(w * 0.75);
    if (Number(svg.getAttribute('width')) !== w) {
      svg.setAttribute('width', w);
      svg.setAttribute('height', h);
    }
  }
  function refreshMinimap() {
    sizeMinimapToViewport();
    if (typeof renderMinimap === 'function') renderMinimap();
  }
  window.addEventListener('resize', refreshMinimap);
  if (window.ResizeObserver) {
    new ResizeObserver(() => {
      if (canvasHex && settings.canvasBg === 'hex') canvasHex.resize();
      sizeMinimapToViewport();
    }).observe($('canvas-wrap'));
  }
  api('/api/devices').then((data) => { devices = data.devices || []; renderPalette(); })
    .catch((e) => setStatus('加载设备目录失败：' + e.message, false));
  refreshHostStats();
  setInterval(refreshHostStats, 10000);
  api('/api/runtime/health').then((h) => {
    const b = $('engine-badge');
    if (!b) return;
    b.classList.add(h.docker ? 'ok' : 'bad');
    b.textContent = h.docker ? '⚙ docker ' + (h.version || '') : '⚙ docker 不可用';
    b.title = h.docker ? 'Docker ' + h.version : (h.error || 'Docker 不可用');
  }).catch(() => {});
  render();
  ensureImplicitTopo();
})();
