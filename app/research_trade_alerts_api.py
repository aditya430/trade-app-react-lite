from fastapi import APIRouter, HTTPException, Request

from app.services.research_trade_alerts import history

router = APIRouter(prefix="/api/research/trade-alerts", tags=["Research"])


@router.get("")
def trade_alerts(request: Request, after: str | None = None, version: str = "", offset: int = 0, limit: int = 25):
    try:
        return history(request.state.user, after=after, version=version, offset=offset, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
