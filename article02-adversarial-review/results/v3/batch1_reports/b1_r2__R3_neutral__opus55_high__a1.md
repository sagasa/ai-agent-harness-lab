## Blockers

**B1. A chained amend is accepted after reloading from disk (violates §4.4).**
- `ledger.py:140` and `ledger.py:365` store the amend depth under the key `_amend_depth`.
- `storage.py:32-38`: `_strip_transient` drops every key that starts with `_` when saving (`storage.py:64`).
- After a reload the key is gone, so `policy.py:77` reads `.get("_amend_depth", 0)` as 0 and lets the amend through.
- Counterexample: `create_request("r1",A,"claude")`, `record_review("r1","codex","Approved")`, `amend(A,B,"x",True)`. In memory, `amend(B,C,...)` correctly raises. With `ReviewLedger(path).amend(B,C,"y",True)` it succeeds and returns `_amend_depth=1`.

**B2. `check_push` accepts an old superseded approval after a reload, or after any failed operation (violates §6 and §1).**
- `index.py:23-30`: `rebuild()` caches every record whose status is `Approved`, whether or not it is the commit's active review, and never clears the entry for a later non-approved record.
- `ledger.py:402-407`: `check_push` trusts that cache and never checks it against `active_request_id`.
- `rebuild()` runs on every load (`ledger.py:29`) and on every rollback (for example `ledger.py:87`, `182`, `223`, `251`). So any rejected call corrupts the gate in memory too.
- Counterexamples (all reproduced):
  - r1 Approved, then `create_request("r2",A)`, then reload: `check_merge` → False, `check_push` → **True ("Push allowed by r1")**.
  - Same setup with no reload, then `record_review("r2","codex","Bogus")` (raises): `check_push` → **True** in memory.
  - r2 recorded `NeedsRevision`, then reload: `check_merge` → False, `check_push` → **True**.

**B3. `resolve_unverified` accepts superseded reviews and escalated commits (violates §6), which opens an invalid push.**
- `ledger.py:226-241`: `_apply_resolve_one` never checks `active_request_id` or `escalated`.
- It then calls `index.on_record_updated` (`ledger.py:240`), which puts the stale record into the approval cache.
- Counterexample: r1 `Approved` with `["U1"]`, then `create_request("r2",A)`, then `resolve_unverified("r1","U1","ok")` succeeds. Now `check_merge(A)` → False and `check_push(A)` → **True**, all in memory.
- Escalated case: r1 PendingUnverified, `escalate("r1","why")`, then `resolve_unverified` succeeds (items become `[]`).

**B4. Protected-path check can be bypassed with `.` / `..` segments (violates §2).**
- `policy.py:16-24`: `is_protected_change` only strips and removes leading `/`. It does not resolve `.`/`..`, and `lstrip("/")` does not remove a leading `./`.
- `ledger.py:56` computes `protected` from the raw paths. The normalized `norm_paths` (`ledger.py:57`) are stored but never used for the check.
- Counterexample: `changed_paths=["./security/x.py"]`, `["src/../auth/k.py"]` or `["a/./../infra/tf"]`, followed by `record_review(..., "claude", "Approved", tier=1)` with the author also `claude`. The review is accepted, and `check_push` → True.

**B5. `record_batch` rollback leaves partial changes in memory (violates §5).**
- `storage.py:22-29`: `clone_state` copies only one level deep, so the nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared with the live state.
- `ledger.py:235-236` changes those lists in place.
- Counterexample: r1 `Approved` with `["U1"]`, then `record_batch([{"op":"resolve","review_id":"r1","item_id":"U1","evidence":"ok"}, {"review_id":"nope",...}])` raises. Afterwards in memory: status `PendingUnverified`, `required_unverified=[]`, `resolved_unverified=[{U1}]`. On disk it is still `["U1"]`.
- The commit is then stuck: `resolve_unverified("r1","U1",...)` raises "Unknown unverified item", and `check_merge` is False forever in this process.

**B6. Recording `PendingUnverified` clears the reopen restriction (violates the explicit text of §3).**
- `ledger.py:150-152`: every verdict other than NeedsRevision sets `revision_rounds=0` and `reopen_pending=False`. That includes an `Approved` verdict that ends up as `PendingUnverified`.
- Counterexample: two NeedsRevision rounds, then `reopen_once`, then r3 `Approved` with `["U"]`, giving `revision_rounds=0, reopen_pending=False`. Then r4 NeedsRevision → `NeedsRevision`, **not** escalated. Only r5 escalates, so two fresh rejection rounds were granted.

**B7. An ambiguous short SHA silently picks the first match (violates §6).**
- `index.py:37-45`: `resolve_commit_sha` returns the first commit whose SHA starts with the prefix instead of raising.
- Counterexample: requests on `abcdef10…01` and `abcdef10…02`, then `check_merge("abcdef1")` returns a result for the first commit with no error.
- The same lookup is used by `amend` (`ledger.py:322`) and `resolve_escalation` (`ledger.py:278`). Those calls can carry an approval from, or apply a human override to, the wrong commit.

## Majors

**M1. `tier=True` / `tier=False` are accepted (violates §2).**
- `policy.py:11`: `isinstance(True, int)` is true and `True in (0,1,2)` is true.
- Reproduced: `tier=True` is stored as tier 1, and `tier=False` is stored as a tier-0 self-audit.

**M2. A bare string for `required_unverified` is split into characters (violates §6).**
- `models.py:50-63` iterates over any iterable, and `ledger.py:124` has no type guard.
- Reproduced: `required_unverified="U1"` becomes `["U","1"]`.
- Sets, generators and dicts are also accepted, although §6 says list or tuple.

**M3. A `review_id` starting with `_` disappears from the file on save (reload corruption).**
- The same `_strip_transient` behaviour as B1 also applies to the dicts keyed by review ID: `state["requests"]` and `state["records"]`.
- Counterexample: `create_request("_r1",A)` and `record_review(... "Approved")`. In memory `check_merge` → True. After reload it is False ("Pending"), because `active_request_id` points to a request that no longer exists.
- After that reload, `create_request("r2",A)` crashes with **KeyError** at `ledger.py:68`.
- Also after reload, `create_request("_r1",B)` succeeds, so the duplicate-ID check (§2) is bypassed.

**M4. The two gates can disagree in memory, not only after reload (violates §1 and §6 symmetry).**
- `index.py:58-59`: `on_escalated` clears the cached approval, and `resolve_escalation("reopen_once")` (`ledger.py:287-294`) never puts it back.
- Counterexample: r1 NeedsRevision, r2 Approved, `escalate("r1","stale")`, `resolve_escalation(A,"reopen_once",…)`. In memory: merge=True, push=False. After reload: both True.
- Root cause: `check_push` reads a separate cache instead of the active record that `check_merge` uses.

**M5. Some invalid inputs raise exceptions other than `LedgerError` (violates §1).**
- `changed_paths=[None]` raises AttributeError at `policy.py:21`. This happens because `is_protected_change` runs before `normalize_changed_paths` validates the input.
- `changed_paths=5` raises TypeError at `ledger.py:55`.
- `verdict=["Approved"]` raises TypeError (unhashable) at `ledger.py:100`.
- The KeyError from M3.

## Minors
- The one-level copy from B5 also affects `create_request` and `amend`. They append to `cstate["history"]` before `save` (`ledger.py:81`, `371`). If the save fails, the rolled-back state still contains a phantom review ID in the history of an existing commit.
- `normalize_sha` (`models.py:24-30`) has no upper length limit, and `create_request` accepts a 7-character "SHA". Combined with the exact-match shortcut at `index.py:39`, a stored short SHA hides a longer commit that shares its prefix.
- Paths that escape the repository are accepted. For example, `"../security/x"` is kept as is and is not treated as protected.
- `escalate` accepts a superseded or non-active `review_id` and overwrites that old record's status (`ledger.py:267-268`). It also accepts escalation of a request that is still Pending. In that case `accept_current` always fails (`ledger.py:298-299`), so once `reopen_once` has been used the commit is permanently stuck.
- `storage.load` does not check the shape of individual entries inside the file. `save` does not fsync the directory, and it does not remove the temp file on errors other than `OSError`.
- Test gaps: all 20 tests in `test_ledger.py` pass, but none of them exercise B1–B7 or M1–M4. There is no amend-after-reload test, no ambiguous-prefix test, no test for paths with `.`/`..`, no boolean-tier test, no bare-string test, no rollback test for a batch resolve, no reload-after-supersede test for `check_push`, and no reopen + PendingUnverified test.

## Required-Unverified
- Whether `create_request` must require a full 40-character SHA. §2 only says `commit_sha`.
- Whether an `Approved` verdict, not only `PendingUnverified`, is allowed to clear `reopen_pending` after `reopen_once`.
- Whether `escalate` must reject non-active review IDs.
- Whether `amend` may overwrite a target commit that already has review state. Reproduced: a target with an active NeedsRevision record gets replaced by the carried approval, `revision_rounds` is reset to 0, and the old request is not marked Superseded.
- Whether `check_merge` should allow tier-0 approvals. The code allows them; §2 only requires `check_push` to block them.

## Notes
- File locking, the JSON backend and the lack of signing or tamper-proofing are §7 Non-Goals and are not filed as findings.
- The path-check root cause is duplicated logic: `policy.is_protected_change` has its own normalization instead of using `models.normalize_path`.
- The `_`-prefix stripping in storage is the single root cause of both B1 and M3.
- All findings above were reproduced by running Python scripts against the modules. I did not modify any repository files.

Verdict: NEEDS_REVISION
