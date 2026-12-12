"""Diff Python function and class definitions without importing user code."""

from __future__ import annotations

import ast
import hashlib


def sample_symbol(data: bytes | None, name: str) -> dict:
    """Match direct module/class children by qualified name, including duplicates."""
    parts = name.split(".")
    if not all(part.isidentifier() for part in parts) or len(parts) > 32:
        raise ValueError("python_symbol must name a function, class or class member")
    if data is None:
        return {"present": False, "occurrences": 0, "definitions": []}
    try:
        nodes = ast.parse(data.decode("utf-8-sig")).body
        for part in parts[:-1]:
            nodes = [
                child
                for node in nodes
                if isinstance(node, ast.ClassDef) and node.name == part
                for child in node.body
            ]
        definitions = [
            {
                "kind": type(node).__name__,
                "start": min([node.lineno] + [d.lineno for d in node.decorator_list]),
                "end": node.end_lineno,
                "ast_sha256": hashlib.sha256(ast.dump(node).encode()).hexdigest(),
            }
            for node in nodes
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == parts[-1]
        ]
    except (SyntaxError, RecursionError, ValueError):
        # A file mid-edit is often temporarily invalid. Never report a deletion.
        return {"present": None, "occurrences": None, "definitions": None}
    return {
        "present": bool(definitions),
        "occurrences": len(definitions),
        "definitions": definitions,
    }


def symbol_diff(old: dict, new: dict, index: int) -> dict | None:
    before, after = old["definitions"], new["definitions"]
    if before is None or after is None:
        action = "unknown"
    elif [item["ast_sha256"] for item in before] == [
        item["ast_sha256"] for item in after
    ]:
        return None
    else:
        action = "add" if not before else "delete" if not after else "modify"
    return {
        "claim_index": index,
        "symbol": new["python_symbol"],
        "action": action,
        "before": before,
        "after": after,
    }
