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
  <div class="brand">XENON <small>本地面板</small></div>
  <div class="meta" id="meta"></div>
  <div class="dot" id="conn" title="未连接"></div>
</header>
<main>
  <section class="left">
    <div class="banner" id="banner"></div>
    <div class="transcript" id="transcript"></div>
    <div id="live"></div>
    <div id="cards"></div>
    <div id="acmenu" class="hidden"></div>
    <form id="composer">
      <textarea id="input" rows="2" placeholder="输入任务，或 /命令。Enter 执行，Shift+Enter 换行"></textarea>
      <button class="primary" type="submit">发送</button>
    </form>
  </section>
  <section class="right">
    <nav id="tabs"></nav>
    <div id="grid">
      <div class="gridcell" id="cell-overview"></div>
      <div class="gridcell" id="cell-diff"></div>
      <div class="gridcell" id="cell-timeline"></div>
      <div class="gridcell" id="cell-evidence"></div>
    </div>
    <div class="panel" id="panel"><div class="empty">加载中…</div></div>
  </section>
</main>
<div class="help hidden" id="help">
  <h4>键位</h4>
  <ul>
    <li>Enter 执行 · Shift+Enter 换行</li>
    <li>/ 补全命令（↑/↓ 选择，Tab 补全）</li>
    <li>1-9 切换右侧面板</li>
    <li>j / k 滚动面板</li>
    <li>? 显示 / 隐藏本帮助</li>
    <li>宽屏（≥1400px）默认四宫格；点标签回到单页</li>
  </ul>
</div>
<script>
${DASHBOARD_SCRIPT}
</script>
</body>
</html>
`;
