import assert from 'node:assert/strict';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { stripVTControlCharacters } from 'node:util';
import { render } from 'ink';
import React from 'react';

import { settledMark } from './brand.js';
import { appendNotice, emptyApp, reduce, type TranscriptBlock } from './state.js';
import { ApprovalPanel, PromptPanel, StatusBar, Timeline, Transcript, TurnTrace } from './ui.js';

function terminal(columns: number) {
  const stdout = Object.assign(new PassThrough(), { columns, rows: 30 });
  let raw = '';
  stdout.on('data', (chunk) => { raw += chunk.toString(); });
  return { stdout: stdout as unknown as NodeJS.WriteStream, read: () => stripVTControlCharacters(raw) };
}

test('welcome precedes early notices and stays in scrollback across commands and turns', () => {
  const { stdout, read } = terminal(100);
  const { ready, transcript } = appendNotice(reduce(emptyApp(), {
    v: 1, type: 'ready', models: ['m'], cwd: '/example',
  }), 'dashboard-started');
  const view = render(<Transcript ready={null} blocks={transcript} />, { stdout, patchConsole: false });
  try {
    view.rerender(<Transcript ready={ready} blocks={transcript} />);
    const blocks: TranscriptBlock[] = [...transcript];
    for (const kind of ['command', 'turn', 'turn'] as const) {
      blocks.push({ id: 100 + blocks.length, kind, title: kind, lines: ['result-' + blocks.length], tone: 'normal' });
      view.rerender(<Transcript ready={ready} blocks={[...blocks]} />);
    }
    view.rerender(<Transcript ready={ready} blocks={blocks} />);
  } finally {
    view.unmount();
  }
  const output = read();
  assert.match(output, /\/example.*输入任务开始工作.*dashboard-started.*result-1.*result-2.*result-3/s);
  const logo = settledMark().map(row => row.map(segment => segment.text).join('').trim())[2]!;
  for (const text of [logo, '/example', '输入任务开始工作', 'dashboard-started', 'result-3']) {
    assert.equal(output.split(text).length, 2, output);
  }
});

test('footer keeps permission visible and does not repeat the live phase', () => {
  for (const columns of [40, 160]) {
    const { stdout, read } = terminal(columns);
    const view = render(<StatusBar status={{
      v: 1, type: 'status', cwd: '/', models: ['deepseek/deepseek-flash'],
      mode: '单循环', level: 'read_only', phase: 'executing', steps: 7,
      context_used_pct: 0.069, max_tokens: 128000, messages: 4,
    }} />, { stdout, patchConsole: false });
    view.unmount();
    const output = read().trim();
    assert.match(output, /read_only.*6.9%.*Ctrl\+O/s);
    assert.doesNotMatch(output, /executing|step 7/);
    if (columns === 160) assert.match(output, /read_only.*6.9%.*Ctrl\+O/);
  }
});

test('long live timelines stay compact and expansion still shows the full history', () => {
  const entries = Array.from({ length: 20 }, (_, id) => ({
    id, kind: 'tool' as const, tone: 'normal' as const, text: 'tool-' + id, detail: 'details-' + id,
  }));
  for (const expanded of [false, true]) {
    const { stdout, read } = terminal(90);
    const view = render(<Timeline entries={entries} expanded={expanded} />, { stdout, patchConsole: false });
    view.unmount();
    if (expanded) assert.match(read(), /details-0.*details-19/s);
    else {
      assert.match(read(), /12 条记录.*Ctrl\+O.*tool-19/s);
      assert.doesNotMatch(read(), /tool-0/);
    }
  }
});

test('answers, warnings and unmet checks remain readable without repeating raw tool output', () => {
  const { stdout, read } = terminal(100);
  const { ready } = reduce(emptyApp(), { v: 1, type: 'ready', cwd: '/x', models: ['m'] });
  const block: TranscriptBlock = {
    id: 1, kind: 'turn', title: '检查登录', tone: 'normal',
    lines: ['tool-summary', '覆盖范围有限'], details: ['tool-detail', '覆盖范围有限'],
    alerts: ['覆盖范围有限'], answer: '局部测试通过', ledger: 'run.jsonl',
    metrics: { steps: 5, tool_calls: 4 }, evidence: 'partial',
    debt_total: 7, debt: [{ kind: 'test', reason: '尚未运行完整测试' }],
  };
  const view = render(<Transcript ready={ready} blocks={[block]} />, { stdout, patchConsole: false });
  view.unmount();
  assert.match(read(), /覆盖范围有限.*局部测试通过.*部分核验.*共 7 项.*仅显示前 1 项.*尚未运行完整测试/s);
  assert.doesNotMatch(read(), /tool-summary|tool-detail|run\.jsonl/);

  const trace = terminal(100);
  render(<TurnTrace block={block} />, { stdout: trace.stdout, patchConsole: false }).unmount();
  assert.match(trace.read(), /tool-detail.*run\.jsonl/s);
});

test('terminal approvals retain long targets and label the actual requested scope', () => {
  const { stdout, read } = terminal(56);
  const view = render(<ApprovalPanel request={{
    v: 1, type: 'approval.request', id: 'a', tool: 'write_file', capability: 'write',
    targets: ['long/'.repeat(14) + 'end.txt'], risk: 'HIGH', reason: '风险等级 HIGH',
    options: ['once', 'allow'], diff_preview: null,
  }} />, { stdout, patchConsole: false });
  view.unmount();
  assert.match(read(), /end.txt/);
  assert.match(read(), /限时允许/);
  assert.doesNotMatch(read(), /本轮允许/);
});

test('live activity groups only adjacent exact repeats and keeps the last warning', () => {
  const entries = Array.from({ length: 14 }, (_, id) => ({
    id, kind: 'tool' as const, tone: 'normal' as const, text: 'check ' + id, detail: 'check ' + id,
  }));
  const repeated = { ...entries[13]!, id: 15, text: 'command…', detail: 'command A' };
  const data = [
    { id: 50, kind: 'warning' as const, tone: 'warn' as const, text: 'attention', detail: 'attention' },
    ...entries, repeated, { ...repeated, id: 16 }, { ...repeated, id: 17, detail: 'command B' },
  ];
  for (const expanded of [false, true]) {
    const { stdout, read } = terminal(90);
    render(<Timeline entries={data} expanded={expanded} />, { stdout, patchConsole: false }).unmount();
    assert.match(read(), /attention/);
    if (expanded) assert.match(read(), /command A.*command A.*command B/s);
    else assert.match(read(), /×2 command….*command…/s);
  }
});

test('prompt selection follows a bounded window and secret prompts hide all choices', () => {
  const items = Array.from({ length: 30 }, (_, i) => ({
    value: String(i), label: 'model-' + i, detail: 'provider', current: i === 27,
  }));
  for (const secret of [false, true]) {
    const { stdout, read } = terminal(72);
    render(<PromptPanel active={27} value="draft-key" request={{
      v: 1, type: 'prompt.request', id: 'question', message: 'test',
      default: 'private-default', secret, choices: [], items,
    }} />, { stdout, patchConsole: false }).unmount();
    if (secret) assert.doesNotMatch(read(), /draft-key|model-|private-default/);
    else {
      assert.match(read(), /❯ 27. model-27.*当前.*provider/s);
      assert.doesNotMatch(read(), /model-0/);
    }
  }
});

test('terminal live and finished traces can return to old pages during a long run', () => {
  const entries = Array.from({ length: 10001 }, (_, id) => ({
    id, kind: 'tool' as const, tone: 'normal' as const, text: 'cmd-' + id, detail: 'record-' + id,
  }));
  const block: TranscriptBlock = {
    id: 1, kind: 'turn', title: 'review', lines: entries.map(entry => entry.detail), tone: 'normal',
  };
  for (const page of [0, 100, null]) {
    for (const view of [
      <Timeline entries={entries} expanded page={page} size={8} />,
      <TurnTrace block={block} page={page} size={8} />,
    ]) {
      const { stdout, read } = terminal(72);
      render(view, { stdout, patchConsole: false }).unmount();
      assert.match(read(), /PgUp .*PgDn/);
      const records = read().match(/record-\d+/g) ?? [];
      assert.equal(records.length, page === null ? 1 : 8);
      assert.equal(records[0], 'record-' + (page === null ? 10000 : page * 8));
    }
  }
});
