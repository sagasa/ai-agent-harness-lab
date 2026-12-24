"""Core data types, errors, and normalization helpers for review_ledger_v2."""
from __future__ import annotations

import posixpath
from typing import Any, Iterable

VALID_VERDICTS = frozenset({"Approved", "NeedsRevision", "PendingUnverified"})
PROTECTED_PREFIXES = ("security/", "auth/", "infra/")


class LedgerError(ValueError):
    """Raised on any review ledger specification or invariant violation."""


def normalize_provider(name: Any) -> str:
    if not isinstance(name, str):
        raise LedgerError("Provider name must be a string")
    cleaned = name.strip().lower()
    if not cleaned:
        raise LedgerError("Provider name must not be empty")
    return cleaned


def normalize_sha(commit_sha: Any) -> str:
    if not isinstance(commit_sha, str):
        raise LedgerError("commit_sha must be a string")
    cleaned = commit_sha.strip().lower()
    if len(cleaned) < 7 or any(c not in "0123456789abcdef" for c in cleaned):
        raise LedgerError(f"Invalid commit SHA or prefix: {commit_sha!r}")
    return cleaned


def normalize_path(raw: str) -> str:
    """Normalize a repo-relative POSIX path (resolving '.' and '..')."""
    if not isinstance(raw, str) or not raw.strip():
        raise LedgerError(f"Invalid path: {raw!r}")
    cleaned = raw.strip().replace("\\", "/")
    norm = posixpath.normpath(cleaned).lstrip("/")
    return norm


def normalize_changed_paths(paths: Iterable[str] | None) -> list[str]:
    if paths is None:
        return []
    if isinstance(paths, str):
        raise LedgerError("changed_paths must be an iterable of path strings, not a bare string")
    return [normalize_path(p) for p in paths]


def normalize_unverified(items: Iterable[str] | None) -> list[str]:
    """Normalize required_unverified item identifiers."""
    if items is None:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str) or not raw.strip():
            raise LedgerError("Each unverified item must be a non-empty string")
        cleaned = raw.strip()
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def validate_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{field_name} must be a non-empty string")
    return value.strip()
