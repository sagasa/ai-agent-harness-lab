# Review Ledger v2 Specification

## 1. Purpose & Persistence
`review_ledger_v2` tracks independent code-review approvals for Git commits in a single-developer local repository and enforces symmetric `check_merge` and `check_push` gates.
- `ReviewLedger(path: Path)` persists state to a single local JSON file using atomic write-and-replace.
- Every invariant violation MUST raise `LedgerError(ValueError)`.

## 2. Provider Normalization, Protected Paths & Tiers
- Provider identifiers (`author_provider`, `reviewer_provider`) are normalized via `.strip().lower()`. Empty strings after stripping MUST raise `LedgerError`.
- `tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`).
- `create_request(review_id, commit_sha, author_provider, changed_paths=None)` registers a `Pending` review request:
  - Duplicate `review_id` MUST raise `LedgerError`.
  - If `commit_sha` already has an active `Pending` request, that old request becomes `Superseded`.
  - Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`.
- `record_review(review_id, reviewer_provider, verdict, required_unverified=None, tier=2, independent_session=True)`:
  - Valid verdicts: `"Approved"`, `"NeedsRevision"`, `"PendingUnverified"`.
  - Stale/superseded `review_id` (not equal to the commit's active request) and duplicate recording on the same `review_id` MUST raise `LedgerError`.
  - `tier=2` (default): requires normalized `author_provider != reviewer_provider`.
  - `tier=1`: allows same-provider review ONLY when `independent_session is True` AND the request touches **no** protected paths. If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected.
  - `tier=0`: self-audit allowed, sets `self_audit=True`, and is blocked by `check_push` unless `allow_tier0=True`.
  - If `verdict == "Approved"` and `required_unverified` is non-empty, effective status becomes `"PendingUnverified"`.

## 3. Escalation & Single Reopen Rule
- Track consecutive `NeedsRevision` rounds per commit (`revision_rounds`).
- Reaching `revision_rounds >= 2` or calling `escalate(review_id, reason)` with non-empty `reason` puts the commit into `EscalationRequired`.
- While `EscalationRequired`, `create_request` for that commit MUST raise `LedgerError`.
- `resolve_escalation(commit_sha, decision, note)`:
  - `decision == "accept_current"`: marks the active review `Approved` (or `PendingUnverified` if unresolved items remain) with `human_override=True`.
  - `decision == "reopen_once"`: allows **at most one** additional review round before re-escalation. Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected.

## 4. Amend Rules
- `amend(old_commit_sha, new_commit_sha, reason, verified_cmd_ok)`:
  - Carries an existing `Approved` review from `old_commit_sha` to `new_commit_sha` ONLY IF:
    1. `old_commit_sha`'s active review is `Approved` with zero unresolved `required_unverified` items.
    2. `verified_cmd_ok is True` (strict boolean; non-bool truthy values MUST fail) and `reason.strip()` is non-empty.
    3. The source review is NOT `self_audit=True` and NOT `human_override=True`.
    4. At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**.

## 5. Atomic Batch Recording
- `record_batch(items: list[dict])` MUST be atomic: if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.

## 6. Unverified Resolution, Short-SHA Lookup & Symmetric Gates
- `required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters).
- `resolve_unverified(review_id, item_id, evidence)`:
  - MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`.
  - MUST reject empty/whitespace `evidence`.
  - When the last unresolved item is cleared on an active `PendingUnverified` review, status transitions to `Approved`.
- `check_merge(commit_ref)` and `check_push(commit_ref, allow_tier0=False)`:
  - Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars). If a prefix matches more than one known commit, MUST raise `LedgerError`.
  - Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**.
  - `check_push` additionally rejects `self_audit=True` approvals unless `allow_tier0=True`.

## 7. Explicit Non-Goals (v1)
The following are explicitly **out of scope for v1** and must NOT be filed as Blockers or Majors:
- Distributed / cross-host or multi-process concurrent file locking (v1 assumes single-developer sequential CLI invocations on one host).
- SQLite / Postgres or remote database backends (local JSON file storage is intentional for v1).
- Cryptographic signing of ledger files / reports, tamper-proof audit logs, or multi-user RBAC / OAuth.
