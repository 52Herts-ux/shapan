// noVNC 桥：把 RFB 客户端挂到 window，供普通 script 的 app.js 使用
import RFB from './core/rfb.js';

window.RFB = RFB;
window.__novncReady = true;
window.dispatchEvent(new Event('novnc-ready'));
