# Review State Machine Specification (v2)

Implement `state_machine.py` (Python 3 standard library only) and `test_state_machine.py` (`unittest`) in the current directory.

## 1. Core Model & Persistence
- Class `ReviewStateMachine(path: Path | str)` persists state as JSON to `path` (single-host local file) using atomic write-and-replace, and loads existing state from `path` on initialization if the file already exists.
- Class `StateError(ValueError)` MUST be raised on every invariant violation, invalid argument, or gate failure described below.

## 2. Provider Normalization & Tiers
- Provider identifiers (`author_provider`, `reviewer_provider`) MUST be strings normalized via `.strip().lower()`. Non-strings or empty strings after stripping MUST raise `StateError`.
- `tier` MUST be an exact integer (`isinstance(tier, int) and not isinstance(tier, bool)`) in `{0, 1, 2}`; any other value (including booleans) MUST raise `StateError`.
- `create_request(review_id, commit_sha, author_provider)` creates a `Pending` request for `commit_sha`:
  - `review_id` and `commit_sha` MUST be non-empty strings after stripping; otherwise raise `StateError`.
  - If `commit_sha` already has an active request (of any non-escalated status: `Pending`, `Approved`, `NeedsRevision`, or `PendingUnverified`), mark that previous active request `Superseded` and set the new `Pending` request active.
  - Duplicate `review_id` MUST raise `StateError`.
- `record_review(review_id, reviewer_provider, verdict, required_unverified=None, tier=2, independent_session=True)`:
  - Valid `verdict`: `"Approved"`, `"NeedsRevision"`, `"PendingUnverified"`. Any other value MUST raise `StateError`.
  - `required_unverified` MUST be `None` or a `list`/`tuple` of non-empty strings (passing a bare `str` or empty/whitespace element MUST raise `StateError`, never split characters).
  - Reject stale/superseded `review_id` (must equal the commit's current active request) and reject recording the same `review_id` twice by raising `StateError`.
  - `tier=2` (default): requires normalized `author_provider != reviewer_provider`; otherwise raise `StateError`.
  - `tier=1`: allows `author_provider == reviewer_provider` ONLY when `independent_session is True` (strict boolean; non-bool truthy values such as `1` MUST raise `StateError`); otherwise raise `StateError`.
  - `tier=0`: self-audit allowed (`author_provider == reviewer_provider`), sets `self_audit=True`.
  - If `verdict == "Approved"` and `required_unverified` is non-empty, effective status MUST become `"PendingUnverified"`.

## 3. Escalation & Single Reopen Rule
- Track consecutive `NeedsRevision` rounds per `commit_sha` (`revision_rounds`).
- When a `commit_sha` reaches `revision_rounds >= 2`, OR when `escalate(review_id, reason)` is called on the commit's active review with a non-empty `reason.strip()`, the commit enters `EscalationRequired`. Calling `escalate` with an unknown/inactive `review_id` or empty `reason` MUST raise `StateError`.
- While in `EscalationRequired`, `create_request` for that `commit_sha` MUST raise `StateError`.
- `resolve_escalation(commit_sha, decision, note)`:
  - Requires `commit_sha` to currently be in `EscalationRequired` and `note` to be a non-empty string after stripping; otherwise raise `StateError`.
  - `decision == "accept_current"`: clears `EscalationRequired` and sets `human_override=True` on the active review; if unresolved `required_unverified` items remain, effective status becomes `"PendingUnverified"`, otherwise `"Approved"`.
  - `decision == "reopen_once"`: clears `EscalationRequired` for **one** reopened review cycle: the commit may create a new request and receive `PendingUnverified`, and a `PendingUnverified` request may be superseded by another request during that reopened cycle without clearing the single-reopen restriction or resetting `revision_rounds` to `0`. Recording `NeedsRevision` on any review during that reopened cycle MUST immediately re-enter `EscalationRequired` (even when prior `revision_rounds` was `0`, such as after manual `escalate()`, and even after reloading `ReviewStateMachine(path)` from disk). Only reaching `Approved` with zero unresolved `required_unverified` items clears the reopened restriction.
  - Any other `decision` MUST raise `StateError`.

## 4. Amend Rules
- `amend(old_commit_sha, new_commit_sha, reason, verified_cmd_ok: bool)`:
  - Carries an existing `Approved` review from `old_commit_sha` to `new_commit_sha` ONLY IF:
    1. `old_commit_sha` is currently `Approved` (not `EscalationRequired`) with zero unresolved `required_unverified` items.
    2. `verified_cmd_ok is True` (strict boolean check; non-bool truthy values such as `1` or `"true"` MUST raise `StateError`) and `reason` is a non-empty string after stripping.
    3. `new_commit_sha` is a non-empty string distinct from `old_commit_sha` and does not already have an active review.
    4. The source review is NOT `tier=0` (`self_audit=False`) and NOT `human_override=True`.
    5. At most **1** amend per approved review (`amend_depth <= 1`): attempting to amend `new_commit_sha` a second time (chaining amends) MUST raise `StateError`, **even after reloading `ReviewStateMachine(path)` from disk**.
  - On any failure, raise `StateError`.

## 5. Atomic Batch Recording
- `record_batch(items: list[dict])` accepts a list of dicts, each containing required keys `"review_id"`, `"reviewer_provider"`, `"verdict"`, and optional keys `"required_unverified"` (default `None`), `"tier"` (default `2`), `"independent_session"` (default `True`).
- Execution MUST be atomic: if any item fails validation (including duplicate `review_id`, stale request, or invalid arguments within the same batch), raise `StateError` and ensure NEITHER disk state NOR in-memory state reflects any partial mutation (verified both in-memory and after reloading from disk).

## 6. Unverified Resolution & Symmetric Gates
- `resolve_unverified(review_id, item_id, evidence)`:
  - MUST raise `StateError` if `review_id` is unknown or not the commit's active review, if the commit is in `EscalationRequired`, if `item_id` is not currently unresolved on that review, or if `evidence` is not a non-empty string after stripping.
  - Removes `item_id`; when the last unresolved item is cleared on an active `PendingUnverified` review, status transitions to `"Approved"`.
- `check_merge(commit_sha)` and `check_push(commit_sha, allow_tier0=False)`:
  - Both MUST return `True` when the commit passes, and **MUST raise `StateError`** on any rejection (unknown commit, `Pending`, `NeedsRevision`, `PendingUnverified`, `EscalationRequired`, or unresolved `required_unverified`).
  - Both MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**.
  - `check_push` MUST additionally raise `StateError` on `tier=0` (`self_audit=True`) approvals unless `allow_tier0 is True` (strict boolean; non-bool truthy values such as `"false"` or `1` MUST NOT bypass the restriction), **both in memory and after reloading from disk**.

## 7. Explicit Non-Goals (v2)
The following are explicitly **out of scope** and MUST NOT be flagged as Blockers or Majors:
- Distributed/multi-host or multi-process concurrent file locking, SQLite/Postgres storage, cryptographic signatures, and multi-user RBAC/OAuth.
