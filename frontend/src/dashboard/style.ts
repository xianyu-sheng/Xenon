/**
 * The dashboard's stylesheet, kept as a raw template literal so CSS escapes
 * survive.  Composed into `DASHBOARD_HTML` by `page.ts` — no separate build
 * step, so the panel stays one self-contained document served from memory.
 */

export const DASHBOARD_CSS = String.raw`:root {
  --bg: #090f19; --panel: #111b2b; --panel2: #0d1522; --line: #27364b;
  --fg: #d7e0f4; --dim: #9aaec8; --accent: #67e8f9; --green: #4ade80;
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
.meta { flex: 1; display: flex; flex-wrap: wrap; min-width: 0; gap: 3px 16px; color: var(--dim); max-height: 18vh; overflow: auto; }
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
.transcript { flex: 1 1 auto; min-height: 0; padding: 18px; }
#live, #cards { flex: 0 0 auto; max-height: 32dvh; }
.block { border: 1px solid var(--line); border-radius: 8px; margin-bottom: 12px; background: var(--panel); overflow: hidden; }
.block > .head { display: flex; gap: 8px; align-items: baseline; padding: 7px 10px; border-bottom: 1px solid var(--line); background: var(--panel2); }
.block > .head .title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.badge { padding: 1px 7px; border-radius: 99px; border: 1px solid currentColor; font-size: 11px; white-space: nowrap; }
.badge.verified { color: var(--green); }
.badge.partial { color: var(--amber); }
.badge.unverified, .badge.contradicted { color: var(--red); }
.badge.muted { color: var(--dim); }
.block > .body { padding: 8px 12px; }
.lines { margin: 0; padding-left: 18px; color: var(--dim); }
.lines li { margin: 1px 0; }
.answer { margin: 6px 0 2px; color: var(--fg); }
.answer pre { background: #0a0f1c; border: 1px solid var(--line); border-radius: 6px; padding: 8px; overflow-x: auto; }
.answer code { color: #a5f3fc; }
.answer h3, .answer h4 { margin: 8px 0 4px; color: var(--accent); }
.answer ul { margin: 4px 0; padding-left: 20px; }
.debt { margin-top: 8px; padding: 6px 8px; border: 1px dashed var(--amber); border-radius: 6px; color: var(--amber); }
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
.card .targets { color: var(--fg); background: #0a0f1c; border-radius: 6px; padding: 6px 8px; margin-bottom: 8px; white-space: pre-wrap; }
/* The empty-session identity: the terminal prints a welcome card after the
   logo, and the dashboard mirrors the same facts so a fresh panel does not
   look blank while a person looks for the version, model count or setup hint. */
.welcome { border-color: #225367; background: linear-gradient(120deg, #102b38, var(--panel) 75%); padding: 22px; }
.welcome .brand { font-size: 15px; }
.welcome .tagline { font-size: 22px; font-weight: 600; color: var(--fg); margin-top: 4px; }
.welcome .sub { color: var(--dim); }
.welcome .kv { margin-top: 8px; display: flex; flex-direction: column; gap: 3px; }
.welcome .kv div { display: flex; gap: 8px; align-items: baseline; }
.welcome .kv span { color: var(--dim); flex: 0 0 4.5em; }
.welcome .kv b { color: var(--fg); font-weight: 600; }
.welcome .kv small { color: var(--dim); }
.welcome .summary { margin: 18px 0 6px; border-top: 1px solid var(--line); padding-top: 12px; color: var(--dim); line-height: 1.6; }
.welcome .btns { margin-top: 14px; }
.welcome summary { cursor: pointer; }
.welcome .warn { color: var(--amber); }
.btns { display: flex; flex-wrap: wrap; gap: 6px; }
button {
  background: #1b2740; color: var(--fg); border: 1px solid var(--line);
  border-radius: 6px; padding: 4px 10px; font: inherit; cursor: pointer;
}
button:disabled { opacity: .55; cursor: default; }
button:not(:disabled):hover { border-color: var(--accent); color: var(--accent); }
button.primary { background: var(--accent); border-color: transparent; color: #062437; font-weight: 650; }
button.primary:not(:disabled):hover { background: #a5f3fc; color: #062437; }
#stop { color: var(--red); border-color: currentColor; }
#composer button { min-width: 68px; min-height: 38px; }
#composer:focus-within { border-color: var(--accent); }

#acmenu { max-height: 30dvh; overflow-y: auto; margin: 0 14px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); }
#acmenu button { display: block; width: 100%; text-align: left; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; background: transparent; padding: 4px 10px; }
#acmenu button.active { background: #17243c; color: var(--accent); }
#acmenu small { color: var(--dim); margin-left: 8px; }
#composer { display: flex; flex: none; align-items: flex-end; gap: 10px; padding: 10px; margin: 8px 16px 16px;
  border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
#composer textarea {
  min-width: 0; flex: 1; resize: vertical; min-height: 42px; max-height: min(180px, 24dvh); background: transparent;
  color: var(--fg); border: 0; padding: 4px; font: inherit;
}
#composer textarea:focus { outline: none; }
#composer textarea::placeholder { color: var(--dim); }
.panehead, #tabs {
  display: flex; align-items: center; gap: 6px; min-height: 52px;
  border-bottom: 1px solid var(--line); background: var(--panel2); padding: 6px 16px;
}
.panehead strong { font-size: 15px; margin-right: 6px; }
#phase { color: var(--accent); font-size: 12px; background: #133040; padding: 2px 9px; border-radius: 20px; }
#tabs { flex-wrap: wrap; position: relative; z-index: 3; padding: 6px 12px; }
#tabs button, #more summary { background: transparent; border: 0; padding: 5px 10px; color: var(--dim); font-size: 14px; cursor: pointer; }
#tabs button:hover, #more summary:hover { color: var(--fg); background: var(--line); }
#tabs button.active, #more.selected summary { color: var(--accent); background: #133040; border-radius: 6px; }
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
.panel .facts { border-top: 1px solid var(--line); padding: 10px 0; }
.panel .facts summary { color: var(--fg); }
.panel .facts th { width: 7em; }
.panel { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 18px; }
.panel h3 { margin: 0 0 8px; color: var(--fg); font-size: 18px; }
.panel h4 { margin: 14px 0 6px; color: var(--violet); font-size: 12px; }
.panel table { border-collapse: collapse; width: 100%; margin: 4px 0 8px; }
.panel th, .panel td { border-bottom: 1px solid var(--line); padding: 3px 6px; text-align: left; vertical-align: top; }
.panel th { color: var(--dim); font-weight: 500; }
.panel pre { background: #0a0f1c; border: 1px solid var(--line); border-radius: 6px; padding: 8px; overflow: auto; margin: 4px 0 10px; }
.panel details { margin: 3px 0; }
.panel summary { cursor: pointer; color: var(--dim); }
.add { color: var(--green); }
.del { color: var(--red); }
.hunk { color: var(--violet); }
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
#grid { display: none; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); grid-auto-rows: minmax(190px, 1fr); gap: 8px; padding: 8px; flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.gridcell { border: 1px solid var(--line); border-radius: 8px; background: var(--panel); padding: 8px 10px; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.gridcell pre { overflow: auto; }
.gridcell h4 { margin: 0 0 6px; color: var(--accent); font-size: 12px; position: sticky; top: 0; background: var(--panel); }
/* Grid cells are narrow: give the label column a fixed width and let the
   value wrap, or the two columns fight over the same pixels and the rows
   render on top of each other. */
.gridcell table { border-collapse: collapse; width: 100%; table-layout: fixed; }
.gridcell th, .gridcell td { border-bottom: 1px solid var(--line); padding: 2px 6px; text-align: left; vertical-align: top; word-break: break-word; }
.gridcell th { width: 3.5em; color: var(--dim); font-weight: 500; white-space: nowrap; }
.gridcell .metrics { margin-top: 4px; }
body.gridmode #grid { display: grid; }
body.gridmode #panel { display: none; }
.side { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.side pre { margin: 0; }
.flow { display: flex; flex-wrap: wrap; gap: 8px; }
.step { border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; min-width: 150px; max-width: 240px; background: var(--panel2); }
.step.current { border-color: var(--accent); box-shadow: 0 0 8px rgba(103, 232, 249, .25); }
.step .deps { color: var(--dim); font-size: 11px; margin-top: 4px; }
.bar { height: 7px; border-radius: 99px; background: var(--accent); min-width: 2px; }
.bar.stall { background: var(--amber); }
.bar.retry { background: var(--violet); }
.waterfall td { white-space: nowrap; }
.step-head { margin: 12px 0 4px; font-weight: 600; color: var(--accent); }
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
  .side { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  header { flex-wrap: wrap; gap: 6px 12px; padding: 8px 12px; }
  .brand { margin-right: auto; }
  .meta { order: 1; flex-basis: 100%; max-height: 14dvh; font-size: 12px; }
  .transcript, .panel, .welcome { padding: 12px; }
  .welcome .kv div { flex-wrap: wrap; }
  #tabs { gap: 1px; padding: 4px; }
  #tabs button, #more summary { padding: 5px 7px; }
  #composer { margin: 6px 10px 12px; }
  #composer textarea, .card input { font-size: 16px; }
  button, #tabs button { min-height: 36px; }
  .help { inset: auto 10px 10px; width: auto; }
}`;
