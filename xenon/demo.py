"""Offline, disposable external audit using the public transcript reader."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from xenon.external import ExternalAudit, audit, to_report


def _scenario(root: Path) -> ExternalAudit:
    repo = root / "example"
    repo.mkdir()
    # Never inherit a caller's repository or index (e.g. inside Git hooks).
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for args in (["init", "-q"], ["commit", "--allow-empty", "-qm", "baseline"]):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Xenon",
                "-c",
                "user.email=demo@example.org",
                *args,
            ],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
        )
    (repo / "calc.py").write_text("def double(x): return 2 * x\n", encoding="utf-8")
    (repo / "test_calc.py").write_text(
        "from calc import double\n\ndef test_double(): assert double(2) == 4\n",
        encoding="utf-8",
    )
    calls = [
        ("Write", {"file_path": str(repo / name)})
        for name in ("calc.py", "test_calc.py", "CHANGELOG.md")
    ]
    calls.append(("Bash", {"command": "pytest -q"}))
    log = root / "demo.jsonl"
    with log.open("w", encoding="utf-8") as stream:
        for index, (name, params) in enumerate(calls):
            tool = {"type": "tool_use", "id": str(index), "name": name, "input": params}
            event = {
                "type": "assistant",
                "message": {"role": "assistant", "content": [tool]},
            }
            print(json.dumps(event), file=stream)
    return audit(log, workspace=repo, base="HEAD")


def run_demo(*, as_json: bool = False) -> int:
    try:
        with TemporaryDirectory(prefix="xenon-demo-") as directory:
            result = _scenario(Path(directory).resolve())
            commands = [item.command for item in result.claimed_commands]
            if as_json:
                report = to_report(result)
                report["replay"] = {"command": "xenon demo --json"}
                report["commands_not_verified"] = commands
                report["synthetic"] = True
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print("Xenon Demo · 合成日志与临时 Git 仓库 · 零模型调用")
                print(
                    f"日志声称改动 {len(result.claimed_changes)} 个文件，工作区实际变动 {len(result.dirty_paths)} 个。"
                )
                for item in result.findings:
                    print(f"  {item.path}  {item.detail}")
                for command in commands:
                    print(f"  {command}  仅有命令声明，未核实执行结果")
                print(
                    f"结论  {result.evidence_status}（仅核对文件路径，未验证内容或功能）"
                )
            reproduced = (
                result.contradicted_paths == ("CHANGELOG.md",)
                and set(result.verified_paths) == {"calc.py", "test_calc.py"}
                and commands == ["pytest -q"]
            )
            return 0 if reproduced else 1
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Demo 无法运行，请检查 Git 和临时目录。{exc}", file=sys.stderr)
        return 2
