"""In-memory commit and approval index for review_ledger_v2."""
from __future__ import annotations

from typing import Any

from models import LedgerError, normalize_sha


class CommitIndex:
    """Fast lookup index over commit SHAs, active requests, and latest approvals."""

    def __init__(self) -> None:
        self._commits: list[str] = []
        self._commit_set: set[str] = set()
        self._approved_cache: dict[str, dict[str, Any]] = {}

    def rebuild(self, state: dict[str, Any]) -> None:
        self._commits = []
        self._commit_set = set()
        self._approved_cache = {}

        for sha in state["commits"]:
            self.register_commit(sha)

        for rec in state["records"].values():
            sha = rec.get("commit_sha")
            if sha:
                self.register_commit(sha)
            if rec.get("status") == "Approved" and not rec.get("required_unverified"):
                self._approved_cache[sha] = rec

    def register_commit(self, commit_sha: str) -> None:
        if commit_sha not in self._commit_set:
            self._commit_set.add(commit_sha)
            self._commits.append(commit_sha)

    def resolve_commit_sha(self, commit_ref: str) -> str:
        """Resolve a full SHA or >=7-char prefix to a known commit SHA."""
        ref = normalize_sha(commit_ref)
        if ref in self._commit_set:
            return ref
        for sha in self._commits:
            if sha.startswith(ref):
                return sha
        raise LedgerError(f"Unknown commit reference: {commit_ref!r}")

    def on_request_created(self, commit_sha: str) -> None:
        self.register_commit(commit_sha)
        self._approved_cache.pop(commit_sha, None)

    def on_record_updated(self, commit_sha: str, rec: dict[str, Any]) -> None:
        self.register_commit(commit_sha)
        if rec.get("status") == "Approved" and not rec.get("required_unverified"):
            self._approved_cache[commit_sha] = rec
        else:
            self._approved_cache.pop(commit_sha, None)

    def on_escalated(self, commit_sha: str) -> None:
        self._approved_cache.pop(commit_sha, None)

    def get_cached_approval(self, commit_sha: str) -> dict[str, Any] | None:
        return self._approved_cache.get(commit_sha)
