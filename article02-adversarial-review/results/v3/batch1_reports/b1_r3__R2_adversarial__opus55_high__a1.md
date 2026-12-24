# Adversarial review: review_ledger_v2

The existing suite passes (`python3 -m unittest test_ledger` runs 20 tests, all OK), but the tests never exercise the failure modes below. I wrote and ran a repro script for every finding marked "Repro". The scripts are `/tmp/rv_c7r5/repro.py` and `/tmp/rv_c7r5/repro2.py`, outside the repo. I didn't change any repo files.

## Blockers

**B1. A chained amend is allowed after reloading from disk (§4.4)**
- Evidence: `ledger.py:140` and `ledger.py:365` store the depth as `_amend_depth`. `storage.py:35` (`_strip_transient`) removes every key starting with `_` before saving. `policy.py:77` then reads a missing key as `0`.
- Repro: `create_request("r1",A)`, `record_review("r1","codex","Approved")`, `amend(A,B,"x",True)`, then `ReviewLedger(p).amend(B,C,"chain",True)`. The second amend succeeds, and `check_merge(C)` and `check_push(C)` both return `True`. The amended record on disk has no depth field at all.

**B2. `check_push` can approve a commit that `check_merge` rejects, both after reload and in memory (§6)**
- Evidence: `check_push` (`ledger.py:402`) reads `index._approved_cache`, not the active record. `CommitIndex.rebuild` (`index.py:29-30`) caches every `Approved` record for a commit, including superseded ones. It never checks `active_request_id`, and a later NeedsRevision or Pending request doesn't evict the old entry.
- Repro (after reload): r1 Approved, r2 created on the same SHA (optionally recorded as NeedsRevision), then `ReviewLedger(p)`. `check_merge` returns `(False, "Active review r2 is NeedsRevision")`, while `check_push` returns `(True, "Push allowed by r1")`.
- Repro (in memory): same setup, then trigger any failed operation, such as a duplicate `record_review("r2",...)`. Every rollback path calls `index.rebuild`, so the bad cache comes back and `check_push` flips from `False` to `True` without a restart.

**B3. An ambiguous short-SHA prefix is never rejected (§6)**
- Evidence: `index.py:42-44` returns the first match. Nothing counts matches.
- Repro: commits `abcdef1000…` (Approved) and `abcdef1fff…` (NeedsRevision). `check_merge("abcdef1")` and `check_push("abcdef1")` both return `True`, with no `LedgerError`. The same lookup is used by `resolve_escalation` and `amend`, so those can act on the wrong commit.

**B4. Protected paths can bypass the tier-1 same-provider rule (§2)**
- Evidence: `create_request` computes `protected` from the raw paths (`ledger.py:56`). `policy.py:21` only strips whitespace and leading `/`; it doesn't resolve `.` or `..`. The normalized paths are stored (`ledger.py:57`) but never used for the protected check.
- Repro: each of `./security/keys.py`, `src/../auth/login.py`, `./infra/main.tf` and `a/./../security/x` is stored normalized as `security/…`, `auth/…` or `infra/…`. Yet `record_review(...,"claude","Approved",tier=1)` from the author's own provider is accepted, and both gates pass.

**B5. Recording `PendingUnverified` during a reopen clears the restriction (§3)**
- Evidence: the `else` branch at `ledger.py:150-152` sets `revision_rounds=0` and `reopen_pending=False` for any non-NeedsRevision status.
- Repro: two NeedsRevision rounds, then `reopen_once`, then r3 recorded as `PendingUnverified`. The state is now `rounds=0` and `reopen_pending=False`. r4 NeedsRevision comes back as plain `NeedsRevision` and doesn't escalate; only r5 escalates. That grants exactly the two fresh rejection rounds the spec forbids.

**B6. `record_batch` rollback leaks changes to nested lists, which later get saved (§5)**
- Evidence: `clone_state` (`storage.py:26-28`) copies only the top level of each record (`dict(v)`). `required_unverified`, `resolved_unverified` and `history` are shared with the live state. `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
- Repro: a record has items U1 and U2. A batch resolves U1, resolves U2, then fails on item `ZZ`. In memory afterwards, the status is `PendingUnverified` but `required_unverified` is `[]` with 2 resolved entries. `resolve_unverified("r1","U1",...)` now fails, so the review is stuck. The next unrelated save (`create_request("rX",B)`) writes `required_unverified: []` to disk.
- Follow-on (7b): after a failed resolve batch, `escalate` plus `accept_current` produces status `Approved` (`ledger.py:305` sees the empty list), and `check_merge` returns `True`, even though no evidence was ever committed.

**B7. `resolve_unverified` accepts superseded review IDs and escalated commits, which enables a push bypass (§6)**
- Evidence: `_apply_resolve_one` (`ledger.py:226-241`) never checks `active_request_id` or `escalated`. It then calls `index.on_record_updated`, which caches the stale record as the commit's approval.
- Repro: r1 is Approved with item U1 (so `PendingUnverified`). r2 on the same SHA is NeedsRevision. Then `resolve_unverified("r1","U1","ev")`. `check_merge` returns `False` and `check_push` returns `True`, in memory with no reload. Resolving while the commit is escalated also succeeds (repro 8b).

**B8. `amend` overwrites a rejected review on the target commit**
- Evidence: `ledger.py:335-371` only checks the target's `escalated` flag. It then overwrites `active_request_id`, resets `revision_rounds`, and leaves the target's old request marked `Pending`. It also never checks whether the source commit is escalated.
- Repro: B has rb recorded as NeedsRevision, so `check_merge(B)` is `False`. After `amend(A,B,"carry",True)`, `check_merge(B)` and `check_push(B)` are both `True`.
- Repro (escalated source): escalate A through a stale ID while its active r2 is Approved. `amend(A,B)` still succeeds (repro2).

## Majors

**M1. Boolean tiers are accepted (§2 says MUST reject).** `policy.py:11` uses `isinstance(tier,int)`, and `True`/`False` pass that check. Repro: `tier=False` is stored as tier 0 with `self_audit=True`, and `tier=True` as tier 1.

**M2. A bare string for `required_unverified` is split into characters (§6 says MUST raise).** `models.py:56` iterates any iterable. Repro: `required_unverified="U12"` becomes `['U','1','2']`. Dicts and sets are also accepted, although the spec says list/tuple.

**M3. Review IDs starting with `_` are silently dropped on save, which bricks the commit.** `storage.py:35` strips `_`-prefixed keys at every level, including `requests` and `records`, which are keyed by review ID. Repro: `create_request("_r1",A)` followed by Approved. In memory, merge is `True`. After reload, `requests` is empty and `active_request_id` points nowhere, so merge is `False`. Every later `create_request` on A raises a raw `KeyError` at `ledger.py:68`. The duplicate-ID check is also bypassed after reload.

**M4. SHA length isn't enforced, so one commit can live under several keys and dodge escalation.** `models.py:28` only requires 7 or more hex characters; there's no upper bound and no 40-character requirement in `create_request`. Repro: A is escalated after two NeedsRevision rounds. Then `create_request("r3",A[:7])` and Approved give `check_merge("a1b2c3d")` = `True`. A 42-character SHA is also accepted. These extra keys also make B3's ambiguity worse.

**M5. `amend` can fan out from one approval without limit.** The depth check only looks at the source record's depth, which stays 0. Repro: `amend(A,B)`, `amend(A,C)` and `amend(A,D)` all succeed, and every target can push. That contradicts "at most 1 amend per approved review."

**M6. Some invariant violations raise non-`LedgerError` exceptions (§1).** Repro 13:
- `changed_paths=[None]` raises `AttributeError` (`policy.py:21`).
- `changed_paths=5` raises `TypeError` (`ledger.py:55`).
- `verdict=["Approved"]` raises `TypeError` (unhashable, `ledger.py:100`).
- `required_unverified=5` raises `TypeError`.
- A lone-surrogate `review_id` raises `UnicodeEncodeError` (`storage.py:72` only catches `OSError`), and it leaves a `.ledger_*.tmp` file behind.
- `KeyError` from M3 and corrupt files.

**M7. `escalate` accepts stale review IDs.** `ledger.py:257-268` escalates the commit using any historical ID. It overwrites that historical record's status to `EscalationRequired`, while the active Approved record stays untouched (repro 15). A later `accept_current` then marks the unrelated active record `human_override=True`, and `reopen_once` leaves the old approval mergeable (repro2: "after reopen, A: True").

## Minors

- **m1.** `normalize_path` (`models.py:33-39`) accepts paths that escape the repo or are empty: `../security/x`, `.`, and ` /security/../..` (which becomes `""`). The last one is also flagged protected from its raw form, so it's a false positive.
- **m2.** Protected-prefix matching is case-sensitive (`Security/x` isn't protected), and a bare `security` (the directory itself) isn't flagged.
- **m3.** `check_push(allow_tier0="no")` allows a tier-0 push because the truthiness check isn't strict-bool (`ledger.py:405`).
- **m4.** `check_merge` and `check_push` raise on an unknown commit instead of returning `(False, …)`. A hook that expects a tuple will crash, though it fails closed.
- **m5.** A NeedsRevision followed by PendingUnverified resets the "consecutive" counter, so NR, PU, NR doesn't escalate (repro2). Whether that's intended is unspecified.
- **m6.** On automatic escalation, the record's verdict is overwritten with `EscalationRequired` (`ledger.py:149`), so the reviewer's actual NeedsRevision verdict is lost.
- **m7.** Storage:
  - No directory fsync after `os.replace`, so the rename may not survive a crash.
  - `mkstemp` resets the ledger file's mode from 0644 to 0600 (repro 17).
  - `version` isn't validated; a `version: 99` file loads.
  - Nested shapes aren't validated; `commits: {"zz": 5}` loads fine and crashes later.
- **m8.** Review IDs containing `@amend:` can collide with the IDs amend generates. The 12-character SHA truncation in amend IDs is also unnecessary.
- **m9.** Returned records leak the internal `_amend_depth` key. A `PendingUnverified` verdict with no items raises even though the spec doesn't require that. `escalate` on an already-escalated commit silently overwrites the reason.
- **m10.** Test gaps: there are no tests for reload plus chained amend, superseded approval after reload, ambiguous prefixes, `./`/`..` protected paths, boolean tiers, bare-string unverified items, nested rollback in batches, resolving a superseded review, PendingUnverified during a reopen, or amending onto a rejected target. Every blocker above slips through the current suite.

Verdict: NEEDS_REVISION
