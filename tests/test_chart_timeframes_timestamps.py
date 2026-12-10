"""Chart boundary handles epoch seconds/milliseconds without changing candle values."""
from datetime import datetime, timezone
from app.services.chart_timeframes import candles_from_payload, resample


def test_mixed_epoch_seconds_milliseconds_and_iso_are_sorted_and_deduplicated():
    first=datetime(2026,12,9,3,45,tzinfo=timezone.utc)
    seconds=int(first.timestamp())
    rows=[[(seconds+120)*1000,102,104,101,103,30],
          [str((seconds+60)*1000),101,103,100,102,20],
          [seconds,100,102,99,101,10],
          ['2026-12-09T09:15:00+05:30',100,102,99,101,10]]
    result=candles_from_payload(rows)
    assert [row['time'] for row in result]==[
        '2026-12-09T09:15:00+05:30','2026-12-09T09:16:00+05:30','2026-12-09T09:17:00+05:30']
    assert [row['close'] for row in result]==[101,102,103]
    bucket=resample(result,15)
    assert len(bucket)==1 and bucket[0]['time']=='2026-12-09T09:15:00+05:30'
    assert (bucket[0]['open'],bucket[0]['high'],bucket[0]['low'],bucket[0]['close'],bucket[0]['volume'])==(100,104,99,103,60)


def test_existing_iso_daily_rows_and_missing_volume_keep_their_values():
    rows=[['2026-12-09T00:00:00+05:30',100,110,90,105,None],['2026-12-08T00:00:00+05:30',95,105,90,100,20]]
    result=candles_from_payload(rows)
    assert result[0]['time']=='2026-12-08T00:00:00+05:30'
    assert result[-1]['volume']==0 and result[-1]['close']==105
