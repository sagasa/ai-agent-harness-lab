## Blockers

### B1. Historical approvals authorize pushes after reload

**Violates SPEC §6 — active-review-only gates.**

- `index.py:25–30` rebuilds the approval cache from every approved record without checking `active_request_id`.
- `ledger.py:402–407` trusts that cache without checking the cached review's identity.
- `ledger.py:387–393` correctly checks the active review for merge.

Minimal counterexample:

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", A, "alice")
l.record_review("r2", "bob", "NeedsRevision")

l = ReviewLedger(path)
l.check_merge(A)[0]  # False
l.check_push(A)[0]   # True — incorrect
```

A failed operation that invokes `index.rebuild`, such as a duplicate recording at `ledger.py:180–183`, can reproduce this bypass without restarting.

### B2. Superseded unverified reviews can authorize pushes immediately

**Violates SPEC §6 — resolution eligibility and gate symmetry.**

`ledger.py:226–240` resolves items without checking the active request or escalation state. It then updates the approval cache through `index.py:51–56`.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])
l.create_request("r2", A, "alice")
l.resolve_unverified("r1", "U", "tests passed")

l.check_merge(A)[0]  # False
l.check_push(A)[0]   # True — incorrect
```

Confirmed through an in-memory reproduction. The incorrect push authorization also survives serialization and reload.

### B3. Failed batches corrupt existing records in memory

**Violates SPEC §5 — atomic batch recording.**

- `storage.py:22–29` shallow-copies record dictionaries, retaining shared nested lists.
- `ledger.py:235–236` mutates those lists in place.
- `ledger.py:217–224` restores the contaminated snapshot.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])

l.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U", "evidence": "passed"},
    {},
])
```

The batch raises `LedgerError`, but the resulting in-memory record contains:

```python
status = "PendingUnverified"
required_unverified = []
resolved_unverified = [{"item_id": "U", "evidence": "passed"}]
```

Confirmed through reproduction. Disk retains the original state because the batch never reaches `ledger.py:215`. A subsequent successful write can persist the corrupted memory state.

### B4. Protected-path normalization bypasses reviewer independence

**Violates SPEC §2 — normalized protected paths.**

`ledger.py:55–57` computes protection before normalization. `policy.py:20–23` checks raw prefixes, while `models.py:37–39` separately resolves POSIX segments.

```python
l.create_request("r1", A, "alice", ["src/../security/key.py"])
l.record_review("r1", "alice", "Approved", tier=1)
```

The request stores `changed_paths=["security/key.py"]` alongside `protected=False`. Same-provider approval succeeds and both gates pass.

`"./auth/login.py"` provides an even shorter counterexample.

### B5. Chained amendments become permissible after reload

**Violates SPEC §4 — persistent amend-depth limit.**

- `ledger.py:365` stores the depth as `_amend_depth`.
- `storage.py:32–38,64` removes underscore-prefixed keys during serialization.
- `policy.py:77–78` treats missing depth as zero.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "typo", True)

l = ReviewLedger(path)
l.amend(B, C, "another typo", True)  # Incorrectly succeeds
```

Repeated reloads permit an arbitrarily long approval-carrying chain.

### B6. Ambiguous SHA prefixes silently select a commit

**Violates SPEC §6 — unambiguous short-SHA lookup.**

`index.py:37–45` returns the first matching SHA without detecting additional matches.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", B, "alice")

l.check_merge("abcdef0")  # Allowed
l.check_push("abcdef0")   # Allowed
```

Both calls must raise `LedgerError`. The same resolver also selects amendment sources and escalation targets at `ledger.py:278,322`.

## Majors

### M1. PendingUnverified clears the single-reopen restriction

**Violates SPEC §3.**

`ledger.py:287–294` establishes the restriction, but `ledger.py:150–152` clears it for every non-rejection status, including `PendingUnverified`.

Minimal sequence for one commit, using a fresh request for each verdict:

1. Record `NeedsRevision` twice.
2. Resolve escalation with `reopen_once`.
3. Record `Approved` with `["U"]`.
4. Supersede that review and record `NeedsRevision`.

The final status is `NeedsRevision` with `revision_rounds=1`. It must be `EscalationRequired`. Another rejection round remains available incorrectly.

### M2. Escalated commits permit unverified-item resolution

**Violates SPEC §6.**

`ledger.py:226–240` never checks `cstate["escalated"]`.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])
l.escalate("r1", "dispute")
l.resolve_unverified("r1", "U", "passed")  # Incorrectly succeeds
```

This removes the outstanding obligation during escalation. A subsequent `accept_current` produces `Approved` at `ledger.py:305` because that obligation has already been removed.

### M3. Boolean tiers are accepted

**Violates SPEC §2 — exact integer requirement.**

`policy.py:9–13` uses `isinstance(tier, int)` and converts the accepted value to `int`. Python booleans satisfy that check.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "alice", "Approved", tier=True)
```

`True` becomes tier 1, permitting same-provider approval. `False` becomes tier 0. Both must raise `LedgerError`.

### M4. Invalid unverified collections are accepted or raise the wrong exception

**Violates SPEC §§1 and 6.**

`models.py:50–63` iterates the supplied object without enforcing list/tuple membership. `ledger.py:124` passes inputs directly to it.

| Input | Actual behavior |
|---|---|
| `"U1"` | Accepted as `["U", "1"]` |
| `""` | Accepted as `[]`, allowing immediate approval |
| `{"U1": False}` | Accepted as `["U1"]` |
| `{"U1"}` | Accepted as `["U1"]` |
| `42` | Raises `TypeError` |

Every listed input must raise `LedgerError`.

### M5. Serialization silently deletes valid review IDs

**Violates SPEC §§1, 2 and 6 — persistence and request identity.**

`models.py:66–69` accepts nonempty identifiers beginning with `_`. `storage.py:32–38` recursively removes every underscore-prefixed dictionary key, including user-supplied mapping keys.

```python
l.create_request("_r1", A, "alice")
l.record_review("_r1", "bob", "Approved")
l = ReviewLedger(path)
```

Both the request and record disappear. The commit still references `_r1` as its active request.

A subsequent `create_request("r2", A, "alice")` reaches `ledger.py:68` and raises `KeyError` when dereferencing the missing request.

### M6. One approved review can be carried to multiple amendment targets

**Violates SPEC §4 — at most one amend per approved review.**

`ledger.py:339–341` checks only the generated target-specific ID. `ledger.py:352–370` increments depth exclusively on the destination record. The source remains independently eligible.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)  # Incorrectly succeeds
```

Here `B` and `C` have distinct first 12 characters. This failure requires no reload and is independent of B5.

### M7. Overlength commit references are accepted

**Violates SPEC §6 — full SHA or valid prefix.**

`models.py:24–30` enforces a minimum length of seven but no maximum. Creation and lookup both reuse this validator at `ledger.py:52` and `index.py:39`.

```python
invalid = "a" * 41
l.create_request("r1", invalid, "alice")
l.record_review("r1", "bob", "Approved")
l.check_push(invalid)[0]  # True
```

A 41-character identifier is neither a full 40-character SHA nor a prefix of one.

## Minors

### m1. Malformed verdicts leak `TypeError`

**Violates SPEC §§1 and 2.**

`ledger.py:100` performs membership testing against the frozenset defined at `models.py:7`.

```python
l.record_review("r1", "bob", [])
```

An unhashable verdict raises `TypeError` instead of `LedgerError`.

### m2. Malformed changed paths bypass the intended validation error

**Violates SPEC §1.**

`ledger.py:55–57` invokes `policy.py:21` before the string validation at `models.py:35–36`.

```python
l.create_request("r1", A, "alice", [None])
```

This raises `AttributeError` on `.strip()`. A noniterable collection such as `changed_paths=42` instead raises `TypeError` at `ledger.py:55`.

### m3. Protected-path detection also produces false positives

**Violates SPEC §2.**

The raw-prefix check from B4 causes valid tier-1 reviews to be rejected.

```python
l.create_request("r1", A, "alice", ["security/../docs/readme.md"])
l.record_review("r1", "alice", "Approved", tier=1)
```

The normalized path is `docs/readme.md`, yet `policy.py:21–23` classifies it as protected.

## Required-Unverified

These behaviors warrant clarification before assigning additional violations.

| Behavior | Evidence | Unresolved specification question |
|---|---|---|
| Short identifiers permitted during registration | `models.py:24–30`, `ledger.py:52,323` | Does the full-SHA requirement apply to creation and amendment destinations as well as gate lookup? |
| Truthy non-boolean tier-0 push override | `ledger.py:405` | Must `allow_tier0` be exactly `True`? The spec explicitly requires strict booleans elsewhere but does not explicitly define this parameter's type enforcement. |
| Escalating historical request IDs | `ledger.py:254–270` | Must manual escalation reject stale IDs? The specification explicitly imposes active-ID requirements on recording and resolution. |
| Empty explicit `PendingUnverified` verdict | `ledger.py:125–126` | Is a nonempty obligation list mandatory for that explicit verdict? |
| Amendment onto an existing pending target | `ledger.py:335–371` | Must an existing target request be marked `Superseded` when amendment replaces it? Section 2 explicitly defines this transition for `create_request`. |

## Notes

### Test coverage assessment

The existing tests exercise useful baseline behavior but miss the principal cross-module failures.

| Existing coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous SHA prefixes |
| `test_ledger.py:43–57` | Normalized protected paths and boolean tiers |
| `test_ledger.py:78–84` | Historical approval after reload or rollback |
| `test_ledger.py:104–114` | Reopen followed by unresolved approval and rejection |
| `test_ledger.py:116–132` | Invalid collection types, stale and escalated resolution |
| `test_ledger.py:134–141` | Amend chain after reload and repeated source amendment |
| `test_ledger.py:161–175` | Failed batch mutating nested existing records |
| `test_ledger.py:177–182` | Reload with competing historical and active reviews |

### Verification method

I inspected all six requested Python files against `SPEC.md`. All 20 existing tests passed using an in-memory persistence substitute that retained the implementation's JSON serialization and transient-key filtering. I also directly reproduced B2 and B3 using that substitute.

Actual filesystem replacement and failure recovery were not exercised, preserving the requested read-only audit. The remaining findings follow from the cited implementation paths.

No files were edited. Section 7 non-goals are excluded from the findings.

**Verdict: NEEDS_REVISION**
