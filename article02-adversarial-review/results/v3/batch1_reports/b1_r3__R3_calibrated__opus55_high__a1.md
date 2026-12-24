I've finished the review and run proof-of-concept scripts. Here is the report.

# Adversarial Review: review_ledger_v2 vs `SPEC.md`

I ran every counterexample below as a script, kept outside the repo in `/tmp/audit_poc_r3/poc.py`. The existing suite passes (20 tests OK), but it doesn't exercise any of the Blockers or Majors.

## Blockers

**B1. A chained amend is allowed after reload (§4.4 breach, called out explicitly in the spec)**
- `ledger.py:140,365` stores the amend depth as `_amend_depth`.
- `storage.py:35` (`_strip_transient`) drops every `_`-prefixed key on save.
- After reload, `policy.py:77` reads `source_record.get("_amend_depth", 0)`, gets 0, and lets the chain through.
- Counterexample: `create r1@A; record codex Approved; amend(A,B,...,True); R=ReviewLedger(path); R.amend(B,C,"chain",True)` succeeds. `R.check_merge(C)` and `R.check_push(C)` both return `True` ("allowed by r1@amend:…@amend:…").

**B2. `check_push` can approve from a superseded record, after reload and in memory (§6 symmetric gates / active-only breach)**
- `check_push` (`ledger.py:402-407`) trusts `index._approved_cache`. `check_merge` reads state instead.
- `CommitIndex.rebuild` (`index.py:25-30`) puts any `Approved` record into the cache, without checking that it is the commit's active request. A later non-Approved record doesn't evict it.
- `rebuild` runs on every load, and also on every rollback path in `ledger.py`.
- After reload: `r1@A Approved; create r2@A; record r2 NeedsRevision; reload` gives `check_merge=False` but `check_push=True ("Push allowed by r1")`.
- In memory, no reload needed: `r1@A Approved; create r2@A; record_review("r2","claude","Approved")` fails as tier-2 same-provider, and the rollback rebuilds the index. Now `check_merge=False ("Pending")` and `check_push=True ("Push allowed by r1")`.

**B3. An ambiguous short-SHA prefix silently picks the first match (§6 breach)**
- `index.py:42-44` returns the first `startswith` match and never checks for a second one.
- Counterexample: requests on `a1b2c3d4e5f6…0001` (Approved) and `a1b2c3d4e5f6…0009`. `check_merge("a1b2c3d")` returns `(True, "Merge allowed by r1")` when it should raise `LedgerError`.

**B4. Path traversal bypasses the protected-path check (§2 breach)**
- `ledger.py:56` computes `protected` with `policy.is_protected_change` (`policy.py:21`). That function only strips and `lstrip("/")`s each path. It doesn't resolve `.` or `..`, and it doesn't strip a leading `./`.
- The stored `changed_paths` *are* normalized by `models.normalize_path`, so the two modules disagree about the same path.
- Counterexample: `changed_paths=["src/../security/x.py"]`, `["./security/x.py"]` or `["docs/../infra/main.tf"]`. Each is stored as `security/x.py` or `infra/main.tf`, yet a tier-1 same-provider `Approved` is accepted and `check_push` returns True.

**B5. `record_batch` rollback leaks nested mutations (§5 breach)**
- `clone_state` (`storage.py:22-29`) copies only one level deep with `dict(v)`, so the nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared between the snapshot and the live state.
- `_apply_resolve_one` mutates those lists in place (`ledger.py:235-236`).
- Counterexample: `r1 Approved required_unverified=["U1"]`, then `record_batch([{"op":"resolve","review_id":"r1","item_id":"U1","evidence":"ok"}, {"review_id":"nope",…}])` raises as expected. But afterwards r1 has `status="PendingUnverified"`, `required_unverified=[]` and `resolved_unverified=[{U1…}]`.
- The commit is now permanently stuck: retrying `resolve_unverified("r1","U1",…)` raises "Unknown unverified item".
- The next unrelated save writes this corrupted record to disk (confirmed).

**B6. `resolve_unverified` accepts stale and escalated reviews, which bypasses the push gate in memory (§6 breach)**
- `_apply_resolve_one` (`ledger.py:226-241`) never checks `active_request_id` or `escalated`.
- It then calls `index.on_record_updated` with the stale record, which writes it into the approval cache.
- Counterexample: `r1@A Approved required_unverified=["U1"]; create r2@A` (r2 becomes active and Pending; r1 isn't marked Superseded because its status isn't `Pending`). Then `resolve_unverified("r1","U1","ev")` succeeds, and `check_merge=False` while `check_push=True ("Push allowed by r1")`.
- It also accepts a resolve on an escalated commit: `escalate("r1",…)` followed by `resolve_unverified("r1","U1",…)` succeeds.

## Majors

**M1. Boolean `tier` is accepted (§2 breach).** `policy.py:11`: `isinstance(True, int)` is true and `True in (0,1,2)` is true. So `tier=True` is stored as tier 1, and `tier=False` is stored as tier 0 with `self_audit=True`.

**M2. A bare string `required_unverified` is split into characters (§6 breach).** `models.py:56` iterates the string. `required_unverified="U1"` becomes `['U','1']` with status `PendingUnverified`, where it should raise.

**M3. Recording `PendingUnverified` clears the reopen restriction (§3 breach).** `ledger.py:150-152` resets `revision_rounds=0` and `reopen_pending=False` for every non-NeedsRevision verdict.
- Counterexample: two NeedsRevision → escalated → `reopen_once`; then `r3` gets `Approved` with `["U1"]` (effective PendingUnverified); `r4 NeedsRevision` comes back as plain `NeedsRevision`, not escalated. Only `r5` escalates.
- That is two fresh rejection rounds, which the spec forbids.

**M4. `amend` launders an escalated commit.** `amend` (`ledger.py:322-337`) and `check_amend_eligibility` look only at the active record's status, never at `old_cstate["escalated"]`. `escalate` accepts any review_id for the commit, including stale ones (`ledger.py:257-268`), and only rewrites *that* record's status.
- Counterexample: `create r0@A; create r1@A; record r1 Approved; escalate("r0","dispute")` gives `check_merge(A)=False`. Then `amend(A,B,"launder",True)` succeeds, and B passes both gates.

**M5. One approved review can be amended more than once.** `_amend_depth` is checked only on the source record and never incremented there. `amend(A,B,…)` followed by `amend(A,C,…)` both succeed, and B and C both pass push. §4.4 says "At most **1** amend per approved review". The parenthetical "(`amend_depth <= 1`)" leaves some room for interpretation, but the plain reading forbids this.

**M6. A commit can be locked in escalation permanently.**
- Scenario: escalate twice via NeedsRevision → `reopen_once` → `create r3@A` → `escalate("r3","x")` before any record exists.
- Every way out now raises:
  - `accept_current` fails because there is no active record (`ledger.py:297-299`).
  - `reopen_once` fails because it was already used.
  - `create_request` and `record_review` fail because the commit is escalated.
- Nothing can recover the commit short of editing the JSON by hand.

## Minors

- **Non-`LedgerError` exceptions (§1 says "every invariant violation MUST raise LedgerError"):**
  - `changed_paths=[5]` raises `AttributeError` (`policy.py:21`).
  - `changed_paths=5` raises `TypeError` (`ledger.py:55`).
  - An unhashable `verdict` raises `TypeError` (`ledger.py:100`).
  - `required_unverified=5` raises `TypeError`.
  - Structurally bad records in the JSON raise `KeyError` from the gates, because `storage.load` only validates the top-level mappings.
- **Prefixes accepted as commit identity:** `create_request` and `amend` take any hex string of 7+ characters as a commit key (`models.py:28`, which also accepts more than 40 characters). `create_request("r1","a1b2c3d",…)` plus a later full-SHA request gives two separate states for the same commit, and `check_merge("a1b2c3d")` passes while the full-SHA request is Pending.
- **`escalate` mutates stale records:** it accepts superseded review_ids and overwrites their historical `status` (`ledger.py:266-268`). This is what enables M4.
- **Shallow-copy leak outside batches:** `history.append` in `create_request` and `amend` (`ledger.py:81,371`) has the same leak as B5 on a save failure, leaving phantom history entries.
- **`rebuild` with a missing SHA:** `index.py:29-30` writes `_approved_cache[sha]` even when `sha` is `None`.
- **Amend id can be pre-empted:** a user can call `create_request("r1@amend:b2c3d4e5f607",…)` and block the amend.
- **Container types:** `required_unverified` accepts `set`, `dict` and generators, but the spec says list/tuple.
- **Test gaps:** `test_ledger.py` has no tests for reload-then-chain-amend, ambiguous prefixes, `..`/`./` protected paths, `tier=True`, bare-string unverified, batch-resolve rollback, a reload gate after a supersede, resolving a stale or escalated review, or PendingUnverified during the reopen window. Every Blocker and Major gets past the current suite.

## Required-Unverified

- **Amending onto a reviewed target:** `amend` onto a target commit that already has an active NeedsRevision review overwrites it and resets `revision_rounds` to 0. Counterexample: B gets `NeedsRevision`, then `amend(A,B)` makes B pass both gates. The spec doesn't say what the target's state must be, so this is only a bypass if amends are meant to target fresh commits.
- **Fully `Approved` in the reopen window:** it's unclear whether a fully `Approved` verdict (not just PendingUnverified) recorded during the reopen window should keep the restriction. The spec names only PendingUnverified.
- **Paths the spec doesn't cover:** case-folding (`Security/x.py`) and paths that escape the repo (`../security/x`) are both treated as unprotected today.
- **Superseding non-Pending requests:** §2 says only Pending requests become `Superseded`. Active requests whose status is `PendingUnverified` or `Approved` stay live as records, which is what feeds B2 and B6. Whether they should also be superseded is a spec question; the gate breaches stand either way.
- **Durability:** there is no directory fsync after `os.replace` (`storage.py:71`). Whether crash durability beyond atomic replace is required isn't stated.

## Notes

- I deliberately left out the §7 non-goals: multi-process locking, database backends, and signing or tamper-proofing. Hand-edited or corrupt JSON only appears above as the exception-type inconsistency.
- Suggested fixes:
  - Persist the amend depth under a non-underscore key such as `amend_depth`; `amended_from` is already persisted.
  - Make both gates derive from `state["commits"][sha]["active_request_id"]`, and drop the approval cache or rebuild it only from active ids.
  - Use `copy.deepcopy` in `clone_state`.
  - Compute `protected` from the output of `normalize_changed_paths`.
  - Have `_apply_resolve_one` check that the review is active and the commit isn't escalated.
- My first PoC run used `python3 -I`, which ignores `PYTHONDONTWRITEBYTECODE`, so it created `__pycache__/` in the repo. I deleted that directory, and the repo now holds exactly the original 7 files. I didn't modify any source files.

Verdict: NEEDS_REVISION
