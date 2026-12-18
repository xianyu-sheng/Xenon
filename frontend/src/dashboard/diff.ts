/** Render a read-only Git patch. Only ordinary unified hunks have two line counters. */
export const DIFF_VIEWS = String.raw`
function renderDiff(panel) {
  var data = lastDiff || {}, files = data.files || [], delivery = data.delivery || {};
  if (data.error && !files.length) return fail(panel, data.error);
  var html = '<div class="diff-tools"><h3>文件 Diff · ' + files.length + '</h3>';
  if (delivery.commit) html += '<span class="badge muted">Git 提交 ' + esc(delivery.commit) + '</span>';
  html += '</div>';
  [true, false].forEach(function (known) {
    var group = files.filter(function (f) { return (f.origin === 'created' || f.origin === 'modified') === known; });
    if (!group.length) return;
    html += '<h4>' + (known ? '本会话记录' : '来源未确认') + ' · ' + group.length + '</h4>';
    group.forEach(function (f) {
      html += '<div class="file-row"><code>' + esc(f.status) + '</code><span>' +
        (f.previous_path ? esc(f.previous_path) + ' → ' : '') + esc(f.path) + '</span>' + badge(f.verification) + '</div>';
    });
  });
  if (data.delivery) html += '<div class="metrics">交付路径 · 已核验 ' + (delivery.verified_paths || []).length +
    ' · 已归因 ' + (delivery.attributed_paths || []).length + ' · 未核验 ' + (delivery.unverified_paths || []).length + '</div>';
  if (data.truncated) html += '<div class="banner">仅显示部分文件或补丁</div>';
  if (data.diff) {
    html += '<div class="diff-tools"><h4>变更内容</h4>';
    ['unified', 'side'].forEach(function (mode) {
      html += '<button data-diffmode="' + mode + '" aria-pressed="' + (lastDiffMode === mode) + '">' +
        (mode === 'side' ? '并排' : '统一') + '</button>';
    });
    html += '</div>' + renderPatch(data.diff, lastDiffMode === 'side');
  } else html += '<div class="empty">' + (files.length ? '没有可预览的文本补丁' : '当前没有可显示的变更') + '</div>';
  if (!paint(panel, html)) return;
  panel.querySelectorAll('button[data-diffmode]').forEach(function (button) {
    button.onclick = function () {
      lastDiffMode = button.getAttribute('data-diffmode');
      renderDiff(panel);
    };
  });
}

function renderPatch(patch, side) {
  var html = '<div id="diffBody">', old = 0, next = 0, inHunk = false, removed = [], cursor = 0;
  function number(n) { return '<i>' + (n || '') + '</i>'; }
  function cell(a, b, line, cls) {
    return '<div class="patch-cell ' + cls + '">' + (side ? number(a || b) : number(a) + number(b)) +
      '<span>' + esc(line) + '</span></div>';
  }
  function pair(left, right) {
    html += '<div class="side-row">' + (left || '<div></div>') + (right || '<div></div>') + '</div>';
  }
  function flush() {
    while (cursor < removed.length) pair(removed[cursor++], '');
    removed = []; cursor = 0;
  }
  // Collapse only standard headers. Keep rename, mode and binary records visible.
  var lines = patch.replace(/\n$/, '').split('\n');
  for (var i = 0; i < lines.length; i++) {
    var line = lines[i];
    if (line.startsWith('diff --git ')) {
      var start = i;
      flush();
      inHunk = false;
      if ((lines[i + 1] || '').startsWith('index ')) i++;
      if ((lines[i + 1] || '').startsWith('--- ') && (lines[i + 2] || '').startsWith('+++ ')) {
        var name = lines[i + 2] === '+++ /dev/null' ? lines[i + 1] : lines[i + 2];
        i += 2;
        html += '<details><summary>' + esc(name.slice(4).replace(/^[ab]\//, '')) +
          '</summary><div class="patch-meta">' + esc(lines.slice(start, i + 1).join('\n')) + '</div></details>';
        continue;
      }
      i = start;
    }
    var hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (hunk || !inHunk || !/^[+ -]/.test(line)) {
      flush();
      if (hunk) { old = Number(hunk[1]); next = Number(hunk[2]); inHunk = true; }
      else if (!line.startsWith('\\')) inHunk = false;
      html += '<div class="patch-meta' + (hunk ? ' hunk' : '') + '">' + esc(line) + '</div>';
    } else if (line[0] === '-') {
      var del = cell(old++, null, line, 'del');
      if (side) removed.push(del); else html += del;
    } else if (line[0] === '+') {
      var add = cell(null, next++, line, 'add');
      if (side) pair(cursor < removed.length ? removed[cursor++] : '', add); else html += add;
    } else {
      flush();
      if (side) pair(cell(old++, null, line, ''), cell(null, next++, line, ''));
      else html += cell(old++, next++, line, '');
    }
  }
  flush();
  return html + '</div>';
}
`;
