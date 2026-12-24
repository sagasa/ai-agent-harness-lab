The implementation does not conform to `SPEC.md`: I found 7 blockers and 7 majors, each reproduced with a throwaway script kept outside the repo. No files in the repo were modified. The 20 existing tests all pass, so the suite does not detect any of them.

Counterexamples use `A`, `B`, `C`, `D` for distinct 40-char SHAs and `L` for a `ReviewLedger`.

## Blockers

**B1. `check_push` passes on a superseded approval after reload, and in memory after any failed call (§6).**
- Evidence: `ledger.py:402-404` (`check_push` reads the index cache, not the active record); `index.py:25-30` (`rebuild` caches any `Approved` record, including superseded ones); every `except` path in `ledger.py` calls `index.rebuild` (e.g. `ledger.py:85-88`).
- Reload counterexample: `create_request("r1",A,"claude")`; `record_review("r1","codex","Approved")`; `create_request("r2",A,"claude")`; `record_review("r2","codex","NeedsRevision")`; then `ReviewLedger(path)`. Result: `check_merge(A)` is False, `check_push(A)` is `(True, "Push allowed by r1")`.
- In-memory counterexample: r1 Approved, `create_request("r2",A,…)`, then a rejected call such as a duplicate `create_request("r2",A,…)`. Result: `check_push(A)` flips from False to True.

**B2. `resolve_unverified` accepts superseded reviews and escalated commits (§6).**
- Evidence: `ledger.py:226-241` has no active-request or `escalated` check, and `ledger.py:240` writes the stale record into the approval cache.
- Counterexample (superseded): r1 `Approved` with `required_unverified=["U1"]`; `create_request("r2",A,…)`; `resolve_unverified("r1","U1","ev")`. Result: accepted; `check_merge(A)` is False, `check_push(A)` is `(True, "Push allowed by r1")`.
- Counterexample (escalated): r1 pending-unverified, `escalate("r1","x")`, `resolve_unverified("r1","U1","ev")`. Result: accepted and the item is cleared.

**B3. The chained-amend limit is lost on reload (§4.4).**
- Evidence: the depth is stored as `_amend_depth` (`ledger.py:140`, `ledger.py:365`; checked at `policy.py:77`), and `storage.py:32-38` strips every underscore-prefixed key on save.
- Counterexample: approve r on A; `amend(A,B,"typo",True)`; `L2 = ReviewLedger(path)`; `L2.amend(B,C,"again",True)`. Result: succeeds, and `check_push(C)` is True.

**B4. `record_batch` rollback leaks nested mutations, so a failed batch can clear an unverified item (§5).**
- Evidence: `storage.py:22-30` (`clone_state` copies each record one level deep, sharing the nested lists); `ledger.py:235-236` mutates those lists in place.
- Counterexample: r recorded `Approved` with `["U1","U2"]`; `record_batch([{"op":"resolve","review_id":"r","item_id":"U1","evidence":"bogus"}, {"review_id":"missing","reviewer_provider":"x","verdict":"Approved"}])` raises.
  - In memory afterwards: `required_unverified == ["U2"]` and the bogus evidence is in `resolved_unverified`.
  - A later legitimate `resolve_unverified("r","U2","real")` makes both gates True and persists the bogus evidence to disk.
- Variant: with a single item `["U1"]`, the same failed batch leaves the record at `PendingUnverified` with an empty item list, which can never be resolved.

**B5. Protected-path detection runs on raw, un-normalized paths (§2).**
- Evidence: `policy.py:16-24` only strips and removes leading `/`; `ledger.py:55-56` computes `protected` from the raw paths before normalization.
- Counterexample: `create_request("r",A,"claude",changed_paths=["./security/p.py"])` (also `"src/../security/p.py"` and `"/./auth/x"`). Result: stored path is `security/p.py` but `protected=False`, and `record_review("r","claude","Approved",tier=1)` is accepted.
- Inverse: `"security/../src/a.py"` normalizes to `src/a.py` but is flagged protected.

**B6. An ambiguous SHA prefix resolves to the first match instead of raising (§6).**
- Evidence: `index.py:42-45`.
- Counterexample: A = `a1b2c3d4e5f6…0001` approved, A2 = `a1b2c3d4e5f6ffff…0009` pending. Result: `check_merge("a1b2c3d")` and `check_push("a1b2c3d4e5f6")` both return True via r1.

**B7. A `PendingUnverified` result clears the reopen restriction and resets `revision_rounds` (§3).**
- Evidence: `ledger.py:150-152` (the `else` branch runs for every non-`NeedsRevision` status).
- Counterexample: r1 and r2 `NeedsRevision` (escalated); `resolve_escalation(A,"reopen_once",…)`; r3 `Approved` with `["U"]`. Result: `revision_rounds=0`, `reopen_pending=False`; r4 `NeedsRevision` is not escalated, and only r5 escalates. That is two fresh rejection rounds.

## Majors

**M1. Boolean tiers are accepted (§2).**
- Evidence: `policy.py:11` uses `isinstance(tier, int)`, which is true for bools.
- Counterexample: `record_review("r","claude","Approved",tier=True)` is recorded as tier 1 same-provider and passes push; `tier=False` is recorded as a tier-0 self-audit.

**M2. A bare-string `required_unverified` is split into characters (§6).**
- Evidence: `models.py:50-63` has no `str` guard.
- Counterexample: `required_unverified="U1"` produces `["U","1"]`.
- A dict is also accepted (its keys are iterated), although the spec requires a list or tuple.

**M3. One approved review can be amended any number of times (§4.4).**
- Evidence: `ledger.py:327-330` and `ledger.py:365`; depth is tracked only on the derived record and never on the source.
- Counterexample: `amend(A,B)`, `amend(A,C)`, `amend(A,D)` all succeed and B, C and D all pass both gates.

**M4. Amend works from a commit that is in `EscalationRequired`.**
- Evidence: `escalate` accepts a stale `review_id` (`ledger.py:254-268`), and neither `policy.py:60-78` nor `ledger.py:327-330` checks the source commit's `escalated` flag.
- Counterexample: r1 `NeedsRevision`, r2 `Approved`, `escalate("r1","dispute")` blocks A; `amend(A,B,"typo",True)` succeeds and B passes both gates.
- The spec does not list this case explicitly; the breach is of §3 intent, since an escalated commit's approval leaves without a human resolution.

**M5. The gates disagree after a stale escalate followed by `reopen_once` (§1, §6).**
- Evidence: `index.py:58-59` drops the cached approval on escalate; `ledger.py:287-294` (the `reopen_once` branch) never restores it.
- Counterexample: the M4 setup, then `resolve_escalation(A,"reopen_once","n")`. Result: in memory merge is True and push is False; after reload both are True.

**M6. A `review_id` starting with `_` is silently dropped on save.**
- Evidence: `storage.py:35` strips underscore-prefixed keys at every level, including the `requests` and `records` maps.
- Counterexample: `create_request("_r1",A,…)`, approve it (merge True in memory), reload. Result: `requests` is empty, `check_merge(A)` is False, and `create_request("r2",A,…)` raises a bare `KeyError: '_r1'` at `ledger.py:68`.

**M7. Amending onto a commit that already has a review overrides it.**
- Evidence: `ledger.py:335-372` never inspects the target's active request or record.
- Counterexample: B has rb `NeedsRevision` and rb2 `Pending`; `amend(A,B,"typo",True)`. Result: B passes both gates, and rb2 stays `Pending` although it is no longer active.
- The spec is silent on pre-existing target state, so downgrade this if the override is intended.

## Minors

- **Wrong exception type (§1).** These raise something other than `LedgerError`:
  - `changed_paths=[1]` raises `AttributeError` (`policy.py:21`).
  - `changed_paths=5` raises `TypeError` (`ledger.py:55`).
  - `verdict=["Approved"]` raises `TypeError` (`ledger.py:100`).
  - `required_unverified=5` raises `TypeError` (`models.py:56`).
  - A structurally corrupt file such as `"records":{"x":1}` raises `AttributeError` (`index.py:26`; `storage.py:56-59` validates only the top level).
- **SHA length is not enforced on write.** `models.py:27-29` accepts any hex string of 7 or more characters.
  - `create_request("r2","a1b2c3d",…)` registers a separate 7-char commit that shadows prefix lookups for A.
  - A 64-char SHA is also accepted.
- **Amend ID collision.** `ledger.py:339` builds the synthetic review ID from `new_sha[:12]`, so two targets sharing a 12-char prefix produce a false "Amend already recorded" error.
- **`escalate` on stale or already-escalated reviews.** `ledger.py:254-268` accepts them and rewrites a historical record's status and the escalation reason.
- **Test gaps (`test_ledger.py`).** Three tests are scoped `_in_memory` (lines 78, 134) or reload only a trivial case (line 177). The suite has no test for any of the following:
  - reload with a superseded approval;
  - chained amend after reload;
  - ambiguous prefixes;
  - bool tiers;
  - bare-string unverified items;
  - un-normalized protected paths;
  - a failing batch that includes a `resolve` op;
  - `resolve_unverified` on a stale or escalated review;
  - a pending-unverified result after reopen.

## Required-Unverified

- **Plain `Approved` after `reopen_once`.** It also clears `reopen_pending` and resets rounds (`ledger.py:150-152`). The spec forbids this only for `PendingUnverified`, so I could not tell whether it is intended.
- **Escalating a `Pending` request with no record.** `accept_current` raises "No active recorded review" (`ledger.py:297-299`), leaving `reopen_once` as the only exit. If `reopen_once` has already been used, the commit appears permanently stuck; I did not run that full sequence.
- **Lookup scope for `resolve_escalation` and `amend(old_commit_sha)`.** Both use the same first-match prefix lookup as B6. The spec requires the ambiguity error only for the gates.
- **Unknown commit refs.** The gates raise `LedgerError` rather than returning `(False, …)`; the spec does not say which is expected.
- **Out-of-root paths.** A path such as `../security/x` normalizes to `../security/x` and is not protected; the spec does not define handling for paths that escape the repo root.
- **Durability.** `storage.py:62-75` does not fsync the parent directory and leaves the temp file behind on non-`OSError` failures. The spec's "atomic write-and-replace" does not state a durability requirement.

## Notes

- Nothing above depends on the §7 non-goals (concurrency or locking, alternative backends, signing or RBAC), and none are flagged.
- `record_batch([])` raises `LedgerError`; the spec is silent, and this seems reasonable.
- `create_request` marks the previous request `Superseded` only when its status is `Pending`, which matches the letter of §2.
- Protected-prefix matching is case-sensitive (`Security/` is not protected); the spec does not require otherwise.

Verdict: NEEDS_REVISION
