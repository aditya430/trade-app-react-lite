"""Default-deny access boundaries for the standalone Lite deployment."""

import hashlib
import json

from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

SCREENERS = frozenset({"indexAnalysis", "researchTerminal", "relativeStrength", "divergenceScanner"})
RESEARCH = frozenset(
    {
        "momentum15",
        "cash",
        "cashv2",
        "vcp",
        "futuresMomentum",
        "weeklyMomentum12m",
        "leaderPullback21",
        "monthlyOptionBuying",
        "weeklyOptionBuying",
        "niftyEmaOtm",
        "priceActionOptions",
        "niftySupertrend",
    }
)


def install(app):
    from app.services.strategy_catalog import ROUTES

    @app.middleware("http")
    async def access(request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        if path in {
            "/api/health",
            "/api/auth/login",
            "/api/auth/setup-status",
            "/api/auth/setup",
            "/api/integrations/upstox/callback",
        }:
            return await call_next(request)
        from app.services.app_auth import can_access_scanner, can_read_research, verify_token

        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        user = await run_in_threadpool(verify_token, token)
        if not user:
            return JSONResponse({"message": "Login required"}, status_code=401)
        request.state.user = user
        scope = hashlib.sha256(
            json.dumps([user["id"], user["is_admin"], sorted(user.get("scanner_permissions", []))]).encode()
        ).hexdigest()[:20]
        headers = {"Cache-Control": "private, no-store", "X-App-Access": scope}
        admin = user["is_admin"]
        denied = path.startswith("/api/admin/") and not admin
        research = path.startswith(("/api/backtests/", "/api/paper-execution/", "/api/research/trade-alerts")) or path == "/api/strategies/activity"
        scanner = None
        for prefix in ("/api/scanners/", "/api/backtests/", "/api/strategies/"):
            if path.startswith(prefix):
                slug = path[len(prefix) :].split("/")[0]
                scanner = ROUTES.get(slug, slug)
                if path == "/api/strategies/catalog" or path == "/api/strategies/activity":
                    scanner = None
                    break
                if scanner not in RESEARCH | SCREENERS:
                    return JSONResponse({"message": "Unavailable in Trade App Lite"}, status_code=404, headers=headers)
                research |= scanner in RESEARCH
                denied |= not can_access_scanner(user, scanner)
        if path.startswith("/api/relative-strength"):
            denied |= not can_access_scanner(user, "relativeStrength")
        if path.startswith("/api/index-detail/"):
            denied |= not can_access_scanner(user, "indexAnalysis")
        denied |= bool(
            research and (not can_read_research(user) or request.method not in ("GET", "HEAD") and not admin)
        )
        if denied:
            return JSONResponse(
                {"message": "Research permission required; execution is admin-only"}, status_code=403, headers=headers
            )
        response = await call_next(request)
        response.headers.update(headers)
        return response

    @app.exception_handler(PermissionError)
    async def permission_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "app": "Trade App Lite"}

    @app.get("/api/market-status")
    def market_status():
        from app.services.market_hours import is_market_hours, now_ist

        return {
            "status": "ok",
            "is_market_hours": is_market_hours(),
            "market_open": is_market_hours(),
            "session_open": is_market_hours(),
            "updated_at": now_ist().isoformat(),
        }
