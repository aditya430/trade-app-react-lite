"""Authenticated attention feed; updating a quote never writes a trade directly."""
import logging
import threading
from fastapi import HTTPException, Request

LOG=logging.getLogger(__name__)
_RETRIES=set()
_LOCK=threading.Lock()


def retry(scanner):
    from app.lite_access import RESEARCH
    if scanner not in RESEARCH:raise ValueError('Strategy unavailable in Trade App Lite')
    # Existing independent strategy cadences consume the verified observation.
    return None


def register(app):
    @app.get('/api/paper-execution/attention')
    def attention(request:Request):
        from .paper_execution import pending,POLICY
        return {'actions':pending(request.state.user),'policy':POLICY}

    @app.post('/api/paper-execution/observation')
    def observation(payload:dict,request:Request):
        from app.lite_access import RESEARCH
        if payload.get('scanner') not in RESEARCH:raise HTTPException(400,'Strategy unavailable in Trade App Lite')
        from .paper_execution import manual_observation
        try:result=manual_observation(request.state.user,payload)
        except PermissionError as exc:raise HTTPException(403,str(exc))
        except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc))
        retry(result['scanner'])
        return result
