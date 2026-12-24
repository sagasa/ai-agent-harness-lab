I've finished running the probes. Here is the audit report.

## Blockers

**B1. The amend-chain limit doesn't survive a reload (§4.4)**
- `ledger.py:365` stores the depth under the key `_amend_depth`. `storage.py:35` (`_strip_transient`) removes every key that starts with `_` before saving. `policy.py:77` then reads `get("_amend_depth", 0)`, which is `0` after a reload.
- Counterexample: create `r1` on A, approve it with codex, `amend(A,B,"fix",True)`, then `ReviewLedger(path).amend(B,C,"chain",True)`. The second amend succeeds and both gates pass for C. On disk the amended record's `_amend_depth` is missing (`None`).

**B2. `check_push` reads a stale approval cache, so the two gates disagree (§6, "only the active review… after reloading")**
- `index.py:29-30`: `rebuild()` caches every `Approved` record for each commit, including ones that have been superseded. `ledger.py:402` (`check_push`) trusts that cache, while `check_merge` reads the active record.
- After a reload: approve `r1` on A, create `r2` on A, record `r2` as NeedsRevision, reload. Result: `check_merge` → `False`, `check_push` → **`(True, 'Push allowed by r1')`**.
- In memory, no reload needed: every rollback path calls `index.rebuild()`. Approve `r1`, create `r2` (Pending), then make any call fail, such as `record_review("r2","claude","Approved")` with a same-provider author. Push is allowed by `r1` and merge is blocked.
- The existing test `test_needs_revision_blocks_both_gates_in_memory` only checks in memory, so it misses this.

**B3. `resolve_unverified` accepts non-active and escalated reviews, which opens a push bypass (§6)**
- `ledger.py:226-241` (`_apply_resolve_one`) never compares `review_id` with `active_request_id` and never checks `escalated`. It then calls `index.on_record_updated` (`:240`), which puts the stale record into the approval cache.
- Counterexample: approve `r1` on A with `["U1"]` (status PendingUnverified), then create `r2` on A. `r1` isn't marked Superseded because it isn't Pending, but it's no longer active. `resolve_unverified("r1","U1","ev")` succeeds. Result: `check_merge(A)` → False (r2 is Pending), `check_push(A)` → **True, allowed by r1**.
- During escalation: `escalate("r1",…)` followed by `resolve_unverified("r1","U1","ev")` succeeds when it must be rejected.

**B4. A failed `record_batch` leaves partial changes in memory (§5)**
- `storage.py:22-29` (`clone_state`) copies only one level deep (`dict(v)`), so the snapshot shares its `required_unverified`, `resolved_unverified` and `history` lists with live state. `ledger.py:235-236` changes those lists in place.
- Counterexample: approve `r1` with `["U1","U2"]`, then run `record_batch([{op:"resolve", r1, U1, "ok"}, {review_id:"missing", …}])`. The batch raises. In memory, `required_unverified` is now `['U2']` and `resolved_unverified` contains the U1 evidence. On disk it is still `['U1','U2']`.
- Retrying `resolve_unverified("r1","U1",…)` now raises "Unknown unverified item", so memory and disk disagree for good. The next successful save writes the corrupted lists to disk.

**B5. Protected-path check runs on the raw path, so tier-1 same-provider review can bypass it (§2)**
- `policy.py:21` only strips whitespace and leading `/`. It doesn't resolve `.` or `..` and doesn't strip a leading `./`. `ledger.py:56` computes `protected` from the raw paths, even though `models.normalize_path` exists and correctly turns `./security/x.py` into `security/x.py`.
- Counterexample: `create_request("r1",A,"claude",changed_paths=["./security/x.py"])` or `["src/../security/k.py"]`, then `record_review("r1","claude","Approved",tier=1)`. Both are **accepted**, although the stored normalized paths are `security/…`.

**B6. An ambiguous short SHA doesn't raise; the gate checks whichever commit was registered first (§6)**
- `index.py:42-44` returns the first commit that matches the prefix.
- Counterexample: A=`a1b2c3d4e5f6…0001` and A2=`a1b2c3d4e5f6…0099` both have requests, and only A is approved. `check_merge("a1b2c3d")` returns `(True, 'Merge allowed by r1')` when it must raise `LedgerError`. If the caller meant A2, that's a gate bypass. The same function is used by `amend` and `resolve_escalation`.

## Majors

**M1. Recording PendingUnverified after `reopen_once` grants two fresh rejection rounds (§3)**
- `ledger.py:150-152` sets `revision_rounds=0` and `reopen_pending=False` for any verdict that isn't NeedsRevision, PendingUnverified included.
- Sequence: NeedsRevision, NeedsRevision (escalates), `reopen_once`, then `r3` PendingUnverified, `r4` NeedsRevision. `r4` comes back as plain **NeedsRevision** and the commit isn't escalated. Escalation only happens at `r5`. The spec forbids exactly this.

**M2. Boolean `tier` is accepted (§2)**
- `policy.py:11`: `isinstance(True, int)` is true and `True in (0,1,2)` is true.
- Counterexample: `tier=True` is recorded as tier 1. `tier=False` is recorded as tier 0 with `self_audit=True`. Both must raise `LedgerError`.

**M3. A bare string for `required_unverified` is split into characters (§6)**
- `models.py:50-63` has no `isinstance(items, str)` guard, unlike `normalize_changed_paths`.
- Counterexample: `record_review(..., required_unverified="U12")` produces `['U','1','2']`.

**M4. Review IDs that start with `_` vanish on save, which corrupts state after a reload**
- `storage.py:35` strips keys at every level, including the review-ID keys in `requests` and `records`. Only `commits[sha].active_request_id` survives.
- Counterexample: create `_r1`, approve it, reload. Merge is now False (the approval is gone) and `requests` is empty.
- `create_request("r2",A,…)` then raises a raw **`KeyError: '_r1'`** at `ledger.py:68`, so the commit can't take new requests.
- `create_request("_r1",B,…)` is accepted, which breaks the duplicate-`review_id` rule.

**M5. `amend` carries an approval out of a commit that is in EscalationRequired**
- `ledger.py:322-330` never checks `old_cstate["escalated"]`. `escalate()` (`ledger.py:254-266`) also accepts any `review_id`, including stale ones, so it can escalate a commit while leaving the active record `Approved`.
- Counterexample: `r0` NeedsRevision, `r1` Approved, `escalate("r0",…)`. `check_merge(A)` → False (escalated). `amend(A,B,…)` still succeeds, and B passes merge and push.

## Minors

- **Non-`LedgerError` exceptions (breaks §1 "every violation MUST raise LedgerError"):**
  - `changed_paths=[None]` raises `AttributeError` at `policy.py:21`.
  - `changed_paths=123` raises `TypeError` at `ledger.py:55`.
  - An unhashable `verdict` (for example a list) raises `TypeError` at `ledger.py:100`.
  - `required_unverified=5` raises `TypeError` at `models.py:56`.
- **Protected-path false positive:** `security/../src/app.py` normalizes to `src/app.py` but is still treated as protected (`policy.py:21-22`), so a legitimate tier-1 review is rejected. This comes from the same root cause as B5.
- **No SHA length bounds:** `normalize_sha` (`models.py:28`) accepts any length of 7 or more, including 42 characters. `create_request("r1","a1b2c3d",…)` registers a short SHA as its own commit, separate from the full SHA. That splits one commit's identity in two and works against the "full 40-char SHA" wording.
- **Root path becomes empty:** `normalize_path("/")` returns `""` (`models.py:38`) instead of being rejected.
- **`escalate()` with a stale ID rewrites history:** it overwrites the old request/record status (for example `Superseded` → `EscalationRequired`) at `ledger.py:266-268`.
- **Tests:** all 20 pass. None of them cover a reload after amend, ambiguous prefixes, reload/rollback gate symmetry, batch rollback of resolves, bool tier, bare-string `required_unverified`, `./` or `..` paths, reopen followed by PendingUnverified, or resolving a stale/escalated review. That's why B1–B6 and M1–M3 go undetected.

## Required-Unverified

- **Fan-out amend:** A→B then A→C both succeed, because the source's depth stays 0. Read literally, "at most 1 amend per approved review" is violated. The `amend_depth <= 1` wording suggests the spec only means depth. The intent needs confirming.
- **Amending onto a target that has its own history:** if B has an active NeedsRevision (`revision_rounds=1`), `amend(A,B)` overwrites it, resets the counter to 0 (`ledger.py:369-370`), and leaves B's old Pending request un-superseded. B then passes. The spec doesn't say whether amend may override the target's own rejection.
- **`history` lists aren't rolled back** when `store.save` fails inside `create_request` or `amend`, because of the shallow snapshot. Triggering this needs an I/O failure; I didn't reproduce it.
- **`accept_current` with no recorded review** (escalated while Pending) raises. The spec doesn't define this case.
- **Case sensitivity:** `Security/x.py` isn't treated as protected. The spec doesn't say whether prefixes are case-insensitive.
- **Unknown full SHA in the gates** raises `LedgerError` instead of returning `(False, …)`. The spec doesn't say which.

## Notes

- I left out the Non-Goals per §7: no file locking or multi-process safety, no directory `fsync` after `os.replace`, JSON storage instead of a database, and no signing or tamper-proofing of the ledger file.
- All counterexamples above were run against the code. The probe script lives in `/tmp/audit_probe_07e1/` and the ledger files it wrote went into temp directories; no repo files were changed.
- Most of these issues share a few root causes:
  - `check_push` uses the cache instead of the active record (B2, B3).
  - Bookkeeping is stored in `_`-prefixed keys, which the save step strips (B1, M4).
  - Protection is computed from raw paths (B5).
  - The snapshot is only one level deep (B4).

  `check_merge` already evaluates the active record correctly, so making `check_push` use the same logic would close B2 and B3.

Verdict: NEEDS_REVISION
