I've finished the review. I read all the files and checked every finding below with a script kept outside the repo (`/tmp/review_probe_w2d5/probe.py`); every result quoted is real output from that script. The 20 existing tests pass. No repo files were changed (I deleted the `__pycache__` the test run created).

Commit names used below: `A=a1b2c3d4e5f6…0001`, `A2=a1b2c3d4e5f6…0099`, `B`, `C` are 40-char commit SHAs, and `L` is a `ReviewLedger`.

## Blockers

**B1. Chained amend is allowed after reloading from disk (breaks SPEC §4.4)**
- `storage.py:32-38` `_strip_transient` drops every key starting with `_`, so `_amend_depth` (`ledger.py:140,365`) is never saved. After a reload, `policy.py:77` reads `.get("_amend_depth", 0)`, which is always 0.
- Repro: `create_request("r1",A)`, `record_review("r1","codex","Approved")`, `amend(A,B,"x",True)`, then `ReviewLedger(p).amend(B,C,"chain",True)` → it succeeds, and `check_merge(C)` returns `(True, 'Merge allowed by r1@amend:…@amend:…')`.

**B2. `check_push` trusts a cache instead of the active review, so old approvals pass the push gate (breaks SPEC §6)**
- `index.py:21-30` `rebuild()` caches *any* `Approved` record for each commit. It never checks whether that record is the active one, and never drops a cached entry when a later record isn't approved. `check_push` (`ledger.py:402`) reads this cache. `check_merge` reads the active record instead, so the two gates give different answers.
- **After reload:** r1 Approved, then r2 created and given `NeedsRevision`. Reloaded: `check_merge(A)` → `False`, but `check_push(A)` → `(True, 'Push allowed by r1')`.
- **In memory, no reload needed:** every rollback path (`ledger.py:87,182,219,223,251,274,312,377`) calls `index.rebuild()`, so any failed call brings the stale cache back. Repro: r1 Approved, then `create_request("r2",A)` (push is correctly `False`). Call `create_request("r2",A)` again; it fails with Duplicate. Now `check_push(A)` → `(True, 'Push allowed by r1')`, while `check_merge` says Pending.

**B3. A short-SHA prefix that matches several commits is not rejected (breaks SPEC §6)**
- `index.py:42-46` returns the first prefix match and never checks for a second one.
- Repro: r1 Approved on `A`, `create_request("r2",A2)`. Then `check_merge("a1b2c3d")` and `check_push("a1b2c3d")` both → `True` ("allowed by r1"). This should raise `LedgerError`. `resolve_escalation` and `amend` also go through this lookup.

**B4. Protected paths are checked before normalization, so tier-1 same-provider reviews can skip the protection (breaks SPEC §2)**
- `ledger.py:56` calls `is_protected_change` on the raw paths. `policy.py:21` only strips whitespace and a leading `/`; it never resolves `.` or `..`. The normalized paths are stored but never checked.
- Repro: for each of `src/../security/x.py`, `./security/x.py`, `./auth/k`, `a/./../infra/main.tf`: `create_request(...,"claude",changed_paths=[p])` then `record_review(...,"claude","Approved",tier=1)`. All four are accepted and `check_push` → `True`.

**B5. `tier=True` is accepted (breaks SPEC §2)**
- `policy.py:11`: `isinstance(True,int)` is true and `True in (0,1,2)` is true.
- Repro: `record_review("r1","claude","Approved",tier=True)` (author is also claude) → stored as `tier=1`, push allowed.

**B6. A bare string for `required_unverified` is split into single characters (breaks SPEC §6)**
- `models.py:50-63` has no `isinstance(items,str)` guard, unlike `normalize_changed_paths`.
- Repro: `record_review(..., required_unverified="U1")` → `['U','1']`.

**B7. A `PendingUnverified` result clears the reopen restriction, giving two fresh rejection rounds (breaks SPEC §3)**
- `ledger.py:150-152`: every verdict other than `NeedsRevision` sets `revision_rounds=0` and `reopen_pending=False`, including `PendingUnverified`.
- Repro: NR, NR (escalated), `reopen_once`, then r3 `Approved` with `["U"]`. State is now `{'revision_rounds': 0, 'reopen_pending': False}`. r4 `NeedsRevision` comes back as `NeedsRevision`, not `EscalationRequired`.

**B8. Batch rollback leaves nested lists changed in memory (breaks SPEC §5)**
- `storage.py:21-27` `clone_state` only copies one level deep, so `required_unverified`, `resolved_unverified`, `history` and `changed_paths` are shared with the live state. `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
- Repro: r1 `Approved` with `["U1"]`. Then `record_batch([{op:resolve, r1, U1, "ok"}, {review_id:"nope",...}])` fails, as it should. Afterwards memory has `required_unverified=[]` and `resolved_unverified=[{U1}]`, but disk still has `['U1']`. Retrying `resolve_unverified("r1","U1",…)` fails with "Unknown unverified item", so the review can never become Approved in this session.
- The same leak happens when `save` fails in `resolve_unverified`, `create_request` (`history` keeps `['r1','r2']` while `active` is back to `r1`) and `amend` (`ledger.py:371`).

**B9. `resolve_unverified` accepts superseded reviews and escalated commits, which opens a push bypass (breaks SPEC §6)**
- `ledger.py:226-241` never checks `active_request_id` or `escalated`, and it calls `index.on_record_updated` for a review that isn't active.
- Push bypass: r1 `Approved` with `["U1"]`, then `create_request("r2",A)`, then `resolve_unverified("r1","U1","ev")`. Now `check_merge(A)` → `False` (Pending) but `check_push(A)` → `(True,'Push allowed by r1')`.
- Escalated: `escalate("r1")`, then `resolve_unverified("r1","U1",…)` is accepted.

## Majors

**M1. Escalating a stale review ID, then amending, bypasses the escalation.**
- `escalate` (`ledger.py:254-275`) doesn't check that the review is active, and `amend` (`ledger.py:322-337`) never checks whether the *source* commit is escalated.
- Repro: r1, r2 on `A`; r2 `Approved`; `escalate("r1",…)`. `check_merge(A)` is now `False`, but `amend(A,B,"carry",True)` succeeds and `B` passes both gates.

**M2. `amend` overwrites a rejection that already exists on the target commit.**
- `ledger.py:369-370` replaces `active_request_id` and resets `revision_rounds=0`. It doesn't check for an existing request or record on the target, and doesn't mark the old one Superseded.
- Repro: `B` has `rb`=`NeedsRevision`; `amend(A,B,…)` → `check_merge(B)` = `True`, rounds = 0.

**M3. One approval can be amended onto several commits.**
- Only the depth is limited; nothing records that the source approval has already been used.
- Repro: `amend(A,B)` then `amend(A,C)` both succeed, which conflicts with "At most 1 amend per approved review".

**M4. A review ID starting with `_` is lost on save, causing data loss and a raw `KeyError`.**
- `_strip_transient` also strips keys from the `requests` and `records` maps, but `commits[*].active_request_id` and `history` still point to them.
- Repro: `create_request("_r1",A)` and approve it. In memory merge → `True`; after reload merge → `False`. Then `create_request("r2",A)` raises `KeyError: '_r1'` (`ledger.py:68`), and the commit can never get a new request.

**M5. A commit can get permanently stuck.**
- Repro: NR, NR, `reopen_once`, `create_request("r3")`, `escalate("r3",…)`. Now `accept_current` fails (no record), `reopen_once` fails (already used), `create_request` fails (escalated) and `record_review` fails (escalated). Nothing can get the commit out.

**M6. Short SHAs are stored as separate commits.**
- `normalize_sha` (`models.py:24-30`) accepts any hex string of 7 or more characters as a commit SHA in `create_request` and `amend`.
- Repro: approve `"a1b2c3d"`, then `create_request(A)`. The commits stored are `['a1b2c3d', A]`. `check_merge("a1b2c3d")` → `True` because an exact match wins over the ambiguity check, while `check_merge(A)` → `False`.

**M7. Many invalid inputs raise exceptions other than `LedgerError` (breaks SPEC §1).**
- `changed_paths=[1]` → `AttributeError` (`policy.py:21`).
- `changed_paths=5`, `[b"security/x"]`, `verdict=["Approved"]` (`ledger.py:100`) and `required_unverified=5` → `TypeError`.
- A lone-surrogate review ID (`"r\ud800"`) → `UnicodeEncodeError`, and `storage.py:73-75` catches only `OSError`, so an orphaned `.ledger_*.tmp` file is left on disk (confirmed).

## Minors

- **m1.** `normalize_path` keeps leading `..`: `../security/x` passes as a repo path. Matching is case-sensitive (`Security/x` isn't protected, which matters on case-insensitive filesystems). A bare `security` or `auth` path doesn't match because the prefixes end in `/`.
- **m2.** Leaving out `changed_paths` makes `protected=False` (fails open), so tier-1 same-provider reviews are allowed whenever the caller omits paths.
- **m3.** `check_push(allow_tier0="no")` → `True`: any truthy value is accepted instead of strictly `True`.
- **m4.** `escalate` on a stale ID rewrites a historical record's status (`ledger.py:266-268`), which corrupts the audit trail.
- **m5.** The amend ID is built from `new_sha[:12]` (`ledger.py:339`). Two targets sharing a 12-character prefix collide, and a user can pre-create that ID to block an amend.
- **m6.** `storage.py`: no `fsync` on the directory after `os.replace` (durability on power loss), and `mkstemp` silently changes the ledger file's permissions to `0600`. `load` doesn't check `version` or the shape of each record, so a malformed record causes an `AttributeError` or `KeyError` later. `clone_state` drops unknown top-level keys.
- **m7.** `index.rebuild` can cache under a `None` key for a record without a SHA (`index.py:29-30`).
- **m8.** `verdict="PendingUnverified"` with no items is rejected, a rule the spec doesn't state. `NeedsRevision` with `required_unverified` is accepted without comment.
- **m9.** Providers are normalized only with `strip().lower()`, so a zero-width or full-width variant of "claude" counts as a different provider. This matches the spec's wording but is a real weakness.
- **m10.** Test gaps in `test_ledger.py`: nothing covers any reload scenario apart from one approval, ambiguous prefixes, `tier=True`, bare-string unverified items, `..` or `./` paths, batch resolve rollback, reopen followed by `PendingUnverified`, resolving superseded reviews, or `check_push` after a failed operation. Every Blocker above gets past the current suite.

Verdict: NEEDS_REVISION
