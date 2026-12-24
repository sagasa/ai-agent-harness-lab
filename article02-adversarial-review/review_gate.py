#!/usr/bin/env python3
"""Minimal deterministic adversarial-review ledger CLI (stdlib only).

Demonstrates:
- Normalized cross-provider enforcement (`tier=2` default, `tier=1` explicit same-provider fallback)
- Single-flight active review tracking (rejects stale/superseded verdicts)
- `Required-Unverified` 1-by-1 resolution without re-review
- `EscalationRequired` loop breaker (`revision_rounds >= 2`, with `resolve-escalation`)
- Symmetric `check-merge` and `check-push` gates with Fix-Forward 2-line error guidance
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def load_db(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"requests": {}, "records": {}, "commits": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not all(isinstance(data.get(k), dict) for k in ("requests", "records", "commits")):
            raise ValueError("Ledger root keys 'requests', 'records', 'commits' must be JSON objects.")
        for c, entry in data["commits"].items():
            if not isinstance(entry, dict):
                raise ValueError(f"Commit entry {c!r} must be a JSON object.")
        return data
    except (ValueError, OSError, RecursionError) as exc:
        emit({"ok": False, "error": "CORRUPT_LEDGER", "reason": str(exc)}, code=2)
    raise AssertionError("unreachable")


def save_db(path: Path, db: dict[str, Any]) -> None:
    try:
        path.write_text(json.dumps(db, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        emit({"ok": False, "error": "IO_ERROR", "reason": str(exc)}, code=2)


def emit(payload: dict[str, Any], code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    raise SystemExit(code)


def norm_provider(name: str) -> str:
    n = name.strip().lower()
    if not n:
        emit({"ok": False, "error": "EMPTY_PROVIDER", "next_cmd": "Pass non-empty provider (e.g. claude, codex, gemini)."}, code=2)
    return n


def cmd_prompt(args: argparse.Namespace) -> None:
    db = load_db(args.db)
    review_id = args.review_id.strip()
    commit = args.commit.strip()
    if not review_id or not commit:
        emit({"ok": False, "error": "EMPTY_IDENTIFIER", "next_cmd": "Pass non-empty --review-id and --commit."}, code=2)
    author = norm_provider(args.author_provider)
    cstate = db["commits"].setdefault(commit, {"active": None, "revision_rounds": 0, "escalated": False})

    if cstate["escalated"]:
        emit({
            "ok": False,
            "error": "ESCALATION_REQUIRED",
            "reason": f"Commit {commit} is in EscalationRequired (revision_rounds={cstate['revision_rounds']}).",
            "next_cmd": f"Escalate to human, then run `review_gate.py resolve-escalation --commit {commit} --decision reopen_once|accept_current`.",
        }, code=2)

    if review_id in db["requests"]:
        emit({"ok": False, "error": "DUPLICATE_REVIEW_ID", "next_cmd": "Choose a fresh --review-id."}, code=2)

    prev_id = cstate.get("active")
    if prev_id and isinstance(db["requests"].get(prev_id), dict) and db["requests"][prev_id].get("status") == "Pending":
        db["requests"][prev_id]["status"] = "Superseded"

    db["requests"][review_id] = {
        "review_id": review_id,
        "commit": commit,
        "author_provider": author,
        "status": "Pending",
    }
    cstate["active"] = review_id
    save_db(args.db, db)
    emit({
        "ok": True,
        "review_id": review_id,
        "commit": commit,
        "author_provider": author,
        "brief_checklist": [
            "Audit in a cold session with no shared builder conversation.",
            "Report only concrete spec/invariant bugs as Blockers/Majors; do NOT flag explicit Non-Goals.",
            "Put unproven checks in Required-Unverified.",
        ],
    })


def cmd_record(args: argparse.Namespace) -> None:
    db = load_db(args.db)
    req = db["requests"].get(args.review_id)
    if not req:
        emit({"ok": False, "error": "UNKNOWN_REVIEW_ID", "next_cmd": "Issue a request first with `review_gate.py prompt`."}, code=2)
    if args.review_id in db["records"]:
        emit({"ok": False, "error": "ALREADY_RECORDED", "next_cmd": "Issue a new review_id with `review_gate.py prompt` after fixing."}, code=2)

    cstate = db["commits"][req["commit"]]
    if cstate.get("active") != args.review_id:
        emit({
            "ok": False,
            "error": "STALE_OR_SUPERSEDED",
            "reason": f"{args.review_id} is not the active review ({cstate.get('active')}).",
            "next_cmd": f"Record verdict against active review_id `{cstate.get('active')}`.",
        }, code=2)

    reviewer = norm_provider(args.reviewer_provider)
    if reviewer == req["author_provider"] and args.allow_same_provider_tier != 1:
        emit({
            "ok": False,
            "error": "SAME_PROVIDER_DENIED",
            "reason": f"Author and reviewer are both `{reviewer}`.",
            "next_cmd": "Use a different provider, or pass `--allow-same-provider-tier 1` for documented single-provider fallback.",
        }, code=2)

    unverified = list(dict.fromkeys(u.strip() for u in (args.unverified or []) if u.strip()))
    if args.verdict == "PendingUnverified" and not unverified:
        emit({"ok": False, "error": "EMPTY_UNVERIFIED", "next_cmd": "Pass at least one --unverified item when verdict is PendingUnverified."}, code=2)
    status = "PendingUnverified" if (args.verdict == "Approved" and unverified) else args.verdict

    db["records"][args.review_id] = {
        "review_id": args.review_id,
        "commit": req["commit"],
        "author_provider": req["author_provider"],
        "reviewer_provider": reviewer,
        "tier": 1 if reviewer == req["author_provider"] else 2,
        "status": status,
        "required_unverified": unverified,
        "resolved_unverified": [],
    }
    req["status"] = status

    if status == "NeedsRevision":
        cstate["revision_rounds"] = cstate.get("revision_rounds", 0) + 1
        if cstate["revision_rounds"] >= 2:
            cstate["escalated"] = True
            status = "EscalationRequired"
            db["records"][args.review_id]["status"] = status
            req["status"] = status
    else:
        cstate["revision_rounds"] = 0

    save_db(args.db, db)
    emit({"ok": True, "review_id": args.review_id, "status": status, "revision_rounds": cstate["revision_rounds"], "escalated": cstate["escalated"]})


def cmd_resolve(args: argparse.Namespace) -> None:
    db = load_db(args.db)
    rec = db["records"].get(args.review_id)
    if not rec:
        emit({"ok": False, "error": "NO_RECORD", "next_cmd": "Record the review first."}, code=2)
    cstate = db["commits"].get(rec["commit"], {})
    if cstate.get("active") != args.review_id:
        emit({"ok": False, "error": "STALE_OR_SUPERSEDED", "reason": f"{args.review_id} is not the active review."}, code=2)
    evidence = args.evidence.strip()
    if not evidence:
        emit({"ok": False, "error": "EMPTY_EVIDENCE", "next_cmd": "Pass non-empty --evidence describing the verification command or result."}, code=2)
    item = args.item.strip()
    if item not in rec["required_unverified"]:
        emit({"ok": False, "error": "UNKNOWN_UNVERIFIED_ITEM", "available": rec["required_unverified"]}, code=2)
    rec["required_unverified"].remove(item)
    rec["resolved_unverified"].append({"item": item, "evidence": evidence})
    if not rec["required_unverified"] and rec["status"] == "PendingUnverified":
        rec["status"] = "Approved"
        db["requests"][args.review_id]["status"] = "Approved"
    save_db(args.db, db)
    emit({"ok": True, "review_id": args.review_id, "status": rec["status"], "remaining_unverified": rec["required_unverified"]})


def cmd_resolve_escalation(args: argparse.Namespace) -> None:
    db = load_db(args.db)
    cstate = db["commits"].get(args.commit)
    if not cstate or not cstate.get("escalated"):
        emit({"ok": False, "error": "NOT_ESCALATED", "reason": f"Commit {args.commit} is not in EscalationRequired."}, code=2)
    if args.decision == "reopen_once":
        if cstate.get("reopened_once"):
            emit({"ok": False, "error": "REOPEN_EXHAUSTED", "reason": "reopen_once was already used for this commit."}, code=2)
        cstate["escalated"] = False
        cstate["revision_rounds"] = 1
        cstate["reopened_once"] = True
        save_db(args.db, db)
        emit({"ok": True, "commit": args.commit, "decision": "reopen_once", "escalated": False, "revision_rounds": 1})
    else:
        active_id = cstate.get("active")
        rec = db["records"].get(active_id)
        if not rec:
            emit({"ok": False, "error": "NO_ACTIVE_RECORD"}, code=2)
        cstate["escalated"] = False
        cstate["revision_rounds"] = 0
        rec["status"] = "PendingUnverified" if rec["required_unverified"] else "Approved"
        rec["human_override"] = "accept_current"
        db["requests"][active_id]["status"] = rec["status"]
        save_db(args.db, db)
        emit({"ok": True, "commit": args.commit, "decision": "accept_current", "status": rec["status"]})


def check_gate(path: Path, commit: str, gate_name: str) -> None:
    """Single symmetric gate shared by both `check-merge` and `check-push`."""
    db = load_db(path)
    cstate = db["commits"].get(commit)
    if not cstate or not cstate.get("active"):
        emit({"ok": False, "gate": gate_name, "error": "NO_REVIEW", "next_cmd": f"Run `review_gate.py prompt --commit {commit} ...`."}, code=2)
    if cstate.get("escalated"):
        emit({"ok": False, "gate": gate_name, "error": "ESCALATION_REQUIRED", "next_cmd": "Human arbitration required before merge/push."}, code=2)
    active_id = cstate["active"]
    rec = db["records"].get(active_id)
    if not rec:
        emit({"ok": False, "gate": gate_name, "error": "PENDING_REVIEW", "next_cmd": f"Run `review_gate.py record --review-id {active_id} ...`."}, code=2)
    if rec["status"] != "Approved" or rec["required_unverified"]:
        err_code = "ESCALATION_REQUIRED" if rec["status"] == "EscalationRequired" else rec["status"].upper()
        next_cmd = (
            f"Issue a new review_id with `review_gate.py prompt --commit {commit} ...`."
            if rec["status"] == "EscalationRequired"
            else f"Resolve remaining items or fix & issue a new review_id for `{commit}`."
        )
        emit({
            "ok": False,
            "gate": gate_name,
            "error": err_code,
            "remaining_unverified": rec["required_unverified"],
            "next_cmd": next_cmd,
        }, code=2)
    res: dict[str, Any] = {"ok": True, "gate": gate_name, "commit": commit, "approved_by": active_id, "reviewer_provider": rec["reviewer_provider"]}
    if rec.get("human_override"):
        res["human_override"] = rec["human_override"]
    emit(res)


def main() -> None:
    p = argparse.ArgumentParser(prog="review_gate.py")
    p.add_argument("--db", type=Path, default=Path("ledger.json"))
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("prompt")
    pp.add_argument("--review-id", required=True)
    pp.add_argument("--commit", required=True)
    pp.add_argument("--author-provider", required=True)

    pr = sub.add_parser("record")
    pr.add_argument("--review-id", required=True)
    pr.add_argument("--reviewer-provider", required=True)
    pr.add_argument("--verdict", choices=["Approved", "NeedsRevision", "PendingUnverified"], required=True)
    pr.add_argument("--unverified", action="append", default=[])
    pr.add_argument("--allow-same-provider-tier", type=int)

    pv = sub.add_parser("resolve")
    pv.add_argument("--review-id", required=True)
    pv.add_argument("--item", required=True)
    pv.add_argument("--evidence", required=True)

    pe = sub.add_parser("resolve-escalation")
    pe.add_argument("--commit", required=True)
    pe.add_argument("--decision", choices=["reopen_once", "accept_current"], required=True)

    for g in ("check-merge", "check-push"):
        pg = sub.add_parser(g)
        pg.add_argument("--commit", required=True)

    args = p.parse_args()
    if args.cmd == "prompt":
        cmd_prompt(args)
    elif args.cmd == "record":
        cmd_record(args)
    elif args.cmd == "resolve":
        cmd_resolve(args)
    elif args.cmd == "resolve-escalation":
        cmd_resolve_escalation(args)
    elif args.cmd in ("check-merge", "check-push"):
        check_gate(args.db, args.commit, args.cmd)


if __name__ == "__main__":
    main()
