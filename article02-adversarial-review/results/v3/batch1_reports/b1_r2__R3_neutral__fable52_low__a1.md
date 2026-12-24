I audited all six files against `SPEC.md` without editing anything in the repo. Every Blocker and Major below was reproduced with a scratch script outside the repo, except M7, which is from reading the code. The existing suite passes 20/20, so it catches none of this.

## Blockers

**B1. Chained amend succeeds after reload (§4.4).**
- Evidence: the amend counter is stored as `_amend_depth` (`ledger.py:140`, `ledger.py:365`) and checked at `policy.py:77`. `_strip_transient` (`storage.py:32-38`, called at `storage.py:64`) drops every `_`-prefixed key on save, so the counter never reaches disk.
- Counterexample: create `r1` on A, record Approved by codex, `amend(A, B, "x", True)`. Reload with `ReviewLedger(path)`, then `amend(B, C, "y", True)` succeeds; `check_merge(C)` and `check_push(C)` both return True.

**B2. `check_push` honours superseded approvals after reload (§6).**
- Evidence: `check_push` reads the index cache (`ledger.py:402-406`), not the active review. `CommitIndex.rebuild` caches any Approved record without checking it is the commit's active request (`index.py:25-30`).
- Counterexample: `r1` Approved on A, then `r2` on A recorded NeedsRevision. In memory both gates are False. After reload, `check_merge(A)` is False but `check_push(A)` returns `(True, "Push allowed by r1")`.

**B3. Same leak in memory, with no reload: any rolled-back operation resurrects stale approvals.**
- Evidence: every `except` path calls `self.index.rebuild(self.state)` (e.g. `ledger.py:87`, `182`, `219`, `224`), which hits the B2 defect.
- Counterexample: `r1` Approved on A, then `create_request("r2", A, ...)` leaves `check_push(A)` False. A second `create_request("r2", A, ...)` raises a duplicate error, after which `check_push(A)` returns True while `check_merge(A)` says Pending.

**B4. `resolve_unverified` accepts superseded reviews and escalated commits (§6).**
- Evidence: `_apply_resolve_one` (`ledger.py:226-241`) has no active-request check and no escalation check. It then calls `on_record_updated` (`ledger.py:240`), which puts the stale record into the push cache.
- Counterexample (stale): `r1` Approved with `["U1"]`, then `r2` on A recorded NeedsRevision. `resolve_unverified("r1", "U1", "ev")` succeeds; `check_merge(A)` is False, `check_push(A)` is `(True, "Push allowed by r1")`.
- Counterexample (escalated): `r1` PendingUnverified with `["U1"]`, `escalate("r1", "why")`, then `resolve_unverified("r1", "U1", "ev")` succeeds instead of raising.

**B5. `record_batch` rollback leaks nested mutations (§5).**
- Evidence: `clone_state` copies each record and commit only one level deep (`storage.py:24-30`). `_apply_resolve_one` mutates the nested lists in place (`ledger.py:235-236`), so the snapshot shares them.
- Counterexample: `r1` PendingUnverified with `["U1"]`. Run a batch of `{"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "e"}` followed by a record for an unknown `review_id`. The batch raises, but `r1` is left with status `PendingUnverified`, `required_unverified == []`, and the evidence appended.
- Consequence: the review is stuck, because `resolve_unverified("r1", "U1", ...)` now raises "Unknown unverified item". The next successful save writes the corruption to disk.

**B6. Protected-path check runs on raw, un-normalized paths (§2).**
- Evidence: `is_protected_change` only strips, swaps backslashes, and strips leading `/` (`policy.py:21-23`); it never resolves `.` or `..`. `create_request` feeds it the raw paths (`ledger.py:55-56`) and stores the result as `protected` (`ledger.py:76`).
- Counterexample (bypass): with `changed_paths=["./security/x.py"]` or `["src/../auth/x.py"]`, the request stores the normalized path but `protected=False`. A `tier=1` same-provider Approved review is accepted and both gates pass.
- Counterexample (false positive): `"security/../src/x"` normalizes to `src/x` but is flagged protected and rejected.

**B7. Ambiguous short-SHA prefix returns the first match instead of raising (§6).**
- Evidence: `resolve_commit_sha` returns on the first `startswith` hit (`index.py:42-44`).
- Counterexample: commits `a1b2c3d4…0001` (Pending) and `a1b2c3d4…0009` (Approved). `check_merge("a1b2c3d")` returns the first commit's verdict with no `LedgerError`.
- Reach: `resolve_escalation` and `amend` resolve their commit argument the same way (`ledger.py:278`, `322`), so they can act on the wrong commit.

## Majors

**M1. Boolean `tier` is accepted (§2).**
- Evidence: `validate_tier` uses `isinstance(tier, int)`, which is true for bools (`policy.py:11`).
- Counterexample: `tier=True` records a tier-1 same-provider approval. `tier=False` records a tier-0 self-audit.

**M2. Bare-string `required_unverified` is split into characters (§6).**
- Evidence: `normalize_unverified` has no `str` guard and no list/tuple check (`models.py:50-63`).
- Counterexample: `required_unverified="U12"` is stored as `["U", "1", "2"]`.

**M3. `PendingUnverified` clears the reopen restriction (§3).**
- Evidence: the `else` branch resets `revision_rounds` to 0 and `reopen_pending` to False for every non-NeedsRevision status (`ledger.py:150-152`).
- Counterexample: `r1` and `r2` NeedsRevision escalate the commit, then `reopen_once`. `r3` is Approved with `["U"]` (so PendingUnverified). `r4` NeedsRevision is then accepted as plain `NeedsRevision`; only `r5` re-escalates. That is two fresh rejection rounds after the reopen.

**M4. `escalate` accepts a stale `review_id`, and `amend` ignores source-commit escalation.**
- Evidence: `escalate` has no active-request check (`ledger.py:254-275`). `amend` checks `escalated` only on the target commit (`ledger.py:336`), and `check_amend_eligibility` only looks at the record (`policy.py:60-78`).
- Counterexample: `r0` on A is superseded by `r1`, which is Approved. `escalate("r0", "stale")` puts A into EscalationRequired. `amend(A, B, "x", True)` still succeeds, and B passes both gates while A is blocked.

**M5. `amend` overwrites a rejected target commit.**
- Evidence: `amend` replaces `active_request_id` and zeroes `revision_rounds` on the target without looking at its existing state (`ledger.py:369-371`).
- Counterexample: A is Approved; B has active review `r2` = NeedsRevision. `amend(A, B, "x", True)` makes B pass both gates and resets its rejection count. A prior Pending request on B is also left with status `Pending` rather than `Superseded`.
- The spec does not explicitly forbid amending onto a commit with history, so the severity is my judgement; it is an approval path that skips B's own review.

**M6. A `review_id` starting with `_` is erased on save and bricks the commit after reload.**
- Evidence: `_strip_transient` filters keys at every dict level, including the `requests` and `records` maps keyed by `review_id` (`storage.py:35`).
- Counterexample: `create_request("_r1", A, "claude")` and record Approved. After reload `requests` is empty, yet the commit's `active_request_id` is still `"_r1"`. The approval is gone, and `create_request("r2", A, ...)` raises a raw `KeyError: '_r1'` at `ledger.py:68`.

**M7. `test_ledger.py` does not cover the spec's reload and cross-module clauses.**
- The only reload test is the happy path (`test_ledger.py:177-182`).
- Two tests are scoped "in memory" by name (`test_ledger.py:78`, `134`), which is exactly where B1 and B2 hide.
- The batch test only rolls back a new record (`test_ledger.py:161-175`), not a resolve.
- Nothing tests bool tiers, bare-string unverified items, `./` or `..` paths, ambiguous prefixes, stale or escalated `resolve_unverified`, or reopen followed by PendingUnverified.

## Minors

- **Non-`LedgerError` exceptions (§1).** Reproduced:
  - `changed_paths=[1]` raises `AttributeError` (`policy.py:21`).
  - `required_unverified=5` raises `TypeError` (`models.py:56`).
  - An unhashable `verdict` raises `TypeError` (`ledger.py:100`).
- **Escalation deadlock.** With a Pending request and no record: `escalate`, `reopen_once`, `escalate` again. After that `reopen_once`, `accept_current`, `create_request` and `record_review` all raise, and there is no way out.
- **SHA length is not enforced on write.** `create_request` and `amend` accept any hex string of 7 or more characters as a commit SHA (`models.py:28`, `ledger.py:52`, `323`), so a 7-character "commit" can be stored.
- **Amend id collisions.** The synthetic id `f"{old_rid}@amend:{new_sha[:12]}"` (`ledger.py:339`) collides for two targets sharing a 12-character prefix, giving a false "Amend already recorded". A user can also pre-register that id.
- **Shallow snapshot outside batches.** If `store.save` fails in `resolve_unverified` or `create_request`, the in-place list changes (`required_unverified`, `history`) survive the rollback, for the same reason as B5.
- **Temp file leak.** `JsonStore.save` only cleans up its temp file on `OSError` (`storage.py:72-75`).

## Required-Unverified

- **Fan-out amends.** `amend(A, B)` followed by `amend(A, C)` both succeed, so one approval can cover any number of sibling commits. Whether that breaks "at most 1 amend per approved review" depends on whether the parenthetical `amend_depth <= 1` is the whole rule. Needs a spec-owner ruling.
- **Paths that escape or equal a protected directory.** `../security/x`, bare `security`, and `Security/x.py` are all treated as unprotected. The spec is silent on leading `..`, the directory itself, and case.
- **Rounds reset by PendingUnverified outside a reopen.** NeedsRevision, PendingUnverified, NeedsRevision never escalates. Whether "consecutive" intends that is unspecified.
- **`accept_current` on a NeedsRevision or tier-0 record.** It yields Approved with `human_override=True` and keeps `self_audit`. This matches the literal spec text; intent is not confirmed.
- **Crash durability.** `save` fsyncs the file but not the parent directory. Whether "atomic write-and-replace" requires that is not stated.

## Notes

- `JsonStore.load` validates only the three top-level mappings and ignores `version`. A hand-edited file can raise `KeyError` later. Tamper resistance is a §7 non-goal, so this is not filed.
- No file locking; concurrent processes can lose updates. Explicit §7 non-goal.
- The split between `check_merge` (reads state) and `check_push` (reads the index cache) is the root cause of B2, B3 and B4. Having `check_push` evaluate the active record the same way `check_merge` does would close all three.

Verdict: NEEDS_REVISION
