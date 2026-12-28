/**
 * Execute the dashboard page's inline script against a minimal DOM.
 *
 * The page is a single HTML string with no build step, so a missing helper
 * (an undefined `applyLayout`, a panel that never renders) would only show up
 * in a browser.  These tests run the script in a VM with just enough of the
 * DOM to catch runtime errors and hold the nine panel contracts: origin and
 * verification badges, the side-by-side diff, waterfall stalls/retries, the
 * plan's current step and dependencies, the five approval actions, baseline
 * pollution, delivery commit and the fork tree.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import vm from 'node:vm';

import { DASHBOARD_HTML } from './page.js';

class FakeClassList {
  private readonly names = new Set<string>();

  add(name: string): void {
    this.names.add(name);
  }

  remove(name: string): void {
    this.names.delete(name);
  }

  contains(name: string): boolean {
    return this.names.has(name);
  }

  toggle(name: string, force?: boolean): boolean {
    const next = force === undefined ? !this.names.has(name) : force;
    if (next) this.names.add(name);
    else this.names.delete(name);
    return next;
  }
}

interface FakeEvent {
  preventDefault(): void;
  key?: string;
  target?: { tagName?: string };
}

class FakeElement {
  private html = '';
  /** How many times this element's markup was replaced (flicker meter). */
  writes = 0;
  textContent = '';
  value = '';
  placeholder = '';
  title = '';
  scrollTop = 0;
  scrollHeight = 0;
  clientHeight = 0;
  tagName = 'DIV';

  get innerHTML(): string {
    return this.html;
  }

  set innerHTML(value: string) {
    this.html = value;
    this.writes += 1;
  }
  onclick: ((this: FakeElement) => void) | null = null;
  readonly classList = new FakeClassList();
  private readonly listeners = new Map<string, Array<(event: FakeEvent) => void>>();

  constructor(readonly id: string) {}

  addEventListener(type: string, fn: (event: FakeEvent) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(fn);
    this.listeners.set(type, list);
  }

  focus(): void {}

  querySelectorAll(): FakeElement[] {
    return [];
  }

  requestSubmit(): void {
    for (const fn of this.listeners.get('submit') ?? []) fn({ preventDefault() {} });
  }
}

const SNAPSHOT = {
  rev: 1,
  commandRunning: null,
  state: {
    ready: { cwd: 'D:/work', mode: '单循环', version: '9.9.9' },
    status: { cwd: 'D:/work', mode: '单循环', models: ['vendor/model'], phase: 'thinking', steps: 2, tool_calls: 1 },
    transcript: [{ kind: 'notice', title: '提示', lines: ['hello'] }],
    turn: {
      id: 't-9',
      objective: 'write and verify a.txt',
      running: false,
      approval: {
        capability: 'file_write',
        reason: 'writes a.txt',
        targets: ['a.txt'],
        options: ['once', 'turn', 'allow', 'deny', 'cancel'],
      },
    },
    prompt: null,
    commands: [
      { name: '/mcp', description: 'MCP 服务器' },
      { name: '/mode', description: '查看当前循环（单一循环，无需切换）' },
    ],
    error: '',
  },
};

const ANSWERS: Record<string, unknown> = {
  'dashboard.snapshot': {
    cwd: 'D:/work',
    mode: '单循环 · Plan → React（逐步） → Reflect（每步校验）',
    models: ['vendor/model'],
    turn: { id: 't-9', objective: 'write and verify a.txt', running: false },
    evidence: { status: 'partial', accepted: true },
    ledger: 'D:/work/.xenon/t-9.jsonl',
    status: { tokens: 42, steps: 2 },
    debt: [
      { kind: 'file_write', reason: 'not verified', target: 'a.txt', next_action: 'write a test for a.txt', attempts: 2 },
    ],
    delivery: { commit: 'abc1234', verified_paths: ['a.txt'], attributed_paths: [], unverified_paths: [] },
    approvals: ['file_write'],
    prompts: [],
  },
  'workspace.status': {
    cwd: 'D:/work',
    is_git: true,
    branch: 'main',
    head: 'abc1234',
    ledger: 'D:/work/.xenon/t-9.jsonl',
    dirty: [
      { status: 'M', path: 'a.txt' },
      { status: '??', path: 'stray.txt' },
    ],
    dirty_count: 2,
    baseline: [{ status: '??', path: 'stray.txt' }],
    baseline_count: 1,
    session_created: ['fresh.txt'],
    session_modified: ['a.txt'],
    delivery: { commit: 'abc1234', verified_paths: ['a.txt'], attributed_paths: ['fresh.txt'], unverified_paths: [] },
  },
  'diff.get': {
    files: [
      { status: 'M', path: 'a.txt', origin: 'modified', verification: 'verified' },
      { status: '??', path: 'fresh.txt', origin: 'created', verification: 'attributed' },
      { status: '??', path: 'stray.txt', origin: 'baseline', verification: 'unverified' },
    ],
    diff: '--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+two\n',
    truncated: false,
    baseline: [{ status: '??', path: 'stray.txt' }],
    baseline_count: 1,
    delivery: { commit: 'abc1234', verified_paths: ['a.txt'], attributed_paths: ['fresh.txt'], unverified_paths: [] },
  },
  'ledger.events': {
    events: [],
    loose: [
      { seq: 1, kind: 'plan_accepted', step_id: '', ts: '2026-11-14T00:00:00Z', source: 'runtime', payload: { steps: [], tokens: 5 } },
    ],
    steps: [
      {
        step_id: '1', tools: 2, status: 'violated',
        counts: { step_started: 1, step_verdict: 1, tool_receipt: 2 },
        events: [
          { seq: 2, kind: 'step_started', step_id: '1', ts: '2026-11-14T00:00:01Z', source: 'runtime', payload: { step_id: '1' } },
          { seq: 3, kind: 'tool_receipt', step_id: '1', ts: '2026-11-14T00:00:41Z', source: 'tool', payload: { tokens: 10 } },
          { seq: 4, kind: 'tool_receipt', step_id: '1', ts: '2026-11-14T00:00:45Z', source: 'tool', payload: { usage: { total_tokens: 7 }, tool: 'bash' } },
        ],
      },
    ],
    total: 6,
    shown: 4,
    folded: 3,
    hidden_by_kind: { state_transition: 2, model_usage: 1 },
    chain: { valid: true, events: 6 },
  },
  'evidence.chain': {
    status: 'partial',
    chain: { valid: true, events: 3 },
    facts: [{ seq: 3, payload: { tool: 'fs_write', ok: true } }],
    verdicts: [],
    claims: [],
    delivered: { seq: 4, payload: { answer: 'done' } },
    projection: { evidence: 'partial', v0: 1 },
  },
  'plan.get': {
    plan: {
      steps: { '1': { status: 'closed', task: 'write' }, '2': { status: 'running', task: 'verify' } },
      plan: {
        steps: [
          { id: '1', kind: 'edit', intent: 'write', depends_on: [] },
          { id: '2', kind: 'test', intent: 'verify', depends_on: [1] },
        ],
      },
      versions: 2,
    },
    proposed: false,
    accepted: true,
    current: '2',
  },
  'report.get': {
    models: [{ model: 'vendor/model', calls: 1, tokens: 42, cache_hit_pct: 50, cost_cny: 0.01 }],
    totals: { calls: 1, tokens: 42, cost_cny: 0.01, saved_cny: 0.01, savings_pct: 50 },
  },
  'sessions.list': { sessions: [{ name: 's-1', saved_at: '2026-11-14', messages: 3 }] },
  'memory.list': { items: [], count: 0 },
  'mcp.status': { servers: [], tools: [] },
  'sessions.tree': {
    nodes: [
      { id: 'root', parent: null, turns: 2, events: 5, first_at: 1000, last_at: 2000 },
      { id: 'fork-1', parent: 'root', turns: 1, events: 3, first_at: 3000, last_at: 4000 },
    ],
    roots: ['root'],
  },
};

const queried: string[] = [];

function answer(url: string): unknown {
  queried.push(url);
  const parsed = new URL(url, 'http://127.0.0.1');
  if (!parsed.searchParams.get('kind')) return SNAPSHOT;
  const kind = parsed.searchParams.get('kind') as string;
  if (kind === 'dashboard.snapshot' && JSON.parse(parsed.searchParams.get('params') || '{}').grid) {
    return {
      ...(ANSWERS[kind] as object),
      grid: { ...(ANSWERS['ledger.events'] as object), diff: { ...(ANSWERS['diff.get'] as object), listed: 100, truncated: true },
        counts: { facts: 1, verdicts: 0, claims: 0 } },
    };
  }
  return ANSWERS[kind] ?? { error: `no stub for ${kind}` };
}

function buildPage(): { context: Record<string, any>; element: (id: string) => FakeElement } {
  const elements = new Map<string, FakeElement>();
  const element = (id: string): FakeElement => {
    let found = elements.get(id);
    if (!found) {
      found = new FakeElement(id);
      elements.set(id, found);
    }
    return found;
  };
  const context: Record<string, any> = {
    document: {
      getElementById: element,
      addEventListener: () => undefined,
      querySelectorAll: () => [],
      body: element('body'),
    },
    location: { search: '?t=secret', hash: '' },
    window: { innerWidth: 1600, addEventListener: () => undefined },
    EventSource: class {
      onerror: (() => void) | null = null;
      onopen: (() => void) | null = null;
      addEventListener(): void {}
    },
    fetch: async (url: string) => ({
      ok: true,
      status: 200,
      json: async () => (url.includes('/api/action') ? { ok: true } : answer(url)),
    }),
    URLSearchParams,
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(context);
  const match = /<script>([\s\S]*?)<\/script>/.exec(DASHBOARD_HTML);
  const script = match?.[1] ?? '';
  assert.ok(script, 'the page carries one inline script');
  vm.runInContext(script, context, { filename: 'dashboard-page.js' });
  return { context, element };
}

async function settle(): Promise<void> {
  for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

test('the page boots, marks a wide window as grid mode and fills the four cells', async () => {
  const { context, element } = buildPage();
  await settle();

  assert.match(element('meta').innerHTML, /D:\/work/);
  assert.equal(element('body').classList.contains('gridmode'), true);
  const start = queried.length;
  context.loadGrid(true);
  await settle();
  assert.equal(queried.length - start, 1);
  assert.match(element('cell-overview').innerHTML, /总览/);
  assert.match(element('cell-overview').innerHTML, /abc1234/);
  assert.match(element('cell-diff').innerHTML, /已列出 100 项.*来源未确认.*已截断.*预览前 3 项/);
  assert.match(element('cell-timeline').innerHTML, /哈希链/);
  assert.match(element('cell-evidence').innerHTML, /证据链/);
});

test('the composer completes /mcp and Tab accepts the highlighted entry', async () => {
  const { context, element } = buildPage();
  await settle();

  const input = element('input');
  input.value = '/mc';
  context.renderAcMenu();
  assert.match(element('acmenu').innerHTML, /\/mcp/);
  assert.equal(element('acmenu').classList.contains('hidden'), false);

  context.completeAc(0);
  assert.equal(input.value, '/mcp ');
  assert.equal(element('acmenu').classList.contains('hidden'), true);
});

test('the diff panel shows origin/verification badges, baseline and a side-by-side view', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('diff');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /来源未确认/);
  assert.equal(panel.split("stray.txt").length, 2);
  assert.match(panel, /Git 提交 abc1234/);
  assert.match(panel, /并排/);

  context.lastDiffMode = 'side';
  context.renderDiff(element('panel'));
  assert.match(element('panel').innerHTML, /side-row/);
});

test('the timeline is a waterfall with long gaps, repeated events and token totals', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('timeline');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /waterfall/);
  assert.match(panel, /长间隔/);
  assert.match(panel, /连续同类/);
  assert.doesNotMatch(panel, /重试/);
  assert.match(panel, /token 22/);
  // #441: a turn is read step by step, not as one 111-row list.
  assert.match(panel, /步骤 1/);
  assert.match(panel, /本轮 · 任务级事件/);
  assert.match(panel, /violated/);
});

test('the timeline folds bookkeeping events by default and says how many', async () => {
  // #441: a real turn is mostly state transitions; the view folds them but the
  // count stays visible, and "show all" is one click away.
  const { context, element } = buildPage();
  await settle();
  context.switchTab('timeline');
  await settle();

  assert.ok(
    queried.some((url) => decodeURIComponent(url).includes('"fold":true')),
    'the timeline must ask the backend to fold bookkeeping events',
  );
  const panel = element('panel').innerHTML;
  assert.match(panel, /已折叠 3 条记账事件/);
  assert.match(panel, /state_transition 2/);
  assert.match(panel, /显示全部事件/);
});

test('the evidence panel exposes the projection JSON', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('evidence');
  await settle();
  assert.match(element('panel').innerHTML, /证据投影/);
});

test('the plan board marks the proposed state, current step and dependencies', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('plan');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /计划已批准/);
  assert.match(panel, /当前步骤 2/);
  assert.match(panel, /依赖 1/);
});

test('the approval inbox renders all five actions and an input box', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('approvals');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /本次允许/);
  assert.match(panel, /本轮允许/);
  assert.match(panel, /限时允许.*默认 30 分钟/);
  assert.match(panel, /拒绝/);
  assert.match(panel, /取消任务/);
});

test('the workspace panel separates session changes from baseline pollution', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('workspace');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /Git 提交/);
  assert.match(panel, /abc1234/);
  assert.match(panel, /来源未确认/);
  assert.equal(panel.split("stray.txt").length, 2);
  assert.match(panel, /新建/);
  const original = context.query;
  context.query = async () => ({ ...ANSWERS['workspace.status'] as object, dirty_count: null, dirty: [] });
  context.loadWorkspace(element('panel'));
  await settle();
  assert.match(element('panel').innerHTML, /abc1234.*工作区变更 · 无法读取/s);
  context.query = original;
  context.loadWorkspace(element('panel'));
  await settle();
  assert.match(element('panel').innerHTML, /工作区变更 · 2/);
});

test('the sessions panel renders the fork tree above saved sessions', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('sessions');
  await settle();

  const panel = element('panel').innerHTML;
  assert.match(panel, /会话树/);
  assert.match(panel, /fork-1/);
  assert.match(panel, /已保存会话/);
});

test('a frame that reports the same facts repaints nothing', async () => {
  const { context, element } = buildPage();
  await settle();
  const transcript = element('transcript').writes;
  const meta = element('meta').writes;
  const cards = element('cards').writes;
  const live = element('live').writes;

  context.render(SNAPSHOT);
  context.render(SNAPSHOT);
  await settle();

  assert.equal(element('transcript').writes, transcript);
  assert.equal(element('meta').writes, meta);
  assert.equal(element('cards').writes, cards);
  assert.equal(element('live').writes, live);
});

test('answering an approval replaces the card with an acknowledgement', async () => {
  const { context, element } = buildPage();
  await settle();
  const transcript = element('transcript').writes;

  context.chooseApproval('once');
  await settle();

  // The conversation did not change, so it must not be rebuilt.
  assert.equal(element('transcript').writes, transcript);
  const cards = element('cards').innerHTML;
  assert.match(cards, /已应答：本次允许/);
  assert.match(cards, /等待它继续/);
  assert.doesNotMatch(cards, /需要审批/);
});

test('the approvals panel refreshes without blanking or repainting unchanged data', async () => {
  const { context, element } = buildPage();
  await settle();
  context.switchTab('approvals');
  await settle();
  const panel = element('panel');
  assert.match(panel.innerHTML, /审批收件箱/);
  const writes = panel.writes;

  context.scheduleRefresh();
  await new Promise((resolve) => setTimeout(resolve, 300));
  await settle();

  assert.equal(panel.writes, writes);
  assert.match(panel.innerHTML, /审批收件箱/);
  assert.doesNotMatch(panel.innerHTML, /读取中/);
});

test('the conversation and the sidebar own their scroll independently', () => {
  // The page itself must not scroll: with `body` scrolling, a wheel over the
  // sidebar moved the conversation (and vice versa).  Each region gets its own
  // scroll box, and `overscroll-behavior: contain` stops a wheel at its end
  // from chaining to the next scroller.
  assert.match(DASHBOARD_HTML, /body \{[^}]*overflow: hidden/s);
  assert.match(DASHBOARD_HTML, /main \{[^}]*overflow: hidden/s);
  assert.match(DASHBOARD_HTML, /\.transcript, #live, #cards \{[^}]*overflow-y: auto/s);
  assert.match(DASHBOARD_HTML, /\.transcript, #live, #cards \{[^}]*overscroll-behavior: contain/s);
  assert.match(DASHBOARD_HTML, /\.panel \{[^}]*overflow: auto/s);
  assert.match(DASHBOARD_HTML, /\.panel \{[^}]*overscroll-behavior: contain/s);
  assert.match(DASHBOARD_HTML, /#grid \{[^}]*overscroll-behavior: contain/s);
});

test('the composer says when the kernel is waiting for an answer', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      prompt: { id: 'p-1', message: '选择模型 #', default: '', secret: false },
    },
  });
  assert.match(element('input').placeholder, /回答上方的问题/);
  assert.match(element('cards').innerHTML, /选择模型/);
});

test('the prompt card lists pickable choices as answerable buttons', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      prompt: {
        id: 'p-1',
        message: '选择模型',
        default: '',
        secret: false,
        choices: ['1. pro — vendor/pro', '2. mini — vendor/mini'],
      },
    },
  });
  const cards = element('cards').innerHTML;
  assert.match(cards, /1\. pro — vendor\/pro/);
  assert.match(cards, /2\. mini — vendor\/mini/);
  // Numbered picker rows answer with the leading index, which the kernel's
  // `ask_choice` maps back to the value; plain choices answer verbatim.
  assert.match(cards, /data-prompt="1"/);
  assert.match(cards, /data-prompt="2"/);
});

test('plain choice buttons answer with the choice verbatim', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      prompt: { id: 'p-2', message: '继续？', default: 'y', secret: false, choices: ['y', 'n'] },
    },
  });
  const cards = element('cards').innerHTML;
  assert.match(cards, /data-prompt="y"/);
  assert.match(cards, /data-prompt="n"/);
  assert.doesNotMatch(cards, /data-prompt=""/);
});

test('an empty session shows the welcome card with the model and startup facts', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      transcript: [],
      status: null, // bootstrap before the first live model update
      ready: {
        cwd: 'D:/work',
        mode: '单循环',
        modeDescription: 'Plan → React',
        version: '9.9.9',
        models: ['vendor/pro', 'vendor/mini'],
        setupNeeded: false,
        modelCount: 2,
        probed: true,
        availableProviders: 1,
        failures: [],
      },
    },
  });
  const transcript = element('transcript').innerHTML;
  assert.match(transcript, /XENON/);
  assert.match(transcript, /vendor\/pro \+1/);
  assert.match(transcript, /已准备 2 个模型/);
  assert.match(transcript, /auto 按任务难度选择/);
});

test('the welcome card surfaces a missing API key and provider failures', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      transcript: [],
      status: null, // bootstrap before the first live model update
      ready: {
        cwd: 'D:/work',
        mode: '单循环',
        version: '9.9.9',
        models: [],
        setupNeeded: true,
        modelCount: 0,
        failures: [{ name: 'OpenAI', reason: '认证失败' }],
      },
    },
  });
  const transcript = element('transcript').innerHTML;
  assert.match(transcript, /尚未配置 API Key，输入 \/setup 进入配置向导/);
  assert.match(transcript, /OpenAI 模型列表不可用：认证失败；已跳过/);
});

test('the welcome card disappears once a real turn starts', async () => {
  const { context, element } = buildPage();
  await settle();
  // Notice-only transcript still shows the card.
  assert.match(element('transcript').innerHTML, /今天想完成什么？/);
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      transcript: [{ kind: 'report', title: '会话报告', lines: ['done'] }],
    },
  });
  assert.doesNotMatch(element('transcript').innerHTML, /今天想完成什么？/);
});

test('the meta bar shows the live context, cost and compact facts', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({
    ...SNAPSHOT,
    state: {
      ...SNAPSHOT.state,
      status: {
        cwd: 'D:/work',
        mode: '单循环',
        level: 'auto',
        models: ['vendor/model'],
        context_used_pct: 0.432,
        max_tokens: 128000,
        cache_hit_pct: 50,
        cost_cny: 0.01,
        savings_pct: 50,
        messages: 12,
        session_elapsed_seconds: 90,
        streaming: true,
        needs_compact: true,
      },
    },
  });
  const meta = element('meta').innerHTML;
  assert.match(meta, /级别 <b>auto<\/b>/);
  assert.match(meta, /上下文 <b>43\.2% · 128K<\/b>/);
  assert.match(meta, /缓存 50%/);
  assert.match(meta, /省 50%/);
  assert.match(meta, /12 条消息/);
  assert.match(meta, /⚠ \/compact/);
});

test('a slow bootstrap cannot replace a newer secret prompt or reuse the composer', async () => {
  const { context, element } = buildPage();
  await settle();
  element('input').value = 'unfinished draft';
  context.render({ ...SNAPSHOT, rev: 5, state: {
    ...SNAPSHOT.state,
    prompt: { id: 'secret-1', message: 'Key', secret: true, default: 'never-render' },
  } });
  context.render(SNAPSHOT);
  assert.equal(element('composer').classList.contains('hidden'), true);
  assert.match(element('cards').innerHTML, /type="password"/);
  assert.doesNotMatch(element('cards').innerHTML, /never-render/);
  const actions: unknown[] = [];
  context.act = async (payload: unknown) => { actions.push(JSON.stringify(payload)); };
  element('promptValue').value = 'test';
  element('promptValueSend').onclick!();
  assert.deepEqual(actions, ['{"action":"prompt","requestId":"secret-1","value":"test"}']);
  context.render({ ...SNAPSHOT, rev: 6 });
  assert.equal(element('input').value, 'unfinished draft');
  assert.equal(element('composer').classList.contains('hidden'), false);
});

test('composer preserves a failed or edited draft and sends only one request at a time', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({ ...SNAPSHOT, state: { ...SNAPSHOT.state, turn: { running: false } } });
  const input = element('input');
  input.value = 'first draft';
  let count = 0;
  context.act = async () => { count++; return { ok: count > 1 }; };
  element('composer').requestSubmit();
  element('composer').requestSubmit();
  await settle();
  assert.equal(count, 1);
  assert.equal(input.value, 'first draft');
  element('composer').requestSubmit();
  input.value = 'second draft';
  await settle();
  assert.equal(input.value, 'second draft');
  element('composer').requestSubmit();
  await settle();
  assert.equal(input.value, '');
});

test('running turn replaces welcome and send with a targeted stop action', async () => {
  const { context, element } = buildPage();
  await settle();
  context.render({ ...SNAPSHOT, state: {
    ...SNAPSHOT.state, turn: { running: true, startedAt: 123, entries: [] },
  } });
  assert.doesNotMatch(element('transcript').innerHTML, /今天想完成什么？/);
  assert.equal(element('send').classList.contains('hidden'), true);
  assert.equal(element('stop').classList.contains('hidden'), false);
  let action = '';
  context.act = async (payload: unknown) => { action = JSON.stringify(payload); };
  element('stop').onclick!();
  assert.equal(action, '{"action":"cancel","startedAt":123}');
});

test('idle sessions start in overview and keep every panel and the wide grid reachable', async () => {
  const { context, element } = buildPage();
  await settle();
  const turn = { running: false, approval: null };
  context.render({ ...SNAPSHOT, rev: 3, state: {
    ...SNAPSHOT.state, turn, transcript: [{ kind: 'notice', lines: ['http://localhost/?t=secret'] }],
  } });
  assert.equal(element('body').classList.contains('gridmode'), false);
  const tabs = element('tabs').innerHTML;
  assert.equal(tabs.match(/data-tab=/g)?.length, 9);
  assert.match(tabs, /<summary>更多.*计划.*审批.*成本.*工作区.*会话/s);
  assert.doesNotMatch(element('transcript').innerHTML, /\?t=secret/);
  context.render({ ...SNAPSHOT, rev: 4, state: {
    ...SNAPSHOT.state, turn: { ...turn, running: true, startedAt: 123 },
  } });
  assert.equal(element('body').classList.contains('gridmode'), true);
  context.switchTab('cost');
  context.render({ ...SNAPSHOT, rev: 5 });
  assert.equal(element('body').classList.contains('gridmode'), false);
  assert.equal(context.activeTab, 'cost');
});

test('a turn separates the answer and warnings from optional technical records', async () => {
  const { context } = buildPage();
  await settle();
  const block = {
    id: 71, title: '<task>', answer: '检查完成', tone: 'normal', evidence: 'partial',
    debt_total: 7, debt: [{ kind: 'test', reason: '缺少回归测试' }], alerts: ['检查超时'],
    metrics: { steps: 5, tool_calls: 4 }, lines: ['<log>'], ledger: '/tmp/task.jsonl',
  };
  const html = context.renderTurn(block);
  assert.match(html, /部分核验.*检查完成.*检查超时.*共 7 项.*仅显示前 1 项.*缺少回归测试.*<details class="trace" data-record="71">.*5 步.*4 次工具调用.*&lt;log&gt;.*task.jsonl/s);
  assert.doesNotMatch(html, /<task>|<log>/);
  assert.doesNotMatch(context.renderTurn({ ...block, debt_total: undefined }), /共 1 项|仅显示/);
  assert.doesNotMatch(context.renderTurn({ ...block, cancelled: true }), /待人工核对/);
  assert.match(context.renderTurn({ ...block, answer: '', tone: 'error' }), /执行出错.*data-record="71" open/s);
  assert.match(context.renderTurn({ ...block, evidence: 'new_status' }), /new_status/);
});

test('a short turn refreshes the grid at completion and a late running snapshot cannot replace it', async () => {
  const { context, element } = buildPage();
  await settle();
  let finishOld!: (snapshot: unknown) => void;
  const earlier = new Promise(resolve => { finishOld = resolve; });
  const original = context.query;
  let calls = 0;
  context.query = (kind: string) => {
    if (kind !== 'dashboard.snapshot') return original(kind);
    calls++;
    return calls === 1 ? earlier : Promise.resolve({ delivery: { commit: 'current' } });
  };
  const state = { ...SNAPSHOT.state, turn: { startedAt: 102, running: true } };
  context.render({ rev: 2, state });
  context.render({ rev: 3, state: { ...state, turn: { ...state.turn, running: false },
    transcript: [{ id: 1, kind: 'turn', title: 'task', answer: 'done' }] } });
  await settle();
  assert.match(element('cell-overview').innerHTML, /current/);
  finishOld({ delivery: { commit: 'expired' } });
  await settle();
  assert.doesNotMatch(element('cell-overview').innerHTML, /expired/);
  const working = context.query;
  context.query = async () => { throw new Error('offline'); };
  context.loadGrid(true);
  await settle();
  for (const id of ['cell-overview', 'cell-diff', 'cell-timeline', 'cell-evidence']) {
    assert.match(element(id).innerHTML, /offline/);
    assert.doesNotMatch(element(id).innerHTML, /current/);
  }
  context.query = working;
  context.loadGrid(true);
  await settle();
  assert.match(element('cell-overview').innerHTML, /current/);
});

test('delivery, evidence and Git are separate, and an active turn never inherits an old commit', async () => {
  const { context, element } = buildPage();
  await settle();
  const panel = element('panel').innerHTML;
  assert.match(panel, /已接受.*部分核验.*abc1234/s);
  const original = context.query;
  context.query = async (kind: string, params: object) => {
    const response = await original(kind, params);
    return kind === 'dashboard.snapshot' ? { ...response, debt_total: 21,
      debt: Array(20).fill(response.debt[0]) } : response;
  };
  context.loadOverview(element('panel'));
  context.loadGrid(true);
  await settle();
  assert.match(element('panel').innerHTML, /待人工核对 · 21.*仅显示前 20 项/s);
  assert.match(element('cell-overview').innerHTML, /待核对.*>21</s);
  assert.match(panel, /已核验路径.*a\.txt.*追溯执行/s);
  const delivery = {
    commit: 'previous', verified_paths: ['one'], attributed_paths: ['one', 'two'],
    unverified_paths: ['<other>'],
  };
  const running = context.deliveryReport({ turn: { running: true }, delivery });
  assert.match(running, /等待本轮结果/);
  assert.doesNotMatch(running, /previous|已核验路径/);
  const missing = context.deliveryReport({ delivery });
  assert.match(missing, /未报告.*previous.*已归因路径.*未核验路径.*&lt;other&gt;/s);
  assert.doesNotMatch(missing, /已接受|<other>/);
  const warning = context.deliveryReport({ evidence: { accepted: false, error: '<stale>' } });
  assert.match(warning, /未接受.*&lt;stale&gt;/s);
});

test('ranked events read chronologically without turning the last passing run into a step verdict', async () => {
  const { context } = buildPage();
  await settle();
  const receipt = (seq: number, failed: number) => ({
    seq, kind: 'tool_receipt', payload: { receipt: {
      tool: '<test>', status: failed ? 'failed' : 'ok',
      effects: [{ type: 'test_run', passed: 2 - failed, failed, exit_code: failed ? 1 : 0 }],
    } },
  });
  const html = context.stepCard({
    step_id: '4', status: 'violated', tools: 2, events: [receipt(38, 0), receipt(11, 2)],
  });
  assert.match(html, /曾有检查未通过.*#11.*失败 2.*#38.*通过 2.*退出码 0/s);
  assert.match(html, /event-11.*event-38/s);
  assert.doesNotMatch(html, /已满足|<test>/);
});

test('evidence jumps refuse the same sequence number from a different ledger', async () => {
  const { context, element } = buildPage();
  await settle();
  context.focusEvent = { seq: 7, ledger: 'original' };
  context.showAllEvents = true;
  context.query = async () => ({ ledger: 'other', events: [{ seq: 7, kind: 'wrong' }] });
  context.switchTab('timeline');
  await settle();
  assert.match(element('panel').innerHTML, /账本已切换/);
  assert.doesNotMatch(element('panel').innerHTML, /wrong/);
});

test('approval cards bind the request and never manufacture choices', () => {
  const { context } = buildPage();
  const card = context.approvalCard({ id: 'a', tool: '<test>', reason: '风险等级 HIGH', risk: 'HIGH' });
  assert.match(card, /data-request="a"/);
  assert.match(card, /&lt;test&gt;/);
  assert.equal(card.split('HIGH').length, 2);
  assert.doesNotMatch(card, /data-approval/);
  const plan = context.approvalCard({ kind: 'plan', options: ['once', 'deny', 'cancel'] });
  assert.match(plan, /批准计划.*退回修改.*取消任务/);
  assert.doesNotMatch(plan, /限时允许/);
});

test('patch counters restart at each hunk and header-like code stays escaped', () => {
  const { context } = buildPage();
  const patch = '@@ -12 +30 @@\n---x\n+++<x>\n@@ -42 +61 @@\n same';
  for (const side of [true, false]) {
    const html = context.renderPatch(patch, side);
    assert.match(html, /del.*<i>12<\/i>.*---x.*add.*<i>30<\/i>.*&lt;x&gt;/);
    assert.match(html, /<i>42<\/i>.*<i>61<\/i>/);
  }
});

test('starter examples are drafts for configured sessions only', async () => {
  const { context, element } = buildPage();
  await settle();
  const ready = { cwd: '/demo', models: [], setupNeeded: true };
  const state = { ready, transcript: [], turn: { running: false } };
  context.render({ rev: 50, state });
  assert.doesNotMatch(element('transcript').innerHTML, /了解项目/);
  context.render({ rev: 51, state: { ...state, status: { models: ['active'] } } });
  assert.match(element('transcript').innerHTML, /了解项目.*审查改动.*梳理测试/s);
  assert.doesNotMatch(element('transcript').innerHTML, /尚未配置/);
  assert.equal(element('input').value, '');
});

test('live activity retains full escaped details behind a compact count', async () => {
  const { context, element } = buildPage();
  await settle();
  const entry = { tone: 'normal', text: 'summary', detail: 'raw <command>' };
  context.render({ rev: 50, activity: [{ index: 0, count: 2 }],
    state: { turn: { running: true, entries: [entry, entry] }, transcript: [] } });
  const html = element('live').innerHTML;
  assert.match(html, /×2.*summary.*完整记录 · 2.*&lt;command&gt;.*&lt;command&gt;/s);
  assert.doesNotMatch(html, /<command>/);
});

test('structured picker keeps original values, current state and escaped output', () => {
  const { context } = buildPage();
  const items = Array.from({ length: 12 }, (_, i) => ({
    value: String(i), label: 'm<' + i + '>', detail: 'provider', current: i === 5,
  }));
  const html = context.promptCard({ id: 'pick', message: '选择模型', items }, 'promptValue');
  assert.match(html, /promptValueFilter.*data-prompt="5".*m&lt;5&gt;.*当前.*data-prompt="11"/s);
  const secret = context.promptCard({ id: 'pick', secret: true, default: 'hidden-key', items }, 'promptValue');
  assert.doesNotMatch(secret, /hidden-key|provider|data-prompt/);
  assert.match(context.renderTurn({ title: 'x', recovery: '<hint>' }), /&lt;hint&gt;/);
});

test('large record views build only the selected page, keeping original numbers', async () => {
  const { context, element } = buildPage();
  await settle();
  const entries = Array.from({ length: 10001 }, (_, index) => ({
    text: 'run ' + index, detail: 'detail <' + index + '>', tone: 'normal',
  }));
  context.render({ rev: 500, state: { turn: { running: true, entries }, transcript: [] } });
  assert.match(element('live').innerHTML, /run 10000.*完整记录 · 10001/s);
  assert.doesNotMatch(element('live').innerHTML, /detail &lt;/);
  const first = context.recordPage(entries, 0);
  assert.equal((first.match(/<li /g) || []).length, 40);
  assert.match(first, /1–40 .*detail &lt;39&gt;/s);
  assert.doesNotMatch(first, /detail &lt;40&gt;/);
  assert.match(context.recordPage(entries, null), /start="10001".*detail &lt;10000&gt;/s);
  const finished = context.renderTurn({ id: 9, lines: entries.map(row => row.detail), answer: 'done' });
  assert.match(finished, /done.*record-page/s);
  assert.doesNotMatch(finished, /detail &lt;/);
});
