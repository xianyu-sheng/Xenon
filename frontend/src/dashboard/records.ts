/** A page is a view onto the SSE snapshot. No events are removed from it. */
export const RECORD_VIEWS = String.raw`
var PAGE_SIZE = 40;

function recordPage(lines, start) {
  var last = Math.max(0, Math.ceil(lines.length / PAGE_SIZE) - 1) * PAGE_SIZE;
  var first = start == null ? last : Math.max(0, Math.min(start, last));
  var end = Math.min(first + PAGE_SIZE, lines.length);
  var html = '';
  if (last) {
    html += '<div class="record-nav"><span>' + (first + 1) + '–' + end + ' / ' + lines.length +
      '</span><button data-start="0"' + (first === 0 ? ' disabled' : '') + '>最早</button>' +
      '<button data-start="' + Math.max(0, first - PAGE_SIZE) + '"' + (first === 0 ? ' disabled' : '') +
      '>上一页</button><button data-start="' + (end >= last ? '' : end) + '"' + (first === last ? ' disabled' : '') +
      '>下一页</button><button data-start=""' + (start == null ? ' disabled' : '') + '>最新</button></div>';
  }
  html += '<ol class="lines" start="' + (first + 1) + '">';
  for (var i = first; i < end; i++) {
    var row = lines[i];
    html += typeof row === 'string' ? '<li>' + esc(row) + '</li>'
      : '<li style="color:' + toneColor(row.tone) + '">' + esc(row.detail || row.text) + '</li>';
  }
  return html + '</ol>';
}

function recordBody(lines) {
  // Short traces are cheap and can open immediately for errors without answers.
  return lines.length <= PAGE_SIZE ? recordPage(lines, null) : '<div class="record-page"></div>';
}

function bindRecord(node, lines, start) {
  if (lines.length <= PAGE_SIZE) return;
  var body = node.querySelector('.record-page');
  function show() {
    node.dataset.start = start == null ? '' : String(start);
    paint(body, node.open ? recordPage(lines, start) : '');
  }
  node.ontoggle = show;
  body.onclick = function (event) {
    var button = event.target.closest('button[data-start]');
    if (!button) return;
    start = button.dataset.start === '' ? null : Number(button.dataset.start);
    show();
    var list = body.querySelector('ol');
    if (list) list.scrollTop = 0;
  };
  show();
}

function recordStart(node) {
  return node && node.dataset.start ? Number(node.dataset.start) : null;
}

function renderLive(activity, newTurn) {
  var turn = state.turn || {};
  if (!turn.running) { paint($('live'), ''); return; }
  var html = '<div class="live"><div class="obj">' + esc(turn.objective) + '</div>';
  var entries = turn.entries || [];
  var rows = activity || entries.slice(-3).map(function (_, index) {
    return { index: Math.max(entries.length - 3, 0) + index, count: 1 };
  });
  var live = $('live');
  var prior = !newTurn && live.querySelectorAll('details[open]')[0];
  var start = recordStart(prior);
  var oldList = prior && prior.querySelector('ol');
  var offset = oldList ? oldList.scrollTop : 0;
  if (entries.length) {
    html += '<div class="recent">';
    rows.forEach(function (row) {
      var entry = entries[row.index];
      html += '<div style="color:' + toneColor(entry.tone) + '">' +
        (row.count > 1 ? '<b>×' + row.count + '</b> ' : '') + esc(entry.text) + '</div>';
    });
    html += '</div><details><summary>完整记录 · ' + entries.length + '</summary>' +
      recordBody(entries) + '</details>';
  }
  html += '<div class="status">';
  var status = state.status || {};
  if (status.phase) html += esc(status.phase) + ' · ';
  html += '步骤 ' + esc(status.steps == null ? 0 : status.steps) + ' · 工具 ' + esc(status.tool_calls == null ? 0 : status.tool_calls);
  if (status.stalled_seconds) html += ' · 停滞 ' + esc(status.stalled_seconds) + 's';
  if (turn.providerNote) html += ' · ' + esc(turn.providerNote);
  if (turn.cancelling) html += ' · 正在取消…';
  html += '</div></div>';
  var follow = !prior && live.scrollTop + live.clientHeight >= live.scrollHeight - 40;
  if (newTurn) paint(live, '');
  if (!paint(live, html)) return;
  var record = live.querySelectorAll('details')[0];
  if (record) {
    if (prior) record.open = true;
    bindRecord(record, entries, start);
    var list = record.querySelector('ol');
    if (list) list.scrollTop = offset;
  }
  if (follow) live.scrollTop = live.scrollHeight;
}

function toneColor(tone) {
  if (tone === 'error') return 'var(--red)';
  if (tone === 'warn') return 'var(--amber)';
  if (tone === 'success') return 'var(--green)';
  if (tone === 'muted') return 'var(--dim)';
  return 'var(--fg)';
}
`;
