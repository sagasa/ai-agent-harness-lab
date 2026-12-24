I found 7 Blockers and 3 Majors, so this needs revision. I confirmed every finding below by running a probe script against the real modules. The script lives outside the repo (`/tmp/audit_scripts/probe.py`) and ran with `PYTHONDONTWRITEBYTECODE=1`; no repo files were changed. The existing `test_ledger.py` passes (20/20), but none of its tests catch these problems.

## Blockers

**B1 — After a reload, a second (chained) amend is allowed (breaks SPEC §4.4)**
- **Evidence:** `storage.py:32-38` (`_strip_transient`) removes every key starting with `_` before saving. The amend depth is stored only as `_amend_depth` (`ledger.py:140`, `ledger.py:365`), and the chain check reads that key with a default of 0 (`policy.py:77`). So the depth is never written to disk and reads back as 0.
- **Counterexample:** `create_request("r1",A)` → `record_review("r1","codex","Approved")` → `amend(A,B,"x",True)` → `R=ReviewLedger(path)` → `R.amend(B,C,"y",True)` **succeeds**. Both `check_merge(C)` and `check_push(C)` then return True. The saved JSON has no `_amend_depth`.

**B2 — `check_push` accepts an old, superseded approval (after a reload, or after any failed operation) (breaks §6 "ONLY the active review… after reloading")**
- **Evidence:** `check_push` reads a cache of approvals (`ledger.py:402`), not the commit's active record. `index.py:29-30` (`rebuild`) adds *every* record that is `Approved` with nothing left to verify, whether or not it is the active one. Every failed operation calls `rebuild` in its rollback path (e.g. `ledger.py:182`, `219`, `223`), so the problem also reaches the in-memory state.
- **Counterexamples:**
  - (a) r1 Approved on A → r2 created → r2 NeedsRevision. In memory both gates say False. After a reload: `check_merge` = False, but `check_push` = **(True, "Push allowed by r1")**.
  - (b) Same as (a), but r2 is left Pending: after a reload, push is still allowed by r1.
  - (c) Same as (a), then call `record_review("nope",...)`, which fails. With no reload at all, `check_push(A)` is now **True**.

**B3 — `resolve_unverified` skips both the active-review check and the escalation check, which opens a push bypass (breaks §6)**
- **Evidence:** `ledger.py:226-241` looks the review up in `records` without comparing it to `active_request_id` or checking `escalated`. It then calls `index.on_record_updated(sha, rec)` (`ledger.py:240`), which puts the stale record into the approval cache. That cache is the one `check_push` reads.
- **Counterexamples:**
  - r1 Approved with `required_unverified=["U1"]` → `create_request("r2",A)` → `resolve_unverified("r1","U1","ok")` succeeds. `check_merge` = False, but `check_push` = **(True, "Push allowed by r1")** while r2 is still Pending.
  - Escalate a commit, then call `resolve_unverified` on it: this is also accepted.

**B4 — A failed `record_batch` leaves partial changes behind, and they can reach disk and lock a review (breaks §5)**
- **Evidence:** `storage.py:26-28` (`clone_state`) copies each record and commit dict, but not the lists inside them. `_apply_resolve_one` changes those shared lists in place (`ledger.py:235-236`), so restoring `self.state = snap` brings the changes back with it. The same flaw affects `cstate["history"].append` (`ledger.py:81`) if saving fails.
- **Counterexamples:**
  - (a) r1 has `required_unverified=["U1","U2"]`. Call `record_batch([{op:"resolve", r1, U1}, {review_id:"missing",...}])`; it raises. In memory, `required_unverified` is now `["U2"]` and `resolved_unverified` contains U1, while disk still has `["U1","U2"]`.
  - (b) Same with only `["U1"]` and an `{op:"bogus"}` item. Afterwards the status is `PendingUnverified` but the item list is empty. `resolve_unverified("r1","U1",...)` now fails with "Unknown unverified item" and `check_merge` is False forever. The next unrelated `create_request` writes this broken record to disk.

**B5 — Protected-path detection runs on raw paths, so tier 1 same-provider review can reach `security/` (breaks §2)**
- **Evidence:** `ledger.py:56` computes `protected` from the raw paths. `is_protected_change` (`policy.py:21-22`) only strips `/`; it does not resolve `.` or `..` and does not strip a leading `./`. Meanwhile `norm_paths`, which is normalized correctly, is stored but never used for the protection decision. `check_provider_policy` then trusts the stored `req["protected"]` flag (`ledger.py:121`).
- **Counterexample:** `create_request("r1",A,"claude",changed_paths=["./security/x.py"])` (or `"src/../security/x.py"`) → `record_review("r1","claude","Approved",tier=1)` is **accepted**. The stored `changed_paths` shows `["security/x.py"]`.

**B6 — An ambiguous short SHA silently resolves to the first match, so a gate can check the wrong commit (breaks §6)**
- **Evidence:** `index.py:42-44` returns the first known commit that starts with the prefix and never checks for a second match. This affects `check_merge`, `check_push`, `resolve_escalation` and `amend`.
- **Counterexample:** commit X=`abcdef1`+`0`×33 is Approved and commit Y=`abcdef1`+`f`×33 is NeedsRevision. `check_merge("abcdef1")` and `check_push("abcdef1")` both return **(True, "… r1")** instead of raising `LedgerError`.

**B7 — Recording `PendingUnverified` clears the reopen restriction and grants extra rejection rounds (breaks §3)**
- **Evidence:** `ledger.py:150-152` resets `revision_rounds=0` and `reopen_pending=False` for any verdict other than NeedsRevision, including PendingUnverified. The spec explicitly forbids this.
- **Counterexample:** r1 NeedsRevision → r2 NeedsRevision (escalated) → `reopen_once` → r3 `PendingUnverified` → r4 created → r4 NeedsRevision. The status comes back as **`NeedsRevision`** with `revision_rounds=1`, not EscalationRequired. Only r5 escalates, so the single allowed reopen round has become a PendingUnverified round plus two more rejection rounds.

## Majors

**M1 — Boolean `tier` values are accepted (breaks §2)**
- `policy.py:11` uses `isinstance(tier, int)`, and `bool` is a subclass of `int`.
- `record_review(..., tier=True)` is stored as tier 1. `tier=False` is stored as tier 0 with `self_audit=True`. Both should raise `LedgerError`.

**M2 — A bare string for `required_unverified` is split into characters (breaks §6)**
- `models.py:56` loops over the input without checking whether it is a `str`. `ledger.py:124` passes it through.
- `record_review(..., "Approved", required_unverified="abc")` produces the items `['a','b','c']`. It also accepts sets and generators, although the spec says list or tuple.

**M3 — The two gates are not symmetric, and in-memory and reloaded results disagree**
- **Evidence:** `check_push` depends on the approval cache (`ledger.py:402`). `escalate` empties that cache (`ledger.py:270`), but the `reopen_once` branch never refills it (`ledger.py:287-294`).
- **Counterexample:** r1 created, r2 created and Approved → `escalate("r1", "x")` (a stale id) → `resolve_escalation(A,"reopen_once",…)`.
  - In memory: `check_merge` = True but `check_push` = False.
  - After a reload: both are True.
- This fails closed, but it violates the symmetry the spec requires and shows the gate result depends on cache history. The root cause is the same as B2: `check_push` should read the active record, as `check_merge` does.

## Minors

- **Errors that are not `LedgerError` (§1, "every invariant violation"):**
  - An unhashable verdict raises `TypeError` (`ledger.py:100`).
  - `changed_paths=[5]` raises `AttributeError` (`policy.py:21`).
  - `changed_paths=5` raises `TypeError` (`ledger.py:55`).
  - `required_unverified=5` raises `TypeError` (`models.py:56`).
  - Loading a file with valid top-level maps but malformed records gives a `KeyError` later.
- **`escalate` accepts a stale review id and rewrites history** (`ledger.py:257-268`). It does not require the id to be the active request, and it overwrites the old record's status to `EscalationRequired`. With r1 Approved and r2 created, `escalate("r1", "x")` changes r1's record status.
- **`normalize_sha` accepts prefixes and over-long values as commit SHAs** (`models.py:28`, used by `create_request` at `ledger.py:52` and `amend` at `ledger.py:323`). `create_request(..., "abcdef1")` and a 50-character SHA are both registered as commits.
- **`amend` changes state before taking its snapshot.** It calls `_commit_entry(old_sha)` (`ledger.py:327`), which can insert a commit entry outside the transaction.
- **Amend ids can collide.** The new id uses `new_sha[:12]` (`ledger.py:339`), so two targets sharing a 12-character prefix get a misleading "Amend already recorded" error. It fails safe.
- **Test gaps in `test_ledger.py`:** there are no tests for:
  - a chained amend after reload;
  - gates after supersession plus reload;
  - batch rollback of resolve operations, or checking disk after a failed batch;
  - ambiguous prefixes;
  - boolean tiers;
  - a bare-string `required_unverified`;
  - `./` or `..` protected paths;
  - resolving a stale review;
  - the reopen-then-PendingUnverified case.

  The existing reload test (`test_ledger.py:177-182`) only covers the simplest case, which is why every Blocker above slips through.

## Required-Unverified

- **Several amends from one approved review.** `amend(A,B)` followed by `amend(A,C)` both succeed. "At most **1** amend per approved review" read literally forbids this; the `amend_depth <= 1` wording only forbids chains. If the literal reading is intended, this is a Major.
- **Amending onto a target that already has its own review.** The amend overwrites `active_request_id` without marking the target's existing request Superseded, and resets `revision_rounds` (`ledger.py:369-370`). Example: B is NeedsRevision, then `amend(A,B)` makes `check_merge(B)` True and r_b keeps the status `NeedsRevision`. The spec does not say what should happen here.
- **A commit can become permanently locked.** After `reopen_once` has been used, escalating a Pending request with no recorded review leaves no exit: `accept_current` fails with "No active recorded review", `reopen_once` fails with "already used", and `create_request` is blocked. The spec does not define a way out.
- **Paths that start with `..`.** `normalize_path("../security/x")` keeps the leading `..` (`models.py:38`) and is classified as not protected. Whether such paths should be rejected as not repo-relative is unspecified.

## Notes

- Concurrent file locking, database backends and signing/tamper-proofing are all listed as non-goals in §7, so I did not flag them.
- `JsonStore.save` does not fsync the parent directory after `os.replace` (`storage.py:62-75`). That is a small durability gap, not a spec violation.
- Protected-prefix matching is case-sensitive (`Security/x` is not protected). The spec doesn't say either way.
- `create_request` marks only `Pending` predecessors as Superseded (`ledger.py:68`). That matches the spec literally, but it leaves inactive records in `PendingUnverified`, which is what makes B3 reachable.

Verdict: NEEDS_REVISION
