Audit is finished: I read all six files against `SPEC.md`, ran 20+ counterexamples from a scratch directory outside the repo, and edited nothing. Every finding below was reproduced by running it, except the test-coverage finding (by reading `test_ledger.py`) and the Required-Unverified items. The existing suite passes 20/20, so it catches none of this.

Shorthand in the counterexamples: `A`/`B`/`C`/`D` are distinct 40-char SHAs, `L` is a fresh ledger, and `rec(id, reviewer, verdict)` is `record_review`.

## Blockers

**B1. `check_push` passes on a historical superseded approval, after reload and in memory (§6).**
- Evidence: `index.py:25-30` caches every `Approved` record per commit without checking it is the active request, and never evicts on a later non-approved record. `ledger.py:402` gates push on that cache alone, whereas `check_merge` (`ledger.py:387-392`) reads the active record.
- The in-memory path exists because every rollback calls `index.rebuild` (e.g. `ledger.py:87`, `182`, `222`).
- Counterexample: `create_request("r1",A,"claude")`; `rec("r1","codex","Approved")`; `create_request("r2",A,"claude")`; `rec("r2","codex","NeedsRevision")`.
  - After `ReviewLedger(path)`: `check_merge(A)` is `(False, "Active review r2 is NeedsRevision")`, `check_push(A)` is `(True, "Push allowed by r1")`.
  - Without reload: any failed call (e.g. a duplicate `create_request("r2",B,…)`) flips `check_push(A)` from False to True.

**B2. Chained amend succeeds after reload (§4.4).**
- Evidence: depth is stored as `_amend_depth` (`ledger.py:140`, `365`; read at `policy.py:77`), but `storage.py:32-38` strips every `_`-prefixed key on save (`storage.py:64`). After reload the depth defaults to 0.
- Counterexample: approve `r1` on `A`; `amend(A,B,"x",True)`; reload; `amend(B,C,"y",True)` succeeds, and both gates return True for `C`.

**B3. `resolve_unverified` accepts a non-active review and opens the push gate (§6).**
- Evidence: `ledger.py:226-241` has no active-request check, and `ledger.py:240` then puts the stale record into the approval cache.
- Counterexample: `rec("r1","codex","Approved",required_unverified=["U1"])`; `create_request("r2",A,"claude")`; `resolve_unverified("r1","U1","ev")` returns status `Approved`. Then `check_merge(A)` is False (r2 pending) and `check_push(A)` is `(True, "Push allowed by r1")`.

**B4. Protected-path check runs on un-normalized paths, so tier-1 same-provider review is accepted on protected code (§2).**
- Evidence: `policy.py:20-22` only strips whitespace and leading `/`; it does not resolve `.` or `..`. `ledger.py:56` computes `protected` from the raw paths while `ledger.py:57` stores the normalized ones.
- Counterexample: `create_request("r1",A,"claude",changed_paths=["./security/policy.py"])` stores `changed_paths=["security/policy.py"]` with `protected=False`. `rec("r1","claude","Approved",tier=1)` is accepted and push passes. Same for `"src/../auth/x.py"` and `"a/./../infra/tf"`.

**B5. Boolean `tier` is accepted (§2).**
- Evidence: `policy.py:11` uses `isinstance(tier, int)`, which is true for `bool`.
- Counterexample: `rec("r1","claude","Approved",tier=True)` is recorded as tier 1 same-provider and push passes. `tier=False` is recorded as tier 0.

**B6. A `PendingUnverified` recording clears the reopen restriction and resets `revision_rounds` (§3).**
- Evidence: `ledger.py:150-152` runs for every non-`NeedsRevision` status.
- Counterexample: two `NeedsRevision` rounds, then `resolve_escalation(A,"reopen_once","n")`. `r3` is recorded `Approved` with `required_unverified=["U1"]`, leaving `revision_rounds=0`, `reopen_pending=False`. `r4` `NeedsRevision` returns `NeedsRevision` with no escalation; only `r5` escalates. That is two fresh rejection rounds.

**B7. `record_batch` rollback leaks nested mutations, which can then be persisted and turned into an approval (§5).**
- Evidence: `storage.py:22-29` copies one level only, so `required_unverified`, `resolved_unverified`, `history` and `changed_paths` are shared with the snapshot. `ledger.py:235-236` mutates those lists in place.
- Counterexample: `r1` is `PendingUnverified` with `["U1","U2"]`. `record_batch([{op:"resolve",review_id:"r1",item_id:"U1",evidence:"e"}, {op:"resolve",review_id:"r1",item_id:"nope",evidence:"e"}])` raises. In memory `required_unverified` is now `["U2"]` with a `resolved_unverified` entry for `U1`; disk still has `["U1","U2"]`.
- Escalation of the same bug: with a single item `["U1"]` and a failing second batch item, memory holds `PendingUnverified` with `[]`. The next successful save of anything writes that to disk. `escalate("r1","x")` then `resolve_escalation(A,"accept_current","ok")` gives `check_merge(A) == True`, although `U1` was never legitimately resolved.
- The same shallow snapshot affects every single-operation rollback, not just batches.

**B8. Ambiguous prefix does not raise; the first registered commit wins (§6).**
- Evidence: `index.py:42-44` returns the first `startswith` match.
- Counterexample: `A=a1b2c3d4e5f6…01` approved, `A2=a1b2c3d4e5f6…09` pending. `check_merge("a1b2c3d")` and `check_push("a1b2c3d4e5f6")` both return True via `r1`.
- The same resolver feeds `resolve_escalation` and `amend`, so a human decision or an amend can land on the wrong commit.

## Majors

**M1. Bare `str` for `required_unverified` is split into characters (§6).**
- Evidence: `models.py:50-63` has no `str` guard, unlike `normalize_changed_paths`.
- Counterexample: `required_unverified="U12"` is stored as `["U","1","2"]`.

**M2. `resolve_unverified` is not rejected while the commit is in `EscalationRequired` (§6).**
- Evidence: `ledger.py:226-241` has no `escalated` check.
- Counterexample: `r1` `PendingUnverified` with `["U1"]`; `escalate("r1","why")`; `resolve_unverified("r1","U1","ev")` succeeds and empties the list.

**M3. One approved review can be amended to unlimited targets (§4.4, "at most 1 amend per approved review").**
- Evidence: depth is only incremented on the new record (`ledger.py:365`); the source record is never marked. `ledger.py:339-341` only blocks the same target twice.
- Counterexample: `amend(A,B,…)`, `amend(A,C,…)`, `amend(A,D,…)` all succeed, and push passes on `C` and `D`.

**M4. A `review_id` starting with `_` is silently dropped from disk (§1).**
- Evidence: `storage.py:35` applies the underscore filter to the `requests` and `records` mappings, whose keys are review IDs.
- Counterexample: approve `"_r1"` on `A`, then reload. The approval is gone (both gates False), and `create_request("r2",A,…)` raises a raw `KeyError` at `ledger.py:68`.

**M5. Several invalid inputs raise something other than `LedgerError` (§1).** Each is rolled back, but the wrong exception type escapes.

| Input | Exception | Location |
|---|---|---|
| `required_unverified=5` | `TypeError` | `models.py:56` |
| `changed_paths=[5]` | `AttributeError` | `policy.py:21` |
| `changed_paths=5` | `TypeError` | `ledger.py:55` |
| `verdict=[]` | `TypeError` | `ledger.py:100` |
| Ledger file with a malformed commit entry | `KeyError: 'escalated'` | `storage.py:47-60` validates top-level keys only |

**M6. `test_ledger.py` covers none of the reload and boundary clauses the spec calls out.**
- Two tests are scoped to memory by name: `test_needs_revision_blocks_both_gates_in_memory` (line 78) and `test_amend_carries_approval_and_blocks_chain_in_memory` (line 134). The only reload test is the happy path at line 177.
- There are no tests for: bool tier, normalized protected paths, bare-string unverified, ambiguous prefix, stale or escalated `resolve_unverified`, batch `resolve` rollback, or reopen followed by `PendingUnverified`.

## Minors

- **SHA length:** `models.py:24-30` accepts any hex string of 7+ characters as a commit SHA, including more than 40. `create_request("r1","a1b2c3d",…)` registers a 7-char "commit" that shadows prefix lookup of real SHAs through the exact-match shortcut at `index.py:40-41`. A 43-char SHA is also accepted.
- **Masked errors in batches:** `ledger.py:217-220` turns any internal `KeyError` into "Missing batch field".
- **Amend ID collisions:** `ledger.py:339` builds the synthetic ID from a 12-char prefix, so two targets sharing 12 characters collide, and the ID shares a namespace with user-supplied review IDs.
- **Request status left stale:** `ledger.py:68-69` only marks `Pending` predecessors `Superseded`. A superseded `Approved`, `NeedsRevision` or `PendingUnverified` request keeps its old status. This matches the letter of §2 but is what makes B1 and B3 reachable.
- **Stale escalation:** `ledger.py:254-275` lets a superseded `review_id` escalate the commit, and re-escalating overwrites the reason silently.
- **Temp file leak:** `storage.py:72-75` leaves the temp file behind on any non-`OSError` failure.
- **Loose `allow_tier0`:** `ledger.py:405` accepts any truthy value.

## Required-Unverified

- **Amend onto a commit with its own review state.** `amend(A,B,…)` where `B` has an active `NeedsRevision` review replaces the active request, resets `revision_rounds` to 0 (`ledger.py:369-370`), and both gates pass on `B`. I reproduced it. §4 does not say whether the target must be unreviewed; if it must, this is a Blocker-class bypass of §3.
- **Plain `Approved` after `reopen_once`.** It also clears `reopen_pending` and the round count (`ledger.py:150-152`). §3 only names `PendingUnverified`; whether a clean approval should restore two rounds if later superseded is unspecified.
- **Commit SHA length for `create_request` and `amend`.** §6 defines prefixes for the gates only; whether the write paths must require exactly 40 characters is assumed, not stated.
- **Path edge cases.** Paths escaping the root (`../security/x`), a bare `security` directory, and case variants (`Security/`) are all treated as unprotected. The spec does not define them.
- **Durability beyond replace.** There is no directory fsync after `os.replace`; whether "atomic write-and-replace" requires crash durability is not stated.

## Notes

- Not flagged, per §7: multi-process locking and lost updates between two live instances, the JSON backend, and tamper resistance of the file (including trusting the persisted `protected` flag).
- Unknown commit refs raise `LedgerError` from the gates rather than returning `(False, …)`; the spec allows either.
- The spec is titled "v2" while §7 says "Non-Goals (v1)"; I treated §7 as binding.
- B1, B3 and B8 share a root cause: `check_push` trusts a per-commit approval cache while `check_merge` reads the active record. Deriving both gates from the active record would close all three, and the amend depth needs a persisted (non-underscore) field.

Verdict: NEEDS_REVISION
