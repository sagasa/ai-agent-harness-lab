"""Atomic JSON persistence and state snapshotting for review_ledger_v2."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from models import LedgerError


def empty_state() -> dict[str, Any]:
    return {
        "version": 2,
        "requests": {},
        "records": {},
        "commits": {},
    }


def clone_state(state: dict[str, Any]) -> dict[str, Any]:
    """Snapshot state prior to transactional mutation."""
    return {
        "version": state.get("version", 2),
        "requests": {k: dict(v) for k, v in state["requests"].items()},
        "records": {k: dict(v) for k, v in state["records"].items()},
        "commits": {k: dict(v) for k, v in state["commits"].items()},
    }


def _strip_transient(obj: Any) -> Any:
    """Strip internal underscore-prefixed helper keys before persisting."""
    if isinstance(obj, dict):
        return {k: _strip_transient(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, list):
        return [_strip_transient(x) for x in obj]
    return obj


class JsonStore:
    """Single-host JSON file store with atomic temp-file replacement."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return empty_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LedgerError(f"Failed to read ledger file: {exc}") from exc
        if not isinstance(data, dict):
            raise LedgerError("Corrupt ledger root: expected JSON object")
        for key in ("requests", "records", "commits"):
            if not isinstance(data.get(key), dict):
                raise LedgerError(f"Corrupt ledger: missing or invalid {key!r} mapping")
        data.setdefault("version", 2)
        return data

    def save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(_strip_transient(state), indent=2, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".ledger_", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except OSError as exc:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise LedgerError(f"Failed to persist ledger: {exc}") from exc
