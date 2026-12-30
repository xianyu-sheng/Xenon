"""
Xenon 主入口。

直接运行 `xenon` 即可启动交互式对话。
也支持 `xenon run <workflow.yaml>` 批量执行工作流。
"""

from __future__ import annotations

import sys

# ── 设置 UTF-8 编码（必须在其他导入之前）──
if sys.platform == "win32":
    import os

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    # 启用 Windows ANSI 支持
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleOutputCP(65001)  # UTF-8
        kernel32.SetConsoleCP(65001)
    except Exception:
        pass

import argparse
import logging
import os
import shutil
import subprocess
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.tree import Tree

console = Console()


class _DimNetworkFormatter(logging.Formatter):
    """交互终端中降低网络请求日志亮度，不影响重定向和日志采集。"""

    _DIM_LOGGERS = ("httpx", "httpcore", "openai")

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        if (
            record.name.startswith(self._DIM_LOGGERS)
            and getattr(sys.stderr, "isatty", lambda: False)()
        ):
            return f"\033[2m{rendered}\033[0m"
        return rendered


def _ts_frontend_script() -> Path | None:
    """The built Ink front-end: packaged bundle first, then a source checkout."""

    package_dir = Path(__file__).resolve().parent
    root = package_dir.parent
    for directory in (
        # A wheel ships the self-contained bundle inside the package
        # (scripts/build_frontend_assets.py); a checkout has tsc output.
        package_dir / "frontend" / "assets",
        root / "frontend" / "dist",
        Path.cwd() / "frontend" / "dist",
    ):
        for name in ("xenon-ui.js", "cli.js"):
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def _launch_ts(args: argparse.Namespace) -> int | None:
    """Run the TS front-end; None means "the caller explicitly chose Python".

    There is no automatic fallback: the TypeScript front-end is the product's
    interactive surface, and starting a reduced editor instead would hand the
    user a different UI without saying so.  A missing build is an error with
    instructions; ``--ui python`` stays as an explicit opt-in for development.
    """

    requested = str(
        getattr(args, "ui", None) or os.environ.get("XENON_UI", "")
    ).strip().lower()
    if requested == "python":
        if getattr(args, "dashboard", False):
            # The panel is a renderer of the TS front-end's session; the Python
            # editor has no such session to lend it.  Say so instead of starting
            # a session with a flag that silently did nothing.
            console.print(
                "[red]--dashboard 需要 TS 前端（默认入口）；"
                "--ui python 不支持。[/red]"
            )
            return 2
        return None
    script = _ts_frontend_script()
    node = shutil.which("node")
    if script is None or node is None:
        missing = []
        if node is None:
            missing.append("node")
        if script is None:
            missing.append("前端构建产物（xenon/frontend/assets/xenon-ui.js 或 frontend/dist/cli.js）")
        console.print(
            "[red]Xenon 的交互界面需要 TypeScript 前端，但缺少："
            + "、".join(missing)
            + "[/red]"
        )
        console.print(
            "\n构建前端：\n"
            "  cd frontend\n"
            "  npm install\n"
            "  npm run build\n"
            "\n无编辑器环境可用 [bold]xenon --ui python[/bold]（内置编辑器，功能较少），"
            "无头执行用 [bold]xenon exec \"<task>\"[/bold]。"
        )
        return 1
    if requested != "ts":
        # Auto mode is for a person at a terminal.  Ink has no screen to draw
        # on for piped input; silently degrading to the editor here is the
        # behaviour this gate exists to remove.
        try:
            interactive = bool(sys.stdin) and sys.stdin.isatty() and sys.stdout.isatty()
        except Exception:  # noqa: BLE001 — exotic streams are not interactive
            interactive = False
        if not interactive:
            console.print(
                "[red]标准输入不是终端，交互界面无法启动。[/red]\n"
                "无头执行请用 [bold]xenon exec \"<task>\"[/bold]，"
                "或显式使用 [bold]--ui python[/bold]。"
            )
            return 1
    command = [
        node,
        str(script),
        "--python",
        sys.executable,
        "--cwd",
        str(Path.cwd()),
    ]
    resume = getattr(args, "resume", None)
    if resume:
        command += ["--resume", str(resume)]
    for model in list(getattr(args, "model", None) or []):
        command += ["--model", str(model)]
    if getattr(args, "dashboard", False):
        command.append("--dashboard")
    console.print(f"[dim]· 交互界面：TS（{script}）[/dim]")
    try:
        return subprocess.call(command)
    except OSError as exc:
        console.print(
            f"[red]TS 前端启动失败：{exc}[/red]\n"
            "修复构建后可重试；无编辑器环境可用 --ui python。"
        )
        return 1


def cli() -> None:
    """CLI 入口函数。直接 xenon 启动 REPL。"""
    if len(sys.argv) > 1 and sys.argv[1] in {"integrations", "skill", "mcp"}:
        from xenon.integration_cli import run_integration_cli

        exit_code = run_integration_cli(sys.argv[1:])
        if exit_code:
            raise SystemExit(exit_code)
        return

    parser = argparse.ArgumentParser(
        prog="xenon",
        description="Xenon — 多模型 AI 编程助手",
    )

    # 位置参数：可以是子命令(chat/run)或工作流文件
    parser.add_argument(
        "command_or_workflow",
        nargs="?",
        default=None,
        help="子命令 (demo/audit-external/chat/run/exec/report/replay/models/import-legacy/ledger-dir/integrations/skill/mcp/mcp-serve) 或 YAML 工作流文件路径",
    )
    parser.add_argument(
        "workflow_path",
        nargs="?",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-m",
        "--model",
        nargs="+",
        metavar="PROVIDER/MODEL",
        help="初始模型列表",
    )
    parser.add_argument(
        "--system-prompt",
        default=None,
        help="自定义系统提示词",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="模型配置文件路径",
    )
    parser.add_argument(
        "-f",
        "--file",
        default=None,
        help="models import 子命令的配置文件路径",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="demo/audit-external/replay/metrics 输出 JSON",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="replay 显示全部事件（默认只显示关键节点）",
    )
    parser.add_argument(
        "--since",
        default=None,
        metavar="7d",
        help="stats：窗口（7d / 12h / 2w / all；默认全部）",
    )
    parser.add_argument(
        "--format",
        dest="stats_format",
        choices=["text", "prometheus"],
        default="text",
        help="stats: output format (text; prometheus = text exposition)",
    )
    parser.add_argument(
        "--stats-dir",
        dest="stats_ledger_dir",
        default=None,
        help="stats：账本目录（默认 ~/.xenon/ledger）",
    )
    parser.add_argument("--test-cases", action="store_true", help="replay：以 JSON 列出每次测试的摘要与用例")
    parser.add_argument("--receipt-id", help="replay --test-cases：仅查看指定回执")
    parser.add_argument("--node-id", help="replay --test-cases：按完整 pytest node id 查询")
    parser.add_argument(
        "--chain",
        action="store_true",
        help="replay：一次工具调用的因果链（谁触发 → 看到什么 → 改了什么 → 算不算数）",
    )
    parser.add_argument(
        "--tool",
        default=None,
        help="replay --chain：按工具名列出本轮全部调用（含被 veto 的尝试）",
    )
    parser.add_argument(
        "--call",
        dest="call_id",
        default=None,
        help="replay --chain：按 call_id 选择一次调用",
    )
    parser.add_argument(
        "--seq",
        type=int,
        default=None,
        help="replay --chain：选择该事件序号处最近的一次调用",
    )
    parser.add_argument(
        "--why",
        action="store_true",
        help="replay：结论 + 最多 5 条决定性事实，回答「为什么没交付」",
    )
    parser.add_argument(
        "--children",
        default=None,
        metavar="PARENT_TASK_ID",
        help="replay 列出该父任务派发的所有子任务（零模型零网络）",
    )
    parser.add_argument(
        "--no-probe",
        action="store_true",
        help="models import 时跳过单 token 探针验活",
    )
    parser.add_argument(
        "--init-context",
        nargs="*",
        metavar="KEY=VALUE",
        help="初始上下文变量（run 模式）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅展示工作流结构，不执行（run 模式）",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="显示详细日志",
    )
    parser.add_argument(
        "--plan",
        default=None,
        help="exec: JSON capability plan path",
    )
    parser.add_argument(
        "--task",
        default=None,
        help="exec: natural-language task (or use a positional task)",
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help="exec: workspace root (default: current directory); "
        "audit-external: the repo being reviewed "
        "(default: the cwd recorded in the session log, else the current directory)",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="audit-external: commit the reviewed session started from "
        "(default: newest commit at or before its first event)",
    )
    parser.add_argument(
        "--redact",
        action="store_true",
        help="audit-external: redact absolute paths in the report",
    )
    parser.add_argument(
        "--session",
        default=None,
        help="record/closure: harness session id (the trace ledger's name)",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="closure: workspace root to compare against (default: cwd)",
    )
    parser.add_argument(
        "--since-seq",
        dest="since_seq",
        type=int,
        default=0,
        help="closure: only consider events after this seq (a long session's "
        "older truncation would otherwise make every path 'possibly truncated')",
    )
    parser.add_argument(
        "--trace-dir",
        dest="trace_dir",
        default=None,
        help="record/closure: trace ledger directory (default: ~/.xenon/ledger)",
    )
    parser.add_argument(
        "--agent",
        default=None,
        help="audit-external: transcript format adapter "
        "(default: detect from the file; e.g. claude-code)",
    )
    parser.add_argument(
        "--ledger-dir",
        default=None,
        help="exec/mcp-serve: durable ledger directory, including MCP checkpoints",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="exec: task id (default: generated)",
    )
    parser.add_argument(
        "--permission",
        choices=["read-only", "auto-edit", "scoped", "bypass"],
        default=None,
        help="exec: permission mode (default: auto-edit); "
        "mcp-serve: (default: read-only)",
    )
    parser.add_argument(
        "--allow-any-workspace",
        action="store_true",
        help="mcp-serve: let tool calls run outside the server's workspace",
    )
    parser.add_argument(
        "--accept-debt",
        action="store_true",
        help="exec: deliver despite unverified gaps (evidence stays PARTIAL)",
    )
    parser.add_argument(
        "--jsonl",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="exec: emit ledger events as JSONL on stdout",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="exec: write TaskResult JSON here",
    )
    parser.add_argument(
        "--no-finalize",
        action="store_true",
        help="exec: do not run the deterministic finalizer",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=0,
        help="exec: global step cap (0 = no cap; per-step and round budgets apply)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="report: output directory (writes .report.md or .report.json)",
    )
    parser.add_argument(
        "--comment",
        action="store_true",
        help="report: compact PR-comment form",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exec checks evidence_status (must be verified), "
        "report checks answer_verified (must be true), "
        "audit-external rejects contradicted claims. Failed checks exit 1.",
    )
    parser.add_argument(
        "--resume",
        "--re",  # Preserve the old abbreviation alongside --redact.
        nargs="?",
        const="list",
        default=None,
        metavar="序号或名称",
        help="恢复历史会话（不带参数列出可选会话，带序号或名称直接恢复）",
    )
    parser.add_argument(
        "--ui",
        choices=["auto", "ts", "python"],
        default=None,
        help=(
            "交互界面：ts（Ink 前端）/ python（内置编辑器）/ auto（有构建产物就用 ts）。"
            "也可用 XENON_UI 设置"
        ),
    )
    parser.add_argument(
        "--dashboard",
        action="store_true",
        help="随会话启动本地 Web 面板（仅监听 127.0.0.1；XENON_DASHBOARD=0 可关闭）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__import__('xenon').__version__}",
        help="显示版本号",
    )

    args = parser.parse_args()

    # 配置日志
    log_level = logging.DEBUG if args.verbose else logging.INFO
    log_handler = logging.StreamHandler()
    log_handler.setFormatter(
        _DimNetworkFormatter(
            "%(asctime)s [%(name)s] %(levelname)s: %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    logging.basicConfig(level=log_level, handlers=[log_handler])

    cmd = args.command_or_workflow

    # --resume 在进入 REPL 之前处理：列表形态直接打印后退出，
    # 序号/名称形态先校验存在性，避免无效参数被静默忽略后进了空白 REPL。
    resume_arg = getattr(args, "resume", None)
    if resume_arg is not None:
        if cmd not in (None, "chat"):
            console.print(
                f"[red]--resume 只能用于交互式会话（xenon 或 xenon chat），"
                f"不能与 '{cmd}' 一起使用。[/red]"
            )
            sys.exit(2)
        if resume_arg == "list":
            _print_session_list()
            return
        resume_arg = _validate_resume_target(resume_arg)
        args.resume = resume_arg

    # ``xenon resume [序号|名称]`` is the positional spelling of --resume;
    # resolve it here so both spellings take the same interactive route.
    if cmd == "resume":
        target = args.workflow_path
        if target is not None and str(target).lower() == "list":
            _print_session_list()
            return
        args.resume = _validate_resume_target(
            str(target) if target is not None else "1"
        )
        cmd = "chat"

    # 路由
    # The interactive entry is the TS front-end.  Explicit subcommands
    # (exec/report/...) stay on the Python side; a missing front-end is an
    # error, not a quiet downgrade to a different UI.
    if cmd in (None, "chat"):
        frontend_code = _launch_ts(args)
        if frontend_code is not None:
            raise SystemExit(frontend_code)
    if cmd == "mcp-serve":
        # Speak MCP over stdio: stdout is the protocol channel from here on.
        from xenon.mcp.server import serve

        raise SystemExit(
            serve(
                workspace=str(args.workspace or Path.cwd()),
                permission=str(args.permission or "read-only"),
                models=list(args.model or []),
                ledger_dir=args.ledger_dir,
                allow_any_workspace=bool(args.allow_any_workspace),
            )
        )

    if cmd == "exec":
        task = getattr(args, "task", None) or args.workflow_path
        if not getattr(args, "plan", None) and not task:
            console.print(
                "[red]用法: xenon exec --plan <plan.json> 或 "
                'xenon exec "<task>" -m <provider/model>[/red]'
            )
            sys.exit(2)
        if getattr(args, "plan", None) and task:
            console.print(
                "[red]错误: --plan 与自然语言任务不能同时使用[/red]"
            )
            sys.exit(2)
        args.task = task
        # The composition root resolves the sandbox once; the harness stays
        # config-agnostic (it only sees a SandboxSpec).
        from xenon.repl.system_config import get_config
        from xenon.sandbox.backends import spec_from_config

        args.sandbox = spec_from_config(get_config().sandbox)
        from xenon.harness.cli import run_from_args

        raise SystemExit(run_from_args(args))

    if cmd == "run":
        workflow = args.workflow_path
        if not workflow:
            console.print("[red]用法: xenon run <workflow.yaml>[/red]")
            sys.exit(1)
        args.workflow = workflow
        _cmd_run(args)

    elif cmd == "chat":
        if args.resume is None:
            args.resume = _interactive_session_picker()
        _cmd_chat(args)

    elif cmd == "record":
        raise SystemExit(_cmd_record(args))

    elif cmd == "closure":
        raise SystemExit(_cmd_closure(args))

    elif cmd == "stats":
        raise SystemExit(_cmd_stats(args))

    elif cmd == "ledger-dir":
        raise SystemExit(_cmd_ledger_dir(args))

    elif cmd in ("replay", "metrics"):
        parent = getattr(args, "children", None)
        if parent:
            raise SystemExit(_cmd_children(str(parent), args))
        target = getattr(args, "task", None) or args.workflow_path
        if not target:
            console.print(
                f"[red]用法: xenon {cmd} <task-id 或 ledger.jsonl>[/red]"
            )
            sys.exit(2)
        raise SystemExit(_cmd_replay(cmd, str(target), args))

    elif cmd == "report":
        target = getattr(args, "task", None) or args.workflow_path
        if not target:
            console.print(
                "[red]用法: xenon report <task-id 或 ledger.jsonl> "
                "[--json] [--out DIR][/red]"
            )
            sys.exit(2)
        raise SystemExit(_cmd_report(str(target), args))

    elif cmd == "import-legacy":
        # One-shot, explicit: the legacy session log is retired (readers moved
        # to the kernel ledger), but old installs may still hold those files on
        # disk.  Importing on every start would re-copy that archive forever;
        # this command exists to migrate it once.
        from xenon.ledger.migrate import migrate_legacy_sessions
        from xenon.ledger.paths import ledger_root

        root = Path.home() / ".xenon"
        logs = root / "sessions" / "events"
        pending = len(list(logs.glob("*.jsonl"))) if logs.is_dir() else 0
        if pending:
            # The sweep opens one ledger per legacy log; on a real install this
            # is minutes, so say so before it starts rather than after.
            console.print(f"[dim]扫描 {pending} 个 legacy 会话日志（可能需要几分钟）…[/dim]")
        destination = ledger_root()
        summary = migrate_legacy_sessions(root / "sessions", destination)
        if not summary.logs:
            console.print("[dim]没有找到 legacy 会话日志[/dim]")
            raise SystemExit(0)
        console.print(
            f"导入 {summary.logs} 个 legacy 会话日志：新增 {summary.imported} 条，"
            f"跳过 {summary.skipped} 条 → {destination / 'legacy'}"
        )
        for error in summary.errors[:5]:
            console.print(f"[yellow]· {error}[/yellow]")
        if len(summary.errors) > 5:
            console.print(f"[yellow]· 另有 {len(summary.errors) - 5} 个错误[/yellow]")
        raise SystemExit(0 if not summary.errors else 1)

    elif cmd == "demo":
        from xenon.demo import run_demo

        raise SystemExit(run_demo(as_json=args.json))

    elif cmd == "audit-external":
        target = getattr(args, "task", None) or args.workflow_path
        if not target:
            console.print(
                "[red]用法: xenon audit-external <transcript.jsonl> "
                "[--workspace DIR] [--json] [--redact][/red]"
            )
            sys.exit(2)
        raise SystemExit(_cmd_audit_external(str(target), args))

    elif cmd == "models":
        sub = args.workflow_path
        if sub == "import":
            _cmd_models_import(args)
        else:
            console.print("[red]用法: xenon models import -f <file>[/red]")
            sys.exit(1)

    elif cmd and (cmd.endswith(".yaml") or cmd.endswith(".yml")):
        # xenon workflow.yaml — 兼容旧用法
        args.workflow = cmd
        args.init_context = args.init_context or []
        args.dry_run = False
        _cmd_run(args)

    else:
        # 默认：直接启动 REPL（进门之前先选会话，pi/Claude Code 式体验）
        if args.resume is None:
            args.resume = _interactive_session_picker()
        _cmd_chat(args)


def _interactive_session_picker() -> str | None:
    """门前进会话选择器：有已保存会话时，先让用户选再进 REPL。

    返回 resume 目标序号（str）或 None（新对话）。
    只在交互终端（stdin 是 TTY）且未显式 --resume/resume 时启用；
    XENON_NO_SESSION_PICKER=1 可关闭（恢复旧行为）。
    """
    import os as _os

    if _os.environ.get("XENON_NO_SESSION_PICKER", "").lower() in (
        "1",
        "true",
        "yes",
    ):
        return None
    if not sys.stdin.isatty():
        return None  # 管道/CI/重定向：不阻塞、不询问

    from rich.prompt import IntPrompt

    from xenon.repl.session import (
        get_session_age,
        list_sessions,
        session_display_name,
    )

    sessions = list_sessions()
    if not sessions:
        return None

    console.print("\n[bold]📂 恢复会话[/bold] [dim]（数字选择，Enter 确认）[/dim]")
    console.print("  [bold cyan]0[/bold cyan]  🆕 新对话")
    for i, s in enumerate(sessions[:9], 1):
        name = session_display_name(s)
        age = get_session_age(s) or str(s.get("saved_at", ""))[:16]
        console.print(
            f"  [bold cyan]{i}[/bold cyan]  {name} · {s['messages']} 条消息"
            f" · 单循环 · {age}"
        )

    try:
        choice = IntPrompt.ask(
            "选择会话",
            choices=[str(i) for i in range(0, min(len(sessions), 9) + 1)],
            default=1,
            show_default=False,
        )
    except (KeyboardInterrupt, EOFError):
        return None
    if choice == 0:
        return None
    return str(choice)


def _print_session_list() -> None:
    """`xenon --resume`（无参数）：打印可恢复的会话表，不进入 REPL。

    表格列与 /resume 无参数分支保持一致（# / 名称 / 时间 / 消息 / 模式），
    这样命令行和 REPL 里看到的是同一张表、同一套序号。
    """
    from xenon.repl.session import (
        get_session_age,
        list_sessions,
        session_display_name,
    )

    sessions = list_sessions()
    if not sessions:
        console.print(
            "\n[yellow]没有已保存的会话。[/yellow]\n"
            "[dim]直接运行 xenon 开始新对话，退出时会自动保存。[/dim]"
        )
        return

    table = Table(
        title="已保存的会话 · 用 xenon --resume <序号> 恢复",
        border_style="dim #64748b",
    )
    table.add_column("#", style="bold cyan", width=3, justify="right")
    table.add_column("名称", style="#67e8f9", max_width=32)
    table.add_column("时间", style="dim #94a3b8", width=12)
    table.add_column("消息", justify="right", width=6)
    # The saved ``paradigm`` is a phase profile, not a selectable mode: every
    # session resumes into the one loop, so the column says so.
    table.add_column("循环", style="dim", width=10)

    for i, s in enumerate(sessions, 1):
        display_name = session_display_name(s)
        age = get_session_age(s) or str(s.get("saved_at", ""))[:16]
        table.add_row(
            str(i),
            display_name,
            age,
            str(s["messages"]),
            "单循环",
        )

    console.print()
    console.print(table)
    console.print(
        "[dim]恢复指定会话: [bold]xenon --resume <序号>[/bold]"
        " 或 [bold]xenon --resume <名称>[/bold][/dim]"
    )


def _validate_resume_target(target: str) -> str:
    """校验 --resume 的序号/名称确实指向一个会话，无效则报错退出。

    只做存在性校验并把「访问」记在账上，实际恢复交给 REPL 里的 /resume
    处理器完成，避免恢复逻辑在 CLI 和 REPL 两处分叉。
    """
    from xenon.repl.session import list_sessions, touch_session

    sessions = list_sessions()
    arg = target.strip()

    if not arg:
        console.print("[red]--resume 的参数不能为空。[/red]")
        sys.exit(2)

    if arg.isdigit():
        idx = int(arg)
        if not sessions:
            console.print(
                "[red]没有已保存的会话，无法按序号恢复。[/red]\n"
                "[dim]用 xenon --resume 查看当前可恢复的会话。[/dim]"
            )
            sys.exit(2)
        if idx < 1 or idx > len(sessions):
            console.print(
                f"[red]序号 {idx} 超出范围（共 {len(sessions)} 个会话）。[/red]\n"
                "[dim]用 xenon --resume 查看可用序号。[/dim]"
            )
            sys.exit(2)
        # 序号分支在 REPL 里走 _load_and_migrate（不计访问），这里补记一次，
        # 保证按序号恢复和按名称恢复的热度统计口径一致。
        touch_session(Path(sessions[idx - 1]["path"]))
        return arg

    if not any(s["name"] == arg for s in sessions):
        console.print(
            f"[red]会话 '{arg}' 不存在。[/red]\n"
            "[dim]用 xenon --resume 查看全部可恢复的会话。[/dim]"
        )
        sys.exit(2)
    return arg


def _cmd_children(parent: str, args: argparse.Namespace) -> int:
    """List the children a task delegated, derived from child ledgers alone."""

    import json

    from xenon.replay import children_of, render_children

    rows = children_of(parent)
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        console.print(render_children(rows, parent=parent))
    return 0


def _cmd_report(target: str, args: argparse.Namespace) -> int:
    """Turn one ledger into the reviewer-facing delivery report."""

    import json

    from xenon.replay import resolve_ledger
    from xenon.report import build_report, render_comment, render_markdown

    try:
        path = resolve_ledger(target)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        return 2

    report = build_report(path)
    if getattr(args, "json", False):
        text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        suffix = ".report.json"
    elif getattr(args, "comment", False):
        text = render_comment(report)
        suffix = ".comment.md"
    else:
        text = render_markdown(report)
        suffix = ".report.md"

    out = getattr(args, "out", None)
    if out:
        directory = Path(out)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / (path.stem + suffix)
        destination.write_text(text + "\n", encoding="utf-8")
        print(destination)
    else:
        print(text)
    if not report["integrity"]["valid"]:
        return 1
    if getattr(args, "strict", False) and not report["status"].get(
        "answer_verified"
    ):
        return 1
    return 0


def _cmd_audit_external(target: str, args: argparse.Namespace) -> int:
    """Review another agent's session: its log claims, the worktree decides."""

    import json as _json

    from xenon.external import (
        TranscriptUnreadable,
        audit,
        redact_paths,
        render_audit,
        to_report,
    )

    transcript = Path(target).expanduser()
    if not transcript.is_file():
        console.print(f"[red]找不到会话日志: {transcript}[/red]")
        return 2
    explicit_workspace = getattr(args, "workspace", None)
    workspace = Path(explicit_workspace).expanduser() if explicit_workspace else None
    if workspace is not None and not workspace.is_dir():
        console.print(f"[red]工作区不存在: {workspace}[/red]")
        return 2

    redact = getattr(args, "redact", False)
    try:
        result = audit(
            transcript,
            workspace=workspace,
            base=getattr(args, "base", None) or None,
            agent=getattr(args, "agent", None) or "",
            confirm_path_scope=redact,
        )
    except (OSError, TranscriptUnreadable) as exc:
        console.print(f"[red]{exc}[/red]")
        return 2
    if redact:
        home = Path.home()
        result = redact_paths(result, home=home, resolved_home=Path(os.path.realpath(home)))
    report = to_report(result)

    if getattr(args, "json", False):
        text = _json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        suffix = ".audit.json"
    elif getattr(args, "comment", False):
        text = render_audit(result, comment=True)
        suffix = ".comment.md"
    else:
        text = render_audit(result)
        suffix = ".audit.md"

    out = getattr(args, "out", None)
    if out:
        directory = Path(out)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / (transcript.stem + suffix)
        destination.write_text(text + "\n", encoding="utf-8")
        print(destination)
    else:
        print(text)
    # Evidence is a label here too: the audit report is the deliverable, so a
    # "contradicted" verdict is a successful audit, not a failed command.
    if getattr(args, "strict", False) and result.evidence_status == "contradicted":
        return 1
    return 0


def _cmd_replay(command: str, target: str, args: argparse.Namespace) -> int:
    """Read-only report over a finished task ledger.

    Deliberately model-free: a replay must work offline, after the worktree is
    gone, and produce the same answer every time.
    """

    import json

    from xenon.ledger.store import Ledger
    from xenon.replay import (
        metrics,
        render_chain,
        render_metrics,
        render_timeline,
        render_why,
        resolve_ledger,
        timeline,
        tool_chain,
        why,
    )

    try:
        path = resolve_ledger(target)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        return 2
    ledger = Ledger(path, path.stem)
    events = list(ledger.read())
    if not events:
        console.print(f"[red]账本为空: {path}[/red]")
        return 2
    if events[0].kind.value == "content_checkpoint":
        ledger.task_id = events[0].task_id  # Exported files can be renamed.
        check = ledger.verify()
        if not check.valid:
            print(f"Invalid checkpoint ledger: {check.reason}")
            return 2
    if getattr(args, "test_cases", False):
        from xenon.ledger.case_history import case_history

        if command != "replay" or getattr(args, "chain", False):
            print("--test-cases requires replay without --chain")
            return 2
        ledger.task_id = events[0].task_id
        check = ledger.verify()
        if not check.valid:
            print(f"Invalid test ledger: {check.reason}")
            return 2
        rows = case_history(events, receipt_id=args.receipt_id or "", node_id=args.node_id or "")
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if command == "metrics":
        data = metrics(events)
        if getattr(args, "json", False):
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            console.print(render_metrics(data))
        return 0
    if getattr(args, "chain", False):
        data = tool_chain(
            events,
            tool=str(getattr(args, "tool", None) or ""),
            call_id=str(getattr(args, "call_id", None) or ""),
            seq=getattr(args, "seq", None),
        )
        if getattr(args, "json", False):
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        else:
            console.print(render_chain(data))
        return 0
    if getattr(args, "why", False):
        data = why(events)
        if getattr(args, "json", False):
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            # Plain print, not `console.print`: the report is column-structured
            # (one fact per line), and rich's wrapping breaks the columns in a
            # narrow terminal and in redirected output — where it is read most.
            print(render_why(data))
        return 0
    rows = timeline(events, include_all=bool(getattr(args, "all", False)))
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(render_timeline(rows))
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    """Tee stdin (JSONL) into a trace ledger.  One process per session (#496).

    The adapter keeps this process alive and writes one line per tool event, so
    the hot path is a pipe write rather than a process spawn.  Silence on stdout
    is deliberate: stdout may belong to the harness.
    """

    import json as _json
    import sys as _sys

    from xenon.trace import TraceBusy, TraceRecorder

    session = str(getattr(args, "session", None) or "")
    if not session:
        print("record: --session is required", file=_sys.stderr)
        return 2
    try:
        recorder = TraceRecorder(session, directory=getattr(args, "trace_dir", None))
    except TraceBusy as exc:
        # Another window owns this session's ledger.  Do not write into it —
        # interleaved writers corrupt the chain (measured) — but do not vanish
        # either: the sidecar is what makes the missing window visible.
        _record_busy_note(session, str(exc), getattr(args, "trace_dir", None))
        print(f"record: {exc}", file=_sys.stderr)
        return 3
    except OSError as exc:
        print(f"record: {exc}", file=_sys.stderr)
        return 2

    for line in _sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            event = _json.loads(line)
        except ValueError:
            print("record: ignoring a line that is not JSON", file=_sys.stderr)
            continue
        try:
            op = str(event.get("op") or "")
            if op == "start":
                recorder.start(
                    str(event.get("call_id") or ""),
                    str(event.get("tool") or "?"),
                    event.get("args") or {},
                    parent_id=event.get("parent_id"),
                    actor=str(event.get("actor") or "harness"),
                )
            elif op == "end":
                recorder.end(
                    str(event.get("call_id") or ""),
                    tool=str(event.get("tool") or "?"),
                    status=str(event.get("status") or "ok"),
                    exit_code=event.get("exit_code"),
                    observation=str(event.get("observation") or ""),
                    error=str(event.get("error") or ""),
                    started_at=event.get("started_at"),
                    ended_at=event.get("ended_at"),
                )
            elif op == "gap":
                recorder.gap(
                    str(event.get("reason") or "unspecified"),
                    missed=int(event.get("missed") or 0),
                    from_ts=event.get("from"),
                    to_ts=event.get("to"),
                )
            else:
                print(f"record: unknown op {op!r}", file=_sys.stderr)
        except (OSError, ValueError) as exc:
            # Fail-open by design: the adapter's tool call must not die because
            # the record could not be written.  It reports a gap instead.
            print(f"record: {exc}", file=_sys.stderr)
    return 0


def _record_busy_note(session: str, reason: str, directory: str | None) -> None:
    """Leave a trace when this window cannot own the session's ledger."""

    from xenon.trace import trace_path

    path = trace_path(session, directory)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".gaps.jsonl").open("a", encoding="utf-8") as handle:
            import json as _json
            import time as _time

            handle.write(
                _json.dumps(
                    {"session": session, "reason": reason, "at": _time.time()},
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        return


def _cmd_closure(args: argparse.Namespace) -> int:
    """Cross-check the call record against the workspace (#496)."""

    from xenon.trace import closure, render_closure, to_json

    session = str(
        getattr(args, "session", None) or getattr(args, "workflow_path", None) or ""
    )
    if not session:
        console.print("[red]用法: xenon closure <session>[/red]")
        return 2
    report = closure(
        session,
        workspace=str(getattr(args, "root", None) or "."),
        base=getattr(args, "base", None),
        directory=getattr(args, "trace_dir", None),
        since_seq=int(getattr(args, "since_seq", 0) or 0),
    )
    if getattr(args, "json", False):
        print(to_json(report))
    else:
        console.print(render_closure(report), soft_wrap=True)
    return 0 if report.consistent else 1


def _cmd_stats(args: argparse.Namespace) -> int:
    """Cross-task metrics over the ledgers on disk (#131, P2).

    Same contract as the other projections: no model, no network, no writes.
    """

    from xenon.ledger.paths import ledger_root
    from xenon.observability import (
        aggregate,
        collect,
        parse_since,
        render_prometheus,
        render_stats,
        to_json,
    )

    try:
        since = parse_since(str(getattr(args, "since", None) or "all"))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        return 2
    directory = getattr(args, "stats_ledger_dir", None) or ledger_root()
    try:
        window = collect(directory, since=since)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        return 2
    if not window.paths:
        console.print(f"[yellow]窗口内没有账本: {window.directory}[/yellow]")
        return 2
    data = aggregate(window)
    if getattr(args, "stats_format", "text") == "prometheus":
        # No rich markup here: this is consumed by a scraper, not a terminal.
        print(render_prometheus(data), end="")
    elif getattr(args, "json", False):
        print(to_json(data))
    else:
        console.print(render_stats(data))
    return 0


def _cmd_ledger_dir(args: argparse.Namespace) -> int:
    """查看/设置账本存储根目录（零模型、零网络、只写 config.yaml）。

    ``xenon ledger-dir``         打印当前解析出的根目录及其来源
    ``xenon ledger-dir <路径>``   把 ``paths.ledger_dir`` 写入 ~/.xenon/config.yaml
    """

    from xenon.ledger.paths import ledger_root
    from xenon.repl.system_config import CONFIG_PATH

    target = getattr(args, "workflow_path", None)

    if target is None:
        root = ledger_root()
        source = "默认 (~/.xenon/ledger)"
        env = os.environ.get("XENON_LEDGER_DIR", "").strip()
        if env:
            source = "环境变量 XENON_LEDGER_DIR"
        else:
            from xenon.repl.system_config import get_config

            configured = (get_config().paths.ledger_dir or "").strip()
            if configured:
                source = "config.yaml (paths.ledger_dir)"
        console.print(f"[bold]账本根目录[/bold]  {root}")
        console.print(f"[dim]来源: {source}[/dim]")
        return 0

    # Setting the path: persist ``paths.ledger_dir`` while leaving every other
    # key in the user's config intact.  A malformed config is read as empty
    # (never a crash), but writing over it would still destroy the user's file,
    # so refuse to save when the file exists yet does not parse as a mapping.
    import yaml

    path = Path(str(target)).expanduser()
    if not path.is_absolute():
        console.print(f"[red]路径必须是绝对路径: {target}[/red]")
        return 2

    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            loaded = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        except (yaml.YAMLError, OSError) as exc:
            console.print(f"[red]无法解析现有配置 {CONFIG_PATH}: {exc}[/red]")
            console.print("[yellow]为避免覆盖，未写入任何内容。[/yellow]")
            return 1
        if not isinstance(loaded, dict):
            console.print(f"[red]现有配置不是映射，拒绝覆盖: {CONFIG_PATH}[/red]")
            return 1
        data = loaded

    paths = data.setdefault("paths", {})
    if not isinstance(paths, dict):
        console.print("[red]配置中的 `paths` 段不是映射，拒绝覆盖。[/red]")
        return 1
    paths["ledger_dir"] = str(path)

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    console.print(f"[green]账本根目录已设为[/green] {path}")
    console.print(f"[dim]写入 {CONFIG_PATH}[/dim]")
    console.print("[dim]（环境变量 XENON_LEDGER_DIR 的优先级仍高于此配置）[/dim]")
    return 0


def _cmd_chat(args: argparse.Namespace) -> None:
    """启动交互式 REPL。"""
    from xenon.repl.repl import start_repl

    start_repl(
        models=getattr(args, "model", None),
        system_prompt=getattr(args, "system_prompt", None),
        config_path=getattr(args, "config", None),
        verbose=getattr(args, "verbose", False),
        resume=getattr(args, "resume", None),
    )


def _cmd_models_import(args: argparse.Namespace) -> None:
    """P1-A: 非交互批量注册模型(脚本/CI 友好)。"""
    from xenon.repl.batch_register import batch_register
    from xenon.repl.model_pool import ModelPool
    from xenon.repl.model_registry import ModelRegistry

    file = getattr(args, "file", None)
    if not file:
        console.print("[red]用法: xenon models import -f <file>[/red]")
        sys.exit(1)

    registry = ModelRegistry()
    pool = ModelPool()
    result = batch_register(
        file, registry, pool, probe=not args.no_probe, dry_run=args.dry_run
    )
    console.print(result.summary())

    if not args.dry_run and (result.registered or result.updated):
        try:
            persist = Path.home() / ".xenon" / "models.yaml"
            registry.save_to_file(persist)
            console.print(f"[dim]💾 已持久化到 {persist}[/dim]")
        except Exception as e:
            console.print(f"[yellow]⚠️  持久化失败: {e}[/yellow]")
    if result.failed:
        sys.exit(1)


def _cmd_run(args: argparse.Namespace) -> None:
    """批量执行工作流。"""
    from xenon.engine.context import AgentContext
    from xenon.engine.scheduler import DAGScheduler
    from xenon.utils.config_parser import load_yaml, parse_workflow

    config_path = Path(args.workflow)
    if not config_path.exists():
        console.print(f"[red]错误: 配置文件不存在: {config_path}[/red]")
        sys.exit(1)

    try:
        config = load_yaml(config_path)
        nodes, models = parse_workflow(config)
    except Exception as e:
        console.print(f"[red]配置解析失败: {e}[/red]")
        sys.exit(1)

    _display_workflow_info(config, nodes, models)

    if args.dry_run:
        console.print("\n[yellow]Dry-run 模式，不执行工作流。[/yellow]")
        return

    initial_ctx = {}
    if args.init_context:
        for kv in args.init_context:
            if "=" in kv:
                k, v = kv.split("=", 1)
                initial_ctx[k] = v

    context = AgentContext(initial=initial_ctx)
    start_node = config.get("start_node", _find_start_node(nodes))

    scheduler = DAGScheduler(nodes, start_node_id=start_node)
    try:
        result = scheduler.run(context)
        _display_result(result)
    except Exception as e:
        console.print(f"\n[red]工作流执行失败: {e}[/red]")
        sys.exit(1)


# ── 展示函数 ──────────────────────────────────────────────


def _display_workflow_info(
    config: dict,
    nodes: dict,
    models: dict[str, list[str]],
) -> None:
    """展示工作流概览信息。"""
    workflow_name = config.get("workflow", "unnamed")
    version = config.get("version", "unknown")

    console.print(
        Panel(
            f"[bold cyan]Xenon[/bold cyan] v{version}\n"
            f"工作流: [bold]{workflow_name}[/bold]",
            title="█ Xenon",
        )
    )

    if models:
        table = Table(title="📦 模型优先级配置")
        table.add_column("角色", style="cyan")
        table.add_column("优先级列表", style="green")
        for role, model_list in models.items():
            table.add_row(role, " → ".join(model_list))
        console.print(table)

    tree = Tree("📊 节点拓扑")
    for node_id, node in nodes.items():
        tree.add(f"[bold]{node_id}[/bold] ({node.__class__.__name__})")
    console.print(tree)


def _find_start_node(nodes: dict) -> str:
    from xenon.nodes.router_node import RouterNode

    for node_id, node in nodes.items():
        if not isinstance(node, RouterNode):
            return node_id
    return next(iter(nodes))


def _display_result(result: dict) -> None:
    status = result.get("status", "unknown")
    steps = result.get("steps", 0)
    color = "green" if status == "completed" else "yellow"
    console.print(f"\n[{color}]状态: {status} | 执行步数: {steps}[/{color}]")

    log_entries = result.get("log", [])
    if log_entries:
        table = Table(title="📋 执行日志")
        table.add_column("步骤", style="dim")
        table.add_column("节点", style="cyan")
        table.add_column("状态", style="bold")
        table.add_column("详情")
        for entry in log_entries:
            step = str(entry["step"])
            node = entry["node"]
            st = entry["status"]
            detail = ""
            if st == "success" and entry.get("result"):
                res = entry["result"]
                if "content" in res:
                    detail = res["content"][:80] + (
                        "..." if len(res["content"]) > 80 else ""
                    )
                elif "next_node" in res:
                    detail = f"→ {res['next_node']}"
                elif "stdout" in res:
                    detail = res["stdout"][:80]
            elif st == "error":
                detail = entry.get("error", "")
            st_style = "green" if st == "success" else "red"
            table.add_row(step, node, f"[{st_style}]{st}[/{st_style}]", detail)
        console.print(table)

    ctx = result.get("context")
    if ctx:
        console.print("\n[bold]📤 Context 输出:[/bold]")
        for key, value in ctx.items():
            preview = str(value)[:200]
            console.print(f"  [cyan]{key}[/cyan]: {preview}")


if __name__ == "__main__":
    cli()
