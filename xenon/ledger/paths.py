"""Single source of truth for where Xenon writes ledgers.

Every producer (headless ``exec``, the interactive REPL, child tasks, trace
recording, replay/import readers) must resolve the ledger directory through
this module, so that one knob -- the ``XENON_LEDGER_DIR`` environment variable
or the ``paths.ledger_dir`` config key -- moves *all* of them together.

Layout under the root::

    <root>/<task-id>.jsonl        headless runs (``xenon exec``)
    <root>/repl/repl-<id>.jsonl   interactive turns
    <root>/children/…             dispatched child tasks
    <root>/legacy/…               imported legacy session logs

Priority (highest first):

1. ``XENON_LEDGER_DIR`` environment variable
2. ``paths.ledger_dir`` in ``~/.xenon/config.yaml``
3. ``~/.xenon/ledger``

The config read is lazy and guarded: this module must stay importable from the
lowest layers (replay, trace, harness) without dragging in the REPL's config
loader and its dependencies.
"""

from __future__ import annotations

import os
from pathlib import Path


def ledger_root() -> Path:
    """The ledger storage root (headless runs write directly under it)."""

    override = os.environ.get("XENON_LEDGER_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    configured = _config_ledger_dir()
    if configured:
        return configured
    return Path.home() / ".xenon" / "ledger"


def repl_ledger_dir() -> Path:
    """Where interactive (REPL) turns write their ledgers."""

    return ledger_root() / "repl"


def _config_ledger_dir() -> Path | None:
    """The ``paths.ledger_dir`` config value, or ``None`` when unset/unreadable."""

    try:
        from xenon.repl.system_config import get_config

        value = (get_config().paths.ledger_dir or "").strip()
    except Exception:  # noqa: BLE001 — a missing config layer must not break callers
        return None
    return Path(value).expanduser() if value else None
