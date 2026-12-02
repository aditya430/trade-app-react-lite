"""Channel rails for React, using the existing Streamlit/Telegram chart math."""
from app.services.fo_mtf_chart import _linreg_channel_series, _parallel_band_series
from app.services.fo_scanner_mtf import LINREG_LENGTH
from app.services.fo_scanner_parallel import PARALLEL_LOOKBACK


def channel_overlays(candles, timeframe):
    if timeframe not in ('1h','4h'):
        return {'status':'unsupported','message':'MTF channels are available on 1h and 4h charts.','channels':[]}
    bars=[{**bar,'ts':bar.get('time') or bar.get('ts')} for bar in candles]
    channels=[]
    times,mids,uppers,lowers=_linreg_channel_series(bars,length=LINREG_LENGTH[timeframe],tail=LINREG_LENGTH[timeframe])
    if times:
        channels.append({'kind':'linreg','label':'LinReg · 100 bars · ±2σ',
                         'points':[{'time':t,'mid':m,'upper':u,'lower':l} for t,m,u,l in zip(times,mids,uppers,lowers)]})
    times,uppers,lowers=_parallel_band_series(bars,lookback=PARALLEL_LOOKBACK[timeframe],tail=PARALLEL_LOOKBACK[timeframe])
    if times:
        channels.append({'kind':'parallel','label':'Parallel · swing anchors',
                         'points':[{'time':t,'mid':(u+l)/2,'upper':u,'lower':l} for t,u,l in zip(times,uppers,lowers)]})
    missing=[]
    if not any(c['kind']=='linreg' for c in channels):missing.append('LinReg needs 100 candles')
    if not any(c['kind']=='parallel' for c in channels):missing.append('No valid parallel swing anchors')
    return {'status':'ok' if channels else 'unavailable','channels':channels,'as_of':bars[-1]['ts'] if bars else None,
            'message':'; '.join(missing),'note':'Recalculated on the displayed chart candles using the scanner channel engines; levels can differ from an older watchlist snapshot.'}
