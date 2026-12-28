/**
 * Rendering.  Every fact shown here came from a kernel frame; nothing is
 * inferred, and the evidence line is displayed exactly as reported.
 *
 * Visual parity with the retired Python TUI is deliberate: the runner logo,
 * the welcome card, the token bar, the collapsed `💭` summary and the
 * verification reminders all existed there and are restored here — in Ink,
 * because the Python process no longer owns the screen.
 */

import { Box, Static, Text, Transform, useStdout } from 'ink';
import React, { useEffect, useMemo, useState } from 'react';

import { settledMark } from './brand.js';
import { approvalCopy, evidenceLabels } from './presentation.js';
import { linkPaths } from './links.js';
import { parseMarkdown, type InlineSpan } from './markdown.js';
import type {
  ApprovalRequestFrame,
  CommandInfo,
  PromptRequestFrame,
  SessionReportFrame,
  StatusFrame,
  TurnEndFrame,
} from './protocol.js';
import {
  activityRows,
  tracePage,
  type ReadyState,
  type TimelineEntry,
  type TranscriptBlock,
} from './state.js';
import type { BrandRow } from './brand.js';

const TONE_COLOR: Record<TimelineEntry['tone'], string | undefined> = {
  normal: undefined,
  muted: 'gray',
  warn: 'yellow',
  error: 'red',
  success: 'green',
};

const KIND_GLYPH: Record<TimelineEntry['kind'], string> = {
  think: '·',
  tool: '→',
  observe: ' ',
  step: '#',
  step_done: '✓',
  review: '?',
  error: '✗',
  warning: '!',
  tip: 'i',
};

const SPINNER = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏'];

/**
 * One line of text whose paths become OSC-8 links *after* layout.
 *
 * Ink measures what it lays out.  When the escape sequences are part of the
 * string handed to `<Text>`, its width pass misreads them: the line is not
 * truncated, the terminal wraps it, and every redraw leaves a stray row behind
 * (a long `open obligation …` message repeated the logo down the screen).
 * `<Transform>` runs on the already-truncated string at write time, so the
 * visible text is measured alone and the zero-width links are added afterwards.
 */
function LinkLine({
  text,
  ...props
}: { text: string } & React.ComponentProps<typeof Text>): React.ReactElement {
  return (
    <Transform transform={(line) => linkPaths(line)}>
      <Text {...props}>{text}</Text>
    </Transform>
  );
}

/** Cycle a spinner glyph while `active`; stops and returns to idle otherwise. */
export function useSpinner(active: boolean, intervalMs = 110): string {
  const [index, setIndex] = useState(0);
  useEffect(() => {
    if (!active) {
      setIndex(0);
      return;
    }
    const timer = setInterval(() => setIndex((value) => (value + 1) % SPINNER.length), intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
  return SPINNER[index] ?? SPINNER[0]!;
}

// ── brand ───────────────────────────────────────────────────────────

export function BrandLogo({ rows }: { rows: BrandRow[] }): React.ReactElement {
  const { stdout } = useStdout();
  if (stdout.columns && stdout.columns < 50) return <Text bold color="cyan">XENON</Text>;
  return (
    <Box flexDirection="column" marginTop={1} paddingLeft={4}>
      {rows.map((row, index) => (
        <Text key={index}>
          {row.map((segment, column) => (
            <Text
              key={column}
              color={segment.color}
              bold={segment.bold}
              dimColor={segment.dim}
            >
              {segment.text}
            </Text>
          ))}
        </Text>
      ))}
    </Box>
  );
}

/** The card the Python TUI printed after the logo; all facts from `ready`. */
export function WelcomeCard({ ready }: { ready: ReadyState }): React.ReactElement {
  const { stdout } = useStdout();
  const first = ready.models[0];
  const extra = ready.models.length > 1 ? ` +${ready.models.length - 1}` : '';
  const model = first ? `${first}${extra}` : '未设置';
  // Same clamp as the Python panel: never wider than the terminal.
  const columns = stdout?.columns || 80;
  const width = Math.min(76, Math.max(1, columns - 2));
  return (
    <Box
      flexDirection="column"
      borderStyle="round"
      borderColor="#155e75"
      paddingX={2}
      paddingY={1}
      marginTop={1}
      width={width}
    >
      <Text>
        <Text bold color="#67e8f9">{'XENON'}</Text>
        {ready.version ? <Text dimColor>{`  v${ready.version}`}</Text> : null}
      </Text>
      <Text bold color="#f8fafc">
        {ready.setupNeeded ? '先连接一个模型' : '输入任务开始工作'}
      </Text>
      <Text color="#94a3b8">
        {ready.setupNeeded ? '输入 /setup 打开配置向导，按提示完成设置。' : '描述你想完成的工作，按 Enter 发送。'}
      </Text>
      <Box marginTop={1}>
        {/* One loop, fixed phases.  The internal preset name is not shown:
            it is configuration, not something the user chooses. */}
        <Text color="#94a3b8">{'循环    '}</Text>
        <Text bold color="#c4b5fd">
          {ready.mode || '?'}
        </Text>
        {ready.modeDescription ? <Text dimColor>{`  ${ready.modeDescription}`}</Text> : null}
      </Box>
      <Box>
        <Text color="#94a3b8">{'模型    '}</Text>
        <Text bold color={first ? 'green' : 'gray'}>
          {model}
        </Text>
      </Box>
      <Box>
        <Text color="#64748b">{'命令    '}</Text>
        <Text dimColor>/help 查看命令 · /model 切换模型 · /dashboard 打开面板</Text>
      </Box>
    </Box>
  );
}

/** The startup summary line(s): local facts only, never a guessed provider. */
export function StartupSummary({ ready }: { ready: ReadyState }): React.ReactElement {
  const loaded = ready.loadedModels || ready.modelCount;
  return (
    <Box flexDirection="column">
      {!ready.setupNeeded && loaded > 0 ? (
        <Text dimColor>
          {ready.probed
            ? `· 已准备 ${loaded} 个模型${ready.availableProviders ? ` · ${ready.availableProviders} 个提供商` : ''} · auto 按任务难度选择`
            : `· 已加载 ${loaded} 个配置模型 · auto 按任务难度选择 · /model 查看完整目录`}
        </Text>
      ) : null}
      {ready.failures.map((failure) => (
        <Text key={failure.name} color="yellow" dimColor>
          {`· ${failure.name} 模型列表不可用：${failure.reason}；已跳过`}
        </Text>
      ))}
    </Box>
  );
}

// ── live turn ───────────────────────────────────────────────────────

function PageHint({ start, end, total }: { start: number; end: number; total: number }) {
  if (start === 0 && end === total) return null;
  return <Text dimColor>{`  ${start + 1}–${end} / ${total} · PgUp / PgDn 翻页`}</Text>;
}

type TraceProps = { page?: number | null; size?: number };

export function Timeline({
  entries, expanded = false, page = null, size = 20,
}: TraceProps & {
  entries: TimelineEntry[];
  expanded?: boolean;
}): React.ReactElement {
  // Keep the live region shorter than the terminal. Ink clears and replays
  // scrollback when the live frame alone fills the screen.
  const { stdout } = useStdout();
  const limit = Math.max(2, Math.min(8, (stdout.rows || 24) - 12));
  const { start, end } = tracePage(entries.length, size, page);
  const rows = useMemo(
    () => expanded
      ? entries.slice(start, end).map((_, offset) => ({ index: start + offset, count: 1 }))
      : activityRows(entries, limit),
    [entries, expanded, limit, start, end],
  );
  const hidden = entries.length - rows.length;
  return (
    <Box flexDirection="column">
      {expanded && <PageHint start={start} end={end} total={entries.length} />}
      {!expanded && hidden > 0 && <Text dimColor>{`  已折叠 ${hidden} 条记录 · Ctrl+O 展开`}</Text>}
      {rows.map(({ index, count }) => {
        const entry = entries[index]!;
        const repeat = count > 1 ? `×${count} ` : '';
        return (
          <LinkLine
            key={entry.id}
            color={TONE_COLOR[entry.tone]}
            wrap={expanded ? 'wrap' : 'truncate-end'}
            text={`  ${KIND_GLYPH[entry.kind]} ${repeat}${expanded ? entry.detail : entry.text}`}
          />
        );
      })}
    </Box>
  );
}

// ── answers ─────────────────────────────────────────────────────────

function Inline({ spans }: { spans: InlineSpan[] }): React.ReactElement {
  return (
    <Text>
      {spans.map((span, index) => (
        <Text
          key={index}
          bold={span.bold}
          color={span.code ? '#fde68a' : undefined}
        >
          {span.text}
        </Text>
      ))}
    </Text>
  );
}

/** Markdown answer body: the anchor line the Python TUI used, then the text. */
export function Answer({ text, title = 'Assistant' }: { text: string; title?: string }): React.ReactElement {
  const blocks = parseMarkdown(text);
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text>
        <Text bold color="#67e8f9">{'● '}</Text>
        <Text bold>{title}</Text>
      </Text>
      <Box flexDirection="column" paddingLeft={2}>
        {blocks.map((block, index) => {
          switch (block.kind) {
            case 'code':
              return (
                <Box
                  key={index}
                  flexDirection="column"
                  borderStyle="round"
                  borderColor="#334155"
                  paddingX={1}
                  marginY={0}
                >
                  {block.language ? <Text dimColor>{block.language}</Text> : null}
                  {block.lines.map((line, row) => (
                    <Text key={row} color="#e2e8f0">
                      {line || ' '}
                    </Text>
                  ))}
                </Box>
              );
            case 'heading':
              return (
                <Text key={index} bold color="#cbd5e1">
                  <Inline spans={block.spans} />
                </Text>
              );
            case 'bullet':
              return (
                <Text key={index} wrap="wrap">
                  {`${'  '.repeat(block.depth)}• `}
                  <Inline spans={block.spans} />
                </Text>
              );
            case 'rule':
              return (
                <Text key={index} dimColor>
                  {'─'.repeat(40)}
                </Text>
              );
            default:
              return (
                <Text key={index} wrap="wrap">
                  <Inline spans={block.spans} />
                </Text>
              );
          }
        })}
      </Box>
    </Box>
  );
}

// ── transcript ──────────────────────────────────────────────────────

export function Transcript({
  ready,
  blocks,
}: {
  ready: ReadyState | null;
  blocks: TranscriptBlock[];
}): React.ReactElement {
  // Ink appends by index. Hold early dashboard notices until the intro settles
  // so the welcome is always item zero, never part of the live prompt.
  const items = ready ? [ready, ...blocks] : [];
  return (
    <Static items={items}>
      {(item) => 'kind' in item ? (
        <Box key={item.id} flexDirection="column" marginTop={item.kind === 'turn' ? 1 : 0}>
          {renderBlock(item)}
        </Box>
      ) : (
        <Box key="welcome" flexDirection="column">
          <BrandLogo rows={settledMark()} />
          <Box marginTop={1}>
            <Text bold wrap="truncate-middle">{`Xenon  ·  ${item.cwd}`}</Text>
          </Box>
          <WelcomeCard ready={item} />
          <StartupSummary ready={item} />
        </Box>
      )}
    </Static>
  );
}

/** Static output cannot be expanded in place. Recall a turn above the input. */
export function TurnTrace({ block, page = null, size = 20 }: TraceProps & { block: TranscriptBlock }): React.ReactElement {
  const lines = block.details ?? block.lines;
  const { start, end } = tracePage(lines.length, size, page);
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text color="cyan" wrap="truncate-end">{`执行记录 · ${block.title}`}</Text>
      <PageHint start={start} end={end} total={lines.length} />
      {lines.slice(start, end).map((line, index) => (
        <LinkLine key={index} text={`  ${line}`} />
      ))}
      {block.ledger && <LinkLine dimColor text={`账本 ${block.ledger}`} />}
      <Text dimColor>← / → 切换任务 · Esc 收起</Text>
    </Box>
  );
}

function renderBlock(block: TranscriptBlock): React.ReactElement {
  if (block.kind === 'report' && block.report) {
    return <SessionReport report={block.report} />;
  }
  const isTurn = block.kind === 'turn';
  const fold = isTurn && (!!block.answer || block.lines.length > 3);
  const details = fold ? (block.alerts ?? []).filter(line => line !== block.answer)
    : block.lines;
  const evidence = block.evidence;
  const label = evidence && Object.hasOwn(evidenceLabels, evidence) ? evidenceLabels[evidence] : evidence;
  const facts = block.metrics ? [`${block.metrics.steps} 步`, `${block.metrics.tool_calls} 次工具调用`] : [];
  if (fold && !block.answer) facts.push('未收到正文 · Ctrl+O 查看执行记录');
  return (
    <>
      {block.title ? (
        <Text bold color={block.kind === 'command' ? 'cyan' : undefined}>
          {block.kind === 'command' ? block.title : `❯ ${block.title}`}
        </Text>
      ) : null}
      {details.map((line, index) => (
        // Paths become clickable links so a ledger file or a written source
        // file can be opened without copy-paste.  The links are added by
        // `Transform` after truncation — see `LinkLine`.
        <LinkLine
          key={index}
          color={fold ? 'yellow' : TONE_COLOR[block.tone]}
          wrap={fold ? 'wrap' : 'truncate-end'}
          text={block.kind === 'command' ? `  ${line}` : line}
        />
      ))}
      {block.cancelled && !block.answer ? (
        <Text dimColor>{'  ⏹ 本轮已中断（Ctrl+C），未交付任何结论'}</Text>
      ) : null}
      {block.answer ? <Answer text={block.answer} title={
        block.cancelled ? 'Xenon · 已中断' : block.tone === 'error' ? 'Xenon · 执行出错' : 'Xenon'
      } /> : null}
      {block.recovery && <Text color="yellow">{block.recovery}</Text>}
      {isTurn && (label || facts.length > 0) && (
        <Text>
          {label && <Text color={evidence === 'verified' ? 'green' : evidence === 'contradicted' ? 'red' : 'yellow'}>
            {`  ${label}`}
          </Text>}
          {facts.length > 0 && <Text dimColor>{`  ${facts.join(' · ')}`}</Text>}
        </Text>
      )}
      {block.planned ? <Text dimColor>{'· 计划已接受，执行等待确认；本轮未写盘。'}</Text> : null}
      {!block.cancelled && block.debt && block.debt.length > 0 ? (
        // The reason can name every dirty file in the worktree.  Without a
        // width the box stretched past the terminal and its border wrapped
        // into three broken rows; 100% keeps it inside and lets the text wrap.
        <Box
          flexDirection="column"
          borderStyle="round"
          borderColor="yellow"
          paddingX={1}
          marginTop={1}
          width="100%"
        >
          <Text color="yellow" bold>
            待人工核对
            {block.debt_total != null && block.debt_total > block.debt.length
              ? ` · 共 ${block.debt_total} 项，仅显示前 ${block.debt.length} 项` : ''}
          </Text>
          {block.debt.map(({ kind, reason }, index) => (
            <Text key={index} color="yellow" wrap="wrap">
              {kind ? `- ${kind} · ${reason}` : `- ${reason}`}
            </Text>
          ))}
        </Box>
      ) : null}
      {block.ledger && !isTurn ? (
        <LinkLine dimColor wrap="truncate-end" text={`账本 ${block.ledger}`} />
      ) : null}
    </>
  );
}

/** The exit-time savings panel, drawn from kernel accounting. */
export function SessionReport({ report }: { report: SessionReportFrame }): React.ReactElement {
  const totals = report.totals;
  const rate = totals.cache_hit_pct === null ? 'n/a' : `${totals.cache_hit_pct.toFixed(0)}%`;
  return (
    <Box
      flexDirection="column"
      borderStyle="round"
      borderColor="gray"
      paddingX={1}
      marginTop={1}
      width="100%"
    >
      <Text bold>📊 本次会话省钱报告</Text>
      {report.models.map((row) => {
        const short = row.model.includes('/') ? row.model.split('/').pop()! : row.model;
        const hit = row.cache_hit_pct === null ? 'n/a' : `${row.cache_hit_pct.toFixed(0)}%`;
        return (
          <Text key={row.model} dimColor wrap="truncate-end">
            {`${short}  ${row.calls} 次 · ${row.tokens.toLocaleString()}t · 缓存 ${hit} · 💰¥${row.cost_cny.toFixed(4)}`}
          </Text>
        );
      })}
      <Text>
        {`合计  ${totals.tokens.toLocaleString()} tokens · 缓存 ${rate} · 💰¥${totals.cost_cny.toFixed(4)} · 💡省 ¥${totals.saved_cny.toFixed(4)} (${totals.savings_pct}%)`}
      </Text>
    </Box>
  );
}

// ── panels ──────────────────────────────────────────────────────────

export function ApprovalPanel({
  request, expanded = false,
}: {
  request: ApprovalRequestFrame;
  expanded?: boolean;
}): React.ReactElement {
  const plan = request.kind === 'plan';
  const copy = plan ? approvalCopy.plan : approvalCopy.tool;
  const preview = request.diff_preview?.split('\n') ?? [];
  const options = request.options ?? [];
  const risk = request.risk && !plan ? '风险等级 ' + request.risk : '';
  return (
    <Box flexDirection="column" borderStyle="round" borderColor="yellow" paddingX={1}>
      <Text bold color="yellow">{plan ? '计划待审批' : '需要授权 · ' + request.tool}</Text>
      <Text>{[risk, !plan && request.capability !== request.tool && request.capability,
        request.reason !== risk && request.reason].filter(Boolean).join(' · ')}</Text>
      {request.targets.map((target, i) => <Text key={i} color="cyan">{target}</Text>)}
      {!!request.advisories?.length && <Text color="yellow">内核标记了 {request.advisories.length} 条可疑内容提示</Text>}
      {(expanded ? preview : preview.slice(0, 8)).map((line, i) => (
        <Text key={i} color={plan ? undefined : line.startsWith('+') ? 'green' : line.startsWith('-') ? 'red' : 'gray'}>{line}</Text>
      ))}
      {!expanded && preview.length > 8 && <Text color="yellow">另有 {preview.length - 8} 行 · Ctrl+O 展开</Text>}
      <Box flexDirection="column" marginTop={1}>
        {options.map((choice, index) => (
          <Text key={choice}>
            <Text bold>{'[' + (index + 1) + '] ' + (copy[choice]?.[0] ?? choice)}</Text>
            <Text dimColor>{'  ' + (copy[choice]?.[1] ?? '')}</Text>
          </Text>
        ))}
      </Box>
      <Text color="gray">{options.length ? '按数字键立即选择，无需回车' : '当前请求未提供可用选项'}</Text>
    </Box>
  );
}

export function EvidenceFooter({ end }: { end: TurnEndFrame }): React.ReactElement {
  const status = end.evidence?.status ?? '未报告';
  const color = status === 'verified' ? 'green' : status === 'unverified' ? 'yellow' : undefined;
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text>
        <Text color={color}>{`证据 ${status}`}</Text>
        {` · ${end.phase}`}
        {end.accepted === undefined ? '' : end.accepted ? ' · 已交付' : ' · 未交付'}
      </Text>
      {end.ledger && <LinkLine color="gray" wrap="truncate-end" text={`账本 ${end.ledger}`} />}
    </Box>
  );
}

export function PromptPanel({
  request, value, active = -1,
}: {
  request: PromptRequestFrame;
  value: string;
  active?: number;
}): React.ReactElement {
  const { stdout } = useStdout();
  const items = request.secret ? [] : request.items ?? [];
  const selected = items[active];
  const size = Math.max(2, Math.min(7, Math.floor(((stdout.rows || 24) - 10) / 2)));
  const focus = selected ? active : items.findIndex(item => item.value === value || (!value && item.current));
  const start = Math.max(0, Math.min(focus - Math.floor(size / 2), items.length - size));
  const shown = request.secret ? '•'.repeat(value.length) : selected?.value ?? value;
  return (
    <Box flexDirection="column" borderStyle="round" borderColor="cyan" paddingX={1}>
      <Text bold>{request.message}</Text>
      {items.length > size && <Text dimColor>{start + 1}–{start + size} / {items.length}</Text>}
      {items.slice(start, start + size).map(item => (
        <Text key={item.value}>
          <Text bold={item === selected} color={item === selected ? 'cyan' : undefined}>
            {item === selected ? '❯ ' : '  '}{item.value}. {item.label}
          </Text>
          {item.current && <Text color="green">  当前</Text>}
          {item.detail && item.detail !== item.label && <Text dimColor>  {item.detail}</Text>}
        </Text>
      ))}
      {!items.length && !request.secret && request.choices.length > 0 && (
        <Text dimColor>{request.choices.join('  ')}</Text>
      )}
      <Text color="cyan">{`› ${shown}█`}</Text>
      <Text dimColor>
        {request.secret ? '输入已隐藏 · ' : items.length ? '↑↓ 选择或输入编号 · ' : ''}
        {!request.secret && request.default ? `默认 ${request.default} · ` : ''}Enter 确认
        {selected ? ' · Esc 撤销选择' : ''}
      </Text>
    </Box>
  );
}

export function Completer({
  matches,
  active,
}: {
  matches: CommandInfo[];
  active: number;
}): React.ReactElement | null {
  if (matches.length === 0) return null;
  const width = Math.min(22, Math.max(...matches.map(item => item.name.length)));
  return (
    <Box flexDirection="column" marginLeft={2}>
      {matches.map((match, index) => (
        <Text
          key={match.name}
          color={index === active ? 'cyan' : 'gray'}
          inverse={index === active}
          wrap="truncate-end"
        >
          {`${match.name.padEnd(width)}  ${match.summary}`}
        </Text>
      ))}
    </Box>
  );
}

// ── status ──────────────────────────────────────────────────────────

function formatWindow(tokens: number): string {
  if (tokens >= 1_000_000) {
    const value = tokens / 1_000_000;
    return Math.abs(value - Math.round(value)) < 0.05 ? `${Math.round(value)}M` : `${value.toFixed(1)}M`;
  }
  if (tokens >= 1000) return `${Math.round(tokens / 1000)}K`;
  return String(tokens);
}

function tokenBar(pct: number, width = 10): string {
  const filled = Math.max(0, Math.min(width, Math.round((pct / 100) * width)));
  return '█'.repeat(filled) + '░'.repeat(width - filled);
}

/** Session duration, formatted exactly like the Python bar: MM:SS / H:MM:SS. */
function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60);
    return `${hours}:${String(minutes % 60).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
  }
  return `${String(minutes).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
}

/** Live turn line: spinner, kernel phase/step/tool counts, local clock. */
export function StatusLine({
  running,
  phase,
  steps,
  toolCalls,
  elapsedSeconds,
  chars,
  providerNote,
  stalledSeconds,
  cancelling,
}: {
  running: boolean;
  phase?: string;
  steps?: number;
  toolCalls?: number;
  elapsedSeconds: number;
  chars: number;
  providerNote: string;
  stalledSeconds?: number;
  cancelling?: boolean;
}): React.ReactElement {
  const glyph = useSpinner(running);
  if (!running) return <Text>{''}</Text>;
  if (cancelling) {
    return (
      <Text color="yellow">
        {`⏹ 正在中断…  ${elapsedSeconds.toFixed(0)}s`}
      </Text>
    );
  }
  const parts: string[] = [];
  if (providerNote) parts.push(providerNote);
  if (phase) parts.push(phase);
  if (steps !== undefined && steps > 0) parts.push(`step ${steps}`);
  if (toolCalls !== undefined && toolCalls > 0) parts.push(`tool ${toolCalls}`);
  parts.push(`${elapsedSeconds.toFixed(0)}s`);
  if (chars > 0) parts.push(`${chars} 字符`);
  if (stalledSeconds !== undefined && stalledSeconds >= 5) parts.push(`停滞 ${stalledSeconds.toFixed(0)}s`);
  return (
    <Text color="gray">
      {`${glyph} 运行中  ${parts.join(' · ')}`}
    </Text>
  );
}

/**
 * Bottom status bar.  Mirrors the Python toolbar as far as the kernel sends
 * facts: model · mode · level, token bar and window, tool count, message
 * count, duration and stream mode, plus cache/cost when the provider reported
 * them.  Missing facts are omitted, never invented.
 */
export function StatusBar({ status, expanded = false }: { status: StatusFrame | null; expanded?: boolean }): React.ReactElement {
  if (!status) return <Text color="gray">· 正在连接内核…</Text>;
  const model = status.models.join(', ') || '(未设置)';
  const pct =
    status.context_used_pct !== undefined ? status.context_used_pct * 100 : undefined;
  const window = status.max_tokens ? ` ${formatWindow(status.max_tokens)}` : '';
  // StatusLine already owns the live phase, step count and stall clock.
  const cache: string[] = [];
  if (status.cache_hit_pct !== undefined) cache.push(`缓存 ${status.cache_hit_pct.toFixed(0)}%`);
  if (status.cost_cny !== undefined) {
    cache.push(`¥${status.cost_cny < 0.01 ? '<0.01' : status.cost_cny.toFixed(2)}`);
  }
  if (status.savings_pct !== undefined) cache.push(`节省 ${status.savings_pct}%`);
  const stats = [
    ...cache,
    ...(status.tool_calls ? [`${status.tool_calls} 次工具调用`] : []),
    ...(status.messages !== undefined ? [`${status.messages} 条消息`] : []),
    // The bar shows how long the *session* has been open, like the Python
    // toolbar; the in-turn clock lives on the live status line.
    ...(status.session_elapsed_seconds !== undefined
      ? [formatDuration(status.session_elapsed_seconds)]
      : []),
    ...(status.streaming !== undefined ? [status.streaming ? '流式' : '非流式'] : []),
  ].join(' · ');
  return (
    <Box flexWrap="wrap">
      <Text color="gray" wrap="truncate-end">
        {[status.needs_compact ? '⚠ /compact' : '', status.level, model, expanded && status.mode].filter(Boolean).join(' · ')}
      </Text>
      {pct !== undefined && (
        <Text color="gray" wrap="truncate-end">
          {`  ${tokenBar(pct)} ${pct.toFixed(1)}%${window}`}
        </Text>
      )}
      {expanded ? (
        <Text dimColor>{stats ? `  ${stats}` : ''}</Text>
      ) : (
        <Text dimColor wrap="truncate-end">  Ctrl+O 详情</Text>
      )}
    </Box>
  );
}
