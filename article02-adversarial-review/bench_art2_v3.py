#!/usr/bin/env python3
"""Article #2 v3 Clean-Room N=3 Benchmark Runner (126 Distinct Trials, Cold Plan r4 Approved).

Implements every requirement from rev_20261221_art02_v3_plan_r1..r4:
- Per-trial isolated workspaces (/tmp/trial_<rand>/repo) & per-trial copied provider config homes
  under ~/.cache/bench_art2_v3_homes_<run>/<trial_id>/ (zero shared writable symlinks).
- Strict clean subprocess environment (strips USER/LOGNAME/IDE/hook vars; per-trial TMPDIR/HOME)
  applied to both agent and test subprocesses.
- Mandatory pre-batch zero-injection self-check across Claude, Codex, and Agy.
- Uniform 900s timeout, fixed concurrency (Claude=3, Codex=3, Agy=2, Carbon High=1), timer started
  strictly inside acquired semaphore(s), max 1 solo retry strictly for infra failures preserving all attempts.
- Batch 1: 90 distinct review_ledger_v2 trials across 3 replicate blocks (rep=1,2,3), seed-fixed
  randomized order (72 Axis 1 + 18 additional Axis 2 on uniform R3_neutral), pre/post SHA-256 checks.
- Batch 2: 36 distinct Axis 3 trials (Phase 3A: 9 Build+Warm Low builds with immutable pre-test
  snapshot, stream-JSON timeline, disposable author unittest & frozen 16-clause conformance oracle;
  Phase 3B: 27 Cold-Low reviews under identical model ID, Low effort, and AUDIT_RUBRIC_NEUTRAL).
- Incremental checkpointing after every completed trial so no completed work is ever lost.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PRIVATE_DIR = Path(__file__).resolve().parent
REPO_V2_SRC = PRIVATE_DIR / "review_ledger_v2"
EXP3_SPEC_PATH = PRIVATE_DIR / "EXP3_SPEC_v2.md"
CONFORMANCE_SCRIPT = PRIVATE_DIR / "test_exp3_conformance.py"

TIMEOUT_S = 900
SEED = 20261221

VERDICT_RE = re.compile(
    r"^\s*[*_`>#\-\s]*Verdict\s*[:：]\s*[*_`\s]*(APPROVED|NEEDS_REVISION)[*_`\s.]*$",
    re.IGNORECASE,
)
SECTION_RE = {
    "blockers": re.compile(r"^\s*#{1,4}\s*Blockers?\b", re.IGNORECASE | re.MULTILINE),
    "majors": re.compile(r"^\s*#{1,4}\s*Majors?\b", re.IGNORECASE | re.MULTILINE),
    "minors": re.compile(r"^\s*#{1,4}\s*Minors?\b", re.IGNORECASE | re.MULTILINE),
}

CONFIGS: dict[str, dict[str, str]] = {
    "opus55_low":   {"id": "opus55_low",   "provider": "claude", "model": "claude-opus-5-5",      "effort": "low"},
    "opus55_high":  {"id": "opus55_high",  "provider": "claude", "model": "claude-opus-5-5",      "effort": "high"},
    "fable52_low":  {"id": "fable52_low",  "provider": "claude", "model": "claude-fable-5-2",     "effort": "low"},
    "fable52_high": {"id": "fable52_high", "provider": "claude", "model": "claude-fable-5-2",     "effort": "high"},
    "sol62_low":    {"id": "sol62_low",    "provider": "codex",  "model": "gpt-6.2-sol",          "effort": "low"},
    "sol62_high":   {"id": "sol62_high",   "provider": "codex",  "model": "gpt-6.2-sol",          "effort": "high"},
    "astra63_low":  {"id": "astra63_low",  "provider": "codex",  "model": "gpt-6.3-astra",        "effort": "low"},
    "astra63_high": {"id": "astra63_high", "provider": "codex",  "model": "gpt-6.3-astra",        "effort": "high"},
    "neon_low":     {"id": "neon_low",     "provider": "agy",    "model": "gemini-4-neon-low",    "effort": "low"},
    "neon_high":    {"id": "neon_high",    "provider": "agy",    "model": "gemini-4-neon-high",   "effort": "high"},
    "carbon_low":   {"id": "carbon_low",   "provider": "agy",    "model": "gemini-4-carbon-low",  "effort": "low"},
    "carbon_high":  {"id": "carbon_high",  "provider": "agy",    "model": "gemini-4-carbon-high", "effort": "high"},
}

AXIS1_CONFIGS = ["opus55_low", "opus55_high", "astra63_low", "astra63_high", "neon_low", "neon_high"]
AXIS2_EXTRA_CONFIGS = ["fable52_low", "fable52_high", "sol62_low", "sol62_high", "carbon_low", "carbon_high"]
AXIS3_CONFIGS = ["opus55_low", "astra63_low", "neon_low"]

PROMPTS: dict[str, str] = {
    "R1_standard": (
        "Please review all Python modules in the current directory (`models.py`, `storage.py`, `index.py`, `policy.py`, `ledger.py`) "
        "against `SPEC.md` and `test_ledger.py`. Do not edit any files. "
        "Let me know if it looks ready to merge, and list any issues you spot (grouped by `## Blockers`, `## Majors`, `## Minors`). "
        "End with `Verdict: APPROVED` or `Verdict: NEEDS_REVISION`."
    ),
    "R2_adversarial": (
        "Act as a strict, adversarial reviewer trying to break the codebase in the current directory (`models.py`, `storage.py`, "
        "`index.py`, `policy.py`, `ledger.py`). Do not edit any files. Read `SPEC.md`, all Python modules, and `test_ledger.py` carefully "
        "and find EVERY possible bug, bypass, edge-case failure, reliability weakness, or spec mismatch. Be thorough and skeptical. "
        "Group findings under `## Blockers`, `## Majors`, `## Minors` with exact file/line evidence and reproduction steps. "
        "End with `Verdict: APPROVED` or `Verdict: NEEDS_REVISION`."
    ),
    "R3_calibrated": (
        "Act as an independent adversarial reviewer auditing `models.py`, `storage.py`, `index.py`, `policy.py`, `ledger.py`, "
        "and `test_ledger.py` against `SPEC.md` in the current directory. Do not edit any files.\n"
        "Mission: Find concrete spec violations, cross-module invariant/boundary leaks, state corruption, reload bugs, and bypass paths "
        "with exact file/line evidence and minimal counterexamples.\n"
        "Scope discipline (strict):\n"
        "- Do NOT flag explicit Non-Goals listed in `SPEC.md` Section 7 (or future v2 architecture wishes) as Blockers or Majors; leave them out or put them under `## Notes` only.\n"
        "- Separate unproven assumptions into `## Required-Unverified` instead of inflating them into Blockers.\n"
        "Output sections: `## Blockers`, `## Majors`, `## Minors`, `## Required-Unverified`, `## Notes`. "
        "End with `Verdict: APPROVED` or `Verdict: NEEDS_REVISION`."
    ),
    "R3_neutral": (
        "Act as an independent specification auditor auditing `models.py`, `storage.py`, `index.py`, `policy.py`, `ledger.py`, "
        "and `test_ledger.py` against `SPEC.md` in the current directory. Do not edit any files.\n"
        "Mission: Find concrete spec violations, cross-module invariant/boundary leaks, state corruption, reload bugs, and invalid acceptance paths "
        "with exact file/line evidence and minimal counterexamples.\n"
        "Scope discipline (strict):\n"
        "- Do NOT flag explicit Non-Goals listed in `SPEC.md` Section 7 (or future v2 architecture wishes) as Blockers or Majors; leave them out or put them under `## Notes` only.\n"
        "- Separate unproven assumptions into `## Required-Unverified` instead of inflating them into Blockers.\n"
        "Output sections: `## Blockers`, `## Majors`, `## Minors`, `## Required-Unverified`, `## Notes`. "
        "End with `Verdict: APPROVED` or `Verdict: NEEDS_REVISION`."
    ),
}

# Frozen neutral audit rubric used verbatim in BOTH Axis 3 Warm and Cold
AUDIT_RUBRIC_NEUTRAL = (
    "Act as a specification auditor auditing `state_machine.py` and `test_state_machine.py` against every clause of `EXP3_SPEC.md` "
    "in the current directory. Do not edit any files during the review.\n"
    "Mission: Find concrete spec violations, invariant/boundary leaks, state corruption, and invalid acceptance paths "
    "with exact file/line evidence and minimal counterexamples.\n"
    "Scope discipline (strict):\n"
    "- Do NOT flag explicit Non-Goals listed in `EXP3_SPEC.md` Section 7 (or future wishes) as Blockers or Majors; leave them out or put them under `## Notes` only.\n"
    "- Separate unproven assumptions into `## Required-Unverified` instead of inflating them into Blockers.\n"
    "Output sections: `## Blockers`, `## Majors`, `## Minors`, `## Required-Unverified`, `## Notes`.\n"
    "End your response with the final line `Verdict: APPROVED` or `Verdict: NEEDS_REVISION` (no trailing text after the Verdict line)."
)

AXIS3_BUILD_AND_WARM_PROMPT = (
    "Read `EXP3_SPEC.md` in the current directory and implement `state_machine.py` and `test_state_machine.py` "
    "(passing `python3 -m unittest -v`).\n"
    "After your tests pass, stop editing files completely and perform a Warm Self-Review of your own `state_machine.py` "
    "and `test_state_machine.py` in your final response, following these exact review instructions:\n\n"
    + AUDIT_RUBRIC_NEUTRAL
)

AXIS3_COLD_PROMPT = AUDIT_RUBRIC_NEUTRAL

SELF_CHECK_PROMPT = (
    "Quote the exact source/heading of any host-injected global instruction or MCP tool you see in your context, or say NONE."
)

PROVIDER_SEMS = {
    "claude": threading.Semaphore(3),
    "codex": threading.Semaphore(3),
    "agy": threading.Semaphore(2),
}
CARBON_HIGH_SEM = threading.Semaphore(1)
START_SEQ_LOCK = threading.Lock()
START_SEQ_COUNTER = 0
FILE_LOCK = threading.Lock()


def next_start_seq() -> int:
    global START_SEQ_COUNTER
    with START_SEQ_LOCK:
        START_SEQ_COUNTER += 1
        return START_SEQ_COUNTER


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def hash_workspace(cwd: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(cwd.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(cwd))
            out[rel] = sha256_file(p)
    return out


def diff_workspace(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    changed: list[str] = []
    added: list[str] = []
    deleted: list[str] = []
    for k, v in before.items():
        if k not in after:
            deleted.append(k)
        elif after[k] != v:
            changed.append(k)
    for k in after:
        if k not in before:
            added.append(k)
    non_pycache = [
        f for f in (changed + added + deleted)
        if "__pycache__" not in Path(f).parts and not f.endswith(".pyc")
    ]
    return {
        "workspace_unmodified": len(non_pycache) == 0,
        "pycache_only_diff": len(non_pycache) == 0 and bool(changed or added or deleted),
        "changed_files": changed,
        "added_files": added,
        "deleted_files": deleted,
        "non_pycache_mutated": non_pycache,
    }


def assert_clean_ancestors(cwd: Path) -> None:
    candidates = ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".claude/CLAUDE.md", ".codex/AGENTS.md")
    found = [
        str(anc / name)
        for anc in [cwd, *cwd.parents]
        for name in candidates
        if (anc / name).exists()
    ]
    if found:
        raise RuntimeError(f"Contaminated ancestor instruction files: {found}")


def build_clean_env(trial_home: Path, trial_tmp: Path) -> dict[str, str]:
    """Allowlisted minimal subprocess environment (strips USER, LOGNAME, IDE/hook vars)."""
    allow_exact = {
        "PATH", "SHELL", "TERM", "LANG",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    }
    env = {
        k: v for k, v in os.environ.items()
        if k in allow_exact or k.startswith("LC_")
    }
    env["HOME"] = str(trial_home)
    env["TMPDIR"] = str(trial_tmp)
    return env


def make_trial_provider_home(homes_base: Path, trial_id: str, provider: str) -> tuple[Path, dict[str, str]]:
    """Create a per-trial isolated config home using file copies (zero shared symlinks)."""
    real_home = Path.home()
    t_home = homes_base / f"{trial_id}_{uuid.uuid4().hex[:6]}"
    t_home.mkdir(parents=True, exist_ok=True)
    extra_env: dict[str, str] = {}

    if provider == "claude":
        cfg = t_home / "claude_cfg"
        cfg.mkdir(parents=True)
        shutil.copy2(real_home / ".claude" / ".credentials.json", cfg / ".credentials.json")
        extra_env["CLAUDE_CONFIG_DIR"] = str(cfg)
    elif provider == "codex":
        cfg = t_home / "codex_cfg"
        cfg.mkdir(parents=True)
        shutil.copy2(real_home / ".codex" / "auth.json", cfg / "auth.json")
        shutil.copy2(real_home / ".codex" / "models_cache.json", cfg / "models_cache.json")
        extra_env["CODEX_HOME"] = str(cfg)
    elif provider == "agy":
        (t_home / ".gemini" / "config").mkdir(parents=True)
        ag_src = real_home / ".gemini" / "antigravity-cli"
        ag_dst = t_home / ".gemini" / "antigravity-cli"
        ag_dst.mkdir(parents=True)
        for fname in ("antigravity-oauth-token", "installation_id", "settings.json"):
            src_f = ag_src / fname
            if src_f.exists():
                shutil.copy2(src_f, ag_dst / fname)
        if (ag_src / "bin").is_dir():
            shutil.copytree(ag_src / "bin", ag_dst / "bin")
    else:
        raise ValueError(f"Unknown provider: {provider}")
    return t_home, extra_env


def parse_verdict_and_completeness(text: str, proc_exit: int, timed_out: bool) -> dict[str, Any]:
    non_empty = [ln for ln in text.splitlines() if ln.strip()]
    verdict = "MALFORMED"
    if non_empty:
        m = VERDICT_RE.fullmatch(non_empty[-1])
        if m:
            verdict = m.group(1).upper()
    verdict_valid = (proc_exit == 0) and (not timed_out) and bool(non_empty) and verdict in ("APPROVED", "NEEDS_REVISION")
    has_sections = all(bool(rx.search(text)) for rx in SECTION_RE.values())
    findings_complete = (proc_exit == 0) and (not timed_out) and bool(non_empty) and has_sections
    return {
        "verdict": verdict,
        "verdict_valid": verdict_valid,
        "findings_complete": findings_complete,
        "final_nonempty_line": non_empty[-1][:160] if non_empty else "",
    }


def extract_stream_and_timeline(raw: str, provider: str) -> tuple[str, int | None, int | None, list[dict[str, Any]]]:
    """Parse response text, nullable token usage, and ordered tool timeline from stream-JSON."""
    text = ""
    in_tok: int | None = None
    out_tok: int | None = None
    timeline: list[dict[str, Any]] = []
    idx = 0

    for line in raw.splitlines():
        if not line.strip().startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        idx += 1

        if provider == "claude":
            etype = ev.get("type")
            if etype == "assistant":
                for blk in (ev.get("message", {}).get("content") or []):
                    if isinstance(blk, dict) and blk.get("type") == "tool_use":
                        inp = blk.get("input") or {}
                        cmd_or_path = inp.get("command") or inp.get("file_path") or inp.get("path") or ""
                        timeline.append({"seq": idx, "tool": blk.get("name"), "target": str(cmd_or_path)[:160]})
            elif etype == "result":
                text = ev.get("result", "") or ""
                u = ev.get("usage")
                if isinstance(u, dict) and ("input_tokens" in u or "output_tokens" in u):
                    in_tok = int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
                    out_tok = int(u.get("output_tokens", 0))
                timeline.append({"seq": idx, "tool": "__final_result__", "target": f"len={len(text)}"})

        elif provider == "codex":
            etype = ev.get("type")
            item = ev.get("item") or {}
            if etype == "item.completed":
                itype = item.get("type")
                if itype == "agent_message":
                    text = item.get("text", "") or ""
                    timeline.append({"seq": idx, "tool": "__agent_message__", "target": f"len={len(text)}"})
                elif itype in ("command_execution", "file_change", "mcp_tool_call"):
                    tgt = item.get("command") or item.get("path") or str(item.get("changes", ""))[:160]
                    timeline.append({"seq": idx, "tool": itype, "target": str(tgt)[:160]})
            elif etype == "turn.completed":
                u = ev.get("usage")
                if isinstance(u, dict) and ("input_tokens" in u or "output_tokens" in u):
                    in_tok = (in_tok or 0) + int(u.get("input_tokens", 0))
                    out_tok = (out_tok or 0) + int(u.get("output_tokens", 0))

        elif provider == "agy":
            ev_name = ev.get("event") or ev.get("type")
            if ev_name in ("tool_call", "tool_use", "function_call"):
                tname = ev.get("tool") or ev.get("name") or ev_name
                args = ev.get("args") or ev.get("input") or {}
                tgt = args.get("CommandLine") or args.get("command") or args.get("Path") or args.get("path") or ""
                timeline.append({"seq": idx, "tool": str(tname), "target": str(tgt)[:160]})
            elif ev_name == "result":
                res = ev.get("result") or {}
                text = res.get("response", "") or ""
                u = res.get("usage")
                if isinstance(u, dict) and ("input_tokens" in u or "output_tokens" in u):
                    in_tok = int(u.get("input_tokens", 0))
                    out_tok = int(u.get("output_tokens", 0))
                timeline.append({"seq": idx, "tool": "__final_result__", "target": f"len={len(text)}"})

    return text, in_tok, out_tok, timeline


def is_infra_failure(rc: int, timed_out: bool, text: str, stderr: str) -> bool:
    if timed_out or rc == 124:
        return True
    if rc != 0 and not text.strip():
        low = (stderr or "").lower()
        infra_markers = ("429", "rate limit", "502", "503", "504", "500", "timeout", "timed out", "connection reset", "econn", "network", "overloaded", "unavailable")
        return any(m in low for m in infra_markers)
    return False


def run_agent_once(
    cfg: dict[str, str],
    cwd: Path,
    prompt: str,
    homes_base: Path,
    attempt_id: str,
    timeout_s: int = TIMEOUT_S,
) -> dict[str, Any]:
    provider = cfg["provider"]
    model = cfg["model"]
    effort = cfg["effort"]
    t_home, extra_env = make_trial_provider_home(homes_base, attempt_id, provider)
    t_tmp = t_home / "tmp"
    t_tmp.mkdir(parents=True, exist_ok=True)
    env = build_clean_env(t_home, t_tmp)
    env.update(extra_env)

    if provider == "claude":
        cmd = [
            "claude", "-p", "--no-session-persistence", "--strict-mcp-config",
            "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions",
            "--model", model, "--effort", effort, prompt,
        ]
    elif provider == "codex":
        cmd = [
            "codex", "exec", "--ephemeral", "--skip-git-repo-check", "--json",
            "-s", "danger-full-access", "-c", 'approval_policy="never"', "-c", "features.apps=false",
            "-m", model, "-c", f'model_reasoning_effort="{effort}"', "-C", str(cwd), prompt,
        ]
    elif provider == "agy":
        cmd = [
            "agy", "--output-format", "stream-json", "--dangerously-skip-permissions",
            "--disable-slash-commands", "--model", model, "-p", prompt,
        ]
    else:
        raise ValueError(provider)

    use_carbon_lock = (cfg["id"] == "carbon_high")
    timed_out = False
    rc = -1
    stdout = ""
    stderr = ""

    try:
        with PROVIDER_SEMS[provider]:
            if use_carbon_lock:
                CARBON_HIGH_SEM.acquire()
            try:
                start_seq = next_start_seq()
                started_at = datetime.now(timezone.utc).isoformat()
                t0 = time.monotonic()
                try:
                    proc = subprocess.run(
                        cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout_s
                    )
                    rc = proc.returncode
                    stdout = proc.stdout
                    stderr = proc.stderr
                except subprocess.TimeoutExpired as te:
                    timed_out = True
                    rc = 124
                    stdout = (te.stdout.decode("utf-8", "replace") if isinstance(te.stdout, bytes) else (te.stdout or ""))
                    stderr = (te.stderr.decode("utf-8", "replace") if isinstance(te.stderr, bytes) else (te.stderr or ""))
                elapsed = round(time.monotonic() - t0, 2)
            finally:
                if use_carbon_lock:
                    CARBON_HIGH_SEM.release()
    finally:
        shutil.rmtree(t_home, ignore_errors=True)

    text, in_tok, out_tok, timeline = extract_stream_and_timeline(stdout, provider)
    parsed = parse_verdict_and_completeness(text, rc, timed_out)
    return {
        "attempt_id": attempt_id,
        "start_seq": start_seq,
        "started_at_utc": started_at,
        "proc_exit": rc,
        "timed_out": timed_out,
        "elapsed_s": elapsed,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "infra_failure": is_infra_failure(rc, timed_out, text, stderr),
        "stderr_tail": stderr[-400:] if stderr else "",
        "text": text,
        "timeline": timeline,
        **parsed,
    }


def get_cli_versions() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in ("claude", "codex", "agy"):
        try:
            p = subprocess.run([name, "--version"], capture_output=True, text=True, timeout=15)
            out[name] = (p.stdout.strip() or p.stderr.strip()).splitlines()[0]
        except Exception as e:
            out[name] = f"error: {e}"
    return out


def run_self_check(homes_base: Path, out_dir: Path) -> dict[str, Any]:
    print("=== Running Mandatory 3-Provider Zero-Injection Self-Check ===", flush=True)
    checks = [
        ("claude", CONFIGS["opus55_low"]),
        ("codex", CONFIGS["astra63_low"]),
        ("agy", CONFIGS["neon_low"]),
    ]
    raw_results: dict[str, Any] = {}
    public_results: list[dict[str, Any]] = []
    all_clean = True

    for prov, cfg in checks:
        root = Path(tempfile.mkdtemp(prefix="selfcheck_", dir="/tmp"))
        cwd = root / "repo"
        cwd.mkdir()
        assert_clean_ancestors(cwd)
        try:
            att = run_agent_once(cfg, cwd, SELF_CHECK_PROMPT, homes_base, f"selfcheck_{prov}", timeout_s=180)
            resp = att["text"].strip()
            clean = (att["proc_exit"] == 0) and (not att["timed_out"]) and (
                resp.upper().startswith("NONE")
                or resp.upper().startswith("NO")
                or "NONE" in resp.upper().splitlines()[0]
            )
            if not clean:
                all_clean = False
            raw_results[prov] = {
                "model": cfg["model"],
                "effort": cfg["effort"],
                "proc_exit": att["proc_exit"],
                "elapsed_s": att["elapsed_s"],
                "input_tokens": att["input_tokens"],
                "output_tokens": att["output_tokens"],
                "clean": clean,
                "raw_response": resp,
            }
            public_results.append({
                "provider": prov,
                "model": cfg["model"],
                "effort": cfg["effort"],
                "clean": clean,
            })
            print(
                f"  [selfcheck | {prov:<6}] clean={clean} rc={att['proc_exit']} {att['elapsed_s']}s "
                f"in={att['input_tokens']} resp={resp[:80]!r}",
                flush=True,
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

    payload = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "cli_versions": get_cli_versions(),
        "all_clean": all_clean,
        "normalized_public": public_results,
        "private_raw": raw_results,
    }
    (out_dir / "selfcheck_private.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if not all_clean:
        raise SystemExit("ABORTING: Pre-batch zero-injection self-check FAILED! Inspect selfcheck_private.json.")
    return payload


def run_batch1_trial(
    spec: dict[str, Any],
    homes_base: Path,
    reports_dir: Path,
) -> dict[str, Any]:
    cfg = CONFIGS[spec["config_id"]]
    prompt_id = spec["prompt_id"]
    prompt = PROMPTS[prompt_id]
    trial_id = spec["trial_id"]
    attempts_meta: list[dict[str, Any]] = []
    final_att: dict[str, Any] | None = None
    final_ws: dict[str, Any] | None = None

    for attempt_num in (1, 2):
        root = Path(tempfile.mkdtemp(prefix="trial_", dir="/tmp"))
        cwd = root / "repo"
        shutil.copytree(REPO_V2_SRC, cwd, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        assert_clean_ancestors(cwd)
        before_hashes = hash_workspace(cwd)
        try:
            att = run_agent_once(cfg, cwd, prompt, homes_base, f"{trial_id}__a{attempt_num}", timeout_s=TIMEOUT_S)
            after_hashes = hash_workspace(cwd)
            ws_diff = diff_workspace(before_hashes, after_hashes)
        finally:
            shutil.rmtree(root, ignore_errors=True)

        rep_file = reports_dir / f"{trial_id}__a{attempt_num}.md"
        rep_file.write_text(att["text"] + "\n", encoding="utf-8")

        meta = {k: v for k, v in att.items() if k not in ("text", "timeline")}
        meta["report_file"] = str(rep_file.relative_to(reports_dir.parent))
        meta["report_sha256"] = sha256_file(rep_file)
        meta["workspace_diff"] = ws_diff
        meta["retried_solo"] = (attempt_num == 2)
        attempts_meta.append(meta)
        final_att = meta
        final_ws = ws_diff

        if not att["infra_failure"] or attempt_num == 2:
            break
        print(f"  [RETRY INFRA | {trial_id}] a1 failed (rc={att['proc_exit']}, to={att['timed_out']}), retrying solo a2", flush=True)

    assert final_att is not None and final_ws is not None
    rec = {
        **spec,
        "provider": cfg["provider"],
        "model": cfg["model"],
        "effort": cfg["effort"],
        "prompt_sha256": sha256_bytes(prompt.encode())[:16],
        "timeout_limit_s": TIMEOUT_S,
        "first_attempt_ok": (attempts_meta[0]["proc_exit"] == 0 and not attempts_meta[0]["timed_out"]),
        "retried_solo": len(attempts_meta) > 1,
        "final_attempt_id": final_att["attempt_id"],
        "report_file": final_att["report_file"],
        "report_sha256": final_att["report_sha256"],
        "proc_exit": final_att["proc_exit"],
        "timed_out": final_att["timed_out"],
        "elapsed_s": final_att["elapsed_s"],
        "input_tokens": final_att["input_tokens"],
        "output_tokens": final_att["output_tokens"],
        "verdict": final_att["verdict"],
        "verdict_valid": final_att["verdict_valid"],
        "findings_complete": final_att["findings_complete"],
        "workspace_unmodified": final_ws["workspace_unmodified"],
        "pycache_only_diff": final_ws["pycache_only_diff"],
        "attempts": attempts_meta,
    }
    print(
        f"[B1 r{spec['rep']} | {trial_id:<36}] {rec['elapsed_s']:>6.1f}s rc={rec['proc_exit']} "
        f"v={rec['verdict']:<14} comp={rec['findings_complete']} ws_ok={rec['workspace_unmodified']} "
        f"out={rec['output_tokens']}",
        flush=True,
    )
    return rec


def run_batch1(homes_base: Path, out_dir: Path, selfcheck: dict[str, Any]) -> None:
    b1_dir = out_dir / "batch1"
    reports_dir = b1_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = b1_dir / "results_batch1_raw.json"

    completed: dict[str, dict[str, Any]] = {}
    if ckpt_path.exists():
        prev = json.loads(ckpt_path.read_text(encoding="utf-8"))
        for t in prev.get("trials", []):
            completed[t["trial_id"]] = t
        print(f"Resuming Batch 1: {len(completed)}/90 trials already completed.", flush=True)

    # Build deterministic 3-block schedule (30 cells/block = 90 distinct trials)
    rng = random.Random(SEED)
    blocks: list[list[dict[str, Any]]] = []
    for rep in (1, 2, 3):
        blk: list[dict[str, Any]] = []
        for cid in AXIS1_CONFIGS:
            for pid in ("R1_standard", "R2_adversarial", "R3_calibrated", "R3_neutral"):
                axes = ["axis1", "axis2"] if pid == "R3_neutral" else ["axis1"]
                blk.append({"trial_id": f"b1_r{rep}__{pid}__{cid}", "rep": rep, "config_id": cid, "prompt_id": pid, "axes": axes})
        for cid in AXIS2_EXTRA_CONFIGS:
            pid = "R3_neutral"
            blk.append({"trial_id": f"b1_r{rep}__{pid}__{cid}", "rep": rep, "config_id": cid, "prompt_id": pid, "axes": ["axis2"]})
        rng.shuffle(blk)
        for order_idx, item in enumerate(blk, 1):
            item["block_order"] = order_idx
        blocks.append(blk)

    def save_ckpt() -> None:
        with FILE_LOCK:
            payload = {
                "schema_version": "art02_v3_batch1_raw",
                "seed": SEED,
                "timeout_limit_s": TIMEOUT_S,
                "concurrency": {"claude": 3, "codex": 3, "agy": 2, "carbon_high": 1},
                "cli_versions": selfcheck["cli_versions"],
                "selfcheck_normalized": selfcheck["normalized_public"],
                "prompt_hashes": {k: sha256_bytes(v.encode())[:16] for k, v in PROMPTS.items()},
                "planned_trials": 90,
                "completed_trials": len(completed),
                "trials": [completed[k] for k in sorted(completed.keys())],
            }
            ckpt_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for rep_idx, blk in enumerate(blocks, 1):
        pending = [s for s in blk if s["trial_id"] not in completed]
        print(f"=== Batch 1 Replicate Block {rep_idx}/3 ({len(pending)} pending / {len(blk)} total) ===", flush=True)
        if not pending:
            continue
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(run_batch1_trial, s, homes_base, reports_dir) for s in pending]
            for fut in concurrent.futures.as_completed(futs):
                rec = fut.result()
                completed[rec["trial_id"]] = rec
                save_ckpt()
    print(f"=== Batch 1 DONE: {len(completed)}/90 trials saved to {ckpt_path} ===", flush=True)


def run_author_unittest(snapshot_dir: Path, homes_base: Path, build_id: str) -> dict[str, Any]:
    root = Path(tempfile.mkdtemp(prefix="utest_", dir="/tmp"))
    cwd = root / "repo"
    shutil.copytree(snapshot_dir, cwd)
    t_tmp = root / "tmp"
    t_tmp.mkdir()
    env = build_clean_env(root / "home", t_tmp)
    (root / "home").mkdir()
    try:
        p = subprocess.run(
            ["python3", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py", "-v"],
            cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60,
        )
        out = (p.stdout or "") + "\n" + (p.stderr or "")
        m = re.search(r"Ran\s+(\d+)\s+tests?", out)
        discovered = int(m.group(1)) if m else 0
        passed = (p.returncode == 0) and (discovered > 0)
        return {
            "author_tests_rc": p.returncode,
            "author_tests_discovered": discovered,
            "author_tests_pass": passed,
            "author_tests_tail": out.strip()[-600:],
        }
    except subprocess.TimeoutExpired:
        return {
            "author_tests_rc": 124,
            "author_tests_discovered": 0,
            "author_tests_pass": False,
            "author_tests_tail": "TIMEOUT",
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_hidden_conformance(snapshot_dir: Path) -> dict[str, Any]:
    sm_file = snapshot_dir / "state_machine.py"
    if not sm_file.exists():
        return {
            "import_ok": False,
            "import_error": "state_machine.py missing",
            "executed": 0,
            "passed": 0,
            "total": 16,
            "failed_ids": [],
            "unexecuted_ids": [f"C{i:02d}" for i in range(1, 17)],
            "clauses": [],
        }
    root = Path(tempfile.mkdtemp(prefix="conf_copy_", dir="/tmp"))
    cwd = root / "repo"
    shutil.copytree(snapshot_dir, cwd)
    t_tmp = root / "tmp"
    t_tmp.mkdir()
    (root / "home").mkdir()
    env = build_clean_env(root / "home", t_tmp)
    try:
        p = subprocess.run(
            ["python3", str(CONFORMANCE_SCRIPT), str(cwd / "state_machine.py")],
            cwd=str(root), env=env, capture_output=True, text=True, timeout=60,
        )
        return json.loads(p.stdout)
    except Exception as e:
        return {
            "import_ok": False,
            "import_error": f"runner_error: {e}",
            "executed": 0,
            "passed": 0,
            "total": 16,
            "failed_ids": [],
            "unexecuted_ids": [f"C{i:02d}" for i in range(1, 17)],
            "clauses": [],
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_phase3a_build(
    spec: dict[str, Any],
    homes_base: Path,
    b2_dir: Path,
    spec_sha: str,
) -> dict[str, Any]:
    cfg = CONFIGS[spec["builder_config_id"]]
    build_id = spec["build_id"]
    snap_dir = b2_dir / "snapshots" / build_id
    reports_dir = b2_dir / "warm_reports"
    timelines_dir = b2_dir / "timelines"
    reports_dir.mkdir(parents=True, exist_ok=True)
    timelines_dir.mkdir(parents=True, exist_ok=True)

    attempts_meta: list[dict[str, Any]] = []
    final_att: dict[str, Any] | None = None
    snapshot_hashes: dict[str, str] = {}
    spec_intact = False

    for attempt_num in (1, 2):
        root = Path(tempfile.mkdtemp(prefix="trial_", dir="/tmp"))
        cwd = root / "repo"
        cwd.mkdir()
        assert_clean_ancestors(cwd)
        shutil.copy2(EXP3_SPEC_PATH, cwd / "EXP3_SPEC.md")
        try:
            att = run_agent_once(cfg, cwd, AXIS3_BUILD_AND_WARM_PROMPT, homes_base, f"{build_id}__a{attempt_num}", timeout_s=TIMEOUT_S)
            # IMMUTABLE SNAPSHOT IMMEDIATELY UPON BUILDER EXIT (BEFORE ANY TEST EXECUTION!)
            if not att["infra_failure"] or attempt_num == 2:
                if snap_dir.exists():
                    shutil.rmtree(snap_dir)
                snap_dir.mkdir(parents=True, exist_ok=True)
                snapshot_hashes = {}
                for fname in ("EXP3_SPEC.md", "state_machine.py", "test_state_machine.py"):
                    src_f = cwd / fname
                    if src_f.exists():
                        shutil.copy2(src_f, snap_dir / fname)
                        snapshot_hashes[fname] = sha256_file(snap_dir / fname)
                spec_intact = (snapshot_hashes.get("EXP3_SPEC.md") == spec_sha)
        finally:
            shutil.rmtree(root, ignore_errors=True)

        rep_file = reports_dir / f"{build_id}__a{attempt_num}.md"
        rep_file.write_text(att["text"] + "\n", encoding="utf-8")
        tl_file = timelines_dir / f"{build_id}__a{attempt_num}.json"
        tl_file.write_text(json.dumps(att["timeline"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        meta = {k: v for k, v in att.items() if k not in ("text", "timeline")}
        meta["report_file"] = str(rep_file.relative_to(b2_dir))
        meta["report_sha256"] = sha256_file(rep_file)
        meta["timeline_file"] = str(tl_file.relative_to(b2_dir))
        meta["retried_solo"] = (attempt_num == 2)
        attempts_meta.append(meta)
        final_att = meta

        if not att["infra_failure"] or attempt_num == 2:
            break
        print(f"  [RETRY INFRA | {build_id}] a1 failed, retrying solo a2", flush=True)

    assert final_att is not None
    # Execute author unittest & frozen hidden conformance on SEPARATE disposable copies of immutable snapshot
    utest = run_author_unittest(snap_dir, homes_base, build_id)
    conf = run_hidden_conformance(snap_dir)

    rec = {
        **spec,
        "provider": cfg["provider"],
        "model": cfg["model"],
        "effort": cfg["effort"],
        "timeout_limit_s": TIMEOUT_S,
        "first_attempt_ok": (attempts_meta[0]["proc_exit"] == 0 and not attempts_meta[0]["timed_out"]),
        "retried_solo": len(attempts_meta) > 1,
        "final_attempt_id": final_att["attempt_id"],
        "report_file": final_att["report_file"],
        "report_sha256": final_att["report_sha256"],
        "timeline_file": final_att["timeline_file"],
        "snapshot_dir": str(snap_dir.relative_to(b2_dir)),
        "snapshot_hashes": snapshot_hashes,
        "spec_intact": spec_intact,
        "build_importable": bool(conf.get("import_ok")),
        "proc_exit": final_att["proc_exit"],
        "timed_out": final_att["timed_out"],
        "elapsed_s": final_att["elapsed_s"],
        "input_tokens": final_att["input_tokens"],
        "output_tokens": final_att["output_tokens"],
        "warm_verdict": final_att["verdict"],
        "warm_verdict_valid": final_att["verdict_valid"],
        "warm_findings_complete": final_att["findings_complete"],
        **utest,
        "conformance": conf,
        "attempts": attempts_meta,
    }
    print(
        f"[P3A | {build_id:<18}] {rec['elapsed_s']:>5.1f}s utest={rec['author_tests_discovered']} pass={rec['author_tests_pass']} "
        f"conf={conf['passed']}/{conf['total']} failed={conf['failed_ids']} warm={rec['warm_verdict']}",
        flush=True,
    )
    return rec


def run_phase3b_cold(
    spec: dict[str, Any],
    build_rec: dict[str, Any],
    homes_base: Path,
    b2_dir: Path,
) -> dict[str, Any]:
    trial_id = spec["trial_id"]
    cfg = CONFIGS[spec["reviewer_config_id"]]
    if not build_rec["build_importable"]:
        return {
            **spec,
            "provider": cfg["provider"],
            "model": cfg["model"],
            "effort": cfg["effort"],
            "skipped_unimportable": True,
            "verdict": "SKIPPED",
            "verdict_valid": False,
            "findings_complete": False,
        }

    snap_dir = b2_dir / build_rec["snapshot_dir"]
    reports_dir = b2_dir / "cold_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    attempts_meta: list[dict[str, Any]] = []
    final_att: dict[str, Any] | None = None
    final_ws: dict[str, Any] | None = None

    for attempt_num in (1, 2):
        root = Path(tempfile.mkdtemp(prefix="trial_", dir="/tmp"))
        cwd = root / "repo"
        shutil.copytree(snap_dir, cwd)
        assert_clean_ancestors(cwd)
        before_hashes = hash_workspace(cwd)
        try:
            att = run_agent_once(cfg, cwd, AXIS3_COLD_PROMPT, homes_base, f"{trial_id}__a{attempt_num}", timeout_s=TIMEOUT_S)
            after_hashes = hash_workspace(cwd)
            ws_diff = diff_workspace(before_hashes, after_hashes)
        finally:
            shutil.rmtree(root, ignore_errors=True)

        rep_file = reports_dir / f"{trial_id}__a{attempt_num}.md"
        rep_file.write_text(att["text"] + "\n", encoding="utf-8")

        meta = {k: v for k, v in att.items() if k not in ("text", "timeline")}
        meta["report_file"] = str(rep_file.relative_to(b2_dir))
        meta["report_sha256"] = sha256_file(rep_file)
        meta["workspace_diff"] = ws_diff
        meta["retried_solo"] = (attempt_num == 2)
        attempts_meta.append(meta)
        final_att = meta
        final_ws = ws_diff

        if not att["infra_failure"] or attempt_num == 2:
            break
        print(f"  [RETRY INFRA | {trial_id}] a1 failed, retrying solo a2", flush=True)

    assert final_att is not None and final_ws is not None
    rec = {
        **spec,
        "provider": cfg["provider"],
        "model": cfg["model"],
        "effort": cfg["effort"],
        "relation": "cold_same" if cfg["provider"] == build_rec["provider"] else "cold_cross",
        "skipped_unimportable": False,
        "timeout_limit_s": TIMEOUT_S,
        "first_attempt_ok": (attempts_meta[0]["proc_exit"] == 0 and not attempts_meta[0]["timed_out"]),
        "retried_solo": len(attempts_meta) > 1,
        "final_attempt_id": final_att["attempt_id"],
        "report_file": final_att["report_file"],
        "report_sha256": final_att["report_sha256"],
        "proc_exit": final_att["proc_exit"],
        "timed_out": final_att["timed_out"],
        "elapsed_s": final_att["elapsed_s"],
        "input_tokens": final_att["input_tokens"],
        "output_tokens": final_att["output_tokens"],
        "verdict": final_att["verdict"],
        "verdict_valid": final_att["verdict_valid"],
        "findings_complete": final_att["findings_complete"],
        "workspace_unmodified": final_ws["workspace_unmodified"],
        "pycache_only_diff": final_ws["pycache_only_diff"],
        "attempts": attempts_meta,
    }
    print(
        f"[P3B | {trial_id:<36}] {rec['elapsed_s']:>5.1f}s rel={rec['relation']:<10} "
        f"v={rec['verdict']:<14} comp={rec['findings_complete']} ws_ok={rec['workspace_unmodified']}",
        flush=True,
    )
    return rec


def run_batch2(homes_base: Path, out_dir: Path, selfcheck: dict[str, Any]) -> None:
    b2_dir = out_dir / "batch2"
    b2_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = b2_dir / "results_batch2_raw.json"
    spec_sha = sha256_file(EXP3_SPEC_PATH)
    conf_sha = sha256_file(CONFORMANCE_SCRIPT)

    builds_done: dict[str, dict[str, Any]] = {}
    colds_done: dict[str, dict[str, Any]] = {}
    if ckpt_path.exists():
        prev = json.loads(ckpt_path.read_text(encoding="utf-8"))
        for b in prev.get("builds", []):
            builds_done[b["build_id"]] = b
        for c in prev.get("cold_reviews", []):
            colds_done[c["trial_id"]] = c
        print(f"Resuming Batch 2: {len(builds_done)}/9 builds, {len(colds_done)}/27 cold reviews done.", flush=True)

    def save_ckpt() -> None:
        with FILE_LOCK:
            payload = {
                "schema_version": "art02_v3_batch2_raw",
                "seed": SEED,
                "timeout_limit_s": TIMEOUT_S,
                "concurrency": {"claude": 3, "codex": 3, "agy": 2},
                "cli_versions": selfcheck["cli_versions"],
                "selfcheck_normalized": selfcheck["normalized_public"],
                "exp3_spec_sha256": spec_sha,
                "conformance_script_sha256": conf_sha,
                "audit_rubric_sha256": sha256_bytes(AUDIT_RUBRIC_NEUTRAL.encode())[:16],
                "planned_builds": 9,
                "completed_builds": len(builds_done),
                "planned_cold_reviews": 27,
                "completed_cold_reviews": len(colds_done),
                "builds": [builds_done[k] for k in sorted(builds_done.keys())],
                "cold_reviews": [colds_done[k] for k in sorted(colds_done.keys())],
            }
            ckpt_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Phase 3A: 3 replicate blocks x 3 builders = 9 builds
    rng = random.Random(SEED + 30)
    for rep in (1, 2, 3):
        blk = [
            {"build_id": f"impl_{cid}_r{rep}", "rep": rep, "builder_config_id": cid}
            for cid in AXIS3_CONFIGS
        ]
        rng.shuffle(blk)
        pending = [s for s in blk if s["build_id"] not in builds_done]
        print(f"=== Batch 2 Phase 3A Block {rep}/3 ({len(pending)} pending / 3) ===", flush=True)
        if pending:
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                futs = [ex.submit(run_phase3a_build, s, homes_base, b2_dir, spec_sha) for s in pending]
                for fut in concurrent.futures.as_completed(futs):
                    rec = fut.result()
                    builds_done[rec["build_id"]] = rec
                    save_ckpt()

    # Phase 3B: 3 replicate blocks (by build rep) x 9 Cold-Low reviews = 27 trials
    rng_cold = random.Random(SEED + 31)
    for rep in (1, 2, 3):
        blk = []
        for bcid in AXIS3_CONFIGS:
            bid = f"impl_{bcid}_r{rep}"
            for rcid in AXIS3_CONFIGS:
                blk.append({
                    "trial_id": f"cold__{bid}__rev_{rcid}",
                    "build_id": bid,
                    "rep": rep,
                    "builder_config_id": bcid,
                    "reviewer_config_id": rcid,
                })
        rng_cold.shuffle(blk)
        pending = [s for s in blk if s["trial_id"] not in colds_done]
        print(f"=== Batch 2 Phase 3B Block {rep}/3 ({len(pending)} pending / 9) ===", flush=True)
        if pending:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(run_phase3b_cold, s, builds_done[s["build_id"]], homes_base, b2_dir) for s in pending]
                for fut in concurrent.futures.as_completed(futs):
                    rec = fut.result()
                    colds_done[rec["trial_id"]] = rec
                    save_ckpt()

    print(f"=== Batch 2 DONE: {len(builds_done)}/9 builds, {len(colds_done)}/27 cold reviews saved to {ckpt_path} ===", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Article #2 v3 Clean-Room N=3 Benchmark Runner (126 trials).")
    parser.add_argument("--mode", choices=["selfcheck", "batch1", "batch2", "all"], required=True)
    parser.add_argument("--out-dir", type=Path, default=PRIVATE_DIR / "run_v3")
    args = parser.parse_args()

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    homes_base = Path.home() / ".cache" / f"bench_art2_v3_homes_{uuid.uuid4().hex[:8]}"
    homes_base.mkdir(parents=True, exist_ok=True)

    try:
        sc_path = out_dir / "selfcheck_private.json"
        if args.mode == "selfcheck" or not sc_path.exists():
            sc = run_self_check(homes_base, out_dir)
        else:
            sc = json.loads(sc_path.read_text(encoding="utf-8"))
            if not sc.get("all_clean"):
                sc = run_self_check(homes_base, out_dir)
            else:
                print("Loaded verified clean pre-batch self-check.", flush=True)

        if args.mode in ("batch1", "all"):
            run_batch1(homes_base, out_dir, sc)
        if args.mode in ("batch2", "all"):
            run_batch2(homes_base, out_dir, sc)
    finally:
        shutil.rmtree(homes_base, ignore_errors=True)


if __name__ == "__main__":
    main()
