/**
 * The dashboard page: one self-contained document, served from memory.
 *
 * No build step and no CDN: the whole point is that a local, offline panel can
 * be trusted.  It renders the same `AppState` the terminal renders plus the
 * read-only query panels, and it sends actions back through `/api/action` —
 * the same four things a keystroke in the terminal can do.
 *
 * The document is assembled from three source modules so the CSS and the
 * inline script are not buried inside one template literal:
 *   * `style.ts`  — the stylesheet (`DASHBOARD_CSS`)
 *   * `script.ts` — the inline browser script (`DASHBOARD_SCRIPT`)
 *   * this file   — the HTML shell and the `DASHBOARD_HTML` composition.
 */

import { DASHBOARD_CSS } from './style.js';
import { DASHBOARD_SCRIPT } from './script.js';

export const DASHBOARD_HTML = String.raw`<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Xenon Dashboard</title>
<style>
${DASHBOARD_CSS}
</style>
</head>
<body>
<header>
  <div class="brand"><svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M2 3h6l14 18h-6Z" fill="currentColor"/><path d="M16 3h6l-6 8-3-4ZM8 13l3 4-3 4H2Z" fill="#a2a4ff"/></svg>XENON</div>
  <span id="project"></span>
  <details id="session">
    <summary>会话信息</summary>
    <div class="meta" id="meta"></div>
  </details>
  <div class="dot" id="conn" role="status" title="正在连接">正在连接</div>
  <button id="shortcuts" aria-label="快捷键" title="快捷键 (?)">?</button>
</header>
<main>
  <section class="left">
    <div class="panehead"><strong>对话</strong><span id="phase" role="status"></span><span id="context"></span></div>
    <div class="banner" id="banner" role="alert"></div>
    <div class="transcript" id="transcript"></div>
    <div id="live"></div>
    <div id="cards"></div>
    <div id="acmenu" class="hidden"></div>
    <form id="composer">
      <textarea id="input" aria-label="任务或命令" rows="2" placeholder="输入任务，或 /命令。Enter 执行，Shift+Enter 换行"></textarea>
      <button id="send" class="primary" type="submit">发送</button>
      <button id="stop" class="hidden" type="button">停止</button>
      <div id="runtime"></div>
    </form>
  </section>
  <section class="right">
    <nav id="tabs" aria-label="会话面板"></nav>
    <div id="grid">
      <div class="gridcell" id="cell-overview"></div>
      <div class="gridcell" id="cell-diff"></div>
      <div class="gridcell" id="cell-timeline"></div>
      <div class="gridcell" id="cell-evidence"></div>
    </div>
    <div id="guide"></div>
    <div class="panel" id="panel"><div class="empty">加载中…</div></div>
  </section>
</main>
<div class="help hidden" id="help">
  <button id="dismiss" aria-label="关闭快捷键">×</button><h4>快捷键</h4>
  <ul>
    <li>Enter 执行 · Shift+Enter 换行</li>
    <li>/ 补全命令（↑/↓ 选择，Tab 补全）</li>
    <li>1–4 总览、改动、执行、证据</li>
    <li>5–9 计划、审批、成本、工作区、会话</li>
    <li>j / k 滚动面板</li>
    <li>? 显示 / 隐藏本帮助</li>
    <li>宽屏任务可用四宫格，点标签回到单页</li>
  </ul>
</div>
<script>
${DASHBOARD_SCRIPT}
</script>
</body>
</html>
`;
