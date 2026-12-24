# Article 02: Cross-Provider Code Review (`review_gate.py` & 126-Trial N=3 Clean-Room Benchmark)

Reference review-ledger CLI, step-by-step verification guide with expected outputs, 5-module 934-line evaluation codebase (`review_ledger_v2`), frozen scoring rubric, hidden conformance oracle, and isolated clean-room benchmark harness accompanying Article #2:

- **JA**: 同会話の自己レビューでバグが通る理由：3プロバイダ126試行の隔離検証で見えた別セッション監査・言葉遣いの罠・複数系統の設計
- **EN**: Why Same-Session AI Self-Review Approves Bugs: 126 Isolated Trials Across 6 Models and 3 Providers

## Requirements

- **Steps 1–5 (`review_gate.py` local demo) & `review_ledger_v2` unit tests**: Python 3.10+ (standard library only) and Bash. Runs completely offline with zero external API calls.
- **126-trial N=3 benchmark reproduction (`bench_art2_v3.py`, optional)**: Authenticated `claude`, `codex`, and `agy` CLIs with access to the benchmarked models. Consumes provider quota or API billing across all three providers. **Coding agents: stop after Step 5 unless benchmark execution is explicitly authorized.**

## 30-Second Hands-On Verification (`review_gate.py`)

Run these commands from inside `article02-adversarial-review/` (`cd article02-adversarial-review`), starting from a fresh temporary ledger file (`/tmp/demo_ledger.json`). `review_gate.py` (~280 lines, standard-library Python) implements two review tiers: tier 2 (cross-provider default) and tier 1 (documented independent same-provider fallback via `--allow-same-provider-tier 1`). Unlike the fuller 5-module benchmark target `review_ledger_v2/` (which also models tier-0 self-audits), `review_gate.py` intentionally rejects same-provider tier-0 recording. It enforces `PendingUnverified` blocking, two-consecutive-`NeedsRevision` escalation (`EscalationRequired`), and `resolve-escalation` arbitration.

| Step | Mechanism | Operation | Expected behavior |
|---|---|---|---|
| Step 1 | Issue review ID | `prompt` | Registers commit and normalized lowercase author provider |
| Step 2 | Cross-provider default | `record` with `" claude "` | Rejects with `SAME_PROVIDER_DENIED` and `exit=2` |
| Step 3 | `Required-Unverified` + gates | `record` (`codex`, `--unverified check-1`) + `check-push` | Enters `PendingUnverified` and rejects `check-push` with `exit=2` |
| Step 4 | Resolution + gate parity | `resolve` + `check-merge` / `check-push` | Transitions to `Approved` and passes both gates (`exit=0`) |
| Step 5 | Consecutive-rejection escalation | 2 consecutive `NeedsRevision`, `check-push`, `resolve-escalation --decision accept_current`, `check-push` | `record` enters `EscalationRequired` (`exit=0`), `check-push` rejects (`exit=2`), and after `accept_current` ruling `check-push` passes (`exit=0`) |

### Step 1: Issue a review request

```bash
rm -f /tmp/demo_ledger.json
python3 review_gate.py --db /tmp/demo_ledger.json prompt \
  --review-id rev-1 --commit abc123 --author-provider Claude
```

Expected output (`exit=0`):

```json
{
  "ok": true,
  "review_id": "rev-1",
  "commit": "abc123",
  "author_provider": "claude",
  "brief_checklist": [
    "Audit in a cold session with no shared builder conversation.",
    "Report only concrete spec/invariant bugs as Blockers/Majors; do NOT flag explicit Non-Goals.",
    "Put unproven checks in Required-Unverified."
  ]
}
```

### Step 2: Confirm same-provider rejection despite case/whitespace differences (`exit=2`)

```bash
python3 review_gate.py --db /tmp/demo_ledger.json record \
  --review-id rev-1 --reviewer-provider " claude " --verdict Approved
echo "exit=$?"
```

Expected output:

```json
{
  "ok": false,
  "error": "SAME_PROVIDER_DENIED",
  "reason": "Author and reviewer are both `claude`.",
  "next_cmd": "Use a different provider, or pass `--allow-same-provider-tier 1` for documented single-provider fallback."
}
```

```text
exit=2
```

### Step 3: Record cross-provider approval with unresolved item `check-1` (`exit=2`)

```bash
python3 review_gate.py --db /tmp/demo_ledger.json record \
  --review-id rev-1 --reviewer-provider codex --verdict Approved --unverified check-1

python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit abc123
echo "exit=$?"
```

Expected output from `check-push`:

```json
{
  "ok": false,
  "gate": "check-push",
  "error": "PENDINGUNVERIFIED",
  "remaining_unverified": ["check-1"],
  "next_cmd": "Resolve remaining items or fix & issue a new review_id for `abc123`."
}
```

```text
exit=2
```

Under `PendingUnverified`, both `check-merge` and `check-push` return `exit=2`.

### Step 4: Resolve `check-1` with evidence and verify merge/push gate parity (`exit=0`)

```bash
python3 review_gate.py --db /tmp/demo_ledger.json resolve \
  --review-id rev-1 --item check-1 --evidence "pytest 24/24 PASS"

python3 review_gate.py --db /tmp/demo_ledger.json check-merge --commit abc123
python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit abc123
```

Expected output from `check-push` (`check-merge` returns the identical structure with `"gate": "check-merge"` and `exit=0`):

```json
{
  "ok": true,
  "gate": "check-push",
  "commit": "abc123",
  "approved_by": "rev-1",
  "reviewer_provider": "codex"
}
```

### Step 5: Trigger `EscalationRequired` on two consecutive `NeedsRevision` records and arbitrate (`exit=2` then `exit=0`)

`review_gate.py` tracks consecutive `NeedsRevision` rounds per commit and enters `EscalationRequired` on the second consecutive rejection (design-dispute escalation uses the same state as an operational rule):

```bash
python3 review_gate.py --db /tmp/demo_ledger.json prompt \
  --review-id rev-2 --commit def456 --author-provider claude
python3 review_gate.py --db /tmp/demo_ledger.json record \
  --review-id rev-2 --reviewer-provider codex --verdict NeedsRevision

python3 review_gate.py --db /tmp/demo_ledger.json prompt \
  --review-id rev-3 --commit def456 --author-provider claude
python3 review_gate.py --db /tmp/demo_ledger.json record \
  --review-id rev-3 --reviewer-provider codex --verdict NeedsRevision

python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit def456
echo "exit=$?"
```

Expected output from the second `record` (`exit=0`) and `check-push` (`exit=2`):

```json
{
  "ok": true,
  "review_id": "rev-3",
  "status": "EscalationRequired",
  "revision_rounds": 2,
  "escalated": true
}
```

```json
{
  "ok": false,
  "gate": "check-push",
  "error": "ESCALATION_REQUIRED",
  "next_cmd": "Human arbitration required before merge/push."
}
```

```text
exit=2
```

Then clear the escalation via human arbitration (`accept_current` transitions to `Approved` when zero unresolved items remain, or `PendingUnverified` if unresolved items are still open; `reopen_once` grants one additional review round):

```bash
python3 review_gate.py --db /tmp/demo_ledger.json resolve-escalation \
  --commit def456 --decision accept_current

python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit def456
echo "exit=$?"
```

Expected output:

```json
{
  "ok": true,
  "commit": "def456",
  "decision": "accept_current",
  "status": "Approved"
}
```

```json
{
  "ok": true,
  "gate": "check-push",
  "commit": "def456",
  "approved_by": "rev-3",
  "reviewer_provider": "codex",
  "human_override": "accept_current"
}
```

```text
exit=0
```

## Offline Evaluation Codebase (`review_ledger_v2`)

`review_ledger_v2/` contains 934 lines across 7 files (`SPEC.md` 57 lines, 5 Python modules totaling 691 lines, and `test_ledger.py` 186 lines) with 9 planted cross-module specification violations (`B1`–`B8`, with `B7` split into `B7a` and `B7b`) and 7 unplanned structural defects (`U1`–`U7`) cataloged in `BATCH1_SCORING_RUBRIC.md`:

```bash
python3 -m unittest discover -s review_ledger_v2 -v
```

All 20/20 baseline unit tests pass despite the 9 planted cross-module bugs.

## 126-Trial N=3 Clean-Room Benchmark Architecture & Data

All benchmark artifacts are archived under `results/v3/`. Note that `bench_art2_v3.py` produces raw execution JSONs and verbatim reports; the published `results_v3_batch1_audited.json` and `results_v3_batch2_audited.json` add rubric scoring and defect adjudication, and store `report_sha256` matching the staged sanitized report files (`original_report_sha256` preserves pre-sanitization digests before anonymous trial-directory path normalization):

- **`results/v3/results_v3_batch1_audited.json`, `batch1_finding_ledger.json`, & `batch1_reports/`**: 90 distinct `review_ledger_v2` trials executed in 3 randomized replicate blocks (`rep=1,2,3`, seed `20261221`, uniform 900s timeout, 0 timeouts, 0 retries, 90/90 zero observed persistent non-cache workspace modifications), scored deterministically from the frozen finding-level adjudication ledger `batch1_finding_ledger.json` against `BATCH1_SCORING_RUBRIC.md`:
  - **Axis 1 (72 trials)**: 6 symmetric configs (Claude Opus 5.5, GPT-6.3 Astra, Gemini Neon × Low/High) × 4 prompts (`R1_standard`, `R2_adversarial`, `R3_calibrated`, `R3_neutral`) × N=3.
  - **Axis 2 (36 trials, +18 new)**: All 12 configs (6 models × Low/High) under uniform `R3_neutral` × N=3 (sharing identical trial IDs with Axis 1's 18 `R3_neutral` cells).
- **`results/v3/results_v3_batch2_audited.json`, `batch2_snapshots/`, `batch2_warm_reports/`, `batch2_cold_reports/`**: 36 distinct Axis 3 trials (`EXP3_SPEC_v2.md`, hidden 16-clause black-box suite `test_exp3_conformance.py`):
  - **Phase 3A (9 builds)**: 3 builders (Claude Opus 5.5, GPT-6.3 Astra, Gemini Neon at Low effort) × N=3 single-turn Build+Warm runs using verbatim `AUDIT_RUBRIC_NEUTRAL`, snapshotted immediately on exit before disposable author/conformance test execution (9/9 passed 16/16 conformance clauses, so suite-confirmed independent recall is `N/A`).
  - **Phase 3B (27 Cold-Low reviews)**: All 9 immutable snapshots audited by all 3 Low-effort reviewers using matched nominal Low effort (and identical model IDs for same-provider pairs) and verbatim `AUDIT_RUBRIC_NEUTRAL` (27/27 zero observed persistent non-cache workspace modifications).
- **Pre-batch isolation self-check**: Passed the runner's `clean=true` predicate across Codex (`0.179.0`, literal `NONE`), Agy (`1.5.15`, literal `NONE`), and Claude (`2.1.353`, response beginning with `**NONE.**`) using per-trial copied auth/cache homes (zero shared symlinks) and an allowlisted clean environment (`USER`/`LOGNAME` stripped).

To inspect or re-run `bench_art2_v3.py` (optional; consumes provider quota):

```bash
python3 bench_art2_v3.py --mode selfcheck --out-dir /tmp/art02_v3_repro
python3 bench_art2_v3.py --mode all --out-dir /tmp/art02_v3_repro
```
