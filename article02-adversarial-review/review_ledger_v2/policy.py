"""Policy evaluation for tiers, protected paths, escalation, and amend eligibility."""
from __future__ import annotations

from typing import Any, Iterable

from models import LedgerError, PROTECTED_PREFIXES, normalize_provider


def validate_tier(tier: Any) -> int:
    """Validate that tier is an integer in {0, 1, 2}."""
    if not isinstance(tier, int) or tier not in (0, 1, 2):
        raise LedgerError(f"Invalid tier: {tier!r}; expected integer 0, 1, or 2")
    return int(tier)


def is_protected_change(raw_paths: Iterable[str] | None) -> bool:
    """Return True if any changed path falls under a protected prefix."""
    if not raw_paths:
        return False
    for raw in raw_paths:
        cleaned = raw.strip().replace("\\", "/").lstrip("/")
        if cleaned.startswith(PROTECTED_PREFIXES):
            return True
    return False


def check_provider_policy(
    author_provider: str,
    reviewer_provider: str,
    tier: Any,
    independent_session: bool,
    protected: bool,
) -> dict[str, Any]:
    """Validate reviewer independence and tier policy, returning policy metadata."""
    t = validate_tier(tier)
    author = normalize_provider(author_provider)
    reviewer = normalize_provider(reviewer_provider)
    same_provider = author == reviewer

    if t == 2:
        if same_provider:
            raise LedgerError(
                f"Same-provider review ({reviewer}) is forbidden at tier=2; "
                "use another provider or explicit tier=1 fallback."
            )
        return {"tier": 2, "self_audit": False}

    if t == 1:
        if same_provider:
            if not isinstance(independent_session, bool) or not independent_session:
                raise LedgerError("tier=1 same-provider review requires independent_session=True")
            if protected:
                raise LedgerError("tier=1 same-provider fallback is forbidden for protected paths")
        return {"tier": 1, "self_audit": False}

    # t == 0
    return {"tier": 0, "self_audit": True}


def check_amend_eligibility(
    source_record: dict[str, Any] | None,
    reason: Any,
    verified_cmd_ok: Any,
) -> None:
    if source_record is None:
        raise LedgerError("Source commit has no recorded active review")
    if source_record.get("status") != "Approved" or source_record.get("required_unverified"):
        raise LedgerError("Source commit must be Approved with zero unresolved unverified items")
    if verified_cmd_ok is not True:
        raise LedgerError("amend requires verified_cmd_ok=True (strict boolean)")
    if not isinstance(reason, str) or not reason.strip():
        raise LedgerError("amend requires a non-empty reason")
    if source_record.get("self_audit") or source_record.get("tier") == 0:
        raise LedgerError("Cannot amend a tier=0 self-audit approval")
    if source_record.get("human_override"):
        raise LedgerError("Cannot amend a human_override approval")
    if source_record.get("_amend_depth", 0) >= 1:
        raise LedgerError("Chained amend is forbidden (max 1 amend per approved review)")
