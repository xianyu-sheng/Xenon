import pytest

from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger


@pytest.mark.parametrize("length", [245, 250, 257])
def test_durable_commit_detects_lost_tail_in_deep_directory(tmp_path, length):
    suffix = "a" * 32 + ".jsonl"
    padding = length - len(str(tmp_path)) - len(suffix) - 2
    if padding < 1:
        pytest.skip("temporary directory is already beyond the boundary under test")
    path = tmp_path / ("x" * padding) / suffix
    assert len(str(path)) == length
    ledger = Ledger.open(path, "t")
    for i in range(2):
        ledger.append(EventKind.USER_INPUT, EventSource.USER, {"n": i})
    assert Ledger.open(path).verify().anchor_seq == 2
    path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
    assert not Ledger.open(path).verify().valid
