import os
os.environ.setdefault('DATABASE_URL','postgresql+psycopg://localhost:55489/trade_app_lite_test')
os.environ.setdefault('LITE_WORKERS_ENABLED','0')
os.environ.setdefault('APP_TESTING','1')
os.environ.setdefault('APP_AUTH_SECRET','lite-test-secret-not-for-deployment-1234567890')
import pytest
from sqlalchemy.engine import make_url
if not make_url(os.environ['DATABASE_URL']).database.endswith('_test'):
    raise RuntimeError('Tests require a separate database ending in _test')
from sqlalchemy import delete
from app.db import SessionLocal
from app.lite_schema import initialize
from app.lite_accounts.models import Account,Position,Intent,Fill,Audit,OAuthState

@pytest.fixture(autouse=True)
def clean_accounts():
    initialize()
    with SessionLocal.begin() as db:
        for model in (Fill,Intent,Position,Audit,OAuthState,Account):db.execute(delete(model))
    from app.lite_accounts.service import invalidate_data_token
    invalidate_data_token()
    yield

@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from app.api_server import app
    with TestClient(app) as c:yield c
