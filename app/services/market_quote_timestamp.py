"""Normalize provider quote time, never local receipt or last-trade time."""
from datetime import datetime,timezone
from math import isfinite


def quote_timestamp(value):
    try:
        if isinstance(value,datetime):when=value
        elif isinstance(value,(int,float)) or isinstance(value,str) and value.replace('.','',1).isdigit():
            epoch=float(value)
            if not isfinite(epoch) or epoch<=0:return None
            when=datetime.fromtimestamp(epoch/1000 if epoch>1e11 else epoch,timezone.utc)
        else:when=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return when.astimezone(timezone.utc).isoformat() if when.tzinfo else None
    except (ValueError,TypeError,OverflowError,OSError):return None
