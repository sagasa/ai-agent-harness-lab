Audit complete: the implementation fails seven spec clauses badly enough to be Blockers, with three further Majors. I edited no repo files; every counterexample below was executed from a scratch script outside the repo (`/tmp/audit_scratch/poc.py`), and the existing 20 tests still pass.

Conventions: `L` is a fresh `ReviewLedger(path)`; `A`, `B`, `C`, `D` are distinct 40-hex SHAs; "reload" means constructing a new `ReviewLedger(path)`.

## Blockers

**B1. `check_push` honours historical, non-active approvals after reload and after any rolled-back operation (§6)**
- Evidence: `index.py:25-30` — `rebuild` caches every `Approved` record without checking it is the commit's `active_request_id`, and never evicts. `ledger.py:402-407` — `check_push` trusts that cache, while `check_merge` (`ledger.py:387-393`) reads the active record.
- `rebuild` runs on load (`ledger.py:29`) and in every `except` rollback path (e.g. `ledger.py:87`, `182`, `219`, `223`).
- Counterexample (reload):
  ```python
  L.create_request("r1", A, "claude"); L.record_review("r1", "codex", "Approved")
  L.create_request("r2", A, "claude"); L.record_review("r2", "codex", "NeedsRevision")
  R = ReviewLedger(path)
  R.check_merge(A)  # (False, 'Active review r2 is NeedsRevision')
  R.check_push(A)   # (True,  'Push allowed by r1')
  ```
- Counterexample (in memory, no reload): same setup, then any failing call such as `L.create_request("r2", B, "claude")` (duplicate id). Afterwards `L.check_push(A)` flips from `False` to `(True, 'Push allowed by r1')`.

**B2. Ambiguous short-SHA prefix resolves to the first match instead of raising (§6)**
- Evidence: `index.py:42-44` returns the first `startswith` hit; there is no ambiguity check.
- Affects `check_merge`, `check_push`, `resolve_escalation` (`ledger.py:278`) and `amend` (`ledger.py:322`).
- Counterexample:
  ```python
  X1 = "abcdef1" + "0"*32 + "1"; X2 = "abcdef1fff" + "0"*29 + "2"
  L.create_request("r1", X1, "claude"); L.record_review("r1", "codex", "Approved")
  L.create_request("r2", X2, "claude"); L.record_review("r2", "codex", "NeedsRevision")
  L.check_merge("abcdef1")  # (True, 'Merge allowed by r1')
  L.check_push("abcdef1")   # (True, 'Push allowed by r1')
  ```
- Both gates pass although `X2` is rejected; the spec requires `LedgerError`.

**B3. Protected-path detection runs on raw paths, so tier-1 same-provider review of protected paths is accepted (§2)**
- Evidence: `ledger.py:56` computes `protected` from the raw input via `policy.py:21-22`, which only strips leading `/` and does not resolve `.` or `..`. The normalized form (`models.py:38`) is stored separately at `ledger.py:57` and never used for the decision; `ledger.py:121` trusts the stored flag.
- Counterexample:
  ```python
  L.create_request("r1", A, "claude", changed_paths=["src/../security/policy.py"])
  # stored: changed_paths=['security/policy.py'], protected=False
  L.record_review("r1", "claude", "Approved", tier=1)   # accepted
  L.check_merge(A), L.check_push(A)                     # both True
  ```
- Also reproduced with `"./security/policy.py"` and `"/./auth/login.py"`.

**B4. Chained amend is allowed after reload (§4.4)**
- Evidence: the only chain guard is `_amend_depth` (`policy.py:77`, set at `ledger.py:365`). `storage.py:35` strips every underscore-prefixed key on save, so the field never reaches disk and defaults to `0` on reload.
- Counterexample:
  ```python
  L.create_request("r1", A, "claude"); L.record_review("r1", "codex", "Approved")
  L.amend(A, B, "typo", True)
  L.amend(B, C, "again", True)                    # LedgerError in memory (correct)
  ReviewLedger(path).amend(B, C, "again", True)   # succeeds
  ReviewLedger(path).amend(C, D, "again", True)   # succeeds; D passes both gates
  ```
- The chain is unbounded across reloads.

**B5. `record_batch` rollback is shallow, so nested mutations survive a failed batch (§5)**
- Evidence: `storage.py:22-29` copies each record/commit dict one level deep, so the snapshot shares `required_unverified`, `resolved_unverified` and `history` lists with live state. `ledger.py:235-236` mutates those lists in place.
- Counterexample:
  ```python
  L.create_request("r1", A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1", "U2"])
  L.record_batch([
    {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "fake"},
    {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
  ])  # LedgerError
  # in memory: required_unverified == ['U2'], resolved_unverified == [{'item_id':'U1','evidence':'fake'}]
  L.resolve_unverified("r1", "U2", "real")   # -> Approved; both gates True
  ```
- The next successful save writes the "rolled-back" U1 evidence to disk, and the approval survives reload.
- With a single item `["U1"]`, the same failed batch leaves the review permanently stuck: `PendingUnverified` with an empty item list, and `U1` can no longer be resolved.
- Same root cause on save failure: `history.append` at `ledger.py:81` and `ledger.py:371` leaks (with `os.replace` forced to fail, `history == ['r1', 'r2']` while `r2` does not exist).

**B6. `resolve_unverified` accepts non-active reviews and escalated commits (§6)**
- Evidence: `ledger.py:226-241` has no `active_request_id` check and no `escalated` check. `ledger.py:240` then pushes the stale record into the push cache.
- Counterexample (non-active):
  ```python
  L.create_request("r1", A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  L.create_request("r2", A, "claude")        # r2 is now active and Pending
  L.resolve_unverified("r1", "U1", "ev")     # accepted, r1 -> Approved
  L.check_merge(A)  # (False, 'Active review request is Pending')
  L.check_push(A)   # (True,  'Push allowed by r1')
  ```
- Counterexample (escalated): after `record_review(..., required_unverified=["U1"])` and `L.escalate("r1", "dispute")`, `L.resolve_unverified("r1", "U1", "ev")` succeeds and clears the item instead of raising.

**B7. Recording `PendingUnverified` after `reopen_once` clears the reopen restriction and resets `revision_rounds` (§3)**
- Evidence: `ledger.py:150-152` — every non-`NeedsRevision` status, including `PendingUnverified`, sets `revision_rounds = 0` and `reopen_pending = False`.
- Counterexample:
  ```python
  L.create_request("r1", A, "claude"); L.record_review("r1", "codex", "NeedsRevision")
  L.create_request("r2", A, "claude"); L.record_review("r2", "codex", "NeedsRevision")  # escalated
  L.resolve_escalation(A, "reopen_once", "one more")
  L.create_request("r3", A, "claude")
  L.record_review("r3", "codex", "Approved", required_unverified=["U1"])  # rounds=0, reopen_pending=False
  L.create_request("r4", A, "claude"); L.record_review("r4", "codex", "NeedsRevision")  # not escalated
  L.create_request("r5", A, "claude"); L.record_review("r5", "codex", "NeedsRevision")  # escalates only now
  ```
- This grants exactly the two fresh rejection rounds the spec forbids.

## Majors

**M1. Boolean `tier` is accepted (§2)**
- Evidence: `policy.py:11` — `isinstance(True, int)` is true and `True in (0, 1, 2)` is true.
- Counterexample: `L.record_review("r1", "claude", "Approved", tier=True)` is accepted as tier 1 for a same-provider review and passes both gates. `tier=False` is accepted as tier 0 with `self_audit=True`.

**M2. Bare `str` for `required_unverified` is split into characters (§6)**
- Evidence: `models.py:50-63` has no `str` guard and no list/tuple check (unlike `normalize_changed_paths` at `models.py:45`).
- Counterexample: `L.record_review("r1", "codex", "Approved", required_unverified="U12")` returns `required_unverified == ['U', '1', '2']` instead of raising.
- Related: a dict, set or generator is also accepted, and `required_unverified=5` raises `TypeError` rather than `LedgerError`.

**M3. Review IDs starting with `_` are silently dropped on persist, losing state on reload (§1)**
- Evidence: `storage.py:35` filters underscore-prefixed keys at every dict level, including the `requests` and `records` maps keyed by user-supplied `review_id`. `validate_non_empty_str` allows such IDs.
- Counterexample:
  ```python
  L.create_request("_r1", A, "claude"); L.record_review("_r1", "codex", "Approved")  # both gates True
  R = ReviewLedger(path)          # requests == {}, records == {}, commits[A].active_request_id == "_r1"
  R.check_merge(A)                # (False, 'Active review request is Pending')
  R.create_request("r2", A, "claude")   # raw KeyError: '_r1' at ledger.py:68
  ```
- The approval is lost and the commit can take no new request.

## Minors

- **Non-`LedgerError` exceptions (§1).**
  - `changed_paths=[None]` raises `AttributeError`, because `policy.py:21` runs before validation at `ledger.py:56-57`.
  - `changed_paths=5` raises `TypeError` (`ledger.py:55`).
  - `verdict=[]` raises `TypeError: unhashable` (`ledger.py:100`).
  - By inspection, not executed: `storage.py:63-65` (`mkdir`, `mkstemp`) sit outside the `try`, so an unwritable parent directory would raise a raw `OSError`.
- **`allow_tier0` is truthiness-based** (`ledger.py:405`): `check_push(A, allow_tier0="no")` permits a tier-0 push.
- **Commit SHA length is unchecked on write paths** (`models.py:28` via `ledger.py:52`, `323`): `create_request("r1", "abcdef1", ...)` registers a 7-character "commit", and a 50-hex string is also accepted.
- **`JsonStore.load` validates only the top-level shape** (`storage.py:56-58`) and ignores `version`; malformed entries surface later as raw `KeyError`.
- **`record_batch` relabels any internal `KeyError` as "Missing batch field"** (`ledger.py:217-220`), which would mask state-corruption errors such as M3.
- **`test_ledger.py` covers none of the failing clauses.** It has no test for:
  - reload of a superseded approval, or chained amend after reload (only `test_reload_preserves_approval`, lines 177-182; the amend and gate tests at 78 and 134 are in-memory only);
  - ambiguous prefixes, or non-canonical protected paths (line 50 uses only a canonical path);
  - boolean tier, or bare-string `required_unverified`;
  - `resolve` ops inside a failed batch (line 161 covers only new-record rollback);
  - stale or escalated `resolve_unverified`, or `PendingUnverified` after reopen (line 104 covers only immediate rejection).

## Required-Unverified

The behaviour in each item is confirmed by execution; whether it is a violation depends on spec intent that the text does not settle.

- **Fan-out amend.** `amend(A, B)` followed by `amend(A, C)` both succeed in memory. §4.4 says "at most 1 amend per approved review" but its only mandated failure is the chained case, and the parenthetical `amend_depth <= 1` reads as a depth limit.
- **Amend out of an escalated commit.** With `r1` (`NeedsRevision`, superseded) and `r2` (active, `Approved`) on `A`, `escalate("r1", ...)` blocks both gates on `A`, yet `amend(A, B, "typo", True)` succeeds and `B` passes both gates. `ledger.py:327-330` never checks `old_cstate["escalated"]`. §4 lists no escalation precondition and §3 only forbids `create_request`.
- **Amend onto a commit with its own review state.** If `B` has an active `NeedsRevision` review, `amend(A, B, ...)` overwrites `active_request_id`, resets `revision_rounds` to 0 (`ledger.py:369-370`), and `B` passes both gates. The spec does not say whether `new_commit_sha` must be unreviewed.
- **`escalate` with a non-active `review_id`.** It is accepted and overwrites that historical request/record status (`ledger.py:266-268`). §3 does not require the id to be active.
- **Clean `Approved` after `reopen_once`.** It also clears the reopen restriction (`ledger.py:150-152`). §3 names only `PendingUnverified`; whether a clean approval legitimately ends the reopen window is unspecified.
- **Escalation dead end.** `escalate` on a `Pending` request, then `reopen_once`, then `escalate` again leaves the commit unrecoverable: `accept_current` fails (no record), a second `reopen_once` fails, and `record_review` and `create_request` both fail. The spec defines no exit for this state.

## Notes

- Nothing under §7 is flagged: no findings on multi-process locking, storage backend, or signing/tamper-proofing. Stale state between two live `ReviewLedger` instances falls under the concurrency non-goal.
- `SPEC.md` is titled "v2" while §7 scopes "v1"; worth reconciling but not a code defect.
- Protected-prefix matching is case-sensitive (`Security/x` is unprotected) and `../security/x` normalizes to an unprotected path. Both are consistent with the literal spec text.
- Gates raise `LedgerError` for an unknown commit rather than returning `(False, ...)`; the spec is silent.
- Three root causes account for most Blockers: the push cache is not keyed to the active request (B1, B6), `clone_state` is shallow (B5), and policy state is hidden from persistence by the underscore filter (B4, M3).

Verdict: NEEDS_REVISION
