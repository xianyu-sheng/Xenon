"""Cross-entry file identity, independent of a model or the replay host."""

import json

from tests.platform_utils import git, init_git
from xenon.catalog.worktree import GitWorktreeProbe
from xenon.external import ClaimBuilder, compare_claims, to_report
from xenon.kernel.contracts import (
    Claim,
    FsWrite,
    PropositionKind,
    ReceiptStatus,
    ToolReceipt,
)
from xenon.kernel.controller import ClaimResolver
from xenon.kernel.paths import path_key
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.mcp.server import McpServer
from xenon.report import build_report


def test_same_targets_across_git_mcp_kernel_and_report(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    init_git(repo)
    path = repo / "a.py"
    path.write_text("before")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    path.write_text("after")
    targets = ["a.py", "A.py", ".a.py", "lib/a.py", "a.py::name", "../a.py"]
    builder = ClaimBuilder(repo)
    for name in targets:
        builder.change(name, created=False, tool="edit")
    claims, _, _ = builder.result()
    audit = to_report(compare_claims(claims, workspace=repo, base="HEAD"))
    server = McpServer(workspace=str(repo))
    response = json.loads(
        server.dispatch(
            "xenon_verify",
            {"base": "HEAD", "claims": [{"target": name} for name in targets]},
        )
    )
    assert len(audit["claims"]) == len(response["claims"]) == len(targets)
    assert audit["delivery"]["verified_paths"] == ["a.py"]
    assert [c["path"] for c in response["claims"] if c["verdict"] == "matched"] == [
        "a.py"
    ]
    assert "../a.py" in audit["delivery"]["out_of_scope_paths"]

    log = tmp_path / "t.jsonl"
    ledger = Ledger(log, "t")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"workspace": str(repo)})
    ledger.append_receipt(
        ToolReceipt(
            receipt_id="r",
            call_id="c",
            task_id="t",
            tool="edit",
            status=ReceiptStatus.OK,
            effects=(FsWrite(paths=(str(path),)),),
        )
    )
    for name in targets + ["./a.py", str(path)]:
        claim = Claim("c", PropositionKind.FILE_CHANGED, name)
        bound = ClaimResolver().resolve(claim, ledger).status.value == "bound"
        assert bound == (name in ("a.py", "./a.py", str(path)))
    assert len(build_report(log)["delivery"]["receipt_paths"]) == 1


def test_replay_uses_recorded_workspace_conventions():
    assert path_key(r"C:\repo\src\a", "C:/repo") == path_key("src/a", "C:/repo")
    assert path_key("src/a", "/repo") == path_key("/repo/src/a", "/repo")
    assert path_key(".env") != path_key("env")
    assert path_key("src/A") != path_key("src/a")
    assert path_key("a") != path_key("/unknown/a")


def test_git_rename_delete_recreate_and_restore(tmp_path):
    init_git(tmp_path)
    original = tmp_path / "a"
    original.write_text("before")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    probe = GitWorktreeProbe(tmp_path)
    git(tmp_path, "mv", "a", "b")
    assert set(probe.changed_since("")) == {"a", "b"}
    git(tmp_path, "commit", "-qm", "rename")
    assert set(probe.changed_since(base)) == {"a", "b"}
    git(tmp_path, "rm", "-q", "b")
    assert probe.changed_since(base) == ("a",)
    original.write_text("new")
    git(tmp_path, "add", "a")
    assert probe.changed_since(base) == ("a",)
    original.write_text("before")
    assert probe.changed_since(base) == ()


def test_subdirectory_git_paths_are_workspace_relative(tmp_path):
    init_git(tmp_path)
    sub = tmp_path / "pkg"
    sub.mkdir()
    (tmp_path / "pkg2").mkdir()
    for path in ("a.py", "pkg/a.py", "pkg2/a.py"):
        (tmp_path / path).write_text("old")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    probe = GitWorktreeProbe(sub)
    server = McpServer(workspace=str(sub))

    def verify():
        return json.loads(server.dispatch(
            "xenon_verify", {"base": base, "claims": [{"target": "a.py"}]}
        ))["verdict"]

    for path in ("a.py", "pkg2/a.py"):
        (tmp_path / path).write_text("outside")
    assert probe.probe().dirty_paths == probe.changed_since(base) == ()
    assert verify() == "contradicted"
    (sub / "a.py").write_text("inside")
    assert probe.probe().dirty_paths == probe.changed_since(base) == ("a.py",)
    assert verify() == "verified"
    (sub / "new").write_text("untracked")
    assert set(probe.probe().created_paths) == {"new"}
    git(sub, "mv", "a.py", "b.py")
    assert set(probe.changed_since(base)) == {"a.py", "b.py", "new"}
    git(sub, "commit", "-qm", "rename", "--", ".")
    assert probe.changed_since("") == ("new",)
    assert set(probe.changed_since(base)) == {"a.py", "b.py", "new"}
    assert probe.known_paths(["a.py", "b.py", "new", "pkg2/a.py"], base=base) == {
        "a.py", "b.py", "new"
    }
    git(sub, "rm", "-q", "b.py")
    assert set(probe.probe().dirty_paths) == {"b.py", "new"}
