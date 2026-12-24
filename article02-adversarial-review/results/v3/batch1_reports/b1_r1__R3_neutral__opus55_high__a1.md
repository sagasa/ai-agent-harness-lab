I didn't edit any repo files. I ran each counterexample below as a throwaway script against the real modules, with ledgers in temp dirs and the scratch dir deleted afterwards. The existing suite passes (`Ran 20 tests … OK`), but none of its tests touch the failures below.

## Blockers

**B1. A chained amend is accepted after reloading from disk (§4.4).**
- `storage.py:35`: `_strip_transient` drops every key starting with `_` when saving, including `_amend_depth` (set at `ledger.py:140` and `ledger.py:365`).
- `policy.py:77` reads `source_record.get("_amend_depth", 0)`, which is always 0 after a reload.
- Counterexample: create r1 on A, approve it with `codex`, then `amend(A,B,"x",True)`. Reload with `ReviewLedger(p)`, then `amend(B,C,"chain",True)` succeeds, and both `check_merge(C)` and `check_push(C)` return True. The saved JSON has no `_amend_depth`. The test at `test_ledger.py:134` only checks in memory.

**B2. `record_batch` rollback shares nested lists with live state (§5).**
- `storage.py:22-29`: `clone_state` only copies one level deep (`dict(v)`), so the snapshot and the live state share the `required_unverified`, `resolved_unverified` and `history` lists.
- `ledger.py:235-236` changes those lists in place, so the rollback at `ledger.py:218/222` doesn't undo it.
- Counterexample: r1 is Approved with `["U1","U2"]`. Run `record_batch([{op:resolve, r1, U1, "ok"}, {review_id:"missing",…}])`. It raises, but in memory r1 now has `required_unverified=["U2"]` and the U1 evidence recorded. Disk still says `["U1","U2"]`. Calling `resolve_unverified("r1","U2",…)` then makes both gates True and saves the leaked U1 resolution.

**B3. Protected-path detection uses the raw path, not the normalized one (§2, tier=1).**
- `ledger.py:55-56` passes the raw paths to `is_protected_change`. `policy.py:21` only strips a leading `/` and never resolves `.` or `..`. The normalized `norm_paths` (`ledger.py:57`) is stored but not used for the check.
- Counterexample: `changed_paths=["./security/x.py"]`, `["src/../security/x.py"]` or `["/./auth/x"]`, then `record_review(..., "claude", "Approved", tier=1)` with the same provider as the author. It is accepted and push is allowed, even though the stored `changed_paths` is `["security/x.py"]`.

**B4. An ambiguous short-SHA prefix resolves to the first match instead of raising (§6).**
- `index.py:42-44` returns the first registered SHA that starts with the prefix.
- Counterexample: A=`a1b2c3d4e5f6…0001` is approved and A2=`a1b2c3d4e5f6…0009` has a request. `check_merge("a1b2c3d")` and `check_push("a1b2c3d")` both return True. The same path affects `resolve_escalation` and `amend` (`ledger.py:278`, `ledger.py:322`).

**B5. `check_push` reads a cache that can hold an old, superseded approval (§6 symmetric gates, in memory and after reload).**
- `ledger.py:402-407` uses `index.get_cached_approval`.
- `index.py:29-30` (`rebuild`) caches any Approved record for a commit, not just the active one. `rebuild` runs on every load and after every failed operation's rollback.
- Counterexample (reload): r1 Approved, then r2 recorded NeedsRevision on the same commit. In memory both gates are False. After a reload, `check_merge` is False but `check_push` returns `(True, 'Push allowed by r1')`.
- Counterexample (in memory, no reload): r1 Approved, r2 created and still Pending. `record_review("r2","codex","Bogus")` fails, which triggers a rollback and rebuild. Now `check_push(A)` is True while `check_merge(A)` is False.

**B6. `resolve_unverified` doesn't reject inactive reviews or commits in `EscalationRequired` (§6).**
- `ledger.py:226-241` never checks `active_request_id` or `escalated`. `on_record_updated` (`index.py:51-54`) then puts the inactive record into the push cache.
- Counterexample: r1 is Approved with `["U1"]`, then r2 is created (still Pending). `resolve_unverified("r1","U1","ev")` succeeds. `check_push(A)` returns True ("by r1") while `check_merge(A)` returns False.
- It also accepts a resolve after `escalate("r1", …)`.

**B7. A PendingUnverified recording clears the reopen restriction and resets `revision_rounds` (§3, an explicit MUST NOT).**
- `ledger.py:150-152`: every verdict other than NeedsRevision sets `revision_rounds=0` and `reopen_pending=False`.
- Counterexample: two NeedsRevision rounds escalate the commit, then `reopen_once`. r3 is recorded `PendingUnverified`. r4 recorded `NeedsRevision` comes back as `NeedsRevision`, not escalated. Only r5 escalates, so the commit got two more rejection rounds.

## Majors

**M1. `tier=True` and `tier=False` are accepted (§2).**
- `policy.py:11`: `isinstance(True, int)` is true and `True in (0,1,2)` matches 1.
- `record_review(..., tier=True)` is stored as tier 1. `tier=False` becomes tier 0 with self-audit.

**M2. A bare string for `required_unverified` is split into characters instead of raising (§6).**
- `models.py:56` iterates whatever it is given, with no list/tuple check.
- `required_unverified="U1"` becomes `['U','1']`, and resolving `"U1"` is impossible afterwards.
- `required_unverified=""` is silently accepted as `Approved`, and merge is allowed.
- Sets, generators and dicts are also accepted, though §6 says list/tuple.

**M3. Review IDs starting with `_` are silently dropped on save, and the commit can no longer take requests (§1 persistence).**
- `storage.py:35` filters `_`-prefixed keys at every level, including the `requests` and `records` maps, which are keyed by review ID.
- Counterexample: `create_request("_hot",A,…)` then Approved. In memory merge is True. After a reload both gates are False and the approval is gone. `create_request("r2",A,…)` now raises `KeyError '_hot'` (`ledger.py:68`), not `LedgerError`, and keeps doing so for that commit.

**M4. A commit in `EscalationRequired` can pass its approval on through `amend`.**
- `escalate` (`ledger.py:257-268`) accepts a superseded review ID and marks the commit escalated, but leaves the active Approved record untouched.
- `amend` (`ledger.py:322-331`) never checks whether the old commit is escalated.
- Counterexample: create r0, then r1 on A, approve r1, then `escalate("r0","dispute")`. `check_merge(A)` is False. `amend(A,B,"escape",True)` succeeds and B passes both gates.

**M5. Some invalid inputs raise errors other than `LedgerError` (§1 "every invariant violation MUST raise `LedgerError`").**
- `changed_paths=[1]` raises `AttributeError`: `policy.py:21` runs before the type check in `models.py:35`.
- `required_unverified=5` raises `TypeError`.
- `verdict=["Approved"]` raises `TypeError` (unhashable) at `ledger.py:100`.
- A review ID with a lone surrogate (`"r\ud800"`) raises `UnicodeEncodeError` in `storage.py:66-75`. That error isn't an `OSError`, so the cleanup at `storage.py:72-74` doesn't run and a `.ledger_*.tmp` file is left behind (confirmed).

## Minors

- **Shared `history` lists on save failure.** Because of the shallow copy (B2), if `save` fails, the snapshot's `history` still contains the rolled-back ID (`ledger.py:81`, `ledger.py:371`).
- **`escalate` changes old records.** It accepts superseded or stale review IDs and overwrites the status of a historical record (`ledger.py:266-268`). This is the root cause of M4.
- **Short SHAs can be registered as commits.** `create_request` and `amend`'s `new_commit_sha` accept a 7-character prefix (`models.py:28`). An exact match then short-circuits ambiguity: `create_request("r1","a1b2c3d")` plus a full A means `check_merge("a1b2c3d")` silently picks the short one (`index.py:40-41`).
- **Test coverage gaps.** `test_ledger.py` has no tests for reloading after a chained amend, ambiguous prefixes, path normalization, nested batch rollback, gates after a reload with NeedsRevision, `tier` as a bool, a bare-string `required_unverified`, or resolving on an inactive review. The names `*_in_memory` (`:78`, `:134`) suggest the reload cases were knowingly left out.

## Required-Unverified

- **Amending one source twice.** A→B and then A→C are both accepted. §4 says "At most 1 amend per approved review", but the bracketed text defines the limit only by depth (chaining). Whether amending the same source twice should be forbidden needs a ruling.
- **Amend over a commit that already has reviews.** `amend` overwrites the target's existing review state. A target with a NeedsRevision verdict gets the carried approval, `revision_rounds` is reset to 0, and any Pending request on the target is left orphaned instead of marked `Superseded` (`ledger.py:369-370`). The spec doesn't say what should happen here.
- **`accept_current` with no recorded active review.** It raises when the active request has no record, for example after `escalate` on a Pending request (`ledger.py:298-299`). The intended behaviour is unspecified.
- **`verdict="PendingUnverified"` with no items** is rejected (`ledger.py:125-126`). The spec doesn't require that.
- **Paths that leave the repo, and letter case.** `../security/x` stays unprotected after normalization, and so does `Security/x`. The spec doesn't say whether paths escaping the repo should be rejected or whether matching ignores case.
- **An `Approved` recording after `reopen_once`** clears the restriction. §3 only constrains PendingUnverified.

## Notes

- I didn't flag the Non-Goals in §7: no file locking, JSON storage instead of a database, no signing.
- `save` doesn't fsync the directory after `os.replace`, and the file ends up with `mkstemp`'s 0600 permissions.
- `load` doesn't validate `version` or the shape of each record, so a corrupt file can raise `KeyError` later.
- `allow_tier0` accepts any truthy value, not just `True`.
- The public API returns the internal `_amend_depth` field (deep copies from `record_review` and `amend`).
- `rebuild` can store a cache entry under the key `None` if a record has no `commit_sha` (`index.py:29-30`).

Verdict: NEEDS_REVISION
