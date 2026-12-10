"""Small display-only study helper; never used by strategy execution."""

def ema(values, period):
    """SMA seed then alpha 2/(period+1), matching the existing chart study."""
    result=[];total=0.0;previous=None
    for i,value in enumerate(values):
        if i<period:
            total+=value
            if i==period-1:previous=total/period
        else:previous+=(value-previous)*2/(period+1)
        result.append(previous)
    return result
