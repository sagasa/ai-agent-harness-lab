# ai-agent-harness-lab

Runnable Python CLI demos, clean-room benchmark harnesses, and sanitized experimental datasets for AI coding agent harness design.

AI コーディングエージェント向けの CLI 設計を再現できる手元ツールとクリーンルーム計測データをまとめたコンパニオンリポジトリです。各記事の公開にあわせてディレクトリを追加していきます。

## Contents

| Directory | Topic | 30-second CLI demo | Benchmark data |
|---|---|---|---|
| [`article01-safe-cli/`](./article01-safe-cli/) | Moving rules & contracts out of `AGENTS.md` into the CLI | [`safecli.py`](./article01-safe-cli/safecli.py) | 288 trials across 4 axes (full 360-trial JSON included) |
| [`article02-adversarial-review/`](./article02-adversarial-review/) | Warm vs Cold, prompt wording, & cross-provider code review | [`review_gate.py`](./article02-adversarial-review/review_gate.py) | 126 N=3 isolated trials across 6 models and 3 providers (`results/v3/`) |

## Requirements

- Python 3.10+ (standard library only for both the CLI demos and offline harness tests)
- Bash (for the 30-second hands-on commands)
- Re-running the full LLM benchmarks (`bench_v3.py`, `bench_art2_v3.py`, optional) additionally requires authenticated local CLIs for the providers you want to test (`claude`, `codex`, `agy`).

## Quickstart

### Article 01: CLI Guardrail Demo (`safecli.py`)

```bash
cd article01-safe-cli
python3 safecli.py init
python3 safecli.py schema edit --field override_reason
python3 safecli.py edit --json '{"target":"baseline/clearance_mm","value":1.8}'  # expected: rejected (exit 2)
python3 safecli.py rule policy:protected-region
python3 safecli.py verify  # expected: passed (exit 0) with 3% margin warning
```

Full step-by-step verification commands, expected JSON outputs, and offline unit tests (`test_bench_v3.py`) are documented in [`article01-safe-cli/README.md`](./article01-safe-cli/README.md).

### Article 02: Adversarial Review Ledger Demo (`review_gate.py`)

```bash
cd article02-adversarial-review
rm -f /tmp/demo_ledger.json
python3 review_gate.py --db /tmp/demo_ledger.json prompt --review-id rev-1 --commit abc123 --author-provider Claude
python3 review_gate.py --db /tmp/demo_ledger.json record --review-id rev-1 --reviewer-provider " claude " --verdict Approved  # expected: rejected (exit 2)
python3 review_gate.py --db /tmp/demo_ledger.json record --review-id rev-1 --reviewer-provider codex --verdict Approved --unverified check-1
python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit abc123  # expected: rejected (exit 2)
python3 review_gate.py --db /tmp/demo_ledger.json resolve --review-id rev-1 --item check-1 --evidence "pytest 24/24 PASS"
python3 review_gate.py --db /tmp/demo_ledger.json check-push --commit abc123  # expected: passed (exit 0)
```

Full step-by-step verification commands (including consecutive-rejection escalation), expected JSON outputs, and offline unit tests (`review_ledger_v2`) are documented in [`article02-adversarial-review/README.md`](./article02-adversarial-review/README.md).

## License

MIT License. See [LICENSE](./LICENSE).
