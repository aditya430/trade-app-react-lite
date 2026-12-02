from fastapi import HTTPException,Request
from .engine import IST
from datetime import datetime


def register(app):
    base='/api/scanners/price-action-options'
    def research(run:str=''):
        from .price_action_research import summary
        from .price_action_jobs import status
        try:return {**summary(run or None),'job':status()}
        except ValueError as exc:raise HTTPException(400,str(exc))
    def run(payload:dict,request:Request):
        if not getattr(request.state,'user',{}).get('is_admin'):raise HTTPException(403,'Admin access required to run research')
        from .price_action_jobs import start
        try:return start(payload.get('start'),payload.get('end'),payload.get('mode','underlying_proxy'),payload.get('profile','both'))
        except (TypeError,ValueError) as exc:raise HTTPException(400,str(exc))
    def export(run:str,kind:str='trades'):
        from .price_action_research import ROOT,BUILTIN,summary
        try:found=summary(run)
        except ValueError as exc:raise HTTPException(400,str(exc))
        if found.get('run_id')!=run:raise HTTPException(404,'Research run not found')
        if kind not in ('trades','equity'):raise HTTPException(400,'Choose trades or equity')
        file=ROOT/run/(kind+'.csv')
        if file.is_file():return {'csv':file.read_text()}
        import gzip,json
        bundled=BUILTIN/(kind+'.csv.gz')
        if bundled.is_file() and json.loads((BUILTIN/'overview.json').read_text())['run_id']==run:
            with gzip.open(bundled,'rt') as stream:return {'csv':stream.read()}
        from app.services.runtime_state import get_runtime_state
        from .price_action_research import csv_text
        stored=get_runtime_state('price_action_research_run:'+run,{}) or {}
        if stored.get('run_id')!=run:raise HTTPException(404,'Saved research ledger is unavailable; no other run is substituted')
        rows=[{'comparison':r.get('setup_key') or 'combined',**p} for r in stored.get('results',[]) for p in r['trades' if kind=='trades' else 'equity_curve']]
        return {'csv':csv_text(rows)}
    def manual_exit(payload:dict,request:Request):
        if not getattr(request.state,'user',{}).get('is_admin'):raise HTTPException(403,'Admin access required to request a paper exit')
        from .service import persist,read_payload
        identity=payload.get('trade_id');found=[]
        def change(state):
            for p in state.get('open_positions',[]):
                if p['trade_id']==identity:
                    p['pending_exit_reason']='manual_exit';p['manual_exit_requested_at']=datetime.now(IST).isoformat();found.append(True)
            return state
        persist('price_action',change)
        if not found:raise HTTPException(404,'Open position not found; no historical price was substituted')
        return read_payload('priceActionOptions')
    app.add_api_route(base+'/research',research,methods=['GET'])
    app.add_api_route(base+'/research',run,methods=['POST'])
    app.add_api_route(base+'/research/export',export,methods=['GET'])
    app.add_api_route(base+'/manual-exit',manual_exit,methods=['POST'])
