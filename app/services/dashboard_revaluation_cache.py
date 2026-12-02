"""Small per-scanner review badges, independent of archived originals and job size."""
import threading
from app.db import SessionLocal
from app.models import AppRuntimeState

LOCK=threading.Lock()
CACHE={}


def decisions(scanner):
    with LOCK:cached=CACHE.get(scanner)
    try:
        with SessionLocal() as db:
            version=db.query(AppRuntimeState.updated_at).filter(AppRuntimeState.key=='futures_revaluation_control_v1').scalar()
            if cached and cached[0]==version:return cached[1]
            flags=db.query(AppRuntimeState.payload).filter(AppRuntimeState.key.like('futures_review_flag:'+scanner+':%')).all()
            manuals=db.query(AppRuntimeState.payload).filter(AppRuntimeState.key.like('futures_manual_exit:'+scanner+':%')).all()
        rows={str(p.get('display_id',p['id'])):p for (p,) in flags}
        rows.update({str(p.get('display_id',p['id'])):{**p,'reliability':'manual_corrected'} for (p,) in manuals})
    except Exception:
        return cached[1] if cached else {}
    with LOCK:CACHE[scanner]=(version,rows)
    return rows
