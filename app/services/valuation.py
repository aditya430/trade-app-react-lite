"""Completeness-aware display summaries; never used to size or execute a trade."""
import math


def money(value):
    if value is None or isinstance(value,bool) or value=='':return None
    try:
        number=float(value)
        return number if math.isfinite(number) else None
    except (TypeError,ValueError):return None


def summary(values, *, complete=True, as_of=None):
    values=list(values);known=[number for value in values if (number:=money(value)) is not None]
    amount=round(sum(known),2) if known else 0 if complete and not values else None
    state='preparing' if not complete and not values else 'unavailable' if amount is None else 'partial' if not complete or len(known)<len(values) else 'complete'
    return {'amount':amount,'priced':len(known),'total':len(values),'as_of':as_of,'status':state}
