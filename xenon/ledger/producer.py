"""Who produced this ledger.

A ledger is evidence, and evidence without provenance cannot answer the first
question an investigation asks: *is this failure still live?*  Every ledger in
``~/.xenon/ledger`` used to look identical in that respect — same
``schema_version``, no version stamp — so "this run failed at 0 tool calls"
could only be dated by the file's mtime and matched against ``git log``.

That is not a hypothetical.  Auditing the 260 local ledgers meant sorting
failures into "fixed", "stale" and "real" by hand; four of the eleven real
undelivered runs turned out to be a month old, and one had already been fixed
in a release the ledger could not name.

The stamp is deliberately small and boring: it is written once per task, it is
not part of any verdict, and a reader that does not know the key ignores it.
"""

from __future__ import annotations

import sys

__all__ = ["producer_stamp"]


def producer_stamp() -> dict[str, str]:
    """The producing build, as three short strings.

    ``platform`` is included because this project has Windows-only defects
    (``msvcrt`` locking, path separators) that are invisible in a ledger
    otherwise, and ``python`` because the floor matters for the same reason.
    """

    from xenon import __version__

    return {
        "app": __version__,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "platform": sys.platform,
    }
