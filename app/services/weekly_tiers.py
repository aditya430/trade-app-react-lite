"""Display tiers from saved weekly scores. No scans or trade-rule changes."""
import math

LEADERSHIP_RANK_CUTOFF=20
TREND_SCORE_CUTOFF=0.15
RULE_VERSION='weekly-four-tiers-v1'


def weekly_tier(score,rank=None):
    if isinstance(score,bool):return None
    try:score=float(score)
    except (ValueError,TypeError):return None
    if not math.isfinite(score):return None
    try:rank=float(rank) if not isinstance(rank,bool) else None
    except (ValueError,TypeError):rank=None
    if score>=TREND_SCORE_CUTOFF:
        return 'Leadership' if rank is not None and 0<rank<=LEADERSHIP_RANK_CUTOFF else 'Trend'
    return 'Choppy' if score>0 else 'Noise'
