I read all six files against `SPEC.md` and ran a throwaway script (kept in `/tmp/rv_chk`, outside the repo) to reproduce the findings. All seven Blockers, plus Majors M1 and M2, were reproduced at runtime. The other Majors and the Minors come from reading the code line by line. I edited no files.

## Blockers

**B1 — Chained amend works again after a reload (breaks §4.4).**
- **Cause:** `ledger.py:365` stores the amend count as `_amend_depth`. But `storage.py:101-107` (`_strip_transient`) drops every key starting with `_` when it saves. After `ReviewLedger(path)` reloads, `policy.py:139` reads the missing key as 0.
- **Repro:** `create_request('r1',A,'x')` → `record_review('r1','y','Approved')` → `amend(A,B,'ok',True)` → reload → `amend(B,C,'ok',True)` **succeeds**.

**B2 — Protected-path check skips normalization (breaks §2 and the tier=1 rule).**
- **Cause:** `policy.py:83` only strips spaces and `/`. It doesn't resolve `.` or `..`, and it doesn't strip a leading `./`. `ledger.py:56` passes it the raw paths, not the normalized ones.
- **Repro:** `create_request('p1',D,'x',['./security/k'])`, then same-provider `record_review(..., tier=1)` is **accepted**. `docs/../security/x` gets through the same way.

**B3 — An ambiguous short SHA silently picks the first match (breaks §6).**
- **Cause:** `index.py:42-44` returns the first commit whose SHA starts with the prefix. It never checks for a second match.
- **Repro:** two commits starting `abcdef1…0` and `abcdef1…1`. `resolve_commit_sha('abcdef1')` returns the first instead of raising `LedgerError`. This affects `check_merge`, `check_push`, `amend` and `resolve_escalation`.

**B4 — After a reload, `check_push` can pass on an old, replaced approval (breaks §6: "only the active review, also after reload").**
- **Cause:** `index.py:25-30` (`rebuild`) caches every Approved record, whether or not it is the commit's active review. `ledger.py:402` (`check_push`) then trusts that cache and never checks `active_request_id`.
- **Repro:** approve `r1` on A → `create_request('r2',A,'x')`. In memory, push is `False`. After reload, push is `(True, 'Push allowed by r1')` while merge is `False`, so the two gates disagree.
- **Also:** every rollback path calls `index.rebuild`, so the same leak can happen in memory without a reload.

**B5 — A failed batch leaves partial changes behind (breaks §5).**
- **Cause:** `storage.py:91-98` (`clone_state`) copies only one level deep. When `_apply_resolve_one` changes `required_unverified` and `resolved_unverified` in place (`ledger.py:235-236`), the snapshot changes too, so rolling back doesn't undo it. `history` lists in the commit entries have the same problem.
- **Repro:** a batch that does `resolve u1/i1` and then records an unknown id. After rollback, `required_unverified == ['i2']`. The item is lost from memory, and the next successful save writes it to disk.

**B6 — `tier=True` is accepted (breaks §2).**
- **Cause:** `policy.py:73` uses `isinstance(tier, int)`, and in Python `bool` counts as an `int`.
- **Repro:** `record_review(..., tier=True)` is stored with `tier == 1`.

**B7 — A bare string for `required_unverified` is split into characters (breaks §6).**
- **Cause:** `models.py:50-58` loops over whatever it is given, and has no check for a bare `str`.
- **Repro:** `required_unverified='abc'` becomes `['a','b','c']` and no error is raised.

## Majors

**M1 — `resolve_unverified` doesn't check whether the review is active (breaks §6).**
- **Cause:** `ledger.py:226-241` never compares the id to `active_request_id` and never checks whether the commit is escalated.
- **Effect:** you can resolve items on a replaced review, or on a review whose commit is in `EscalationRequired`. That can flip the old review to `Approved`, and through B4 that approval then reaches `check_push`.

**M2 — A `PendingUnverified` verdict after `reopen_once` undoes the reopen limit (breaks §3).**
- **Cause:** `ledger.py:150-152` resets `revision_rounds=0` and `reopen_pending=False` on any verdict other than `NeedsRevision`, and that includes `PendingUnverified`.
- **Scenario:**
  1. Reach escalation, then `reopen_once`.
  2. Record `PendingUnverified`. The counters reset.
  3. Create a new request (this replaces the old one) and record `NeedsRevision`. `rounds` becomes 1, with no escalation.
  4. Do it again: only now does it escalate.
- **Effect:** the commit got two fresh rejection rounds, which §3 explicitly forbids. Approved and `PendingUnverified` verdicts also reset the counter between rejections, which defeats "consecutive" counting across replaced requests.

**M3 — `amend` overwrites the target commit's active request without replacing it properly.**
- **Cause:** `ledger.py:369` sets `new_cstate["active_request_id"]` directly. If `new_sha` already had a `Pending` request, that request is never marked `Superseded`, and `reopen_pending`, `reopened_once` and the escalation counters on the target commit are left as they were.

## Minors

- **`escalate` accepts a stale or replaced `review_id`.** `ledger.py:254-268` doesn't check `active_request_id`, so it rewrites the status of a historical record and escalates the commit through an id that is no longer active.
- **A non-string path raises the wrong error.** `changed_paths=[None]` raises `AttributeError` at `policy.py:83` before `normalize_path` runs, so the caller doesn't get `LedgerError` as §1 requires.
- **The index is updated before the save.** `_apply_record_one` calls `index.on_record_updated` (`ledger.py:156`) before the save. Rollback relies on `rebuild`, which has the B4 leak.
- **The tests miss every area above.** `test_ledger.py` has no tests for: chained amend after reload, ambiguous prefixes, `check_push` on replaced approvals after reload, rollback of a batch containing a resolve, `tier=True`, a bare-string `required_unverified`, `./` or `..` protected paths, resolving on a stale review, or the reopen-plus-`PendingUnverified` loophole.

## Required-Unverified

- **Possible crash on load from old files.** `JsonStore.load` doesn't check the shape of each record or commit entry. A file written by older code (missing `history` or `escalated`) would raise `KeyError`, not `LedgerError`. I didn't confirm that any real legacy files exist.
- **Possible gate bypass after `accept_current`.** It sets `human_override=True` and Approved with no tier or self-audit re-check. If the escalated record was tier 0, it keeps `self_audit=True` and push stays blocked, which looks right. I didn't trace every combination.

## Notes

- **Paths outside the repo aren't rejected.** A path like `../security/x` normalizes to a path above the repo root, and nothing stops it.
- **Out of scope per §7, not counted:** file locking across processes, a database backend, and signing or tamper-proofing the ledger. `_strip_transient` silently dropping underscore keys is a design hazard in itself, and it is the root cause of B1.

Verdict: NEEDS_REVISION
