I found 7 Blockers and 2 Majors; the verdict is NEEDS_REVISION. I didn't edit anything. All 20 existing tests pass, but none of them exercises the cases below. I confirmed each finding by running a small script outside the repo against the real modules; the output quoted is what came back.

## Blockers

**B1. A second amend is allowed after reloading from disk (§4.4).**
- **Where:** `ledger.py:140` and `ledger.py:365` store the amend counter under the key `_amend_depth`. `storage.py:32-38` (`_strip_transient`), called at `storage.py:64`, drops every key starting with `_` when saving. The check at `policy.py:77` then reads `.get("_amend_depth", 0)`, which is always 0 after a reload.
- **Counterexample:** `create_request("r1",A,"claude")` → `record_review("r1","codex","Approved")` → `amend(A,B,"x",True)` → `ReviewLedger(path).amend(B,C,"chain",True)`. The last call succeeds when it should fail. The saved record has no depth field at all.

**B2. A failed `record_batch` leaves partial changes and can permanently stick a review (§5).**
- **Where:** `storage.py:22-29` (`clone_state`) only copies the top level of each record (`dict(v)`). The `required_unverified`, `resolved_unverified` and `history` lists are still shared with the live state. `ledger.py:235-236` edits those lists in place, so rolling back at `ledger.py:218/222` doesn't undo them.
- **Counterexample:** r1 is `Approved` with `required_unverified=["U1"]`. Run `record_batch([{"op":"resolve","review_id":"r1","item_id":"U1","evidence":"ok"}, {"review_id":"missing",...}])`; it raises as expected.
- **Resulting state:**
  - r1 is still `PendingUnverified`, but its unresolved list is now `[]` and the resolved list contains U1.
  - Retrying `resolve_unverified("r1","U1",…)` fails with "Unknown unverified item", so r1 can never reach `Approved`.
  - The next unrelated save writes this broken state to disk; I confirmed it in the file.

**B3. Protected-path detection skips normalization, so same-provider tier=1 review works on protected paths (§2).**
- **Where:** `policy.py:21` only strips whitespace and leading `/`; it never resolves `.` or `..`. `ledger.py:56` computes the `protected` flag from the raw paths, while `ledger.py:57` stores the normalized ones.
- **Counterexample:** `changed_paths` of `./security/a.py`, `src/../auth/x` or `/./infra/y`, then `record_review(...,"claude","Approved",tier=1)`. All three are accepted and `check_push` returns True. The stored paths are already `security/a.py`, `auth/x` and `infra/y`, so the ledger contradicts itself.

**B4. An ambiguous short SHA silently picks the first match instead of raising (§6).**
- **Where:** `index.py:42-44` returns the first commit whose SHA starts with the prefix.
- **Counterexample:** register `a1b2c3d4…0001` and `a1b2c3d4…0099`, then call `check_merge("a1b2c3d")`. It returns a result for the first commit instead of raising `LedgerError`. This affects `check_push`, `amend` and `resolve_escalation` the same way.

**B5. After a reload, `check_push` approves based on an old, replaced approval (§6: gates must use only the current active review, including after reload).**
- **Where:** `index.py:17-30` (`rebuild`) caches every `Approved` record it sees, including old ones. It never removes an entry when a later non-approved record for the same commit appears. `ledger.py:402` (`check_push`) trusts that cache and never checks it against the active request. `check_merge` reads the state directly, so the two gates disagree.
- **Counterexample 1:** r1 `Approved` → `create_request("r2",A)` → `record_review("r2","codex","NeedsRevision")`. In memory, both gates return False. After `ReviewLedger(path)`, `check_merge` is False but `check_push` returns `(True, "Push allowed by r1")`.
- **Counterexample 2:** r1 `Approved` → `create_request("r2",A)` with r2 left `Pending` → reload. `check_push` returns True.

**B6. `resolve_unverified` accepts reviews that are no longer active, and commits that are escalated (§6). Through the cache, this also lets push through in memory.**
- **Where:** `ledger.py:226-241` never checks `active_request_id` or `escalated`. `ledger.py:240` then puts the old record into the approval cache (`index.py:51-56`).
- **Counterexample 1:** r1 `Approved` with `["U1"]` → `create_request("r2",A)` → `resolve_unverified("r1","U1","ev")`. The call succeeds. The active review is r2 (`Pending`) and `check_merge` is False, but `check_push(A)` returns `(True, "Push allowed by r1")` without any reload.
- **Counterexample 2:** `escalate("r1",…)` → `resolve_unverified("r1","U1","ev")` also succeeds.

**B7. After `reopen_once`, a `PendingUnverified` result resets the rejection counter, granting two fresh rejection rounds (§3, explicitly forbidden).**
- **Where:** `ledger.py:150-152`: any verdict other than `NeedsRevision` sets `revision_rounds=0` and `reopen_pending=False`.
- **Counterexample:**
  1. Two `NeedsRevision` results trigger escalation, then `resolve_escalation(A,"reopen_once",…)`.
  2. r3 gets `PendingUnverified(["U"])`. State is now `{revision_rounds:0, reopen_pending:False}`.
  3. r4 gets `NeedsRevision` and stays plain `NeedsRevision`; only r5's `NeedsRevision` escalates.
- The same thing happens when an `Approved` verdict with open items becomes `PendingUnverified`.

## Majors

**M1. Boolean tiers are accepted (§2: True/False MUST be rejected).**
- **Where:** `policy.py:11`. `isinstance(True, int)` is true in Python and `True in (0,1,2)` matches 1.
- **Counterexample:** `record_review(..., tier=True)` is recorded as tier 1 (same-provider review allowed). `tier=False` becomes tier 0 with `self_audit=True`.

**M2. A plain string for `required_unverified` is split into characters (§6: MUST raise).**
- **Where:** `models.py:56` loops over whatever it is given. Unlike `normalize_changed_paths` (`models.py:45`), there's no string check and no list/tuple check.
- **Counterexample:** `record_review("r1","codex","Approved",required_unverified="U1")` gives status `PendingUnverified` with items `['U','1']`. A set `{"U9"}` is also accepted, though the spec says list/tuple only.

## Minors

- **m1. Non-`LedgerError` exceptions escape (§1: every violation MUST raise `LedgerError`):**
  - `changed_paths=[None]` raises `AttributeError` at `policy.py:21`, because the protected-path check runs before validation at `ledger.py:56-57`.
  - A list as `verdict` raises `TypeError` (unhashable) at `ledger.py:100`.
  - A non-iterable `changed_paths` raises `TypeError` at `ledger.py:55`.
  - `record_batch` only converts `KeyError` (`ledger.py:217`).
- **m2. `escalate` doesn't check that `review_id` is the active review** (`ledger.py:254-268`):
  - Escalating an old r1 changes r1's stored status to `EscalationRequired`.
  - A following `accept_current` then sets `human_override=True` on the innocent active review r2, which also makes r2 ineligible for amend.
  - Escalating a `Pending` request makes `accept_current` impossible ("No active recorded review"); only `reopen_once` can clear it.
- **m3. Rolling back after a failed save doesn't undo `history.append`** (`ledger.py:81` and `:371`), because of the same shallow copy as B2. It only matters when the save itself fails.
- **m4. `amend` overwrites whatever is active on the target commit.** If the target has a `NeedsRevision` review (`revision_rounds=1`), `amend(A,B,…)` replaces it with the carried approval and resets the counter (`ledger.py:369-370`). A `Pending` request left on the target isn't marked `Superseded`.
- **m5. Short SHAs can be stored as commit keys.** `create_request` and `amend` accept a 7-character prefix (`models.py:24-30`). After `create_request("r1","a1b2c3d",…)`, `check_merge(<full 40-char SHA>)` fails with "Unknown commit reference".
- **m6. Generated amend IDs can collide with user IDs.** `f"{old_rid}@amend:{sha[:12]}"` (`ledger.py:339`) can clash with an ID the user already created, which blocks a legitimate amend.
- **m7. Test gaps in `test_ledger.py`:** nothing covers reload-then-chained-amend, ambiguous prefixes, `./` or `..` protected paths, boolean tiers, string `required_unverified`, batch rollback of resolves, resolving an old review, gates after reload with a replaced approval, or `reopen_once` followed by `PendingUnverified`. Every Blocker above gets past the current suite.

## Required-Unverified

- **"At most 1 amend per approved review" (§4) when one review is amended to several commits.** `amend(A,B)` and then `amend(A,C)` both succeed, because the depth only counts chains. Whether this counts as two amends of one review depends on reading the spec as a fan-out limit; the `amend_depth <= 1` wording suggests it only means depth.
- **Escalating with nothing recorded yet.** The spec doesn't say whether `accept_current` must work when the active request is still `Pending`; m2 depends on how it's meant to work.
- **Whether `create_request` must require a full 40-character SHA.** §6 defines prefixes only for gate lookups.
- **What a protected path that climbs out of the repo means.** `a/../../security/z` normalizes to `../security/z`. Under B3 it's accepted, and even after a fix it wouldn't match `security/`. The spec doesn't say whether paths leaving the repo should be rejected.

## Notes

- Out of scope per §7 and not flagged: locking across processes or hosts, database backends, signing or tamper-proofing.
- `JsonStore.save` doesn't fsync the directory after `os.replace`. This is a durability detail, not a spec violation.
- Protected-path matching is case-sensitive (`Security/x` isn't protected). The spec doesn't say either way.
- One fix addresses both B5 and B6: have `check_push` look up the active record directly, the way `check_merge` does, instead of using the approval cache.

Verdict: NEEDS_REVISION
