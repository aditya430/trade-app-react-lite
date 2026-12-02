"""Price-derived cash rankings: reconstructed weekly return times efficiency.

Legacy regression candidates remain available for reproducible comparisons.
Predictions never consume source scores, source ranks or stock identities.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date

import numpy as np

MODEL_VERSION = "cash-structural-efficiency-v2"
EFFICIENCY_MODEL = {"kind": "weekly_return_efficiency", "timeframe": "weekly", "lookback": 52, "smooth": 1}
DEFAULT_MODEL = {"timeframe": "daily", "lookback": 90, "smooth": 1, "annualization": "compound"}


def candidate_models() -> list[dict]:
    return [EFFICIENCY_MODEL] + [{"timeframe": timeframe, "lookback": lookback, "smooth": smooth, "annualization": annualization}
            for timeframe, windows in (("daily", (40, 60, 90, 126, 180)), ("weekly", (8, 13, 26, 39)))
            for lookback in windows for smooth in (1, 3) for annualization in ("compound", "linear")]


def score_history(history: list, cutoff: date, model: dict) -> dict:
    # Fail closed on malformed prices and conflicting dates; discard all future data.
    by_day = {}
    for day_string, value in history:
        day = date.fromisoformat(day_string)
        if day > cutoff:
            continue
        close = float(value)
        if not math.isfinite(close) or close <= 0:
            raise ValueError("Invalid close")
        if day in by_day and by_day[day] != close:
            raise ValueError("Conflicting close")
        by_day[day] = close
    ordered = sorted(by_day.items())
    if not ordered or (cutoff - ordered[-1][0]).days > 4:
        raise ValueError("Missing weekly closing prices")
    if model["timeframe"] == "weekly":
        weeks = {}
        for day, close in ordered:
            weeks[day.isocalendar()[:2]] = close
        closes = list(weeks.values())
        periods = 52
    elif model["timeframe"] == "daily":
        closes = [close for _, close in ordered]
        periods = 252
    else:
        raise ValueError("Unknown model timeframe")
    if model.get("kind") == "weekly_return_efficiency":
        if model["timeframe"] != "weekly" or int(model["lookback"]) != 52:
            raise ValueError("Efficiency model requires 52 weekly changes")
        if len(closes) < 53:
            raise ValueError("Need 53 weekly closes for 52-week efficiency")
        # Reject gaps rather than quietly stretching the lookback over missing weeks.
        from datetime import timedelta
        week_days = sorted({day - timedelta(days=day.weekday()) for day, _ in ordered})[-53:]
        if any((b-a).days != 7 for a,b in zip(week_days, week_days[1:])):
            raise ValueError("Missing weekly history")
        window = closes[-53:]
        growth = window[-1] / window[0] - 1
        path = sum(abs(b-a) for a,b in zip(window, window[1:]))
        efficiency = abs(window[-1]-window[0]) / path if path > 0 else 0.0
        return {"score": max(0.0, growth) * efficiency, "annual_return": growth,
                "directional_efficiency": efficiency, "last_close": ordered[-1][1],
                "price_date": ordered[-1][0].isoformat()}
    n, smooth = int(model["lookback"]), int(model["smooth"])
    if n < 3 or smooth < 1 or len(closes) < n + smooth - 1:
        raise ValueError("Insufficient ranking history")
    x = np.arange(n, dtype=float)
    x -= x.mean()
    ssx = float(x @ x)
    scores, latest_r2 = [], 0.0
    for offset in range(smooth):
        end = len(closes) - offset
        y = np.log(np.asarray(closes[end - n:end], dtype=float))
        y -= y.mean()
        ssy = float(y @ y)
        slope = float(x @ y) / ssx
        r2 = min(1.0, max(0.0, float(x @ y) ** 2 / (ssx * ssy))) if ssy > 1e-20 else 0.0
        if offset == 0:
            latest_r2 = r2
        exponent = max(-20.0, min(20.0, slope * periods))
        annualized = math.expm1(exponent) if model["annualization"] == "compound" else exponent
        scores.append(max(0.0, annualized * r2))
    return {"score": float(sum(scores) / smooth), "r_squared": latest_r2,
            "last_close": ordered[-1][1], "price_date": ordered[-1][0].isoformat()}


def build_ranking(symbols: list[str], histories: dict, cutoff: date, model: dict) -> dict:
    # The universe size tracks the real current constituent count (Nifty Total
    # Market drifts a little around its nominal 750 as membership changes),
    # not a fixed literal — only non-empty and unique are actually required.
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Automatic ranking requires a non-empty, unique universe symbol list.")
    universe_size = len(symbols)
    rows = []
    for symbol in symbols:
        try:
            detail = score_history(histories.get(symbol, []), cutoff, model)
        except (ValueError, TypeError, OverflowError):
            detail = {"score": None, "reason": "Insufficient or invalid ranking history"}
        rows.append({"symbol": symbol, **detail})
    rows.sort(key=lambda row: (row["score"] is None, -(row["score"] or 0), row["symbol"]))
    for i, row in enumerate(rows, 1):
        row["rank"] = i
        # Do not reuse SSSS thresholds/categories for a different score scale.
        row["category"] = "Positive trend" if (row["score"] or 0) > 0 else "Flat / declining" if row["score"] is not None else "Unavailable"
    return {"date": cutoff.isoformat(), "stocks": rows, "source": "automatic",
            "model_version": MODEL_VERSION, "model": model,
            "ranking_coverage_percent": 100 * sum(row["score"] is not None for row in rows) / universe_size,
            "sha256": hashlib.sha256(json.dumps({"model": model, "rows": rows}, sort_keys=True).encode()).hexdigest()}


def compare_reference(reference: dict, generated: dict) -> dict:
    import pandas as pd

    actual = {r["symbol"]: r for r in reference["stocks"]}
    predicted = {r["symbol"]: r for r in generated["stocks"]}
    pairs = [(r["score"], predicted[s]["score"]) for s, r in actual.items()
             if r["score"] is not None and predicted[s]["score"] is not None]
    # Average ranks handle the many tied zeros correctly; no scipy dependency.
    frame = pd.DataFrame(pairs, columns=["source", "model"])
    correlation = float(frame.rank().corr().iloc[0, 1]) if len(frame) > 1 else 0.0
    if not math.isfinite(correlation):
        correlation = 0.0
    source_top = {r["symbol"] for r in reference["stocks"] if r["rank"] <= 20}
    model_top = {r["symbol"] for r in generated["stocks"][:20] if r["score"] is not None}
    return {"date": reference["date"], "overlap_top20": len(source_top & model_top),
            "rank_correlation": correlation, "compared_stocks": len(pairs),
            "reference_only": sorted(source_top - model_top), "model_only": sorted(model_top - source_top)}


def calibrate(reports: list[dict], histories: dict) -> dict:
    reports = sorted(reports, key=lambda r: r["date"])
    if len(reports) < 3:
        raise ValueError("Need at least three reference weeks: two for selection, one held out.")
    training, validation = reports[:-1], reports[-1]
    symbol_sets = [{r["symbol"] for r in report["stocks"]} for report in reports]
    common = set.intersection(*symbol_sets)
    all_symbols = set.union(*symbol_sets)
    dropped = sorted(all_symbols - common)
    # Leadership/trend names (top 20 of every reference week) must agree exactly —
    # that is what selection and validation actually score on. Only tail-universe
    # drift (a handful of renamed/delisted/added names outside the top 20) is
    # tolerated, so a stray rename can't silently mask a real reconstitution.
    for report in reports:
        leaders = {r["symbol"] for r in report["stocks"] if r["rank"] <= 20}
        if not leaders <= common:
            raise ValueError(
                f"Top-20 leadership/trend symbols for {report['date']} are not present in every "
                "reference week; reconcile them before fitting.")
    if len(dropped) > 5:
        raise ValueError(
            f"Reference universes differ by {len(dropped)} symbols outside the top 20 "
            f"({dropped[:10]}{'…' if len(dropped) > 10 else ''}); reconcile them before fitting.")
    # Score each week on its own 750-symbol list (build_ranking requires exactly
    # 750), not the cross-week intersection — the intersection is only used above
    # to bound how much tail-universe drift is tolerated between weeks.
    def symbols_for(report: dict) -> list[str]:
        return sorted(r["symbol"] for r in report["stocks"])

    candidates = []
    for model in candidate_models():
        comparisons = [compare_reference(report, build_ranking(symbols_for(report), histories, date.fromisoformat(report["date"]), model))
                       for report in training]
        overlap = sum(r["overlap_top20"] for r in comparisons) / len(comparisons)
        correlation = sum(r["rank_correlation"] for r in comparisons) / len(comparisons)
        candidates.append({"model": model, "train_overlap": overlap, "train_correlation": correlation,
                           "selection_score": overlap / 20 + correlation, "training": comparisons})
    candidates.sort(key=lambda r: r["selection_score"], reverse=True)
    best = candidates[0]
    generated = build_ranking(symbols_for(validation), histories, date.fromisoformat(validation["date"]), best["model"])
    return {"model_version": MODEL_VERSION, "selected_model": best["model"], "training": best["training"],
            "validation": compare_reference(validation, generated), "candidate_count": len(candidates),
            "selection_rule": "Mean training top-20 overlap / 20 + mean training rank correlation",
            "candidates": [{k: v for k, v in c.items() if k != "training"} for c in candidates],
            "limitations": "Only three reference weeks; held-out agreement measures imitation, not returns. "
                            "The exact SSSS formula is unknown. Historical prices may reflect later corporate-action adjustments."}
