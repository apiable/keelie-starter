"""Daylight, protected by the Keelie SDK. Run with `uv run --env-file .env uvicorn daylight.main:app`.

The SDK checks the token of every request inside this process, against the issuer's key set,
and checks SCOPE (`sun:read` unless set) on `GET /sun`. After a good answer it records CREDITS_PER_CALL credits
(1,000 unless set), which it reports to Keelie in batches. Keelie answers with the credits that
are left. The SDK counts them down, and refuses the next call at zero with a 402.
Nothing goes through Keelie on the way: it is not in the path of the call.

The route sits under the path of KEELIE_RESOURCE, so `https://daylight.example.com/v1` serves
`GET /v1/sun`. The SDK checks the token on those paths only.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from apiable import (
    InsufficientScope,
    ProtectedResourceMetadata,
    ScopeMap,
    TokenGuard,
    TokenVerifier,
    UsageReporter,
)
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import Response

from daylight.keelie_auth import sdk_credential
from daylight.pricing import credits_per_call
from daylight.routes import DESCRIPTION, SUMMARY, Day, Daylight, Lat, Lon, daylight

env = os.environ
keelie = httpx.AsyncClient(
    base_url=env["KEELIE_URL"],
    auth=sdk_credential(env),
    timeout=10,
)
# The scope that your plans sell for the route.
SCOPE = env.get("SCOPE", "") or "sun:read"
verifier = TokenVerifier(env["KEELIE_ISSUER"], env["KEELIE_RESOURCE"], env["KEELIE_ORG_ID"])
metadata = ProtectedResourceMetadata(
    env["KEELIE_RESOURCE"], env["KEELIE_ISSUER"], scopes_supported=[SCOPE]
)
scopes = ScopeMap({("GET", "/sun"): SCOPE})
reporter = UsageReporter(keelie)
# What a good call costs. 1 in a real price list; raise it on a test copy to test limits fast.
CALL_CREDITS = credits_per_call(env)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await reporter.start()
    yield
    await reporter.aclose()
    await keelie.aclose()


app = FastAPI(title="Daylight", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    TokenGuard,
    verifier=verifier,
    metadata=metadata,
    reporter=reporter,
    billing_url=env.get("BILLING_URL") or None,
)


@app.exception_handler(InsufficientScope)
async def insufficient_scope(request: Request, exc: InsufficientScope) -> Response:
    return Response(
        status_code=403, headers={"WWW-Authenticate": metadata.challenge("insufficient_scope")}
    )


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


# The path of the address that customers call. A route outside it would get no token check.
router = APIRouter(prefix=urlsplit(env["KEELIE_RESOURCE"]).path.rstrip("/"))


@router.get("/sun", operation_id="getDaylight", summary=SUMMARY, description=DESCRIPTION)
async def get_sun(request: Request, lat: Lat, lon: Lon, date: Day = None) -> Daylight:
    claims = request.state.apiable_claims
    scopes.check(claims, "GET", "/sun")
    answer = daylight(date, lat, lon)
    # Only a good answer costs credits. A 422 is free.
    reporter.record(claims.azp, "GET /sun", credits=CALL_CREDITS, consumer_id=claims.consumer_id)
    return answer


app.include_router(router)
