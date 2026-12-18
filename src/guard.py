"""Stop-loss with a veto window. Pause only. Never touch a winner. Never raise a budget."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from src.config import ROOT

PAUSE_FLAGS = {"pause ad", "hook/page problem", "TURN CAMPAIGN OFF", "turn off"}


class GuardError(RuntimeError):
    pass


def _pending_path() -> Path:
    return ROOT / "logs" / "guard_pending.json"


def load_pending(path: Path | None = None) -> dict[str, Any]:
    path = path or _pending_path()
    if not path.exists():
        return {"actions": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save_pending(state: dict[str, Any], path: Path | None = None) -> None:
    path = path or _pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _breakeven(cfg: dict) -> Decimal:
    guard = cfg.get("guard") or {}
    reporter = cfg.get("reporter") or {}
    return Decimal(str(guard.get("breakeven_roas", reporter.get("breakeven_roas", 2))))


def _is_winner(metrics: dict, breakeven: Decimal) -> bool:
    spend = Decimal(str(metrics.get("spend") or 0))
    if spend <= 0:
        return False
    return Decimal(str(metrics.get("roas") or 0)) >= breakeven


def recommendations(report: dict, cfg: dict) -> list[dict[str, Any]]:
    """Pause recommendations only. Scale flags are never actions."""
    breakeven = _breakeven(cfg)
    actions = []
    mapping = (
        ("ad", report.get("ads") or [], "pause_ad"),
        ("adset", report.get("adsets") or [], "pause_adset"),
        ("campaign", report.get("campaigns") or [], "pause_campaign"),
    )
    for _level, rows, kind in mapping:
        for row in rows:
            flags = [flag for flag in row.get("flags") or [] if flag in PAUSE_FLAGS]
            if not flags:
                continue
            if _is_winner(row, breakeven):
                continue
            if any(str(flag).startswith("scale") for flag in row.get("flags") or []):
                continue
            actions.append(
                {
                    "kind": kind,
                    "level": _level,
                    "object_id": str(row.get("id") or ""),
                    "object_name": row.get("name") or "",
                    "reason": "; ".join(flags),
                    "roas": str(row.get("roas")),
                    "spend": str(row.get("spend")),
                }
            )
    return actions


def veto(action_id: str, path: Path | None = None) -> dict:
    state = load_pending(path)
    found = None
    for action in state["actions"]:
        if action["id"] == action_id and action["status"] == "pending":
            action["status"] = "vetoed"
            action["vetoed_at"] = datetime.now(timezone.utc).isoformat()
            found = action
    if not found:
        raise GuardError(f"No pending action with id {action_id}")
    save_pending(state, path)
    return found


def run_guard(
    cfg: dict,
    report: dict,
    client=None,
    now: datetime | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    trust = ((cfg.get("guard") or {}).get("trust") or "WATCH").upper()
    if trust == "FULL_AUTO":
        raise GuardError("FULL_AUTO is not built. This tool will not raise budgets or edit creatives.")
    if trust not in {"WATCH", "RECOMMEND", "ACT_WITH_VETO"}:
        raise GuardError(f"Unknown trust level {trust}")

    now = now or datetime.now(timezone.utc)
    window = int((cfg.get("guard") or {}).get("veto_window_minutes") or 30)
    state = load_pending(state_path)
    recs = recommendations(report, cfg)
    breakeven = _breakeven(cfg)
    winners = set()
    for row in (report.get("ads") or []) + (report.get("adsets") or []) + (report.get("campaigns") or []):
        if _is_winner(row, breakeven):
            winners.add(str(row.get("id") or ""))
    executed = []
    messages = []

    if trust == "ACT_WITH_VETO" and client is not None:
        for action in state["actions"]:
            if action["status"] != "pending":
                continue
            execute_after = datetime.fromisoformat(action["execute_after"])
            if now < execute_after:
                continue
            if action["object_id"] in winners:
                action["status"] = "blocked_winner"
                messages.append(f"Left {action['object_name']} alone. It is above breakeven.")
                continue
            object_type = {"pause_ad": "ad", "pause_adset": "adset", "pause_campaign": "campaign"}[action["kind"]]
            client.set_status(object_type, action["object_id"], "PAUSED", "ACTIVE")
            action["status"] = "done"
            action["done_at"] = now.isoformat()
            executed.append(action)
            messages.append(f"Paused {action['object_name']} because {action['reason']}")

    if trust == "RECOMMEND":
        for rec in recs:
            messages.append(f"I would pause {rec['object_name']} because {rec['reason']}")
    elif trust == "ACT_WITH_VETO":
        open_ids = {
            (action["kind"], action["object_id"])
            for action in state["actions"]
            if action["status"] in {"pending", "done", "vetoed", "blocked_winner"}
        }
        for rec in recs:
            if (rec["kind"], rec["object_id"]) in open_ids:
                continue
            action = {
                **rec,
                "id": uuid.uuid4().hex[:12],
                "status": "pending",
                "created_at": now.isoformat(),
                "execute_after": (now + timedelta(minutes=window)).isoformat(),
            }
            state["actions"].append(action)
            messages.append(
                f"Will pause {action['object_name']} in {window} minutes because {action['reason']}. "
                f"Reply with: python cli.py veto {action['id']}"
            )
    else:
        messages.append("WATCH: read only, nothing will be paused.")

    save_pending(state, state_path)
    return {"trust": trust, "messages": messages, "executed": executed, "pending": state["actions"]}
