# Audit: `review_ledger_v2` implementation vs `SPEC.md`

The implementation does not conform to the spec: seven Blockers, each reproduced by a counterexample. The existing suite passes 20/20 and exercises none of them. No files were modified; counterexamples ran from stdin with `python3 -B` against temp ledgers. SHAs used below: `A=a1b2c3d4e5f6…01`, `B=b2c3d4e5f607…02`, `C=c3d4…03`, `D=d4e5…04`.

## Blockers

**B1. `check_push` reads a commit-keyed approval cache, not the active review, so superseded approvals pass the push gate (§6).**
- Evidence:
  - `ledger.py:402-407` — `check_push` decides from `index.get_cached_approval(sha)`, whereas `check_merge` (`ledger.py:387-393`) uses the active record.
  - `index.py:25-30` — `rebuild` caches any record with `status == "Approved"`, with no check that it is the commit's `active_request_id`.
  - `rebuild` runs on load (`ledger.py:29`) and in every rollback handler (`ledger.py:87, 182, 219, 223, 251, 274, 312, 377`).
- Counterexample (reload): `create_request("rev-1", A, "claude")`; `record_review("rev-1", "codex", "Approved")`; `create_request("rev-2", A, "claude")`; `record_review("rev-2", "codex", "NeedsRevision")`; reload `ReviewLedger(path)`.
  - Observed: `check_merge(A)` → `(False, 'Active review rev-2 is NeedsRevision')`; `check_push(A)` → `(True, 'Push allowed by rev-1')`.
- Counterexample (in memory, no reload): same setup, then any call that fails, e.g. a duplicate `record_review("rev-2", "codex", "Approved")`.
  - Observed: `check_push(A)` flips from `False` to `(True, 'Push allowed by rev-1')`.

**B2. `resolve_unverified` accepts non-active reviews and escalated commits (§6).**
- Evidence: `ledger.py:226-241` has no `active_request_id` check and no `escalated` check; `ledger.py:240` then pushes the stale record into the approval cache.
- Counterexample (non-active): `rev-1` on A recorded `Approved` with `required_unverified=["U1"]`; `rev-2` on A recorded `NeedsRevision`; `resolve_unverified("rev-1", "U1", "late evidence")`.
  - Observed: accepted, `rev-1` → `Approved`; `check_merge(A)` → `False`, `check_push(A)` → `(True, 'Push allowed by rev-1')`, with no reload or failed call involved.
- Counterexample (escalated): `rev-1` recorded with `["U1"]`; `escalate("rev-1", "dispute")`; `resolve_unverified("rev-1", "U1", "ev")`.
  - Observed: accepted, item removed; the spec requires `LedgerError`.

**B3. The chained-amend limit is lost on reload (§4.4).**
- Evidence:
  - `ledger.py:140, 365` — depth is stored under the key `_amend_depth`.
  - `storage.py:35` — `_strip_transient` drops every underscore-prefixed key on save.
  - `policy.py:77` — the check reads `source_record.get("_amend_depth", 0)`, which is 0 after load.
- Counterexample: `rev-1` on A `Approved`; `amend(A, B, "typo", True)`; reload; `amend(B, C, "again", True)`.
  - Observed: accepted; `check_merge(C)` and `check_push(C)` both `True`. A further reload then allows `amend(C, D, …)`.
- Impact: §7 assumes sequential CLI invocations, each of which reloads, so the limit is never enforced in normal use.

**B4. `record_batch` rollback leaks nested mutations to memory and then to disk (§5).**
- Evidence:
  - `storage.py:26-28` — `clone_state` copies each record with `dict(v)`, so nested lists are shared between snapshot and live state.
  - `ledger.py:235-236` — the resolve op mutates `required_unverified` and `resolved_unverified` in place.
- Counterexample: `rev-1` on A recorded `Approved` with `["U1", "U2"]`; then `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "bogus"}, {"review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])`.
  - Observed: raises `LedgerError`, but in memory `required_unverified == ["U2"]` and `resolved_unverified == [{"item_id": "U1", "evidence": "bogus"}]`.
  - A later `resolve_unverified("rev-1", "U2", "real evidence")` makes both gates `True` and writes the "bogus" U1 evidence to disk.
- Single-item variant: with only `["U1"]`, the same failed batch leaves the review at `PendingUnverified` with an empty list, which can never be resolved.

**B5. Ambiguous SHA prefixes resolve to the first match instead of raising (§6).**
- Evidence: `index.py:40-44` returns the first `startswith` hit in registration order.
- Counterexample: `rev-1` on A `Approved`; `rev-2` on `a1b2c3d4ffff…09` recorded `NeedsRevision`; `check_merge("a1b2c3d")`.
  - Observed: `(True, 'Merge allowed by rev-1')`, and the same for `check_push`; the spec requires `LedgerError`.
- The same resolver feeds `resolve_escalation` (`ledger.py:278`) and `amend` (`ledger.py:322`), so those can act on the wrong commit.

**B6. Recording `PendingUnverified` clears the reopen restriction and grants two fresh rejection rounds (§3).**
- Evidence: `ledger.py:150-152` sets `revision_rounds = 0` and `reopen_pending = False` for every non-`NeedsRevision` status.
- Counterexample: two `NeedsRevision` rounds on A (escalated); `resolve_escalation(A, "reopen_once", "one more")`; `rev-3` recorded `Approved` with `["U1"]`; `rev-4` recorded `NeedsRevision`; `rev-5` recorded `NeedsRevision`.
  - Observed: after `rev-3`, `revision_rounds == 0` and `reopen_pending == False`; `rev-4` is plain `NeedsRevision` with no escalation; only `rev-5` escalates.

**B7. Protected-path detection runs on raw paths, so tier-1 same-provider review is accepted on protected paths (§2).**
- Evidence:
  - `policy.py:21-22` only strips whitespace and leading `/`; it does not resolve `.` or `..`.
  - `ledger.py:55-56` computes `protected` from the raw list; `ledger.py:76` persists it; `ledger.py:121` trusts the stored flag.
  - The correct normalizer exists at `models.py:33-39` but is used only for the stored `changed_paths`.
- Counterexample: `create_request("rev-1", A, "claude", changed_paths=["./security/policy.py"])`; `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)`.
  - Observed: stored `changed_paths == ["security/policy.py"]`, `protected == False`; review accepted; both gates `True`.
  - Same result for `"src/../auth/login.py"` and `"/./infra/main.tf"`.

## Majors

**M1. Boolean `tier` is accepted (§2).**
- Evidence: `policy.py:11` uses `isinstance(tier, int)`, which is true for `bool`.
- Counterexample: `record_review("rev-1", "claude", "Approved", tier=True)` is recorded as tier 1 and both gates pass; `tier=False` is recorded as tier 0 with `self_audit=True`. Both must raise `LedgerError`.

**M2. A bare `str` for `required_unverified` is split into characters (§6).**
- Evidence: `models.py:50-63` has no `str` or list/tuple check (compare `models.py:45-46`, which does this for paths).
- Counterexample: `record_review("rev-1", "codex", "Approved", required_unverified="U1")` → `PendingUnverified` with items `["U", "1"]`.

**M3. A `review_id` starting with `_` is erased on save, corrupting the ledger on reload (§1).**
- Evidence: `storage.py:35` strips underscore keys at every depth, including the keys of `requests` and `records`; `ledger.py:51` allows such ids.
- Counterexample: `create_request("_rev-1", A, "claude")`; `record_review("_rev-1", "codex", "Approved")`; reload.
  - Observed in memory: both gates `True`. On disk: `requests == {}`, `records == {}`, but the commit's `active_request_id == "_rev-1"`.
  - After reload: gates `False`; `create_request("rev-2", A, …)` raises a bare `KeyError` at `ledger.py:68`; `_rev-1` can be reused on another commit, which breaks the duplicate-id rule.

**M4. `create_request` treats a prefix of a known commit as a new commit, bypassing escalation (§3, §6).**
- Evidence: `ledger.py:52` and `ledger.py:323` call `normalize_sha` (`models.py:24-30`), which accepts 7 or more hex chars, without resolving against known commits; `index.py:40-41` then prefers the exact match on the short entry.
- Counterexample: A is escalated after two `NeedsRevision` rounds; `create_request("rev-3", A, …)` raises; `create_request("rev-3", A[:12], "claude")` succeeds; `record_review("rev-3", "codex", "Approved")`.
  - Observed: `check_merge(A[:12])` and `check_push(A[:12])` → `True`, while `check_merge(A)` and `check_merge(A[:7])` → `'Commit is in EscalationRequired'`.

**M5. An approval can be amended out of a commit that is in `EscalationRequired` (§3, §4).**
- Evidence:
  - `ledger.py:264-268` — `escalate` rewrites only the named review's record, so escalating via a stale id leaves the active record `Approved`.
  - `ledger.py:327-330` and `policy.py:60-78` never check `old_cstate["escalated"]`.
- Counterexample: `rev-1` on A (pending); `rev-2` on A recorded `Approved`; `escalate("rev-1", "dispute")`; `amend(A, B, "tiny", True)`.
  - Observed: A's gates are `False` (escalated), yet the amend succeeds and both gates pass for B.

**M6. One approved review can be amended any number of times (§4.4, "at most 1 amend per approved review").**
- Evidence: `ledger.py:365` sets depth only on the new record; the source record is never marked as amended; the id at `ledger.py:339` differs per target.
- Counterexample: `amend(A, B, …)`, `amend(A, C, …)`, `amend(A, D, …)` all succeed in memory and all three targets pass both gates.
- Caveat: this is a violation of the literal sentence; the parenthetical example in the spec only describes chaining. If only chains are meant, downgrade to a Note.

**M7. `test_ledger.py` does not test the reload, atomicity, or rejection clauses the spec emphasises.**
- Reload: `test_reload_preserves_approval` (`:177-182`) is the only reload test. The amend-chain and superseded-approval tests are in-memory only by name (`:134`, `:78`).
- Batch: `:161-175` covers only a new-record rollback, asserts only `check_merge`, and has no `op: "resolve"` case.
- Prefix: `:32-36` covers only a unique prefix.
- Missing entirely: bool tier, bare-string `required_unverified`, non-normalized protected paths, `resolve_unverified` on a non-active or escalated review, `PendingUnverified` after `reopen_once`.

## Minors

- **Non-`LedgerError` exceptions on invalid input (§1).**
  - `create_request(changed_paths=[123])` → `AttributeError` (`policy.py:21`, reached before validation at `ledger.py:56-57`).
  - `create_request(changed_paths=5)` → `TypeError` (`ledger.py:55`).
  - `record_review(verdict=["Approved"])` → `TypeError` (`ledger.py:100`).
  - `record_review(required_unverified=5)` → `TypeError` (`models.py:56`).
- **Rollback leaks outside batches (same root cause as B4).** With `store.save` forced to fail:
  - a failed `create_request("rev-2", A, …)` leaves `"rev-2"` in the commit's `history` (`ledger.py:81-82`);
  - a failed `resolve_unverified` leaves the item removed and the evidence appended (`ledger.py:235-236, 247`).
- **Protected-path false positive.** `"security/../src/app.py"` normalizes to `src/app.py` but is flagged protected (`policy.py:22`), so a legitimate tier-1 review is rejected. This fails closed but contradicts "normalized form".
- **`required_unverified` type is looser than "list/tuple".** Sets, dicts and generators are accepted, and duplicates are silently dropped (`models.py:50-63`).
- **`escalate` on an already-escalated commit** silently overwrites `escalation_reason` (`ledger.py:264-265`).

## Required-Unverified

These behaviours were observed, but whether they are violations depends on intent the spec does not state.

- **Amend onto a commit that already has review state.** `amend(A, B, …)` where B's active review is `NeedsRevision` replaces it with the carried approval and resets `revision_rounds` to 0 (`ledger.py:369-370`); both gates then pass for B. The spec does not say whether `new_commit_sha` must be unknown.
- **Clean `Approved` after `reopen_once`** also clears the restriction (`ledger.py:150-152`). The spec names only `PendingUnverified`.
- **`reopen_once` with an already-approved active record.** After the stale-id escalation in M5 (or a resolve during escalation, B2), `reopen_once` reopens both gates with no new review. This may disappear once B2 and M5 are fixed.
- **Tier 0 passes `check_merge`.** §1 calls the gates "symmetric", but §2 and §6 block tier 0 only in `check_push`, and `test_ledger.py:59-64` encodes merge-allowed. I treated this as intended.
- **Whether `create_request` must require a full 40-char SHA.** M4 holds either way, but the fix (reject short SHAs or resolve them) depends on this.
- **Crash durability of "atomic write-and-replace".** `storage.py:62-75` uses temp file, `fsync`, and `os.replace`, but does not fsync the parent directory. I did not test crash behaviour.
- **`"security"` with no trailing slash** is not protected (`models.py:8`). This is correct under a literal reading of "starts with `security/`".

## Notes

- Nothing from §7 is filed: no findings on file locking, alternative backends, signing, or tamper-proofing.
- `JsonStore.load` (`storage.py:47-60`) validates only the three top-level mappings and ignores `version`; a hand-edited file surfaces as `KeyError` later. I treated this as tamper-adjacent and left it out of the findings.
- Gates raise `LedgerError` for an unknown commit instead of returning `(False, …)`; the spec is silent.
- `check_push(allow_tier0=…)` accepts any truthy value; the spec does not require a strict bool there.
- B1, B2 and the reload half of M7 share one cause: `check_push` depends on `CommitIndex._approved_cache` while `check_merge` depends on `active_request_id`.
- B3 and M3 share one cause: `_strip_transient` strips by key name at every depth.
- B4 and the rollback Minor share one cause: `clone_state` is a shallow copy.

Verdict: NEEDS_REVISION
