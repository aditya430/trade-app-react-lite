"""Saved research only. No historical replay or download from a page visit."""

import json
from pathlib import Path

from app.lite_access import RESEARCH

ROOT = Path(__file__).resolve().parents[1] / "data" / "research" / "lite"


def read(scanner, mode="compounded"):
    if scanner not in RESEARCH or mode not in {"compounded", "fixed"}:
        raise ValueError("Unsupported saved research selection")
    path = ROOT / (scanner + "-" + mode + ".json")
    try:
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ValueError("Saved research file is too large")
        value = json.loads(path.read_text())
        return value
    except FileNotFoundError:
        return {
            "status": "not_run",
            "reason": "No saved backtest imported into this fresh Lite deployment. Opening this page never launches a replay or broker download.",
            "mode": mode,
            "annual": [],
        }
