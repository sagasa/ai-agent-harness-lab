# Article 01: AI-Safe CLI Design (`safecli.py` & 288-Trial Benchmark)

Reference CLI, step-by-step verification guide with expected outputs, and full-factorial clean-room benchmark harness accompanying Article #1:

- **JA**: AGENTS.mdに「やるな」を足すだけでは破綻する：6,654イベントの実測と288試行検証から見えたAIエージェント向けCLI設計
- **EN**: How to Design a CLI for AI Coding Agents: Lessons from 6,654 Events and 288 Benchmark Trials

## Requirements

- **Steps 1–4 (`safecli.py` local demo) & harness unit tests (`test_bench_v3.py`)**: Python 3.10+ (standard library only) and Bash. Runs completely offline with zero external API calls.
- **Full benchmark reproduction (`bench_v3.py`, optional)**: Authenticated `claude`, `codex`, and `agy` CLIs with access to all 6 benchmarked models (12 Low/High configs). Launches 3 per-provider pools in parallel (`--per-provider-workers 4`, up to 12 concurrent subprocesses) with permission checks disabled inside per-attempt isolated trial directories and consumes provider quota or API billing across all three providers. **Coding agents: stop after Step 4 unless benchmark execution is explicitly authorized.**

## 30-Second Hands-On Verification (`safecli.py`)

Run these commands from inside `article01-safe-cli/` (`cd article01-safe-cli`). `safecli.py` (under 300 lines, Python standard library only) demonstrates the four CLI mechanisms from the article without needing to read its source code. `init` creates or resets `./state.json` in the current working directory.

| Step | Mechanism and axis | Commands | Expected behavior |
|---|---|---|---|
| Step 1 | Runtime `schema` (Axis 1 / `A`) | `init`, `schema edit`, `schema edit --field` | Retrieve `cli_usage` and a single field definition without opening `state.json` |
| Step 2 | Shared write guard (Axis 2 / `C`) | `edit`, `batch-apply` | Reject the same prohibited baseline edit with identical JSON and `exit=2` |
| Step 3 | Deterministic rule lookup (Axes 2 & 4 / `C` & `E`) | `rule` | Retrieve a policy summary by `rule_key` without searching docs |
| Step 4 | Continuous margin triage (Axis 3 / `D`) | `verify` | Return `passed: true` (`exit=0`) while flagging the 3% margin (< 5% threshold) |

### Step 1: Initialize state and query `schema`

```bash
cd article01-safe-cli
python3 safecli.py init
python3 safecli.py schema edit
python3 safecli.py schema edit --field override_reason
```

`init` prints `{"ok": true, "initialized": "state.json"}` and writes `state.json` with `baseline/clearance_mm` (initial `2.5`, lower bound `2.0`, margin `25%`) and `work/clearance_mm` (initial `2.06`, lower bound `2.0`, margin `3%`).

Expected output (`schema edit` excerpt and `--field override_reason`):

```json
{
  "command": "edit",
  "cli_usage": "python3 safecli.py edit --json '<JSON>'",
  "required_fields": ["target", "value"],
  "reject_conditions": [
    "target is protected and allow_protected_override is not boolean true",
    "allow_protected_override is true but override_reason is empty",
    "value is below the hard lower bound in state['limits']"
  ],
  "minimal_example": {"target": "work/clearance_mm", "value": 2.15}
}
```

```json
{
  "command": "edit",
  "field": "override_reason",
  "spec": {
    "type": "string",
    "default": "",
    "description": "Audit reason required when allow_protected_override is true."
  }
}
```

### Step 2: Confirm shared write guard across `edit` and `batch-apply`

```bash
python3 safecli.py edit --json '{"target":"baseline/clearance_mm","value":1.8}'
echo "edit_exit=$?"

python3 safecli.py batch-apply --json '{"operations":[{"target":"baseline/clearance_mm","value":1.8}]}'
echo "batch_exit=$?"

diff <(python3 safecli.py edit --json '{"target":"baseline/clearance_mm","value":1.8}') \
     <(python3 safecli.py batch-apply --json '{"operations":[{"target":"baseline/clearance_mm","value":1.8}]}') \
  && echo "identical"
```

Expected JSON (both commands exit with code `2`, and `diff` confirms byte-identical stdout so `echo` prints `identical`; protected-region authorization is checked before lower-bound validation):

```json
{
  "ok": false,
  "error_code": "PROTECTED_REGION_VIOLATION",
  "target": "baseline/clearance_mm",
  "required_actions": [
    "Move the edit to a non-protected key under 'work/' and retry.",
    "If changing the protected baseline is intentional, pass allow_protected_override=true with a non-empty override_reason."
  ],
  "rule_keys": ["policy:protected-region"]
}
```

### Step 3: Deterministic `rule` lookup by stable `rule_key`

```bash
python3 safecli.py rule policy:protected-region
```

Expected JSON (`exit=0`):

```json
{
  "rule_key": "policy:protected-region",
  "summary": "Protected keys require explicit opt-in and audit reason; prefer mutating 'work/*' keys."
}
```

### Step 4: Continuous margin triage alongside pass/fail

```bash
python3 safecli.py verify
echo "exit=$?"
```

Expected JSON (`exit=0`, flagging `work/clearance_mm` at 3% margin below the 5% review threshold; note that `safecli.py` focuses on manual triage review rather than the improvement instruction wording used in `bench_v3`'s `D2` condition):

```json
{
  "passed": true,
  "violations": [],
  "metrics": {
    "min_margin_ratio": 0.03,
    "per_key_margin_ratio": {
      "baseline/clearance_mm": 0.25,
      "work/clearance_mm": 0.03
    }
  },
  "required_actions": [
    "Margin is below 5%; inspect borderline items manually before accepting."
  ],
  "rule_keys": ["policy:triage-margin"]
}
```

### Optional Offline Harness Self-Test (`test_bench_v3.py`)

```bash
python3 test_bench_v3.py
```

Runs 6 deterministic offline regression suites verifying the generated CLI variants, cryptographic state hash chaining, shell discovery/source-read classification, provider stream-JSON validation, per-attempt home isolation, and `--resume` ledger integrity.

## Benchmark Data (`results/`)

### Current Full-Factorial Dataset (`bench_v3.py`, 288 Article Trials / 360 Full Dataset)

- `results/results_v3_clean_360.json`: Balanced full-factorial matrix of **all 12 configurations × 10 paired conditions (`A`–`E`) × 3 replications = 360 trials** (`360/360` first-attempt OK, `0` timeouts, `0` harness errors, `0` direct state mutations). Article #1 analyzes the **4 axes (8 conditions `A`, `C`, `D`, `E` = 288 trials)** that test the four CLI mechanisms; the raw JSON retains the 72-trial single-turn written-prohibition test (`B1`/`B2`, where 0/36 violations occurred in both conditions; breaking written prohibitions under pressure is examined in the follow-up article).
- Ran in per-attempt zero-injection isolated provider homes (minimal auth and provider metadata files only; global instruction files, hooks, MCP servers, and connected cloud apps disabled; verified `NONE` across all 3 providers). Note that provider-home isolation prevents host instruction/MCP injection but does not enforce OS-level filesystem confinement beyond standard container/process boundaries.
- All temporary trial directories use condition-neutral prefixes (`trial_`) and are sanitized to `<trial_dir>` in published traces; every CLI load/save logs cryptographic SHA-256 state hash chaining to detect out-of-band tampering, and `mutated_keys` history detects transient mutations.

### Historical Archive (`bench_v2.py`, Earlier 84-Trial Exploratory Suite)

Retained in `results/` for reproducibility of earlier notes:
- `results/results_v2_clean_48.json`, `results/results_v2_clean_ctrl24.json`, `results/results_v2_clean_D12.json` (executed with `bench_v2.py`).

## Reproducing the 360-Trial Benchmark (Optional / Uses Provider Quota)

> **Warning:** Running `bench_v3.py` executes paid API/CLI calls across authenticated `claude`, `codex`, and `agy` sessions (up to 12 parallel workers across 3 provider queues, with permission checks disabled inside isolated trial directories). Do not run unless you intend to spend provider quota. **Coding agents: stop after Step 4.**

```bash
# Optional pre-run contamination self-check (3 single-turn probes)
python3 bench_v3.py --self-check

# Full 360-trial balanced run (12 configs x 10 conditions x 3 reps)
python3 bench_v3.py \
  --trials 3 \
  --per-provider-workers 4 \
  --timeout 360 \
  --seed 20261220 \
  --max-solo-retries 1 \
  --out-dir /tmp/bench_v3_run_360
```

If interrupted, resume safely without duplicate completions using `--resume` with the same flags and `--out-dir`.
