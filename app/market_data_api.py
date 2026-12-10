"""Admin-only data provider setup, distinct from execution accounts."""

from fastapi import APIRouter, Depends, HTTPException, Request
from app.services import market_data_provider as service


def admin(request: Request):
    user = getattr(request.state, "user", None)
    if not user or not user.get("is_admin"):
        raise HTTPException(403, "Administrator required")


router = APIRouter(prefix="/api/admin/market-data", dependencies=[Depends(admin)])


def run(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception:
        raise HTTPException(503, "Data provider unavailable; check the connection and try again") from None


@router.get("")
def status():
    return run(service.public)


@router.patch("")
def save(payload: dict):
    return run(service.save, payload)


@router.post("/login")
def login(payload: dict):
    return run(service.login, payload)


@router.post("/master")
def master():
    from app.services.definedge_data import refresh_master

    return run(refresh_master)
