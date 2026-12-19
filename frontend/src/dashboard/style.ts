/**
 * The dashboard's stylesheet, kept as a raw template literal so CSS escapes
 * survive.  Composed into `DASHBOARD_HTML` by `page.ts` — no separate build
 * step, so the panel stays one self-contained document served from memory.
 */

export const DASHBOARD_CSS = String.raw`:root {
  --bg: #101216; --panel: #1a1e24; --panel2: #15181d; --line: #30353d;
  --fg: #edf1f6; --dim: #a1acbb; --accent: #70e1cf; --green: #7edbae;
  --red: #f87171; --amber: #fbbf24; --violet: #c4b5fd;
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 14px/1.6 system-ui, "Microsoft YaHei", sans-serif;
  display: grid; grid-template-rows: auto minmax(0, 1fr); height: 100dvh;
  color-scheme: dark; overflow-wrap: anywhere;
  /* The page itself never scrolls: the conversation and the side panel are
     independent scroll views.  Without this a wheel over a pane that fits its
     content chained up to the document and moved both columns at once. */
  overflow: hidden;
}
pre, code, .metrics, .meta, .live .status, .lines, .targets {
  font: 13px/1.55 ui-monospace, Consolas, monospace; font-variant-numeric: tabular-nums;
}
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
header {
  display: flex; align-items: center; gap: 14px; padding: 10px 16px;
  border-bottom: 1px solid var(--line); background: var(--panel2);
  position: sticky; top: 0; z-index: 5;
}
.brand { display: flex; align-items: center; gap: 8px; font-weight: 700; letter-spacing: 2px; color: var(--accent); }
.brand small { color: var(--dim); letter-spacing: 0; font-weight: 400; margin-left: 8px; }
#project { flex: 1; min-width: 0; color: var(--dim); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#project:not(:empty)::before { content: "/"; color: #647182; padding-right: 14px; }
#session summary { cursor: pointer; font-size: 13px; list-style: none; color: var(--fg); }
#session summary::after { content: " ⌄"; color: var(--dim); }
#session[open] summary { color: var(--accent); }
.meta { display: grid; gap: 10px; position: absolute; right: 14px; top: 94%; background: var(--panel);
  color: var(--dim); max-height: 65dvh; overflow: auto; border: 1px solid var(--line); padding: 18px;
  border-radius: 12px; width: min(380px, 92vw); box-shadow: 0 12px 48px #0007; }
.meta span { display: flex; justify-content: space-between; gap: 14px; }
.meta b { min-width: 0; text-align: right; }
.meta b { color: var(--fg); font-weight: 500; }
.dot { flex: none; color: var(--amber); font-size: 12px; }
.dot::before { content: ""; display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: currentColor; margin-right: 6px; }
.dot.on { color: var(--green); }
#shortcuts, #dismiss { padding: 0; width: 30px; height: 30px; flex: none; }
#dismiss { float: right; }
main { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 0; min-height: 0; overflow: hidden; }
.left { display: flex; flex-direction: column; min-width: 0; min-height: 0; border-right: 1px solid var(--line); }
.right { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.banner { margin: 10px 14px 0; padding: 8px 10px; border: 1px solid var(--amber); border-radius: 6px; color: var(--amber); white-space: pre-wrap; }
.banner:empty { display: none; }
.transcript, #live, #cards { overflow-y: auto; overscroll-behavior: contain; }
/* min-height keeps the flex child from growing past the column (which made
   the whole page scroll); contain stops a wheel at the edge from chaining
   into the sibling pane. */
.transcript { flex: 1 1 auto; min-height: 0; padding: clamp(18px, 2.3vw, 42px); }
#live, #cards { flex: 0 0 auto; max-height: 32dvh; }
.block { border: 1px solid var(--line); border-radius: 8px; margin-bottom: 12px; background: var(--panel); overflow: hidden; }
.block > .head { display: flex; gap: 8px; align-items: baseline; padding: 7px 10px; border-bottom: 1px solid var(--line); background: var(--panel2); }
.block > .head .title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 5px; font-weight: 500;
  background: color-mix(in srgb, currentColor 10%, transparent); font-size: 12px; white-space: nowrap; }
.badge.verified { color: var(--green); }
.badge.partial { color: var(--amber); }
.badge.unverified, .badge.contradicted { color: var(--red); }
.badge.muted { color: var(--dim); }
.block > .body { padding: 8px 12px; }
.lines { margin: 0; padding-left: 18px; color: var(--dim); }
.lines li { margin: 1px 0; }
.turn { width: min(100%, 800px); margin: 0 auto 34px; }
.question { width: fit-content; max-width: 88%; margin: 0 0 26px auto; padding: 12px 17px;
  background: #242b34; border-radius: 16px 16px 3px 16px; white-space: pre-wrap; font-size: 15px; }
.speaker { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; font-weight: 650; font-size: 16px; }
.speaker i { width: 21px; height: 21px; background: linear-gradient(115deg, var(--accent), #a2a4ff);
  clip-path: polygon(4% 12%,32% 12%,50% 36%,68% 12%,96% 12%,65% 50%,96% 88%,68% 88%,50% 64%,32% 88%,4% 88%,35% 50%); }
.answer { margin: 12px 0; color: var(--fg); font-size: 15px; line-height: 1.8; }
.answer code:not(pre code) { border-radius: 4px; background: #263236; padding: 2px 5px; }
.trace { margin-top: 15px; color: var(--dim); font-size: 13px; }
.trace summary, .live summary { cursor: pointer; padding: 5px 0; }
.trace summary:hover, .live summary:hover { color: var(--accent); }
.trace summary span { margin-left: 10px; }
.trace ol { background: var(--panel2); padding: 12px 12px 12px 40px; border-radius: 8px; }
.trace li { white-space: pre-wrap; padding: 2px 0; }
.trace .metrics { user-select: all; }
.answer pre { background: #101216; border: 1px solid var(--line); border-radius: 6px; padding: 8px; overflow-x: auto; }
.answer code { color: #a5f3fc; }
.answer h3, .answer h4 { margin: 8px 0 4px; color: var(--accent); }
.answer ul { margin: 4px 0; padding-left: 20px; }
.debt { margin-top: 18px; padding: 12px 16px; background: #29241c; border-left: 3px solid #dda951;
  border-radius: 2px 9px 9px 2px; color: #edddbc; }
.alert-line { color: var(--amber); margin: 8px 0; white-space: pre-wrap; }
.delivery-report { margin: 12px 0; padding: 16px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel2); }
.outcome { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); margin-top: 14px; gap: 10px; }
.outcome > span { display: grid; align-content: start; color: var(--dim); font-size: 12px; gap: 5px; }
.outcome b { color: var(--fg); font-size: 14px; }
.paths { padding: 10px 0; border-top: 1px solid var(--line); }
.panel .paths:first-of-type { margin-top: 16px; }
.paths code { display: block; margin: 6px 0 0 16px; font-size: 13px; white-space: pre-wrap; }
.delivery-report .muted { font-size: 12px; }
.report-links { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 18px; }
.timeline-heading { display: flex; justify-content: space-between; align-items: center; }
.timeline-heading a { font-size: 13px; font-weight: 500; color: var(--accent); }
.milestones { margin: 20px 0 16px 6px; border-left: 1px solid var(--line); }
.milestone { position: relative; margin: 0 0 14px 18px; padding: 12px 14px; border-radius: 10px; background: var(--panel2); border: 1px solid var(--line); }
.milestone::before { content: ""; position: absolute; left: -24px; top: 20px; width: 9px; height: 9px;
  border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 4px var(--bg); }
.milestone-title, .receipt { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; justify-content: space-between; }
.targets-line { display: block; margin: 6px 0; color: var(--dim); }
.receipt { justify-content: flex-start; margin: 8px 0; }
.receipt > span:first-child { color: var(--dim); font-size: 12px; }
.receipt small { flex-basis: 100%; font-size: 13px; }
.milestone details, .milestone .alert-line { font-size: 13px; }
.event-scroll { max-width: 100%; overflow: auto; }
.event-jump { white-space: nowrap; color: var(--accent); font-size: 12px; }
.focused-event { background: #1b3936; }
.check { border-left: 2px solid var(--amber); padding: 6px 14px; margin-top: 12px; }
.counts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin: 14px 0; }
.counts span { background: #20252b; border-radius: 8px; padding: 10px 2px; color: var(--dim); text-align: center; font-size: 12px; }
.counts b { display: block; color: var(--fg); font-size: 21px; font-weight: 550; }
.debt strong { color: #f2bf6b; }
.debt code { color: #d8ba84; }
.debt ul { margin: 4px 0 0; padding-left: 18px; }
.metrics { color: var(--dim); margin-top: 6px; }
.live { margin: 0 14px 8px; border: 1px solid var(--accent); border-radius: 8px; padding: 8px 12px; background: var(--panel); }
.live .obj { font-weight: 600; margin-bottom: 4px; }
.live ol { margin: 4px 0; padding-left: 20px; }
.live .status { color: var(--dim); }
#cards { padding: 0 14px; }
.card { border: 1px solid var(--amber); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #1a1a12; }
.card pre { overflow: auto; }
.card input { min-width: 0; font: inherit; }
.card h4 { margin: 0 0 6px; color: var(--amber); }
.card.note { border-color: var(--green); background: #0e1a12; }
.card.note h4 { color: var(--green); }
.card .why { color: var(--dim); margin-bottom: 8px; }
.card .targets { color: var(--fg); background: #101216; border-radius: 6px; padding: 6px 8px; margin-bottom: 8px; white-space: pre-wrap; }
/* The empty-session identity: the terminal prints a welcome card after the
   logo, and the dashboard mirrors the same facts so a fresh panel does not
   look blank while a person looks for the version, model count or setup hint. */
.welcome { border: none; background: transparent; margin: clamp(8px, 5vh, 70px) auto 0;
  padding: 0; width: min(100%, 560px); }
.welcome::before { content: ""; display: block; width: 64px; height: 55px; margin-bottom: 20px;
  background: linear-gradient(125deg, #68eed4 15%, #8ba9fc 65%, #c1abff);
  clip-path: polygon(0 0,30% 0,50% 29%,70% 0,100% 0,65% 50%,100% 100%,70% 100%,50% 71%,30% 100%,0 100%,35% 50%); }
.welcome .brand { font-size: 15px; }
.welcome .tagline { margin-bottom: 10px; font-size: clamp(24px, 2.2vw, 34px); font-weight: 600; color: var(--fg); margin-top: 4px; }
.welcome .sub { color: var(--dim); }
.welcome .kv { margin-top: 8px; display: flex; flex-direction: column; gap: 3px; }
.welcome .kv div { display: flex; gap: 8px; align-items: baseline; }
.welcome .kv span { color: var(--dim); flex: 0 0 4.5em; }
.welcome .kv b { color: var(--fg); font-weight: 600; }
.welcome .kv small { color: var(--dim); }
.welcome .summary { margin: 18px 0 6px; border-top: 1px solid var(--line); padding-top: 12px; color: var(--dim); line-height: 1.6; }
.welcome .btns { margin-top: 22px; gap: 10px; }
.welcome button { padding: 8px 16px; border-radius: 8px; }
.welcome summary { cursor: pointer; }
.welcome .warn { color: var(--amber); }
.btns { display: flex; flex-wrap: wrap; gap: 6px; }
button {
  background: #252b33; color: var(--fg); border: 1px solid var(--line);
  border-radius: 6px; padding: 4px 10px; font: inherit; cursor: pointer;
}
button:disabled { opacity: .55; cursor: default; }
button:not(:disabled):hover { border-color: var(--accent); color: var(--accent); }
button.primary { background: var(--accent); border-color: transparent; color: #062437; font-weight: 650; }
button.primary:not(:disabled):hover { background: #a5f3fc; color: #062437; }
#stop { color: var(--red); border-color: currentColor; }
#composer button { grid-row: 2; min-width: 62px; min-height: 34px; border-radius: 8px; }
#runtime { grid-area: 2 / 1; }
#composer:focus-within { border-color: var(--accent); }

#acmenu { max-height: 30dvh; overflow-y: auto; margin: 0 14px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); }
#acmenu button { display: block; width: 100%; text-align: left; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: transparent; padding: 4px 10px; }
#acmenu button.active { background: #203837; color: var(--accent); }
#acmenu small { color: var(--dim); margin-left: 8px; }
#context { margin-left: auto; font-size: 12px; color: var(--dim); }
#context b { color: var(--amber); }
meter { width: 54px; margin-left: 6px; vertical-align: middle; }
meter::-webkit-meter-bar { background: var(--line); border: none; }
meter::-webkit-meter-optimum-value { background: var(--accent); }
#runtime { display: flex; align-items: center; min-width: 0; gap: 8px; font-size: 12px; color: var(--dim); }
#runtime span { text-overflow: ellipsis; overflow: hidden; white-space: nowrap; }
#runtime b { flex: none; font-weight: 500; color: #c1b7fd; }
#composer { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; flex: none; align-items: center;
  gap: 6px; padding: 12px 14px; margin: 8px 22px 22px;
  border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
#composer textarea {
  grid-column: 1 / -1; width: 100%; min-width: 0; resize: vertical; min-height: 42px; max-height: min(180px, 24dvh); background: transparent;
  color: var(--fg); border: 0; padding: 4px; font: inherit;
}
#composer textarea:focus { outline: none; }
#composer textarea::placeholder { color: var(--dim); }
.panehead, #tabs {
  display: flex; align-items: center; gap: 6px; min-height: 52px;
  border-bottom: 1px solid var(--line); background: var(--panel2); padding: 6px 16px;
}
.panehead strong { font-size: 15px; margin-right: 6px; }
#phase { color: var(--accent); font-size: 12px; background: #203837; padding: 2px 9px; border-radius: 20px; }
#tabs { flex-wrap: wrap; position: relative; z-index: 3; padding: 6px 12px; }
#tabs button, #more summary { background: transparent; border: 0; padding: 5px 10px; color: var(--dim); font-size: 14px; cursor: pointer; }
#tabs button:hover, #more summary:hover { color: var(--fg); background: var(--line); }
#tabs button.active, #more.selected summary { color: var(--accent); background: #203837; border-radius: 6px; }
#more summary { list-style: none; }
#more summary::after { content: " ⌄"; }
#more div { position: absolute; right: 12px; top: 92%; padding: 6px; width: 200px; border: 1px solid var(--line);
  background: var(--panel); border-radius: 10px; box-shadow: 0 10px 36px #030712aa; max-height: 44dvh; overflow: auto; }
#more button { display: flex; width: 100%; justify-content: space-between; }
kbd { color: var(--dim); }
#gridbtn { margin-left: auto; }
#guide { color: var(--dim); padding: 12px 18px 0; font-size: 13px; }
.start { display: grid; gap: 10px; margin: 16px 0; }
.start button { display: grid; grid-template-columns: 1fr auto; text-align: left; padding: 14px 16px;
  border-radius: 10px; background: var(--panel); }
.start button::after { content: '→'; grid-area: 1 / 2 / 3; align-self: center; color: var(--accent); font-size: 18px; }
.start span { font-size: 13px; color: var(--dim); }
.live .recent { font: 13px/1.65 ui-monospace, Consolas, monospace; }
.live .recent > div { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.live .recent b { color: var(--accent); }
.live:has(details[open]) .recent { display: none; }
.live li { white-space: pre-wrap; }
.live summary { color: var(--dim); font-size: 12px; }
.record-nav { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; font-size: 12px; }
.record-nav span { margin-right: auto; color: var(--accent); font-variant-numeric: tabular-nums; }
.record-nav button { padding: 3px 8px; }
.record-page ol { max-height: 32dvh; overflow-y: auto; scrollbar-gutter: stable; list-style-position: inside; }
.live .record-page ol, .trace .record-page ol { padding: 6px; }
.record-page li::marker { color: var(--dim); }
#live:has(.record-page ol) { max-height: 55dvh; }
.left:has(.card) #live { max-height: 16dvh; }
.welcome .examples { display: grid; gap: 7px; margin-top: 16px; }
.welcome .examples button { display: flex; align-items: baseline; flex-wrap: wrap; gap: 3px 16px; text-align: left; padding: 10px 14px; background: var(--panel2); }
.welcome .examples button:hover { background: var(--panel); border-color: var(--accent); }
.examples span { color: var(--accent); font-weight: 600; }
.examples small { font-size: 13px; color: var(--dim); }
.workspace-intro { display: flex; gap: 8px; align-items: center; justify-content: space-between; flex-wrap: wrap; padding-bottom: 12px; border-bottom: 1px solid var(--line); }
.workspace-intro strong { color: var(--fg); font-size: 14px; }
.workspace-intro span { color: var(--accent); }
.guide { margin: 24px 0; }
.guide p { display: flex; align-items: baseline; gap: 10px; color: var(--dim); font-size: 13px; }
.guide button, .guide b { flex: 0 0 3.5em; text-align: center; font-size: 13px; padding: 2px; }
.guide button { color: var(--accent); }
.panel .facts { border-top: 1px solid var(--line); padding: 10px 0; }
.panel .facts summary { color: var(--fg); }
.panel .facts th { width: 7em; }
.panel { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 18px; }
.panel h3 { margin: 0 0 8px; color: var(--fg); font-size: 18px; }
.panel h4 { margin: 14px 0 6px; color: var(--violet); font-size: 12px; }
.panel table { border-collapse: collapse; width: 100%; margin: 4px 0 8px; }
.panel th, .panel td { border-bottom: 1px solid var(--line); padding: 3px 6px; text-align: left; vertical-align: top; }
.panel th { color: var(--dim); font-weight: 500; }
.panel pre { background: #101216; border: 1px solid var(--line); border-radius: 6px; padding: 8px; overflow: auto; margin: 4px 0 10px; }
.panel details { margin: 3px 0; }
.panel summary { cursor: pointer; color: var(--dim); }
.add { color: var(--green); }
.del { color: var(--red); }
.hunk { color: var(--violet); }
#cards:has(.approval) { max-height: 56dvh; }
#cards:has(.picker) { max-height: 70dvh; }
.card.picker { border-color: var(--line); background: var(--panel2); padding: 14px; }
.picker h4 { color: var(--accent); font-size: 15px; margin-bottom: 10px; }
.picker .options { display: grid; gap: 5px; max-height: 36dvh; overflow-y: auto; }
.picker .options button:not([hidden]) { display: flex; align-items: baseline; gap: 10px; text-align: left; padding: 7px 10px; background: var(--panel); }
.picker .options button:has(b) { border-color: #41635f; }
.picker kbd { min-width: 2em; text-align: center; border-radius: 4px; color: var(--dim); background: var(--bg); }
.picker b { margin-left: auto; flex-shrink: 0; color: var(--accent); font-size: 12px; }
.picker small { display: block; font-size: 13px; color: var(--dim); }
.picker input { flex: 1; background: var(--bg); color: var(--fg); border: 1px solid var(--line); border-radius: 6px; padding: 7px 10px; }
.picker .filter { width: 100%; margin-bottom: 8px; }
.picker .btns { margin-top: 10px; }
.recovery { padding: 8px 12px; margin: 10px 0; border-left: 2px solid var(--amber); color: var(--amber); background: #272219; }
.approval pre { white-space: pre-wrap; }
.decisions { display: grid; gap: 4px; }
.decisions button { display: flex; flex-wrap: wrap; gap: 0 12px; text-align: left; align-items: baseline; padding: 6px 9px; }
.decisions b { min-width: 7em; }
.decisions span { color: var(--dim); font-size: 12px; }
.decisions [data-approval="cancel"] b { color: var(--red); }
.diff-tools { display: flex; align-items: center; gap: 5px; margin: 10px 0; flex-wrap: wrap; }
.diff-tools :is(h3,h4) { margin: 0 auto 0 0; }
.diff-tools [aria-pressed="true"] { background: #203837; color: var(--accent); border-color: var(--accent); }
.file-row { display: grid; align-items: center; gap: 8px; grid-template-columns: 3ch minmax(0,1fr) auto; padding: 6px 0; border-bottom: 1px solid var(--line); }
.file-row code { color: var(--dim); }
.file-row > span:first-of-type { white-space: pre-wrap; }
#diffBody { background: var(--bg); border: 1px solid var(--line); border-radius: 8px; overflow: hidden; font: 12px/1.65 ui-monospace, Consolas, monospace; white-space: pre-wrap; tab-size: 4; }
#diffBody summary { padding: 6px 9px; background: var(--panel); color: var(--fg); cursor: pointer; }
.patch-meta { padding: 1px 9px; color: var(--dim); }
.patch-meta.hunk { background: #28263b; color: var(--violet); }
.side-row { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); }
.side-row > :last-child { border-left: 1px solid var(--line); }
.patch-cell { display: flex; padding-right: 5px; }
.patch-cell i { user-select: none; color: var(--dim); font-style: normal; text-align: right; flex: 0 0 5ch; padding-right: 1ch; }
.patch-cell.add { background: #15332a; }
.patch-cell.del { background: #391f29; color: #ffa5ad; }
.err { color: var(--red); }
.empty { color: var(--dim); }
.hidden { display: none !important; }
.help {
  position: fixed; right: 20px; bottom: 20px; width: 300px; z-index: 20;
  background: var(--panel); border: 1px solid var(--accent); border-radius: 10px; padding: 12px 14px;
}
.help h4 { margin: 0 0 6px; color: var(--accent); }
.help ul { margin: 0; padding-left: 18px; color: var(--dim); }
/* Four-cell board for the wide layout: the left conversation pane stays,
   the right side becomes 总览 / Diff / 执行 / 证据 at once.  Narrower
   viewports fall back to the tab strip. */
#grid { display: none; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); grid-auto-rows: minmax(190px, 1fr); gap: 12px; padding: 14px; flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.gridcell { border: 1px solid var(--line); border-radius: 8px; background: var(--panel2); padding: 0 15px 15px; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.gridcell pre { overflow: auto; }
.gridcell h4 { display: flex; align-items: center; gap: 9px; margin: 0 0 12px; border-bottom: 1px solid var(--line);
  padding: 14px 0; font-size: 14px; position: sticky; top: 0; background: var(--panel2); }
.gridcell h4::before { content: ""; height: 14px; width: 4px; border-radius: 2px; background: var(--accent); }
#cell-diff h4::before { background: #87b6ff; }
#cell-timeline h4::before { background: #bfafff; }
#cell-evidence h4::before { background: #f0c284; }
.gridcell .objective { margin-bottom: 12px; font-weight: 550; }
.gridcell .event { display: flex; gap: 12px; font: 13px/2 ui-monospace, monospace; }
.gridcell .event span { color: var(--dim); }
#cell-diff .badge { margin: 6px 2px 0 0; }
body.gridmode #guide { display: none; }
/* Grid cells are narrow: give the label column a fixed width and let the
   value wrap, or the two columns fight over the same pixels and the rows
   render on top of each other. */
.gridcell table { border-collapse: collapse; width: 100%; table-layout: fixed; }
.gridcell th, .gridcell td { border-bottom: 1px solid var(--line); padding: 7px 4px; text-align: left; vertical-align: top; word-break: break-word; }
.gridcell th { width: 4.5em; color: var(--dim); font-weight: 500; white-space: nowrap; }
.gridcell .metrics { margin-top: 4px; }
body.gridmode #grid { display: grid; }
body.gridmode #panel { display: none; }
.flow { display: flex; flex-wrap: wrap; gap: 8px; }
.step { border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; min-width: 150px; max-width: 240px; background: var(--panel2); }
.step.current { border-color: var(--accent); box-shadow: 0 0 8px rgba(103, 232, 249, .25); }
.step .deps { color: var(--dim); font-size: 11px; margin-top: 4px; }
.bar-track { width: 62px; }
.bar { display: block; height: 7px; border-radius: 99px; background: var(--accent); min-width: 2px; }
.bar.stall { background: var(--amber); }
.bar.repeated { background: var(--violet); }
.waterfall td { white-space: nowrap; }
.waterfall details { max-width: 320px; white-space: normal; }
.muted { color: var(--dim); font-weight: 400; }
.tree { margin: 0; padding-left: 17px; }
.tree li { margin: 2px 0; }
@media (max-width: 1399px) {
  #gridbtn, body.gridmode #grid { display: none; }
  body.gridmode #panel { display: block; }
}
@media (max-width: 999px) {
  /* One column: the panes stack, so the document itself has to scroll. */
  html, body { display: block; height: auto; overflow: auto; }
  main { grid-template-columns: 1fr; height: auto; overflow: visible; }
  .right { border-top: 1px solid var(--line); min-height: 420px; }
  .transcript { flex: auto; max-height: 55dvh; }
}
@media (max-width: 640px) {
  header { flex-wrap: wrap; gap: 6px 12px; padding: 8px 12px; }
  .brand { margin-right: auto; }
  #project { order: 1; flex-basis: 100%; font-size: 12px; }
  #project:not(:empty)::before { display: none; }
  .transcript, .panel { padding: 16px; }
  .question { max-width: 96%; }
  .record-nav span { flex-basis: 100%; }
  .live .record-page ol { max-height: 24dvh; }
  .welcome { margin-top: 0; }
  .welcome::before { width: 38px; height: 34px; margin-bottom: 8px; }
  #context meter { display: none; }
  .welcome .kv div { flex-wrap: wrap; }
  #tabs { gap: 1px; padding: 4px; }
  #tabs button, #more summary { padding: 5px 7px; }
  #composer { margin: 6px 10px 12px; }
  #composer textarea, .card input { font-size: 16px; }
  button, #tabs button { min-height: 36px; }
  .help { inset: auto 10px 10px; width: auto; }
}`;
