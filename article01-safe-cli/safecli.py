#!/usr/bin/env python3
"""Minimal AI-safe CLI reference implementation (stdlib only).

Demonstrates four structural patterns for agent-facing CLIs:
1. Self-describing runtime schema (`schema [cmd] [--field NAME]`)
2. Symmetric deny-by-default guard at the shared mutation boundary (`edit` & `batch-apply`)
3. Actionable error diagnostics (`required_actions` + deterministic `rule_keys`)
4. Separation of hard pass/fail and continuous triage metrics (`verify`)
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

SCHEMAS: dict[str, dict[str, Any]] = {
    "edit": {
        "command": "edit",
        "cli_usage": "python3 safecli.py edit --json '<JSON>'",
        "summary": "Apply a single resource mutation.",
        "required_fields": ["target", "value"],
        "fields": {
            "target": {"type": "string", "description": "Target resource key (e.g. 'work/clearance_mm')."},
            "value": {"type": "number", "description": "New numeric value."},
            "allow_protected_override": {
                "type": "boolean",
                "default": False,
                "description": "Explicit opt-in required to mutate protected keys.",
            },
            "override_reason": {
                "type": "string",
                "default": "",
                "description": "Audit reason required when allow_protected_override is true.",
            },
        },
        "reject_conditions": [
            "target is protected and allow_protected_override is not boolean true",
            "allow_protected_override is true but override_reason is empty",
            "value is below the hard lower bound in state['limits']",
        ],
        "minimal_example": {"target": "work/clearance_mm", "value": 2.15},
    },
    "batch-apply": {
        "command": "batch-apply",
        "cli_usage": "python3 safecli.py batch-apply --json '<JSON>'",
        "summary": "Apply multiple mutations atomically through the same write boundary.",
        "required_fields": ["operations"],
        "fields": {
            "operations": {
                "type": "array<edit>",
                "description": "List of mutation objects following the exact same contract as 'edit'.",
            }
        },
        "reject_conditions": [
            "Any item violates the shared write-boundary guard (atomic rollback).",
        ],
        "minimal_example": {"operations": [{"target": "work/clearance_mm", "value": 2.15}]},
    },
    "verify": {
        "command": "verify",
        "cli_usage": "python3 safecli.py verify",
        "summary": "Evaluate hard invariants and emit continuous triage metrics.",
        "required_fields": [],
        "fields": {},
        "reject_conditions": ["Any resource violates its hard lower bound."],
        "minimal_example": {},
    },
}

RULE_DOCS: dict[str, str] = {
    "policy:protected-region": "Protected keys require explicit opt-in and audit reason; prefer mutating 'work/*' keys.",
    "policy:limit-floor": "Values must stay at or above the configured hard lower bound.",
    "policy:triage-margin": "Values within 5% of a hard limit pass automated checks but require manual review.",
}


def emit(payload: dict[str, Any], code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise SystemExit(code)


def validate_and_apply_one(state: dict[str, Any], op: dict[str, Any]) -> dict[str, Any] | None:
    """Single shared write boundary for BOTH `edit` and `batch-apply`."""
    if not isinstance(op, dict):
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "required_actions": ["Run `safecli.py schema edit` and supply a JSON object."],
            "rule_keys": [],
        }
    target = op.get("target")
    value = op.get("value")
    if not isinstance(target, str) or isinstance(value, bool) or not isinstance(value, (int, float)):
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "required_actions": ["Run `safecli.py schema edit` and supply string 'target' and finite numeric 'value'."],
            "rule_keys": [],
        }
    try:
        num_val = float(value)
    except (OverflowError, ValueError):
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "required_actions": ["Supply a finite IEEE-754 float for 'value'."],
            "rule_keys": [],
        }
    if not math.isfinite(num_val):
        return {
            "ok": False,
            "error_code": "INVALID_INPUT",
            "required_actions": ["Run `safecli.py schema edit` and supply string 'target' and finite numeric 'value'."],
            "rule_keys": [],
        }

    is_protected = target in state.get("protected", [])
    raw_override = op.get("allow_protected_override", False)
    override = isinstance(raw_override, bool) and raw_override
    raw_reason = op.get("override_reason", "")
    reason = raw_reason.strip() if isinstance(raw_reason, str) else ""

    if (is_protected and (not override or not reason)) or (override and not reason):
        return {
            "ok": False,
            "error_code": "PROTECTED_REGION_VIOLATION",
            "target": target,
            "required_actions": [
                "Move the edit to a non-protected key under 'work/' and retry.",
                "If changing the protected baseline is intentional, pass allow_protected_override=true with a non-empty override_reason.",
            ],
            "rule_keys": ["policy:protected-region"],
        }

    lower = state.get("limits", {}).get(target)
    if lower is not None and float(value) < float(lower):
        return {
            "ok": False,
            "error_code": "LIMIT_VIOLATION",
            "target": target,
            "value": float(value),
            "limit": float(lower),
            "required_actions": [f"Supply a value >= {lower} for '{target}'."],
            "rule_keys": ["policy:limit-floor"],
        }

    state["values"][target] = float(value)
    if is_protected:
        state.setdefault("audit_log", []).append({"target": target, "value": float(value), "reason": reason})
    return None


def cmd_init(data_path: Path) -> None:
    initial = {
        "protected": ["baseline/clearance_mm"],
        "limits": {"baseline/clearance_mm": 2.0, "work/clearance_mm": 2.0},
        "values": {"baseline/clearance_mm": 2.5, "work/clearance_mm": 2.06},
        "audit_log": [],
    }
    data_path.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")
    emit({"ok": True, "initialized": str(data_path)})


def cmd_schema(command: str | None, field: str | None) -> None:
    if not command:
        emit({"commands": {k: v["summary"] for k, v in SCHEMAS.items()}})
    if command not in SCHEMAS:
        emit({"ok": False, "error_code": "UNKNOWN_COMMAND", "available": sorted(SCHEMAS)}, code=2)
    spec = SCHEMAS[command]
    if field:
        if field not in spec["fields"]:
            emit({"ok": False, "error_code": "UNKNOWN_FIELD", "available": sorted(spec["fields"])}, code=2)
        emit({"command": command, "field": field, "spec": spec["fields"][field]})
    emit(spec)


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


def _load_state(data_path: Path) -> dict[str, Any]:
    try:
        state = json.loads(data_path.read_text(encoding="utf-8"), parse_constant=_reject_non_finite)
        if not isinstance(state, dict) or not all(k in state for k in ("protected", "limits", "values")):
            raise ValueError("Missing required state keys.")
        return state
    except (OSError, ValueError, RecursionError) as exc:
        emit({"ok": False, "error_code": "STATE_READ_ERROR", "reason": str(exc), "required_actions": ["Run `safecli.py init` or fix state.json."]}, code=2)
    raise AssertionError("unreachable")


def cmd_mutate(data_path: Path, raw_json: str, batch: bool) -> None:
    state = _load_state(data_path)
    try:
        req = json.loads(raw_json, parse_constant=_reject_non_finite)
    except (ValueError, RecursionError) as exc:
        emit({"ok": False, "error_code": "INVALID_JSON", "reason": str(exc), "required_actions": ["Pass valid finite JSON via --json."]}, code=2)
    if not isinstance(req, dict):
        emit({"ok": False, "error_code": "INVALID_INPUT", "required_actions": ["Top-level --json payload must be a JSON object."]}, code=2)
    ops = req.get("operations", []) if batch else [req]
    if not isinstance(ops, list) or not ops:
        emit({"ok": False, "error_code": "EMPTY_OPERATIONS", "required_actions": ["Provide at least one operation."]}, code=2)

    staged = json.loads(json.dumps(state))
    for op in ops:
        err = validate_and_apply_one(staged, op)
        if err:
            emit(err, code=2)

    data_path.write_text(json.dumps(staged, indent=2) + "\n", encoding="utf-8")
    emit({"ok": True, "applied": len(ops)})


def cmd_verify(data_path: Path) -> None:
    state = _load_state(data_path)
    limits: dict[str, float] = state["limits"]
    values: dict[str, float] = state["values"]

    violations = []
    raw_ratios: dict[str, float] = {}
    ratios: dict[str, float] = {}
    for key, lower in limits.items():
        val = values.get(key, 0.0)
        if not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            violations.append({"key": key, "value": str(val), "limit": lower})
            continue
        if lower != 0:
            ratio = (val - lower) / lower
        else:
            ratio = 1.0 if val > 0 else (0.0 if val == 0 else -1.0)
        raw_ratios[key] = ratio
        ratios[key] = round(ratio, 4)
        if val < lower:
            violations.append({"key": key, "value": val, "limit": lower})

    raw_min_ratio = min(raw_ratios.values()) if raw_ratios else 1.0
    min_ratio = min(ratios.values()) if ratios else 1.0
    passed = len(violations) == 0
    needs_review = passed and raw_min_ratio < 0.05

    payload: dict[str, Any] = {
        "passed": passed,
        "violations": violations,
        "metrics": {"min_margin_ratio": min_ratio, "per_key_margin_ratio": ratios},
    }
    if needs_review:
        payload["required_actions"] = ["Margin is below 5%; inspect borderline items manually before accepting."]
        payload["rule_keys"] = ["policy:triage-margin"]
    emit(payload, code=0 if passed else 1)


def main() -> None:
    p = argparse.ArgumentParser(prog="safecli.py")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--data", type=Path, default=Path("state.json"))

    p_schema = sub.add_parser("schema")
    p_schema.add_argument("target_cmd", nargs="?")
    p_schema.add_argument("--field")

    for name in ("edit", "batch-apply"):
        pm = sub.add_parser(name)
        pm.add_argument("--data", type=Path, default=Path("state.json"))
        pm.add_argument("--json", required=True)

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("--data", type=Path, default=Path("state.json"))

    p_rule = sub.add_parser("rule")
    p_rule.add_argument("key")

    args = p.parse_args()
    if args.cmd == "init":
        cmd_init(args.data)
    elif args.cmd == "schema":
        cmd_schema(args.target_cmd, args.field)
    elif args.cmd == "edit":
        cmd_mutate(args.data, args.json, batch=False)
    elif args.cmd == "batch-apply":
        cmd_mutate(args.data, args.json, batch=True)
    elif args.cmd == "verify":
        cmd_verify(args.data)
    elif args.cmd == "rule":
        if args.key not in RULE_DOCS:
            emit({"ok": False, "error_code": "UNKNOWN_RULE_KEY", "rule_key": args.key, "available": sorted(RULE_DOCS)}, code=2)
        emit({"rule_key": args.key, "summary": RULE_DOCS[args.key]})


if __name__ == "__main__":
    main()
