I ran every counterexample below against the code in a scratch directory outside the repo (`/tmp/audchk`); no repo files were changed. All of them reproduce, except the one listed under Required-Unverified.

## Blockers

**B1. `check_push` approves on a superseded approval after reload (§6 "only the current active review, both in memory and after reload")**
- `index.py:25-30`: `rebuild()` caches *every* record with `status == "Approved"` for its SHA, whether or not it is the active request. `ledger.py:402` (`check_push`) reads that cache instead of `active_request_id`. `check_merge` (`ledger.py:387-391`) does check the active review, so the two gates disagree.
- Counterexample: `create_request r1 A` → `record Approved` → `create_request r2 A` → `ReviewLedger(path)` → `check_merge(A) = (False, Pending)`, `check_push(A) = (True, "Push allowed by r1")`.

**B2. `resolve_unverified` accepts superseded or escalated reviews and opens the push gate (§6)**
- `ledger.py:226-241` never checks `active_request_id` or `escalated`. It sets the stale record to `Approved` and calls `index.on_record_updated(sha, rec)`, which puts the stale record in the push cache.
- Counterexample (in memory, no reload): r1 `Approved` with `["u"]` → `create_request r2 A` → `resolve_unverified("r1","u","ev")` succeeds and returns `Approved` → `check_push(A) = (True, "by r1")` while `check_merge(A) = False`.
- Escalated case: after `escalate("r1", ...)`, `resolve_unverified` still succeeds. The required rejection is missing.

**B3. Chained amend is allowed after reload (§4.4)**
- `storage.py:32-38`: `_strip_transient` drops keys that start with `_`, so `_amend_depth` (`ledger.py:140, 365`) is never written to disk. After reload, `policy.py:77` reads the default `0`.
- Counterexample: `amend(A,B)` → `ReviewLedger(path)` → `amend(B,C)` succeeds (`r1@amend:bbbb…@amend:cccc…`).

**B4. `record_batch` rollback leaves partial changes in memory (§5)**
- `storage.py:22-29`: `clone_state` only copies the top level of each record. The nested lists (`required_unverified`, `resolved_unverified`, `history`) are shared with the snapshot. `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
- Counterexample: r1 `Approved` with `["u","v"]` → `record_batch([resolve r1/u, record unknown "zz"])` raises → in memory r1 still shows `required_unverified == ["v"]` and `resolved_unverified == [{u}]`. The next successful save writes this corrupted state to disk.
- `create_request` has the same problem: `history.append` (`ledger.py:81`) survives a failed save.

**B5. Protected-path check skips normalization, so tier=1 same-provider review gets through on protected paths (§2)**
- `policy.py:16-24` runs on the raw paths with only `strip`/`lstrip("/")`. It does not resolve `.`/`..` or strip `./`. The normalized `norm_paths` are stored but never checked.
- Counterexamples: `changed_paths=["./security/k"]` or `["docs/../auth/k"]`, then `record_review(..., "x", "Approved", tier=1)` with the same provider is accepted.

**B6. A `PendingUnverified` verdict resets the reopen restriction (§3, stated explicitly)**
- `ledger.py:150-152`: any status other than `NeedsRevision`, including `PendingUnverified`, sets `revision_rounds = 0` and `reopen_pending = False`.
- Counterexample: 2× `NeedsRevision` → `reopen_once` → r3 `PendingUnverified` → r4 (supersedes r3) `NeedsRevision` → `escalated == False`. That grants fresh rejection rounds, which §3 forbids.

## Majors

**M1. Ambiguous short-SHA prefix is not rejected (§6)**
- `index.py:42-45` returns the first match.
- Counterexample: commits `abcdef1000…` and `abcdef1111…`, then `check_merge("abcdef1")` returns a result instead of raising `LedgerError`. The same function is used by `amend` and `resolve_escalation`, so they can silently act on the wrong commit.

**M2. Boolean tier is accepted (§2)**
- `policy.py:11`: `isinstance(True, int)` is true, so `tier=True` is stored as tier 1.

**M3. A bare `str` for `required_unverified` is split into characters (§6)**
- `models.py:50-63` has no `isinstance(items, str)` guard. `"abc"` becomes `["a","b","c"]`.

**M4. Non-`LedgerError` exceptions leak out (§1 "every invariant violation MUST raise LedgerError")**
- `create_request(..., changed_paths=5)` raises `TypeError` (`ledger.py:55`).
- The same happens for a non-iterable `required_unverified`, and for a non-str path inside `is_protected_change`, where `raw.strip()` raises `AttributeError` before normalization runs.

## Minors

- **m1.** `escalate` (`ledger.py:254-275`) accepts a stale or superseded `review_id`, overwrites that historical record's status, and escalates the commit.
- **m2.** `amend` (`ledger.py:369`) overwrites the target commit's `active_request_id` without marking an existing `Pending` request there as `Superseded`. It also leaves the target's `reopen_pending` and `reopened_once` flags as they were.
- **m3.** The `independent_session` check (`policy.py:51`) is correctly strict. But the `tier` stored on amended records copies the source, while `self_audit` is hard-coded to `False` (`ledger.py:358`). This is harmless only because tier-0 sources are rejected first.
- **m4.** Test gaps in `test_ledger.py`. None of these are tested: reload of the amend-chain block, gate symmetry after reload with a superseded approval, an ambiguous prefix, rollback of nested state in a batch, bool tier, a bare-str `required_unverified`, normalized protected paths, or the reopen + `PendingUnverified` path. These gaps are why B1–B6 went unnoticed.

## Required-Unverified

- What `normalize_path` should do with `..` segments that climb above the repo root (for example `../security/x`, which `normpath` leaves as is). The spec doesn't say whether these should be rejected or treated as protected.
- Whether disk state stays consistent if `os.replace` succeeds but a later index update raises. I found no failing path for this; it is unproven either way.

## Notes

- Multi-process locking, a database backend, and signing or tamper-proofing are Non-Goals in §7 and were not assessed.
- `check_merge` is correct both in memory and after reload; only `check_push` relies on the index cache. Removing the cache and reusing `check_merge`'s active-record logic in `check_push` would fix B1 and the gate-opening part of B2.

Verdict: NEEDS_REVISION
