/**
 * The dashboard's inline script, kept as a raw template literal.
 *
 * Static labels and report views are interpolated at build time.
 * Browser data is escaped where it is rendered.
 */

import { evidenceLabels } from '../presentation.js';
import { REPORT_VIEWS } from './report.js';

export const DASHBOARD_SCRIPT = String.raw`'use strict';
var evidenceLabels = ${JSON.stringify(evidenceLabels)};
${REPORT_VIEWS}
var BT = String.fromCharCode(96);
var token = new URLSearchParams(location.search).get('t') || '';
var state = null;
var commandRunning = null;
var activeTab = 'overview';
var layout = 'auto';  // auto | grid | tabs
var acIndex = 0;
var acItems = [];
var lastDiff = null;
var lastDiffMode = 'unified';
var lastTurnId = '';
var gridLoadedAt = 0;
var gridGeneration = 0;
var lastGridKey = '';
var lastRev = -1;
var sending = false;
var refreshTimer = null;
var lastPanelKey = '';
var answeredApproval = null;
var TABS = [
  ['overview', '总览'], ['diff', 'Diff'], ['timeline', '执行过程'],
  ['evidence', '证据链'], ['plan', '计划'], ['approvals', '审批'],
  ['cost', '成本'], ['workspace', '工作区'], ['sessions', '会话']
];

function $(id) { return document.getElementById(id); }

// Replacing innerHTML is the page's only expensive operation: it throws away
// and rebuilds every node, which flickers, resets scroll anchoring and kills
// focus.  Every renderer goes through paint(), which writes only when the
// markup actually changed.  A frame that reports the same facts (the common
// case: a status poll during a turn) then costs nothing at all.
var painted = typeof WeakMap === 'function' ? new WeakMap() : null;
function paint(node, html) {
  if (!node) return false;
  if (painted && painted.get(node) === html) return false;
  if (painted) painted.set(node, html);
  node.innerHTML = html;
  return true;
}
function unpainted(node) { return !painted || !painted.has(node); }

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function md(text) {
  var src = esc(text == null ? '' : String(text));
  var lines = src.split('\n');
  var out = [];
  var inCode = false;
  var inList = false;
  var fence = BT + BT + BT;
  for (var i = 0; i < lines.length; i += 1) {
    var line = lines[i];
    if (line.indexOf(fence) === 0) {
      if (inCode) { out.push('</code></pre>'); inCode = false; }
      else { if (inList) { out.push('</ul>'); inList = false; } out.push('<pre><code>'); inCode = true; }
      continue;
    }
    if (inCode) { out.push(line + '\n'); continue; }
    var h = /^(#{1,4})\s+(.*)$/.exec(line);
    if (h) { if (inList) { out.push('</ul>'); inList = false; } out.push('<h4>' + inline(h[2]) + '</h4>'); continue; }
    var li = /^\s*[-*]\s+(.*)$/.exec(line);
    if (li) { if (!inList) { out.push('<ul>'); inList = true; } out.push('<li>' + inline(li[1]) + '</li>'); continue; }
    if (inList) { out.push('</ul>'); inList = false; }
    out.push(inline(line) + '<br>');
  }
  if (inList) out.push('</ul>');
  if (inCode) out.push('</code></pre>');
  return out.join('');
}

function inline(text) {
  var code = new RegExp(BT + '([^' + BT + ']+)' + BT, 'g');
  return text.replace(code, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
}

function evidenceLabel(value) {
  return Object.prototype.hasOwnProperty.call(evidenceLabels, value) ? evidenceLabels[value] : value;
}

function badge(status) {
  var value = String(status || '未报告');
  var cls = ['verified', 'partial', 'unverified', 'contradicted'].indexOf(value) >= 0 ? value : 'muted';
  return '<span class="badge ' + cls + '" title="' + esc(value) + '">' + esc(evidenceLabel(value)) + '</span>';
}

function table(headers, rows) {
  var html = '<table><thead><tr>';
  for (var i = 0; i < headers.length; i += 1) html += '<th>' + esc(headers[i]) + '</th>';
  html += '</tr></thead><tbody>';
  for (var r = 0; r < rows.length; r += 1) {
    html += '<tr>';
    for (var c = 0; c < rows[r].length; c += 1) html += '<td>' + rows[r][c] + '</td>';
    html += '</tr>';
  }
  return html + '</tbody></table>';
}

function kv(rows) {
  var html = '<table><tbody>';
  for (var i = 0; i < rows.length; i += 1) {
    html += '<tr><th>' + esc(rows[i][0]) + '</th><td>' + esc(rows[i][1]) + '</td></tr>';
  }
  return html + '</tbody></table>';
}

// ── state rendering ────────────────────────────────────────────────
function render(payload) {
  // A malformed bootstrap answer must not blank the panel: keep the last
  // good state and wait for the SSE snapshot.
  if (!payload || !payload.state || payload.rev < lastRev) return;
  var initial = !state;
  var wasRunning = !!(state && state.turn && state.turn.running);
  var oldPrompt = state && state.prompt && state.prompt.id;
  var wasEditing = document.activeElement === $('input') || document.activeElement === $('promptValue');
  state = payload.state;
  commandRunning = payload.commandRunning;
  var previousTurnId = lastTurnId;
  var turnId = String(state.turn && (state.turn.startedAt || state.turn.id) || '');
  if (turnId !== lastTurnId) { lastTurnId = turnId; lastDiff = null; answeredApproval = null; }
  // An answered approval is acknowledged until the turn it belonged to ends.
  if (answeredApproval && answeredApproval.turn && !(state.turn && state.turn.running)) {
    answeredApproval = null;
  }
  // A different request is a different decision: drop any previous note.
  var currentApprovalId = state.turn && state.turn.approval ? state.turn.approval.id : null;
  if (answeredApproval && currentApprovalId && currentApprovalId !== answeredApproval.id) {
    answeredApproval = null;
  }
  lastRev = payload.rev;
  renderMeta();
  renderTranscript();
  renderLive();
  renderCards();
  renderComposerHint();
  if (wasEditing && oldPrompt !== (state.prompt && state.prompt.id)) {
    var field = $(state.prompt ? 'promptValue' : 'input');
    if (field && document.activeElement !== field) field.focus();
  }
  $('banner').textContent = state.error || '';
  applyLayout();
  var boundary = wasRunning !== !!state.turn.running || turnId !== previousTurnId;
  if (boundary && (activeTab === 'timeline' || activeTab === 'evidence')) {
    if (!initial) focusEvent = null;
    loadPanel();
  }
  if (boundary) {
    if (activeTab === 'overview' && !initial) {
      if (refreshTimer) clearTimeout(refreshTimer);
      lastPanelKey = panelKey();
      loadOverview($('panel'));
    }
    lastDiff = null;
    if (activeTab === 'diff') loadPanel();
  }
  if (document.body.classList.contains('gridmode')) {
    // A short turn can finish entirely within the polling interval.
    loadGrid(boundary);
  }
  scheduleRefresh();
}

function isCommand() {
  return $('input').value.trim().charAt(0) === '/';
}

function renderComposerHint() {
  var turn = state.turn || {};
  var running = !!turn.running;
  var busy = ((running || !!commandRunning) && !isCommand()) || !!turn.approval;
  $('phase').textContent = state.prompt ? '等待回答' : turn.cancelling ? '正在停止'
    : turn.approval ? '等待审批' : running ? '执行中' : commandRunning ? '命令执行中'
    : !state.ready ? '正在启动' : state.ready.setupNeeded && !(state.status && state.status.models && state.status.models.length)
    ? '待配置模型' : '等待输入';
  // Keep drafts separate from answers, especially passwords.
  $('composer').classList.toggle('hidden', !!state.prompt);
  $('input').placeholder = state.prompt ? '回答上方的问题（Enter 提交）'
    : busy ? '可先写下下一条任务，当前操作结束后发送'
    : '输入任务，或 /命令。Enter 执行，Shift+Enter 换行';
  $('send').disabled = busy || sending;
  $('send').textContent = sending ? '发送中…' : '发送';
  $('send').classList.toggle('hidden', running && !isCommand());
  $('stop').classList.toggle('hidden', !running);
  $('stop').disabled = !!turn.cancelling;
  $('stop').textContent = turn.cancelling ? '停止中…' : '停止';
  if (state.prompt || busy) hideAcMenu();
}

function formatWindow(tokens) {
  if (tokens >= 1000000) {
    var v = tokens / 1000000;
    return Math.abs(v - Math.round(v)) < 0.05 ? Math.round(v) + 'M' : v.toFixed(1) + 'M';
  }
  if (tokens >= 1000) return Math.round(tokens / 1000) + 'K';
  return String(tokens);
}

function formatDuration(seconds) {
  var total = Math.max(0, Math.floor(seconds));
  var minutes = Math.floor(total / 60);
  var rest = total % 60;
  var mm = minutes % 60;
  if (minutes >= 60) {
    var hours = Math.floor(minutes / 60);
    return hours + ':' + (mm < 10 ? '0' + mm : mm) + ':' + (rest < 10 ? '0' + rest : rest);
  }
  return (minutes < 10 ? '0' + minutes : minutes) + ':' + (rest < 10 ? '0' + rest : rest);
}

function renderMeta() {
  var status = state.status || {};
  var ready = state.ready || {};
  var path = status.cwd || ready.cwd || '';
  $('project').textContent = path;
  $('project').title = path;
  var models = status.models || ready.models || [];
  paint($('runtime'), (models.length ? '<span>' + esc(models.join(', ')) + '</span>' : '') +
    (status.level ? '<b>' + esc(status.level) + '</b>' : ''));
  var parts = [];
  parts.push('目录 <b>' + esc(path) + '</b>');
  if (status.mode || ready.mode) parts.push('循环 <b>' + esc(status.mode || ready.mode) + '</b>');
  if (status.level) parts.push('级别 <b>' + esc(status.level) + '</b>');
  if (status.models && status.models.length) parts.push('模型 <b>' + esc(status.models.join(', ')) + '</b>');
  if (ready.version) parts.push('版本 <b>' + esc(ready.version) + '</b>');
  // Live session facts the terminal status bar shows but the dashboard used to
  // drop: context window, cache/cost/savings, the /compact warning, message
  // count and session duration.
  var pct = status.context_used_pct != null ? status.context_used_pct * 100 : undefined;
  paint($('context'), (status.needs_compact ? '<b>⚠ /compact</b> ' : '') +
    (pct == null ? '' : '上下文 ' + esc(pct.toFixed(1)) + '% <meter aria-label="上下文用量" min="0" max="100" value="' + esc(pct) + '"></meter>'));
  if (pct !== undefined) {
    parts.push('上下文 <b>' + esc(pct.toFixed(1)) + '%' +
      (status.max_tokens ? ' · ' + esc(formatWindow(status.max_tokens)) : '') + '</b>');
  }
  var led = [];
  if (status.cache_hit_pct != null) led.push('缓存 ' + esc(status.cache_hit_pct.toFixed(0)) + '%');
  if (status.cost_cny != null) led.push('¥' + esc(status.cost_cny < 0.01 ? '<0.01' : status.cost_cny.toFixed(2)));
  if (status.savings_pct != null) led.push('省 ' + esc(status.savings_pct) + '%');
  if (status.messages != null) led.push(esc(status.messages) + ' 条消息');
  if (status.session_elapsed_seconds != null) led.push(esc(formatDuration(status.session_elapsed_seconds)));
  if (status.streaming != null) led.push(status.streaming ? '流式输出' : '非流式输出');
  if (led.length) parts.push(led.join(' · '));
  if (status.needs_compact) parts.push('<b style="color:var(--amber)">⚠ /compact</b>');
  paint($('meta'), '<span>' + parts.join('</span><span>') + '</span>');
}

function hasConversation(blocks) {
  for (var i = 0; i < blocks.length; i += 1) {
    if (blocks[i].kind !== 'notice') return true;
  }
  return false;
}

/** The empty-session identity card: mirrors the terminal's WelcomeCard +
 *  StartupSummary (XENON brand, LOOP/MODEL facts, setup/model-count guidance,
 *  provider failures) so a fresh dashboard is not blank where the TUI is not. */
function welcomeCard() {
  var ready = state.ready;
  if (!ready) return '';
  var models = ready.models || [];
  var first = models[0];
  var extra = models.length > 1 ? ' +' + (models.length - 1) : '';
  var model = first ? first + extra : '未配置 — 输入 /setup 开始';
  var setup = ready.setupNeeded && !(state.status && state.status.models && state.status.models.length);
  var html = '<div class="card welcome"><div class="brand">XENON';
  if (ready.version) html += ' <small>v' + esc(ready.version) + '</small>';
  html += '</div><div class="tagline">' + (setup ? '先连接一个模型' : '今天想完成什么？') + '</div>';
  html += '<div class="sub">' + (setup
    ? '选择「配置模型」，再按 Enter 启动向导。配置完成后就可以在这里发送任务。'
    : '在下方描述任务，或选一条命令填入输入框。按 Enter 发送。') + '</div>';
  html += '<div class="btns"><button class="primary" data-fill="' + (setup ? '/setup' : '/model') + '">' +
    (setup ? '配置模型' : '切换模型') + '</button><button data-fill="/help">查看命令</button></div>';
  html += '<details class="summary"><summary>启动信息</summary><div class="kv">';
  html += '<div><span>循环</span><b>' + esc(ready.mode || '?') + '</b><small>' + esc(ready.modeDescription || '') + '</small></div>';
  html += '<div><span>模型</span><b>' + esc(model) + '</b></div></div>';
  html += startupSummary(ready) + '</details></div>';
  return html;
}

function startupSummary(ready) {
  var lines = [];
  var loaded = ready.loadedModels || ready.modelCount || 0;
  if (ready.setupNeeded) {
    lines.push('尚未配置 API Key，输入 /setup 进入配置向导');
  } else if (loaded > 0) {
    lines.push(ready.probed
      ? '已准备 ' + loaded + ' 个模型' + (ready.availableProviders ? ' · ' + ready.availableProviders + ' 个提供商' : '') + ' · auto 按任务难度选择'
      : '已加载 ' + loaded + ' 个配置模型 · auto 按任务难度选择 · /model 查看完整目录');
  }
  for (var i = 0; i < (ready.failures || []).length; i += 1) {
    lines.push('<span class="warn">' + esc(ready.failures[i].name) + ' 模型列表不可用：' + esc(ready.failures[i].reason) + '；已跳过</span>');
  }
  return lines.length ? '<div class="sub">' + lines.join('<br>') + '</div>' : '';
}

// The kernel owns the verdict. Keep the answer and outstanding checks in
// view even for turns with hundreds of tool events.
function renderTurn(block) {
  var html = '<article class="turn"><div class="question">' + esc(block.title) + '</div>';
  html += '<div class="speaker"><i aria-hidden="true"></i>Xenon';
  if (block.cancelled) html += '<span class="badge muted">已中断</span>';
  else if (block.tone === 'error') html += '<span class="badge contradicted">执行出错</span>';
  if (block.planned) html += '<span class="badge muted">仅计划</span>';
  if (block.evidence) html += badge(block.evidence);
  html += '</div>';
  if (block.answer) html += '<div class="answer">' + md(block.answer) + '</div>';
  (block.alerts || []).forEach(function (message) {
    if (message !== block.answer) html += '<div class="alert-line">' + esc(message) + '</div>';
  });
  if (block.debt && block.debt.length) {
    html += '<div class="debt"><strong>待人工核对</strong><ul>';
    for (var d = 0; d < block.debt.length; d += 1) {
      var item = block.debt[d];
      html += '<li>' + (item.kind ? '<code>' + esc(item.kind) + '</code> ' : '') + esc(item.reason) + '</li>';
    }
    html += '</ul></div>';
  }
  var lines = block.lines || [];
  var counts = block.metrics ? block.metrics.steps + ' 步 · ' + block.metrics.tool_calls + ' 次工具调用' : '';
  if (lines.length || block.ledger) {
    html += '<details class="trace" data-record="' + esc(block.id) + '"' +
      (!block.answer && lines.length ? ' open' : '') + '><summary>' +
      (lines.length ? '执行记录' : '账本') + ' <span>' + esc(counts) + '</span></summary>';
    if (lines.length) html += '<ol class="lines"><li>' + lines.map(esc).join('</li><li>') + '</li></ol>';
    if (block.ledger) html += '<div class="metrics">账本 ' + esc(block.ledger) + '</div>';
    html += '</details>';
  } else if (counts) html += '<div class="metrics">' + esc(counts) + '</div>';
  return html + '</article>';
}

function renderTranscript() {
  var blocks = state.transcript || [];
  var html = '';
  if (state.ready && !state.turn.running && !hasConversation(blocks)) html += welcomeCard();
  for (var i = 0; i < blocks.length; i += 1) {
    var block = blocks[i];
    // The terminal's launch notice includes the bearer URL. The browser
    // already opened it, so don't repeat it in the visible transcript.
    if (block.kind === 'notice' && token && (block.lines || []).some(function (line) {
      return line.indexOf('?t=' + token) >= 0;
    })) continue;
    if (block.kind === 'turn') {
      html += renderTurn(block);
      continue;
    }
    html += '<div class="block">';
    html += '<div class="head"><span class="title">' + esc(block.title || labelFor(block.kind)) + '</span>';
    html += '</div><div class="body">';
    if (block.answer) html += '<div class="answer">' + md(block.answer) + '</div>';
    if (block.lines && block.lines.length && block.kind !== 'report') {
      html += '<ul class="lines">';
      for (var j = 0; j < block.lines.length; j += 1) html += '<li>' + esc(block.lines[j]) + '</li>';
      html += '</ul>';
    }
    if (block.report) html += renderReport(block.report);
    html += '</div></div>';
  }
  var box = $('transcript');
  var atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 40;
  var expanded = Array.from(box.querySelectorAll('details[data-record][open]'), function (node) {
    return node.getAttribute('data-record');
  });
  var changed = paint(box, html || '<div class="empty">还没有对话。在下方输入任务，或在终端里继续。</div>');
  if (changed) {
    box.querySelectorAll('details[data-record]').forEach(function (node) {
      if (expanded.includes(node.getAttribute('data-record'))) node.open = true;
    });
    var fills = box.querySelectorAll('button[data-fill]');
    for (var f = 0; f < fills.length; f += 1) {
      fills[f].onclick = function () {
        if (state.prompt || commandRunning) return;
        var input = $('input');
        if (!input.value.trim() || input.value === '/help' || input.value === '/model' || input.value === '/setup') {
          input.value = this.getAttribute('data-fill');
          hideAcMenu();
        } else {
          banner('输入框中已有草稿，请先处理草稿。');
        }
        input.focus();
      };
    }
  }
  if (changed && atBottom && !expanded.length && hasConversation(blocks)) box.scrollTop = box.scrollHeight;
}

function labelFor(kind) {
  if (kind === 'notice') return '提示';
  if (kind === 'report') return '会话报告';
  return kind;
}

function renderReport(report) {
  var html = table(['模型', '调用', 'tokens', '缓存命中', '花费 ¥'], (report.models || []).map(function (m) {
    return [esc(m.model), esc(m.calls), esc(m.tokens), m.cache_hit_pct == null ? '—' : esc(m.cache_hit_pct) + '%', esc(m.cost_cny)];
  }));
  if (report.totals) {
    var t = report.totals;
    html += '<div class="metrics">合计 ' + esc(t.calls) + ' 次 · ' + esc(t.tokens) + ' tokens · ¥' + esc(t.cost_cny) +
      ' · 节省 ¥' + esc(t.saved_cny) + '（' + esc(t.savings_pct) + '%）</div>';
  }
  return html;
}

function renderLive() {
  var turn = state.turn || {};
  if (!turn.running) { paint($('live'), ''); return; }
  var html = '<div class="live"><div class="obj">' + esc(turn.objective) + '</div>';
  var entries = turn.entries || [];
  var split = Math.max(0, entries.length - 3);
  var live = $('live');
  var prior = live.querySelectorAll('details[open]').length;
  if (split) html += '<details' + (prior ? ' open' : '') + '><summary>较早的 ' + split + ' 条记录</summary>';
  html += '<ol>';
  for (var i = 0; i < entries.length; i += 1) {
    if (split && i === split) html += '</ol></details><ol start="' + (split + 1) + '">';
    html += '<li style="color:' + toneColor(entries[i].tone) + '">' + esc(entries[i].text) + '</li>';
  }
  html += '</ol><div class="status">';
  var status = state.status || {};
  if (status.phase) html += esc(status.phase) + ' · ';
  html += '步骤 ' + esc(status.steps == null ? 0 : status.steps) + ' · 工具 ' + esc(status.tool_calls == null ? 0 : status.tool_calls);
  if (status.stalled_seconds) html += ' · 停滞 ' + esc(status.stalled_seconds) + 's';
  if (turn.providerNote) html += ' · ' + esc(turn.providerNote);
  if (turn.cancelling) html += ' · 正在取消…';
  html += '</div></div>';
  var follow = !prior && live.scrollTop + live.clientHeight >= live.scrollHeight - 40;
  if (paint(live, html) && follow) live.scrollTop = live.scrollHeight;
}

function toneColor(tone) {
  if (tone === 'error') return 'var(--red)';
  if (tone === 'warn') return 'var(--amber)';
  if (tone === 'success') return 'var(--green)';
  if (tone === 'muted') return 'var(--dim)';
  return 'var(--fg)';
}

function promptChoiceValue(label) {
  // The kernel's picker labels rows "1. alias — detail"; answering the leading
  // number is what the host resolves back to the value.  A plain list of
  // choices (["y","n"], ["ok","cancel"]) is answered verbatim.
  var text = label == null ? '' : String(label);
  var m = /^\s*(\d+)\s*[.)]\s?/.exec(text);
  return m ? m[1] : text;
}

/** One prompt card: the question, its pickable choices (when any) and a free
 *  answer box.  The terminal shows the same choices as a static line; here a
 *  click answers directly instead of asking the person to retype the number. */
function promptCard(prompt, inputId) {
  var html = '<div class="card" data-request="' + esc(prompt.id) + '"><h4>输入 · ' + esc(prompt.message) + '</h4>';
  html += '<div class="why">默认：' + (prompt.secret ? '••••' : esc(prompt.default || '（空）')) + (prompt.secret ? ' · 敏感输入' : '') + '</div>';
  var choices = prompt.choices || [];
  if (choices.length) {
    html += '<div class="btns">';
    for (var c = 0; c < choices.length; c += 1) {
      html += '<button data-prompt="' + esc(promptChoiceValue(choices[c])) + '">' + esc(choices[c]) + '</button>';
    }
    html += '</div>';
  }
  html += '<div class="btns"><input aria-label="回答问题" autocomplete="off" id="' + inputId + '" type="' + (prompt.secret ? 'password' : 'text') +
    '" style="flex:1;background:#0a0f1c;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:4px 8px">';
  html += '<button id="' + inputId + 'Send" class="primary">提交</button></div></div>';
  return html;
}

// Bind to the request that produced these controls, even if the other
// renderer answers it before the next snapshot reaches this page.
function bindCards(root, inputId) {
  var approval = state.turn && state.turn.approval;
  var buttons = root.querySelectorAll('button[data-approval]');
  for (var b = 0; b < buttons.length; b += 1) {
    buttons[b].onclick = function () {
      if (approval && state.turn.approval && approval.id === state.turn.approval.id) {
        chooseApproval(this.getAttribute('data-approval'));
      }
    };
  }
  var prompt = state.prompt;
  if (!prompt) return;
  function answer(value) {
    act({ action: 'prompt', requestId: prompt.id, value: value });
  }
  var choices = root.querySelectorAll('button[data-prompt]');
  for (var p = 0; p < choices.length; p += 1) {
    choices[p].onclick = function () { answer(this.getAttribute('data-prompt')); };
  }
  var input = $(inputId);
  $(inputId + 'Send').onclick = function () { answer(input.value); };
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      answer(input.value);
    }
  });
}

function renderCards() {
  var html = '';
  var approval = state.turn && state.turn.approval;
  // Once a choice is sent, that request is no longer a card: a stale frame
  // must not resurrect it, and the person must see that the answer landed.
  var showing = approval && !(answeredApproval && answeredApproval.id === approval.id) ? approval : null;
  if (showing) {
    html += '<div class="card"><h4>需要审批 · ' + esc(showing.capability || showing.tool) + '</h4>';
    html += '<div class="why">' + esc(showing.reason || '') + '</div>';
    if (showing.targets && showing.targets.length) {
      html += '<div class="targets">' + esc(showing.targets.join('\n')) + '</div>';
    }
    if (showing.diff_preview) html += '<pre>' + esc(showing.diff_preview) + '</pre>';
    html += '<div class="btns">';
    var options = showing.options || [];
    for (var i = 0; i < options.length; i += 1) {
      html += '<button data-approval="' + esc(options[i]) + '">' + (i + 1) + '. ' + esc(choiceLabel(options[i])) + '</button>';
    }
    html += '</div></div>';
  }
  if (answeredApproval) {
    html += '<div class="card note"><h4>✓ 已应答：' + esc(answeredApproval.label) + '</h4>';
    html += '<div class="why">已发送给内核，等待它继续本轮。若长时间停在这里，说明内核没有确认这次应答。</div></div>';
  }
  if (state.prompt) html += promptCard(state.prompt, 'promptValue');
  // Only touch the DOM when the cards actually changed: rebuilding this box on
  // every frame is what wiped a half-typed prompt answer and dropped focus.
  if (!paint($('cards'), html)) return;
  bindCards($('cards'), 'promptValue');
}

/** Send an approval choice and say so immediately, before the kernel answers. */
function chooseApproval(choice) {
  var approval = state && state.turn && state.turn.approval;
  if (!approval) return;
  answeredApproval = {
    id: approval.id,
    label: choiceLabel(choice),
    turn: !!(state.turn && state.turn.running)
  };
  renderCards();
  if (activeTab === 'approvals') loadPanel();
  act({ action: 'approval', requestId: approval.id, choice: choice }).then(function (body) {
    if (body && body.ok) return;
    // The request never reached the server: bring the card back rather than
    // show an acknowledgement that is not real.
    answeredApproval = null;
    renderCards();
    if (activeTab === 'approvals') loadPanel();
  });
}

function choiceLabel(choice) {
  var labels = { once: '本次允许', turn: '本轮允许', allow: '全部允许（30 分钟）', deny: '拒绝', cancel: '取消任务' };
  return labels[choice] || choice;
}

// ── composer slash completion ──────────────────────────────────────
function commandMatches(needle) {
  var commands = (state && state.commands) || [];
  var scored = [];
  for (var i = 0; i < commands.length; i += 1) {
    var name = String(commands[i].name || '').slice(1).toLowerCase();
    var rank = 0;
    if (name === needle) rank = 3;
    else if (name.indexOf(needle) === 0) rank = 2;
    else if (needle && name.indexOf(needle) > 0) rank = 1;
    if (rank > 0) scored.push({ rank: rank, item: commands[i] });
  }
  scored.sort(function (a, b) { return b.rank - a.rank; });
  return scored.slice(0, 8).map(function (entry) { return entry.item; });
}

function hideAcMenu() {
  acItems = [];
  acIndex = 0;
  $('acmenu').classList.add('hidden');
  $('acmenu').innerHTML = '';
}

function renderAcMenu() {
  if (!state || state.prompt) return hideAcMenu();
  var text = $('input').value;
  var trimmed = text.trim();
  if (!trimmed || trimmed.charAt(0) !== '/' || trimmed.indexOf(' ') >= 0) return hideAcMenu();
  var items = commandMatches(trimmed.slice(1).toLowerCase());
  if (!items.length) return hideAcMenu();
  if (items.length === 1 && String(items[0].name).toLowerCase() === trimmed.toLowerCase()) return hideAcMenu();
  acItems = items;
  if (acIndex >= items.length) acIndex = 0;
  var html = '';
  for (var i = 0; i < items.length; i += 1) {
    html += '<button data-ac="' + i + '" class="' + (i === acIndex ? 'active' : '') + '">' + esc(items[i].name) +
      '<small>' + esc(items[i].description || '') + '</small></button>';
  }
  $('acmenu').innerHTML = html;
  $('acmenu').classList.remove('hidden');
  var buttons = $('acmenu').querySelectorAll('button');
  for (var b = 0; b < buttons.length; b += 1) {
    buttons[b].onclick = function () { completeAc(Number(this.getAttribute('data-ac'))); };
  }
}

function completeAc(index) {
  var chosen = acItems[index];
  if (!chosen) return;
  var input = $('input');
  input.value = chosen.name + ' ';
  hideAcMenu();
  input.focus();
}

// ── actions ────────────────────────────────────────────────────────
function act(payload) {
  return fetch('/api/action?t=' + encodeURIComponent(token), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(function (res) {
    return res.json().catch(function () { return {}; }).then(function (body) {
      if (!res.ok) throw new Error(body.error || ('HTTP ' + res.status));
      return body;
    });
  }).catch(function (error) {
    banner('操作失败：' + error.message);
  });
}

function banner(text) {
  var box = $('banner');
  box.textContent = text;
  setTimeout(function () { if (box.textContent === text) box.textContent = state && state.error || ''; }, 5000);
}

function query(kind, params) {
  var url = '/api/query?t=' + encodeURIComponent(token) + '&kind=' + encodeURIComponent(kind);
  if (params) url += '&params=' + encodeURIComponent(JSON.stringify(params));
  return fetch(url).then(function (res) { return res.json(); });
}

// ── tabs ───────────────────────────────────────────────────────────
var GUIDES = {
  overview: '查看当前任务、工作区与交付状态',
  diff: '对比文件变化，区分已有改动和本轮修改',
  timeline: '按时间查看每一步调用与执行结果',
  evidence: '核对哪些声明有证据支持，还有哪些需要人工确认',
  plan: '查看任务拆分、依赖和当前步骤',
  approvals: '处理等待授权的操作或尚未回答的问题',
  cost: '查看模型调用、用量与费用',
  workspace: '检查工作区状态和改动归属',
  sessions: '查找已保存的会话及分支'
};

function renderTabs() {
  var html = '';
  for (var i = 0; i < TABS.length; i += 1) {
    if (i === 4) html += '<details id="more"><summary>更多</summary><div>';
    var id = TABS[i][0];
    html += '<button data-tab="' + id + '" title="' + (i + 1) + ' · ' + GUIDES[id] + '">' +
      (i < 4 ? ['总览', '改动', '执行', '证据'][i] : TABS[i][1] + '<kbd>' + (i + 1) + '</kbd>') + '</button>';
  }
  html += '</div></details><button id="gridbtn" title="四宫格">▦ 宫格</button>';
  $('tabs').innerHTML = html;
  var buttons = $('tabs').querySelectorAll('button[data-tab]');
  for (var b = 0; b < buttons.length; b += 1) {
    buttons[b].onclick = function () { switchTab(this.getAttribute('data-tab')); };
  }
  var grid = $('gridbtn');
  if (grid) grid.onclick = function () { layout = 'grid'; applyLayout(); loadGrid(true); };
}

function switchTab(name) {
  if (name !== activeTab) {
    // Detach the old target: a slow reply must not overwrite a newer tab.
    var previous = $('panel');
    if (previous.replaceWith) previous.replaceWith(previous.cloneNode(false));
  }
  activeTab = name;
  $('more').open = false;
  layout = 'tabs';
  lastPanelKey = '';  // the newly opened tab must load on the next frame
  applyLayout();
  loadPanel();
}

function applyLayout() {
  var wide = window.innerWidth >= 1400;
  var task = state && (state.turn.running || state.turn.approval ||
    (state.transcript || []).some(function (block) { return block.kind === 'turn'; }));
  var grid = wide && (layout === 'grid' || (layout === 'auto' && !!task));
  $('guide').textContent = grid ? '四宫格 · 选择标签查看完整内容' : GUIDES[activeTab];
  $('more').classList.toggle('selected', !grid && !['overview', 'diff', 'timeline', 'evidence'].includes(activeTab));
  document.body.classList.toggle('gridmode', grid);
  var button = $('gridbtn');
  if (button) button.classList.toggle('active', grid);
  var tabs = $('tabs').querySelectorAll('button[data-tab]');
  for (var i = 0; i < tabs.length; i += 1) {
    tabs[i].classList.toggle('active', !grid && tabs[i].getAttribute('data-tab') === activeTab);
  }
}

window.addEventListener('resize', function () {
  applyLayout();
  // Crossing the 1400px line turns the grid on; fill it without waiting for
  // the next SSE frame.
  if (document.body.classList.contains('gridmode')) loadGrid(false);
});

/**
 * What the live panels actually render, so a frame that only ticks a clock
 * (elapsed seconds, a poll answering the same numbers) does not reload them.
 */
function panelKey() {
  if (!state) return '';
  var turn = state.turn || {};
  var status = state.status || {};
  var approval = turn.approval;
  var prompt = state.prompt;
  return [
    turn.startedAt || turn.id || '', turn.running ? '1' : '0',
    approval ? String(approval.id || approval.capability || 'a') : '',
    prompt ? String(prompt.id || 'p') : '',
    (state.transcript || []).length,
    status.phase || '',
    status.steps == null ? '' : status.steps,
    status.tool_calls == null ? '' : status.tool_calls,
    commandRunning || ''
  ].join('|');
}

function scheduleRefresh() {
  // Only panels whose data is cheap and live are refreshed automatically;
  // git-backed panels reload when the person opens them (or on the tab).
  if (activeTab !== 'overview' && activeTab !== 'approvals') return;
  var key = panelKey();
  if (key === lastPanelKey) return;
  lastPanelKey = key;
  if (refreshTimer) clearTimeout(refreshTimer);
  refreshTimer = setTimeout(function () {
    if (activeTab === 'overview' || activeTab === 'approvals') loadPanel();
  }, 250);
}

function loadGrid(force) {
  if (!document.body.classList.contains('gridmode')) return;
  var now = Date.now();
  // The four cells are backed by git and ledger queries; reloading them for a
  // frame that only moved a clock is wasted work (the diff.get behind one
  // cell shells out to git).
  var key = panelKey();
  if (!force && key === lastGridKey) return;
  if (!force && now - gridLoadedAt < 2500) return;
  gridLoadedAt = now;
  lastGridKey = key;
  var generation = ++gridGeneration;
  function update(id, html) {
    if (generation === gridGeneration) paint($(id), html);
  }
  query('dashboard.snapshot').then(function (snap) {
    if (snap.error && !snap.cwd) return update('cell-overview', '<div class="err">' + esc(snap.error) + '</div>');
    var html = '<h4>总览</h4>';
    if (snap.turn && snap.turn.objective) html += '<div class="objective">' + esc(short(snap.turn.objective, 90)) + '</div>';
    if ((state && state.turn.running) || (snap.turn && snap.turn.running)) return update('cell-overview', html + '<div class="muted">等待本轮结果</div>');
    if (snap.evidence && snap.evidence.error) html += '<div class="alert-line">' + esc(snap.evidence.error) + '</div>';
    html += kv([
      ['证据', snap.evidence ? evidenceLabel(snap.evidence.status) : '未报告'],
      ['待核对', String((snap.debt || []).length)],
      ['交付', snap.evidence && snap.evidence.accepted === true ? '已接受' :
        snap.evidence && snap.evidence.accepted === false ? '未接受' : '未报告'],
      ['提交', snap.delivery && snap.delivery.commit || '未记录']
    ]);

    update('cell-overview', html);
  }).catch(function (error) { update('cell-overview', '<h4>总览</h4><div class="err">' + esc(error.message) + '</div>'); });
  query('diff.get').then(function (data) {
    var html = '<h4>文件改动</h4>';
    if (data.error && !(data.files || []).length) return update('cell-diff', html + '<div class="err">' + esc(data.error) + '</div>');
    var files = data.files || [];
    html += '<div class="metrics">' + files.length + ' 个文件' + (data.baseline_count ? ' · 既有改动 ' + data.baseline_count : '') + '</div>';
    for (var i = 0; i < files.length && i < 6; i += 1) {
      html += '<div>' + badge(files[i].verification) + ' ' + esc(files[i].status) + ' ' + esc(files[i].path) + '</div>';
    }
    var lines = String(data.diff || '').split('\n').slice(0, 10);
    html += '<pre>' + esc(lines.join('\n')) + '</pre>';
    update('cell-diff', html);
  }).catch(function (error) { update('cell-diff', '<h4>Diff</h4><div class="err">' + esc(error.message) + '</div>'); });
  query('ledger.events', { limit: 80 }).then(function (data) {
    var html = '<h4>执行过程</h4>';
    if (state && state.turn.running) html += '<div class="muted">最近可用的账本</div>';
    if (data.error) return update('cell-timeline', html + '<div class="err">' + esc(data.error) + '</div>');
    if (data.chain) html += '<div>哈希链 ' + (data.chain.valid ? '<span class="badge verified">完整</span>' : '<span class="badge contradicted">断裂</span>') + ' · ' + esc(data.chain.events) + ' 条</div>';
    var names = new Map([
      ['tool_call', '调用工具'], ['receipt', '收到回执'], ['verification', '核验结果'],
      ['step_started', '开始步骤'], ['step_closed', '结束步骤'], ['task_end', '任务结束']
    ]);
    (data.events || []).slice(-6).forEach(function (event) {
      html += '<div class="event" title="' + esc(event.kind) + '"><span>#' + esc(event.seq) + '</span>' +
        esc(names.get(event.kind) || event.kind) + '</div>';
    });
    update('cell-timeline', html);
  }).catch(function (error) { update('cell-timeline', '<h4>执行过程</h4><div class="err">' + esc(error.message) + '</div>'); });
  query('evidence.chain').then(function (data) {
    var html = '<h4>证据链 ' + badge(data.status) + '</h4>';
    if (state && state.turn.running) html += '<div class="muted">最近可用的账本</div>';
    if (data.chain) html += '<div>L0 ' + (data.chain.valid ? '<span class="badge verified">完整</span>' : '<span class="badge contradicted">断裂</span>') + '</div>';
    if (data.error) html += '<div class="err">' + esc(data.error) + '</div>';
    else {
      html += '<div class="counts">';
      [['事实', data.facts], ['核验', data.verdicts], ['主张', data.claims]].forEach(function (entry) {
        html += '<span><b>' + (Array.isArray(entry[1]) ? entry[1].length : '—') + '</b>' + entry[0] + '</span>';
      });
      html += '</div><div class="metrics">交付记录 · ' + (data.delivered ? '有' : '无') + '</div>';
    }
    update('cell-evidence', html);
  }).catch(function (error) { update('cell-evidence', '<h4>证据链</h4><div class="err">' + esc(error.message) + '</div>'); });
}

function loadPanel() {
  var panel = $('panel');
  if (activeTab === 'overview') return loadOverview(panel);
  if (activeTab === 'diff') return loadDiff(panel);
  if (activeTab === 'timeline') return loadTimeline(panel);
  if (activeTab === 'evidence') return loadEvidence(panel);
  if (activeTab === 'plan') return loadPlan(panel);
  if (activeTab === 'approvals') return loadApprovals(panel);
  if (activeTab === 'cost') return loadCost(panel);
  if (activeTab === 'workspace') return loadWorkspace(panel);
  if (activeTab === 'sessions') return loadSessions(panel);
}

function fail(panel, error) {
  var hint = error === '工作区不是 git 仓库' ? '请从 Git 仓库目录启动 Xenon，再查看文件改动。'
    : error === '没有可读的账本' ? '运行任务并生成账本后，可在这里查看记录。' : '';
  if (hint) return paint(panel, '<h3>' + esc(error) + '</h3><div class="empty">' + hint + '</div>');
  paint(panel, '<div class="err">' + esc(error || '查询失败') + '</div>');
}

var overviewGeneration = 0;
function loadOverview(panel) {
  var generation = ++overviewGeneration;
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  if (state && state.turn.running) {
    paint(panel, '<h3>本轮交付</h3><div class="muted">执行中，等待本轮结果</div>');
    return;
  }
  Promise.all([query('dashboard.snapshot'), query('workspace.status')]).then(function (both) {
    if (generation !== overviewGeneration) return;
    var snap = both[0], ws = both[1];
    if (snap.error && !snap.cwd) return fail(panel, snap.error);
    var delivery = snap.delivery;
    var hasTurn = snap.ledger || delivery || (snap.turn && (snap.turn.id || snap.turn.objective));
    var html = hasTurn ? '<h3>本轮交付</h3>' : '<h3>工作区</h3>';
    if (!hasTurn) {
      html += '<div class="start">' +
        '<button data-open="diff"><b>查看有哪些改动</b><span>文件列表与代码对比</span></button>' +
        '<button data-open="timeline"><b>追踪任务执行</b><span>步骤、工具与耗时</span></button>' +
        '<button data-open="evidence"><b>核验交付结果</b><span>声明、事实与待确认项</span></button></div>';
    }
    if (hasTurn) html += deliveryReport(snap);
    html += '<details class="facts"><summary>会话详情</summary>';
    html += kv([
      ['目录', snap.cwd],
      ['循环', snap.mode],
      ['模型', (snap.models || []).join(', ') || '未设置'],
      ['轮次', snap.turn ? snap.turn.id : ''],
      ['目标', snap.turn ? snap.turn.objective : ''],
      ['账本', snap.ledger || '（本轮无）'],
      ['分支', ws.is_git ? ws.branch + ' @ ' + (ws.head || '') : '非 git 仓库'],
      ['脏文件', String(ws.dirty_count == null ? 0 : ws.dirty_count) + (ws.baseline_count ? '（既有 ' + ws.baseline_count + '）' : '')],
      ['提交记录', snap.turn && snap.turn.running ? '等待结果' : delivery && delivery.commit || '未记录']
    ]);
    html += '</details><details class="facts"><summary>内核状态</summary>' + kv(Object.keys(snap.status || {}).map(function (k) {
      return [k, String(snap.status[k])];
    }));
    html += '</details>';
    if (!(snap.turn && snap.turn.running) && snap.debt && snap.debt.length) {
      html += '<h4>待人工核对 · ' + snap.debt.length + '</h4>';
      snap.debt.forEach(function (d) {
        html += '<div class="check"><strong>' + esc(d.reason) + '</strong>';
        if (d.next_action) html += '<div>下一步 · ' + esc(d.next_action) + '</div>';
        html += '<div class="metrics">' + esc([d.kind, d.target].filter(Boolean).join(' ')) +
          (d.attempts == null ? '' : ' · 已尝试 ' + esc(d.attempts) + ' 次') + '</div></div>';
      });
    }
    if ((snap.approvals || []).length || (snap.prompts || []).length) {
      html += '<h4>等待中的交互</h4>';
      html += '<div>审批：' + esc((snap.approvals || []).join(', ') || '无') + '</div>';
      html += '<div>提问：' + esc((snap.prompts || []).join(', ') || '无') + '</div>';
    }
    if (paint(panel, html)) {
      var links = panel.querySelectorAll('[data-open]');
      for (var i = 0; i < links.length; i += 1) {
        links[i].onclick = function () { switchTab(this.getAttribute('data-open')); };
      }
    }
  }).catch(function (error) { if (generation === overviewGeneration) fail(panel, error.message); });
}

var diffGeneration = 0;
function loadDiff(panel) {
  var generation = ++diffGeneration;
  if (lastDiff && Date.now() - (lastDiff.at || 0) < 4000) return renderDiff(panel);
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('diff.get').then(function (data) {
    if (generation !== diffGeneration) return;
    data.at = Date.now();
    lastDiff = data;
    renderDiff(panel);
  }).catch(function (error) { if (generation === diffGeneration) fail(panel, error.message); });
}

function originBadge(origin) {
  if (origin === 'created') return '<span class="badge partial">新建</span>';
  if (origin === 'modified') return '<span class="badge partial">修改</span>';
  if (origin === 'baseline') return '<span class="badge unverified">既有改动</span>';
  return '';
}

function renderDiff(panel) {
  var data = lastDiff || {};
  if (data.error && !(data.files || []).length) return fail(panel, data.error);
  var delivery = data.delivery || {};
  var html = '<h3>文件 Diff</h3>';
  html += '<div class="metrics">';
  html += '<button data-diffmode="unified" class="' + (lastDiffMode === 'unified' ? 'active' : '') + '">unified</button>';
  html += '<button data-diffmode="side" class="' + (lastDiffMode === 'side' ? 'active' : '') + '">并排</button>';
  if (delivery.commit) html += ' <span class="badge muted">Git 提交 ' + esc(delivery.commit) + '</span>';
  if (data.baseline_count) html += ' <span class="badge unverified">既有改动 ' + esc(data.baseline_count) + '（非本会话）</span>';
  html += '</div>';
  html += table(['状态', '路径', '来源', '核验'], (data.files || []).map(function (f) {
    return [esc(f.status), esc(f.path), originBadge(f.origin), badge(f.verification)];
  }));
  html += '<div class="metrics">已核验 ' + ((delivery.verified_paths || []).length) +
    ' · 归因 ' + ((delivery.attributed_paths || []).length) +
    ' · 未核验 ' + ((delivery.unverified_paths || []).length) + '</div>';
  if (data.truncated) html += '<div class="banner" style="margin:0 0 8px">diff 已截断</div>';
  if (lastDiffMode === 'side') html += renderSideDiff(String(data.diff || ''));
  else html += renderUnifiedDiff(String(data.diff || ''));
  if ((data.baseline || []).length) {
    html += '<h4>baseline 污染 · ' + data.baseline.length + '</h4>';
    html += '<div class="empty">这些改动在会话开始前就已存在，不是本次任务的产物，交付时不会被计入核验。</div>';
    html += table(['状态', '路径'], data.baseline.map(function (f) { return [esc(f.status), esc(f.path)]; }));
  }
  panel.innerHTML = html;
  var buttons = panel.querySelectorAll('button[data-diffmode]');
  for (var b = 0; b < buttons.length; b += 1) {
    buttons[b].onclick = function () {
      lastDiffMode = this.getAttribute('data-diffmode');
      renderDiff(panel);
    };
  }
}

function renderUnifiedDiff(patch) {
  var html = '<pre id="diffBody">';
  var lines = patch.split('\n');
  for (var i = 0; i < lines.length; i += 1) {
    var line = lines[i];
    var cls = line.indexOf('+++') === 0 || line.indexOf('---') === 0 ? 'hunk' :
      line.charAt(0) === '+' ? 'add' : line.charAt(0) === '-' ? 'del' :
      line.indexOf('@@') === 0 ? 'hunk' : '';
    html += '<span class="' + cls + '">' + esc(line) + '</span>\n';
  }
  return html + '</pre>';
}

function diffSideRows(patch) {
  // Pair each removed line with the added line that replaced it.  Git emits a
  // run of '-' lines then a run of '+' lines, so holding the deletes until the
  // adds arrive gives a stable side-by-side reading without a diff engine.
  var rows = [];
  var deletes = [];
  var lines = patch.split('\n');
  for (var i = 0; i < lines.length; i += 1) {
    var line = lines[i];
    if (line.indexOf('---') === 0 || line.indexOf('+++') === 0 || line.indexOf('@@') === 0) {
      while (deletes.length) rows.push([deletes.shift(), '']);
      rows.push([line, '']);
    } else if (line.charAt(0) === '-') {
      deletes.push(line);
    } else if (line.charAt(0) === '+') {
      rows.push([deletes.length ? deletes.shift() : '', line]);
    } else {
      while (deletes.length) rows.push([deletes.shift(), '']);
      rows.push([line, line]);
    }
  }
  while (deletes.length) rows.push([deletes.shift(), '']);
  return rows;
}

function renderSideDiff(patch) {
  var rows = diffSideRows(patch).map(function (pair) {
    var left = pair[0], right = pair[1];
    var lcls = left.indexOf('@@') === 0 ? 'hunk' : left.charAt(0) === '-' ? 'del' : '';
    var rcls = right.indexOf('@@') === 0 ? 'hunk' : right.charAt(0) === '+' ? 'add' : '';
    return ['<span class="' + lcls + '">' + esc(left) + '</span>', '<span class="' + rcls + '">' + esc(right) + '</span>'];
  });
  return '<pre class="side-by-side">' + rows.map(function (pair) {
    return '<span class="side-row">' + pair[0] + '│' + pair[1] + '</span>\n';
  }).join('') + '</pre>';
}

// 执行过程默认折叠「记账事件」（状态流转 / token 用量 / 思考）。它们对回放是
// 骨架，对读的人是噪声：一次真实任务有上百条，其中大半只是 running→thinking。
// 账本一条不少，这里只是视图（#441）。
var showAllEvents = false;
var focusEvent = null;
function eventButton(seq) {
  return Number.isSafeInteger(seq) ? '<button class="event-jump" title="在执行时间线中定位" data-seq="' + seq + '">#' + seq + ' ↗</button>' : esc(seq);
}


function waterfallRows(events) {
  var rows = '';
  var times = events.map(function (e) { return Date.parse(e.ts) || 0; });
  var maxGap = 0;
  var gaps = [];
  for (var g = 1; g < times.length; g += 1) {
    var gap = times[g] && times[g - 1] ? Math.max(0, (times[g] - times[g - 1]) / 1000) : 0;
    gaps.push(gap);
    if (gap > maxGap) maxGap = gap;
  }
  var prevKind = '';
  for (var i = 0; i < events.length; i += 1) {
    var e = events[i];
    var delta = i > 0 ? gaps[i - 1] : 0;
    var stall = delta > 30;
    var repeated = i > 0 && e.kind === prevKind;
    var cancelled = /interrupt|cancel/.test(e.kind);
    var width = maxGap ? Math.max(2, Math.round(delta / maxGap * 100)) : 0;
    var cellClass = 'bar' + (stall ? ' stall' : '') + (repeated ? ' repeated' : '');
    if (e.kind === 'reads') {
      // 只读行：一次一行会把注意力从副作用上挤走，所以折成计数，但数量与其点名文件仍可见。
      rows += '<tr class="folded" id="event-' + esc(e.seq) + '"><td>' + esc(e.seq) + '</td>';
      rows += '<td><div class="bar-track"><span class="bar" style="width:2%"></span></div></td>';
      rows += '<td>只读 ×' + esc(e.count) + '</td><td>—</td><td></td>';
      rows += '<td><details><summary>' + esc(e.file_count) + ' 个文件' +
        ((e.files || []).length ? '：' + esc((e.files || []).join(', ').slice(0, 120)) : '') +
        '</summary><pre>' + esc((e.files || []).join(String.fromCharCode(10)) || '（未记录路径）') + '</pre></details></td></tr>';
      prevKind = e.kind;
      continue;
    }
    var signalBadge = e.signal === 'effect' ? ' <span class="badge unverified">副作用</span>'
      : e.signal === 'sensitive' ? ' <span class="badge contradicted">敏感</span>'
      : e.signal === 'disagree' ? ' <span class="badge unverified">分歧</span>' : '';
    rows += '<tr id="event-' + esc(e.seq) + '"><td>' + esc(e.seq) + '</td>';
    rows += '<td><div class="bar-track"><span class="' + cellClass + '" style="width:' + width + '%"></span></div></td>';
    rows += '<td>' + esc(e.kind) + (repeated ? ' <span class="badge muted">连续同类</span>' : '') +
      (cancelled ? ' <span class="badge contradicted">取消/中断</span>' : '') + signalBadge + '</td>';
    rows += '<td>' + (i === 0 ? '—' : esc(fmtDur(delta))) + (stall ? ' <span class="badge partial">长间隔</span>' : '') + '</td>';
    rows += '<td>' + esc(String(tokenOf(e.payload) || '')) + '</td>';
    rows += '<td><details><summary>' + esc(short(JSON.stringify(e.payload), 80)) + '</summary><pre>' + esc(JSON.stringify(e.payload, null, 2)) + '</pre></details></td></tr>';
    prevKind = e.kind;
  }
  return rows;
}

function waterfallTable(events) {
  var times = events.map(function (e) { return Date.parse(e.ts) || 0; });
  var total = 0;
  for (var t = 1; t < times.length; t += 1) if (times[t] && times[t - 1]) total += Math.max(0, (times[t] - times[t - 1]) / 1000);
  var html = '';
  if (total) html += '<div class="metrics">总耗时 ' + esc(fmtDur(total)) + ' · ' + events.length + ' 事件 · token ' + esc(String(tokenTotals(events))) + '</div>';
  html += '<div class="event-scroll"><table class="waterfall"><thead><tr><th>#</th><th>时间线</th><th>事件</th><th>Δ</th><th>token</th><th>负载</th></tr></thead><tbody>';
  html += waterfallRows(events);
  return html + '</tbody></table></div>';
}

var timelineGeneration = 0;
function loadTimeline(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  var generation = ++timelineGeneration;
  var limit = showAllEvents ? 500 : 200;
  query('ledger.events', { limit: limit, fold: !showAllEvents, group: 'step' }).then(function (data) {
    if (generation !== timelineGeneration) return;
    if (data.error) return fail(panel, data.error);
    if (focusEvent && focusEvent.ledger && focusEvent.ledger !== data.ledger) {
      focusEvent = null;
      return fail(panel, '账本已切换，请从当前证据链重新定位事件。');
    }
    var html = '<h3 class="timeline-heading">执行过程' +
      (showAllEvents ? ' <a href="#" id="fold-events">只看结论性事件</a>'
                     : ' <a href="#" id="show-events">显示全部事件</a>') + '</h3>';
    if (data.chain) {
      html += '<div>哈希链：' + (data.chain.valid ? '<span class="badge verified">完整</span>' : '<span class="badge contradicted">断裂</span>') +
        ' · ' + esc(data.chain.events) + ' 条事件</div>';
    }
    if (state && state.turn.running) html += '<div class="alert-line">任务执行中，以下为最近可用的账本记录。</div>';
    if (data.total > limit) html += '<div class="alert-line">共 ' + esc(data.total) + ' 条事件，仅展示最近 ' + limit + ' 条中的记录</div>';
    if (data.folded) {
      var byKind = data.hidden_by_kind || {};
      var parts = [];
      for (var kind in byKind) {
        if (Object.prototype.hasOwnProperty.call(byKind, kind)) parts.push(kind + ' ' + byKind[kind]);
      }
      html += '<div class="metrics">本轮 ' + esc(data.total) + ' 条事件 · 显示 ' + esc(data.shown) +
        ' 行 · 已折叠 ' + esc(data.folded) + ' 条记账事件' +
        '</div>';
      if (parts.length) html += '<details class="metrics"><summary>折叠明细</summary>' + esc(parts.join('、')) + '</details>';
    }
    // 按步骤分组：读者的问题是「这一步做了什么、算不算数」，不是「第 47 条事件是什么」。
    var steps = data.steps || [];
    if (steps.length && !showAllEvents) {
      var loose = data.loose || [];
      var visible = data.events && data.events.length ? data.events :
        loose.concat(steps.flatMap(function (step) { return step.events || []; }));
      var tokens = tokenTotals(visible);
      html += '<div class="metrics">' + steps.length + ' 个步骤' +
        (tokens ? ' · 可见事件 token ' + esc(tokens) : '') + '</div>';
      html += '<div class="milestones">' + steps.map(stepCard).join('') + '</div>';
      if (loose.length) html += '<details><summary>本轮 · 任务级事件</summary>' +
        waterfallTable(chronological(loose)) + '</details>';
    } else {
      html += waterfallTable(chronological(data.events || []));
    }
    paint(panel, html);
    var showLink = document.getElementById('show-events');
    if (showLink) showLink.onclick = function (ev) { ev.preventDefault(); showAllEvents = true; loadTimeline(panel); };
    var foldLink = document.getElementById('fold-events');
    if (foldLink) foldLink.onclick = function (ev) { ev.preventDefault(); showAllEvents = false; loadTimeline(panel); };
    if (focusEvent && showAllEvents) {
      var row = document.getElementById('event-' + focusEvent.seq);
      if (row && panel.contains(row)) {
        row.classList.add('focused-event');
        row.scrollIntoView({ block: 'center' });
      } else banner('该事件不在当前账本窗口内。');
      focusEvent = null;
    }
  }).catch(function (error) { if (generation === timelineGeneration) fail(panel, error.message); });
}

var evidenceGeneration = 0;
function loadEvidence(panel) {
  var generation = ++evidenceGeneration;
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('evidence.chain').then(function (data) {
    if (generation !== evidenceGeneration) return;
    var html = '<h3>证据链 ' + badge(data.status) + '</h3>';
    if (data.chain) {
      html += '<div>L0 哈希链：' + (data.chain.valid ? '<span class="badge verified">完整</span>' : '<span class="badge contradicted">断裂</span>') + '</div>';
    }
    if (data.error) html += '<div class="alert-line">' + esc(data.error) + '</div>';
    if (state && state.turn.running) html += '<div class="alert-line">任务执行中，以下为最近可用的账本记录。</div>';
    html += evidencePart('事实（工具回执）', data.facts);
    html += evidencePart('核验（步骤判定）', data.verdicts);
    html += evidencePart('主张', data.claims);
    if (data.delivered) {
      html += '<h4>交付</h4>' + eventButton(data.delivered.seq) + '<details><summary>交付详情</summary><pre>' +
        esc(JSON.stringify(data.delivered.payload, null, 2)) + '</pre></details>';
    }
    if (data.projection && Object.keys(data.projection).length) {
      html += '<h4>证据投影</h4><details><summary>V0/V1/V2 投影 JSON</summary><pre>' +
        esc(JSON.stringify(data.projection, null, 2)) + '</pre></details>';
    }
    paint(panel, html);
    panel.querySelectorAll('[data-seq]').forEach(function (button) {
      button.onclick = function () {
        focusEvent = { seq: Number(button.getAttribute('data-seq')), ledger: data.ledger };
        showAllEvents = true;
        switchTab('timeline');
      };
    });
  }).catch(function (error) { if (generation === evidenceGeneration) fail(panel, error.message); });
}

function evidencePart(title, rows) {
  var html = '<h4>' + esc(title) + ' · ' + ((rows || []).length) + '</h4>';
  if (!rows || !rows.length) return html + '<div class="empty">无</div>';
  html += '<table><tbody>';
  for (var i = 0; i < rows.length; i += 1) {
    var payload = rows[i].payload || {};
    var receipt = payload.receipt || payload;
    var title = [receipt.tool || payload.obligation_id || payload.claim_id, receipt.status, payload.reason].filter(Boolean).join(' · ');
    html += '<tr><td>' + eventButton(rows[i].seq) + '</td><td><details><summary>' +
      esc(short(title || JSON.stringify(payload), 90)) + '</summary><pre>' +
      esc(JSON.stringify(rows[i].payload, null, 2)) + '</pre></details></td></tr>';
  }
  return html + '</tbody></table>';
}

function loadPlan(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('plan.get').then(function (data) {
    if (data.error) return fail(panel, data.error);
    var projection = data.plan || {};
    var statuses = projection.steps || {};
    var declared = projection.plan && projection.plan.steps ? projection.plan.steps : projection.plan;
    var defs = [];
    if (Array.isArray(declared)) defs = declared;
    else if (declared && typeof declared === 'object' && Array.isArray(declared.steps)) defs = declared.steps;
    var order = [];
    var byId = {};
    for (var d = 0; d < defs.length; d += 1) {
      var item = defs[d] || {};
      var id = String(item.id == null ? (d + 1) : item.id);
      byId[id] = item;
      order.push(id);
    }
    Object.keys(statuses).forEach(function (id) {
      if (!byId[id]) { byId[id] = {}; order.push(id); }
    });
    var html = '<h3>计划看板</h3>';
    if (data.proposed && !data.accepted) html += '<div class="banner" style="margin:0 0 8px">待批准计划：终端里确认后才会执行</div>';
    else if (data.accepted) html += '<div class="metrics">计划已批准 · 版本 ' + esc(projection.versions == null ? 1 : projection.versions) + '</div>';
    else if (data.rejected) html += '<div class="banner" style="margin:0 0 8px">计划已驳回，未执行</div>';
    if (data.current) html += '<div class="metrics"><span class="badge partial">当前步骤 ' + esc(data.current) + '</span></div>';
    if (!order.length) { html += '<div class="empty">本轮没有计划</div>'; paint(panel, html); return; }
    html += '<div class="flow">';
    for (var i = 0; i < order.length; i += 1) {
      var id2 = order[i];
      var def = byId[id2] || {};
      var live = statuses[id2] || {};
      var status = String(live.status || def.status || 'pending');
      var task = live.task || def.intent || def.task || def.description || '';
      var deps = def.depends_on || [];
      html += '<div class="step' + (id2 === data.current ? ' current' : '') + '">';
      html += '<div><b>' + esc(id2) + '</b> ' + badge(planBadge(status)) + ' <span class="badge muted">' + esc(def.kind || '') + '</span></div>';
      if (task) html += '<div>' + esc(short(String(task), 140)) + '</div>';
      if (deps.length) html += '<div class="deps">依赖 ' + esc(deps.map(String).join(', ')) + '</div>';
      html += '</div>';
      if (i < order.length - 1) html += '<div class="deps">↓</div>';
    }
    html += '</div>';
    html += '<div class="metrics">版本 ' + esc(projection.versions == null ? 1 : projection.versions) +
      ' · 状态 ' + (data.accepted ? '已批准' : data.proposed ? '待批准' : data.rejected ? '已驳回' : '未报告') + '</div>';
    paint(panel, html);
  }).catch(function (error) { fail(panel, error.message); });
}

function planBadge(status) {
  if (status === 'closed' || status === 'satisfied') return 'verified';
  if (status === 'running') return 'partial';
  if (status === 'released-with-gaps' || status === 'released_with_gaps') return 'unverified';
  return status;
}

function loadApprovals(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('dashboard.snapshot').then(function (snap) {
    if (snap.error && !snap.cwd) return fail(panel, snap.error);
    var html = '<h3>审批收件箱</h3>';
    html += '<div>待审批：' + esc((snap.approvals || []).join(', ') || '无') + '</div>';
    html += '<div>待回答：' + esc((snap.prompts || []).join(', ') || '无') + '</div>';
    html += '<h4>当前卡片</h4>';
    var approval = state.turn && state.turn.approval;
    var showing = approval && !(answeredApproval && answeredApproval.id === approval.id) ? approval : null;
    if (showing) {
      html += '<div class="card"><h4>' + esc(showing.capability || showing.tool || '审批') + '</h4>';
      if (showing.reason) html += '<div class="why">' + esc(showing.reason) + '</div>';
      if (showing.targets && showing.targets.length) html += '<div class="targets">' + esc(showing.targets.join('\n')) + '</div>';
      if (showing.diff_preview) html += '<pre>' + esc(showing.diff_preview) + '</pre>';
      var options = showing.options && showing.options.length ? showing.options : ['once', 'turn', 'allow', 'deny', 'cancel'];
      html += '<div class="btns">';
      for (var i = 0; i < options.length; i += 1) {
        html += '<button data-approval="' + esc(options[i]) + '">' + esc(choiceLabel(options[i])) + '</button>';
      }
      html += '</div>';
      html += '<div class="empty">终端与浏览器看到的是同一个请求；任一侧作答后另一侧立即失效。</div></div>';
    } else if (answeredApproval) {
      html += '<div class="card note"><h4>✓ 已应答：' + esc(answeredApproval.label) + '</h4>' +
        '<div class="why">已发送给内核，等待它继续。若长时间停在这里，说明内核没有确认这次应答。</div></div>';
    } else {
      html += '<div class="empty">没有等待确认的请求</div>';
    }
    if (approval && answeredApproval && approval.id === answeredApproval.id) {
      html += '<div class="empty">这张卡片已经应答过，不会再接受第二次选择。</div>';
    }
    if (state.prompt) html += promptCard(state.prompt, 'panelPromptValue');
    if (paint(panel, html)) bindCards(panel, 'panelPromptValue');
  }).catch(function (error) { fail(panel, error.message); });
}

function loadCost(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('report.get').then(function (data) {
    if (data.error) return fail(panel, data.error);
    var html = '<h3>成本与缓存</h3>' + renderReport(data);
    paint(panel, html);
  }).catch(function (error) { fail(panel, error.message); });
}

function loadWorkspace(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  query('workspace.status').then(function (ws) {
    if (ws.error) return fail(panel, ws.error);
    var delivery = ws.delivery || {};
    var html = '<h3>工作区与交付</h3>';
    html += kv([
      ['目录', ws.cwd],
      ['git', ws.is_git ? '是' : '否'],
      ['分支', ws.branch || ''],
      ['HEAD', ws.head || ''],
      ['账本', ws.ledger || '（本轮无）'],
      ['Git 提交', delivery.commit || '未记录'],
      ['已核验', (delivery.verified_paths || []).join(', ') || '无'],
      ['归因（未直接核验）', (delivery.attributed_paths || []).join(', ') || '无'],
      ['未核验', (delivery.unverified_paths || []).join(', ') || '无'],
      ['本会话新建', (ws.session_created || []).join(', ') || '无'],
      ['本会话修改', (ws.session_modified || []).join(', ') || '无']
    ]);
    html += '<h4>脏文件 · ' + (ws.dirty_count == null ? 0 : ws.dirty_count) + '</h4>';
    html += table(['状态', '路径', '来源'], (ws.dirty || []).map(function (f) {
      var origin = coveredBy(ws.session_created, f.path) ? '<span class="badge partial">新建</span>'
        : coveredBy(ws.session_modified, f.path) ? '<span class="badge partial">修改</span>'
        : '<span class="badge unverified">既有改动</span>';
      return [esc(f.status), esc(f.path), origin];
    }));
    if ((ws.baseline || []).length) {
      html += '<h4>baseline 污染 · ' + ws.baseline_count + '</h4>';
      html += '<div class="empty">会话开始前已存在，不计入本次交付。</div>';
      html += table(['状态', '路径'], ws.baseline.map(function (f) { return [esc(f.status), esc(f.path)]; }));
    }
    paint(panel, html);
  }).catch(function (error) { fail(panel, error.message); });
}

function coveredBy(list, path) {
  var wanted = String(path == null ? '' : path).replace(/\\/g, '/').replace(/^\.\//, '');
  var items = list || [];
  for (var i = 0; i < items.length; i += 1) {
    var candidate = String(items[i] == null ? '' : items[i]).replace(/\\/g, '/').replace(/^\.\//, '');
    if (candidate === wanted || candidate.slice(-(wanted.length + 1)) === '/' + wanted) return true;
  }
  return false;
}

function loadSessions(panel) {
  if (unpainted(panel)) paint(panel, '<div class="empty">读取中…</div>');
  Promise.all([query('sessions.list'), query('memory.list'), query('mcp.status'), query('sessions.tree')]).then(function (all) {
    var sessions = all[0], memory = all[1], mcp = all[2], tree = all[3];
    var html = '<h3>会话</h3>';
    html += renderSessionTree(tree);
    html += '<h4>已保存会话</h4>';
    html += table(['名称', '时间', '消息', '循环'], (sessions.sessions || []).map(function (s) {
      // Old sessions stored a preset name; every one of them is the same
      // single loop, so the panel says what is true now, not the old label.
      return [esc(s.name), esc(s.saved_at), esc(s.messages), '单循环'];
    }));
    html += '<h4>记忆 · ' + (memory.count == null ? 0 : memory.count) + '</h4>';
    var items = memory.items || [];
    if (!items.length) html += '<div class="empty">无</div>';
    for (var i = 0; i < items.length && i < 50; i += 1) {
      html += '<details><summary>' + esc(short(JSON.stringify(items[i]), 90)) + '</summary><pre>' +
        esc(JSON.stringify(items[i], null, 2)) + '</pre></details>';
    }
    html += '<h4>MCP 服务器 · ' + ((mcp.servers || []).length) + '</h4>';
    html += '<div>工具：' + esc((mcp.tools || []).join(', ') || '未连接') + '</div>';
    for (var s = 0; s < (mcp.servers || []).length; s += 1) {
      html += '<details><summary>' + esc(JSON.stringify(mcp.servers[s]).slice(0, 120)) + '</summary><pre>' +
        esc(JSON.stringify(mcp.servers[s], null, 2)) + '</pre></details>';
    }
    paint(panel, html);
  }).catch(function (error) { fail(panel, error.message); });
}

function renderSessionTree(tree) {
  var html = '<h4>会话树 · fork / rewind</h4>';
  if (!tree || tree.error) return html + '<div class="empty">' + esc((tree && tree.error) || '无事件日志') + '</div>';
  var nodes = tree.nodes || [];
  if (!nodes.length) return html + '<div class="empty">没有会话事件日志</div>';
  var byId = {};
  for (var i = 0; i < nodes.length; i += 1) byId[nodes[i].id] = nodes[i];
  var children = {};
  for (var n = 0; n < nodes.length; n += 1) {
    var parent = nodes[n].parent;
    if (parent && byId[parent]) {
      if (!children[parent]) children[parent] = [];
      children[parent].push(nodes[n].id);
    }
  }
  var roots = (tree.roots || []).slice();
  if (!roots.length) {
    for (var r = 0; r < nodes.length; r += 1) if (!nodes[r].parent || !byId[nodes[r].parent]) roots.push(nodes[r].id);
  }
  var lines = [];
  function walk(id, depth, seen) {
    if (seen[id]) return;
    seen[id] = true;
    var node = byId[id];
    if (!node) return;
    var line = '<div class="metrics tree-node">';
    for (var d = 0; d < depth; d += 1) line += '&nbsp;&nbsp;&nbsp;';
    line += (depth ? '└ ' : '') + '<b>' + esc(id) + '</b> · ' + esc(node.turns) + ' 轮 · ' + esc(node.events) + ' 事件';
    var when = node.last_at || node.first_at;
    if (when) line += ' · ' + esc(fmtTime(when));
    lines.push(line + '</div>');
    var kids = children[id] || [];
    for (var k = 0; k < kids.length; k += 1) walk(kids[k], depth + 1, seen);
  }
  var seen = {};
  for (var root = 0; root < roots.length; root += 1) walk(roots[root], 0, seen);
  for (var leftover = 0; leftover < nodes.length; leftover += 1) if (!seen[nodes[leftover].id]) walk(nodes[leftover].id, 0, seen);
  return html + '<div class="tree">' + lines.join('') + '</div>';
}

function fmtTime(seconds) {
  var value = Number(seconds);
  if (!value) return '';
  var date = new Date(value < 1e12 ? value * 1000 : value);
  return date.toLocaleString();
}

function fmtDur(seconds) {
  var value = Number(seconds) || 0;
  if (value < 60) return value.toFixed(1) + 's';
  var minutes = Math.floor(value / 60);
  var rest = Math.round(value - minutes * 60);
  return minutes + 'm' + (rest ? rest + 's' : '');
}

function tokenOf(payload) {
  if (!payload || typeof payload !== 'object') return 0;
  var keys = ['tokens', 'total_tokens', 'prompt_tokens', 'completion_tokens', 'input_tokens', 'output_tokens'];
  var total = 0;
  var usage = payload.usage && typeof payload.usage === 'object' ? payload.usage : {};
  for (var i = 0; i < keys.length; i += 1) {
    if (typeof payload[keys[i]] === 'number') total += payload[keys[i]];
    if (typeof usage[keys[i]] === 'number') total += usage[keys[i]];
  }
  return total;
}

function tokenTotals(events) {
  var total = 0;
  for (var i = 0; i < (events || []).length; i += 1) total += tokenOf(events[i].payload);
  return total;
}

function short(text, limit) {
  return text.length > limit ? text.slice(0, limit - 1) + '…' : text;
}

// ── wiring ─────────────────────────────────────────────────────────
renderTabs();
document.addEventListener('click', function (event) {
  if (!$('session').contains(event.target)) $('session').open = false;
  if (!$('more').contains(event.target)) $('more').open = false;
});

$('composer').addEventListener('submit', function (event) {
  event.preventDefault();
  if (!state || sending || state.prompt || state.turn.approval) return;
  if ((commandRunning || state.turn.running) && !isCommand()) return;
  var input = $('input');
  var draft = input.value;
  if (!draft.trim()) return;
  sending = true;
  renderComposerHint();
  act({ action: 'submit', text: draft.trim(), idleOnly: true }).then(function (body) {
    sending = false;
    if (body && body.ok && input.value === draft) {
      input.value = '';
      hideAcMenu();
    }
    renderComposerHint();
  });
});

$('stop').onclick = function () {
  if (state && state.turn.running && !state.turn.cancelling) {
    act({ action: 'cancel', startedAt: state.turn.startedAt });
  }
};
$('shortcuts').onclick = function () { $('help').classList.toggle('hidden'); };
$('dismiss').onclick = function () { $('help').classList.add('hidden'); };

$('input').addEventListener('input', function () {
  if (state) renderComposerHint();
  renderAcMenu();
});
$('input').addEventListener('keydown', function (event) {
  if (event.isComposing || event.keyCode === 229) return;
  if (acItems.length && !$('acmenu').classList.contains('hidden')) {
    if (event.key === 'ArrowDown') { event.preventDefault(); acIndex = (acIndex + 1) % acItems.length; renderAcMenu(); return; }
    if (event.key === 'ArrowUp') { event.preventDefault(); acIndex = (acIndex - 1 + acItems.length) % acItems.length; renderAcMenu(); return; }
    if (event.key === 'Tab') { event.preventDefault(); completeAc(acIndex); return; }
    if (event.key === 'Escape') { event.preventDefault(); hideAcMenu(); return; }
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    $('composer').requestSubmit();
  }
});

document.addEventListener('keydown', function (event) {
  if (event.key === 'Escape') { $('help').classList.add('hidden'); $('more').open = false; $('session').open = false; }
  var tag = (event.target && event.target.tagName) || '';
  if (tag === 'TEXTAREA' || tag === 'INPUT') return;
  if (event.key === '?') { $('help').classList.toggle('hidden'); return; }
  var index = Number.parseInt(event.key, 10);
  if (!Number.isNaN(index) && index >= 1 && index <= TABS.length) { switchTab(TABS[index - 1][0]); return; }
  if (event.key === 'j') { $('panel').scrollTop += 60; }
  if (event.key === 'k') { $('panel').scrollTop -= 60; }
});

var source = new EventSource('/api/events?t=' + encodeURIComponent(token));
source.addEventListener('state', function (event) {
  var payload = JSON.parse(event.data);
  render(payload);
  $('conn').classList.add('on');
  $('conn').textContent = $('conn').title = '已连接';
});
source.onerror = function () {
  $('conn').classList.remove('on');
  $('conn').textContent = '重连中';
  $('conn').title = '连接中断，正在重连…';
};
source.onopen = function () {
  $('conn').classList.add('on');
  $('conn').textContent = $('conn').title = '已连接';
};

fetch('/api/state?t=' + encodeURIComponent(token))
  .then(function (res) { return res.json(); })
  .then(function (payload) { render(payload); })
  .catch(function () { /* SSE will retry */ });

var eventHash = /^#event=(\d+)$/.exec(location.hash);
if (eventHash) {
  focusEvent = { seq: Number(eventHash[1]) };
  showAllEvents = true;
  switchTab('timeline');
} else loadPanel();`;
