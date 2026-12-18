/** Read-only views over dashboard.snapshot and ledger.events. The inline
 * dashboard supplies esc, badge and waterfallTable. Never infer a verdict
 * from a commit, a clean tree or the last successful tool call. */
export const REPORT_VIEWS = String.raw`
function deliveryReport(snap) {
  var evidence = snap.evidence || {};
  var record = snap.delivery || {};
  var accepted = evidence.accepted === true ? '已接受' : evidence.accepted === false ? '未接受' : '未报告';
  var html = '<div class="delivery-report">';
  if (snap.turn && snap.turn.objective) html += '<strong>' + esc(snap.turn.objective) + '</strong>';
  if (snap.turn && snap.turn.running) return html + '<div class="muted">执行中，等待本轮结果</div></div>';
  html += '<div class="outcome"><span>交付状态<b>' + accepted + '</b></span>' +
    '<span>证据状态<b>' + badge(evidence.status) + '</b></span>' +
    '<span>Git 提交<b title="' + esc(record.commit) + '">' +
    (record.commit ? esc(String(record.commit).slice(0, 9)) : '未记录') + '</b></span></div>';
  if (evidence.error) html += '<div class="alert-line">' + esc(evidence.error) + '</div>';
  var groups = [
    ['verified_paths', '已核验路径', 'verified'],
    ['attributed_paths', '已归因路径', 'muted'],
    ['unverified_paths', '未核验路径', 'partial']
  ];
  var files = '';
  groups.forEach(function (group) {
    var paths = record[group[0]];
    if (!Array.isArray(paths) || !paths.length) return;
    files += '<details class="paths"' + (paths.length <= 3 ? ' open' : '') +
      '><summary><span class="badge ' + group[2] + '">' + group[1] + '</span> ' + paths.length + '</summary>';
    paths.forEach(function (path) { files += '<code>' + esc(path) + '</code>'; });
    files += '</details>';
  });
  if (files) {
    html += files;
    if (record.attributed_paths && record.attributed_paths.length) {
      html += '<div class="muted">路径分组可能重叠。归因不代表已核验。</div>';
    }
    if (evidence.accepted == null && (!evidence.status || evidence.status === '未报告')) {
      html += '<div class="muted">记录仅提供文件信息，未报告整体任务结论。</div>';
    }
  }
  return html + '</div><div class="report-links"><button data-open="diff">查看改动</button>' +
    '<button data-open="timeline">追溯执行</button><button data-open="evidence">核对证据</button></div>';
}

function receiptSummary(event) {
  var payload = event.payload || {};
  var receipt = payload.receipt || payload;
  var status = event.kind === 'tool_interrupted' ? '中断' : receipt.status;
  var html = '<div class="receipt"><span>#' + esc(event.seq) + '</span><code>' +
    esc(receipt.tool || '工具') + '</code>';
  if (status) html += '<span class="badge ' + (status === 'ok' ? 'verified' : 'partial') +
    '">' + esc(status) + '</span>';
  if (event.signal === 'sensitive') html += '<span class="badge contradicted">敏感</span>';
  (receipt.effects || []).forEach(function (effect) {
    if (!effect) return;
    if (effect.type === 'test_run') {
      var facts = [];
      [['passed', '通过'], ['failed', '失败'], ['errors', '错误'], ['skipped', '跳过']].forEach(function (field) {
        var count = effect[field[0]];
        if (typeof count === 'number' && (count || field[0] === 'passed')) facts.push(field[1] + ' ' + count);
      });
      if (typeof effect.exit_code === 'number') facts.push('退出码 ' + effect.exit_code);
      if (facts.length) html += '<small>' + esc(facts.join(' · ')) + '</small>';
    }
    if (effect.type === 'vcs_commit' && effect.sha) html += '<small>提交 ' + esc(String(effect.sha).slice(0, 9)) + '</small>';
  });
  return html + '</div>';
}

function chronological(events) {
  return events.slice().sort(function (a, b) { return a.seq - b.seq; });
}

function stepCard(step) {
  var events = chronological(step.events || []);
  var start = events.find(function (e) { return e.kind === 'step_started'; });
  var payload = start && start.payload || {};
  var intent = payload.intent || {};
  var label = intent.capability || payload.kind || '';
  var targets = payload.targets || intent.targets || [];
  var actions = new Map([['read', '读取'], ['edit', '编辑'], ['verify', '验证'], ['inspect', '检查']]);
  var states = new Map([['satisfied', '已满足'], ['violated', '曾有检查未通过'], ['unsatisfied', '未满足']]);
  var tone = step.status === 'satisfied' ? 'verified' : step.status === 'violated' ? 'contradicted' : 'muted';
  var html = '<section class="milestone"><div class="milestone-title"><strong>步骤 ' + esc(step.step_id) +
    (label ? ' · ' + esc(actions.get(label) || label) : '') + '</strong><span class="badge ' + tone + '" title="' +
    esc(step.status) + '">' + esc(states.get(step.status) || step.status || '未报告判定') + '</span></div>';
  if (Array.isArray(targets) && targets.length) html += '<code class="targets-line">' + esc(targets.join(' · ')) + '</code>';
  events.forEach(function (event) {
    if (event.kind === 'tool_receipt' || event.kind === 'tool_interrupted') html += receiptSummary(event);
    if (event.kind === 'reads') html += '<div class="muted">只读 ×' + esc(event.count) + '</div>';
    var p = event.payload || {};
    if (event.kind === 'step_verdict' && p.status !== 'satisfied' && p.reason) {
      html += '<div class="alert-line">#' + esc(event.seq) + ' · ' + esc(p.reason) + '</div>';
    }
  });
  if (events.length) html += '<details><summary>工具 ' + esc(step.tools) + ' · 展开事件明细</summary>' +
    waterfallTable(events) + '</details>';
  return html + '</section>';
}
`;
