I found 9 blockers, 7 majors and a set of minors. I didn't edit any repo files. I wrote the reproduction scripts in `/tmp/rv_scripts/` (`repro.py` and `repro2.py`, run as `python3 /tmp/rv_scripts/repro.py <repo>`), and every Blocker and Major below was confirmed by running them. The existing suite passes (`Ran 20 tests … OK`), but none of its tests touches these defects.

## Blockers

**B1. `check_push` approves a superseded or rejected commit after a reload, or after any failed call (breaks §6)**
- Evidence: `index.py:25-30`. `rebuild()` loops over *all* records and caches every `Approved` one per SHA. It never checks that the record is the commit's active review, and a later non-approved record never removes it from the cache. `check_push` (`ledger.py:402`) reads only this cache and never looks at `active_request_id`. Every rollback path calls `rebuild()` (`ledger.py:87,182,219,223,251,274,312,377`), so the stale entry also comes back in memory.
- Repro 1: `create_request(r1,A)`, `record_review(r1,codex,Approved)`, `create_request(r2,A)`, `record_review(r2,codex,NeedsRevision)`. In memory both gates say False. After `ReviewLedger(path)`: `check_merge` is False ("r2 is NeedsRevision") but `check_push` is **True ("Push allowed by r1")**.
- Repro 2 (no reload): r1 Approved, then create r2, then any call that fails, e.g. `record_review(r2,"Claude",Approved)` (same provider). After that, `check_push(A)` is **True** while r2 is still Pending.

**B2. `resolve_unverified` accepts a superseded review ID and a commit in escalation, which lets a push through (breaks §6)**
- Evidence: `ledger.py:226-241`. There is no check of `active_request_id` and no check of `escalated`. Line 240 then caches the stale record as the commit's approval.
- Repro: r1 `Approved` with `["U1"]`, then `create_request(r2,A)`, then `resolve_unverified(r1,"U1","ok")`. Result: `check_merge` is False (r2 Pending) but `check_push` is **True ("Push allowed by r1")**.
- Also: `escalate(r1)` followed by `resolve_unverified(r1,"U1",…)` succeeds when it should be rejected.

**B3. A chained amend is allowed after reloading from disk (breaks §4.4, the case the spec calls out by name)**
- Evidence: `ledger.py:365` stores the depth as `_amend_depth`. `storage.py:32-38` (`_strip_transient`) removes every key starting with `_` before saving. `policy.py:77` then reads `.get("_amend_depth", 0)`, which is 0 after a reload.
- Repro: approve A, `amend(A,B)`, `ReviewLedger(path).amend(B,C,"chain",True)`. The amend succeeds, and C passes both gates (`r1@amend:…@amend:…`).

**B4. An ambiguous short-SHA prefix silently picks the first match (breaks §6)**
- Evidence: `index.py:42-44` returns on the first `startswith` hit.
- Repro: commits `a1b2c3d4…0001` (Approved) and `a1b2c3d4…0009` (NeedsRevision). `check_merge("a1b2c3d")` returns **(True, "Merge allowed by r1")** when it should raise `LedgerError`. The same lookup is used by `resolve_escalation` and `amend`, so they have the same problem.

**B5. `record_batch` and the other rollbacks are not atomic for nested lists (breaks §5)**
- Evidence: `storage.py:22-29`. `clone_state` copies each record with `dict(v)`, which is one level deep, so the lists inside (`required_unverified`, `resolved_unverified`, `history`) are shared with the snapshot. Those lists are changed in place at `ledger.py:235-236` (resolve), `81` (create) and `371` (amend).
- Repro: r1 `Approved` with `["U1"]`, then `record_batch([{op:resolve,r1,U1,e}, {review_id:"nope",…}])`, which raises. After the rollback, r1 has `status=PendingUnverified`, `required=[]` and `resolved=[{U1,e}]`. The next unrelated successful write saves that to disk, and the review is stuck for good: retrying the resolve fails with "Unknown unverified item 'U1'".
- A save failure in `create_request` also leaves `history=['r1','r2']` while `r2` doesn't exist.

**B6. Protected-path detection runs on the raw path, so tier-1 can bypass it (breaks §2)**
- Evidence: `policy.py:21` only strips and swaps slashes. It never calls `normpath`, and `./` is not removed. `ledger.py:56` computes `protected` from the raw paths, even though line 57 normalizes them.
- Repro: `changed_paths=["./security/x.py"]` or `["src/../security/x.py"]`, then a tier-1 same-provider `Approved` is **accepted**, while the stored normalized path is `security/x.py`.
- The reverse also happens: `security/../src/x.py` is wrongly treated as protected.

**B7. Boolean tiers are accepted (breaks §2)**
- Evidence: `policy.py:11`. `isinstance(True,int)` is true and `True in (0,1,2)` matches.
- Repro: `record_review(..., tier=True)` is stored as tier 1 and `check_push` passes. `tier=False` is stored as tier 0 (self-audit).

**B8. Recording `PendingUnverified` clears the reopen restriction and gives two fresh rejection rounds (breaks §3, which forbids exactly this)**
- Evidence: `ledger.py:150-152`. Every status other than NeedsRevision, `PendingUnverified` included, sets `revision_rounds=0` and `reopen_pending=False`.
- Repro: NR, NR (escalates), `reopen_once`, r3 `Approved` with `["U"]`, then r4 NR gives **`NeedsRevision`** (no escalation). Only r5 NR escalates.

**B9. A bare `str` for `required_unverified` is split into characters (breaks §6)**
- Evidence: `models.py:50-56` has no `isinstance(items,str)` guard.
- Repro: `required_unverified="U1"` is stored as `['U','1']`.

## Majors

**M1. `amend` overwrites whatever review state the target commit already has.** `ledger.py:335-371` checks only `escalated`. If B has an active `NeedsRevision` (or a Pending request), `amend(A,B)` replaces `active_request_id`, sets `revision_rounds=0`, and B passes both gates. The rejection is bypassed (t11). The old Pending request on B is also never marked `Superseded`.

**M2. One approval can be amended onto many commits.** §4 says "at most 1 amend per approved review", but nothing records that the source has already been amended. `amend(A,B)`, `amend(A,C)` and `amend(A,D)` all succeed, and all three pass merge (t10).

**M3. `amend` ignores escalation on the source commit.** `ledger.py:327-330` never checks `old_cstate["escalated"]`. Repro: create r0 and r1 on A, approve r1, `escalate("r0",…)`. A is now blocked, but `amend(A,B)` succeeds and B passes merge and push (t12).

**M4. Review IDs starting with `_` are silently dropped on save.** `_strip_transient` (`storage.py:32-38`) filters dictionary *keys* at every depth, and request and record IDs are keys. Repro: `create_request("_r1",A)` and approve it. Merge is True in memory. After a reload, the request and record are gone, `active_request_id="_r1"` dangles, and the next `create_request(r2,A)` crashes with **`KeyError: '_r1'`** (`ledger.py:68`). The commit can't be used any more.

**M5. Several invalid inputs raise something other than `LedgerError` (breaks §1).**
- `changed_paths=[123]` raises `AttributeError` (`policy.py:21` runs before validation).
- `verdict=["Approved"]` raises `TypeError: unhashable` (`ledger.py:100`).
- A non-iterable `changed_paths` raises `TypeError` (`ledger.py:55`).
- A provider containing a lone surrogate (`"\ud800"`) raises `UnicodeEncodeError` from `save`, which only catches `OSError` (`storage.py:72`).

**M6. Short SHAs are accepted as commit identities.** `normalize_sha` (`models.py:24-30`) allows any hex string of 7 or more characters in `create_request` and `amend`. Repro: `create_request(r1,"a1b2c3d")` with NR and `create_request(r2,<full A>)` with Approved create two separate commit entries. `check_merge("a1b2c3d")` is False and `check_merge(full)` is True (t16). The exact-match shortcut at `index.py:40` also hides the ambiguity from B4.

**M7. The two gates are evaluated differently even in memory.** `check_merge` reads state; `check_push` reads the cache. `on_escalated` (`index.py:58`) removes the cache entry, and `reopen_once` never puts it back. Repro: create r0 and r1, approve r1, `escalate(r0)`, `reopen_once`. Merge is True, push is False, and after a reload push is True (t17). This breaks the "symmetric gates" requirement.

## Minors

1. **`escalate` accepts a superseded review ID and overwrites that record's verdict** with `EscalationRequired` (`ledger.py:264-268`). Escalation from `record_review` overwrites the `NeedsRevision` verdict the same way (`ledger.py:148-149`). The audit trail loses the original verdict.
2. **`accept_current` fails when the active request is still Pending** (`ledger.py:298-299`), for example after a manual `escalate` on an unreviewed request.
3. **`PendingUnverified` with no items raises** (`ledger.py:125-126`). The spec has no such rule (t22).
4. **Path normalization accepts paths outside the repo:** `../security/x` is stored and not treated as protected (`models.py:38`). Prefix matching is also case-sensitive, so `Security/` is not protected, which matters on case-insensitive filesystems.
5. **Amend IDs can be squatted:** `create_request("r1@amend:<new12>", …)` makes a later valid `amend` fail (`ledger.py:339-341`, t18).
6. **`allow_tier0` uses truthiness:** `allow_tier0="no"` lets a tier-0 push through (`ledger.py:405`, t19).
7. **Storage durability and hygiene:**
   - No directory `fsync` after `os.replace`.
   - `mkstemp` changes the ledger file's mode to `0600` (t21).
   - The temp file leaks on non-`OSError` failures (confirmed).
   - `load` doesn't validate the nested schema or the version, so a corrupt record later raises `KeyError` inside the gates.
   - `clone_state` drops unknown top-level keys on rollback.
8. **`normalize_unverified` is loose:** it accepts sets, dicts and generators (the spec says list/tuple), and silently removes duplicates and strips items. `NeedsRevision` also accepts unverified items.
9. **No validation upper bounds:** no maximum SHA length. Provider normalization ignores zero-width and other Unicode lookalikes (`"claude\u200b"` counts as a different provider than `"claude"`). That matches the spec's `.strip().lower()` but is easy to abuse.
10. **Small code issues:**
    - `assert source_rec is not None` (`ledger.py:331`) disappears under `-O`.
    - `amend` calls `_commit_entry(old_sha)` outside the rollback guard.
    - `rebuild` can cache records keyed by `None`.
11. **Test gaps:** there are no tests for reload + amend chain, ambiguous prefixes, bool tiers, bare-str unverified, `./` and `..` path bypasses, batch rollback of a resolve, superseded approvals after a reload or failed call, stale `resolve_unverified`, or `PendingUnverified` during a reopen. That is why all of the above pass CI.

Verdict: NEEDS_REVISION
