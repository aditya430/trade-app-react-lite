"""No public trading controls; all Telegram setup is private Admin access."""

from fastapi import APIRouter, Depends
from app.market_data_api import admin, run
from app import lite_telegram as service

router = APIRouter(prefix="/api/admin/lite-telegram", dependencies=[Depends(admin)])


@router.get("")
def status():
    return run(service.public)


@router.patch("")
def save(payload: dict):
    return run(service.save, payload)


@router.post("/login")
def login(payload: dict):
    return run(service.login, payload)
