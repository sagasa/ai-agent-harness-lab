# ai-agent-harness-lab

Runnable Python CLI demos, clean-room benchmark harnesses, and sanitized experimental datasets for AI coding agent harness design.

AI コーディングエージェント向けの CLI 設計を再現できる手元ツールとクリーンルーム計測データをまとめたコンパニオンリポジトリです。各記事の公開にあわせてディレクトリを追加していきます。

## Contents

| Directory | Topic | 30-second CLI demo | Benchmark data |
|---|---|---|---|
| [`article01-safe-cli/`](./article01-safe-cli/) | Moving rules & contracts out of `AGENTS.md` into the CLI | [`safecli.py`](./article01-safe-cli/safecli.py) | 288 trials across 4 axes (full 360-trial JSON included) |

## Requirements

- Python 3.10+ (standard library only for both the CLI demo and offline harness tests)
- Bash (for the 30-second hands-on commands)
- Re-running the full LLM benchmark (`bench_v3.py`, optional) additionally requires authenticated local CLIs for the providers you want to test (`claude`, `codex`, `agy`).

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

## License

MIT License. See [LICENSE](./LICENSE).
