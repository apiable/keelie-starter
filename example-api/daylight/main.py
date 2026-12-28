"""Daylight, protected by the Keelie SDK. Run with `uv run --env-file .env uvicorn daylight.main:app`.

The SDK checks the token of every request inside this process, against the issuer's key set,
and checks `sun:read` on `GET /sun`. After a good answer it records CREDITS_PER_CALL credits
(1,000 unless set), which it reports to Keelie in batches. Keelie answers with the credits that
are left. The SDK counts them down, and refuses the next call at zero with a 402.
Nothing goes through Keelie on the way: it is not in the path of the call.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from apiable import (
    InsufficientScope,
    ProtectedResourceMetadata,
    ScopeMap,
    TokenGuard,
    TokenVerifier,
    UsageReporter,
)
from fastapi import FastAPI, Request
from fastapi.responses import Response

from daylight.keelie_auth import SdkCredential
from daylight.pricing import credits_per_call
from daylight.routes import DESCRIPTION, SUMMARY, Day, Daylight, Lat, Lon, daylight

env = os.environ
keelie = httpx.AsyncClient(
    base_url=env["KEELIE_URL"],
    auth=SdkCredential(
        env["KEELIE_TOKEN_URL"], env["KEELIE_SDK_CLIENT_ID"], env["KEELIE_SDK_CLIENT_SECRET"]
    ),
    timeout=10,
)
verifier = TokenVerifier(env["KEELIE_ISSUER"], env["KEELIE_RESOURCE"], env["KEELIE_ORG_ID"])
metadata = ProtectedResourceMetadata(
    env["KEELIE_RESOURCE"], env["KEELIE_ISSUER"], scopes_supported=["sun:read"]
)
scopes = ScopeMap({("GET", "/sun"): "sun:read"})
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


@app.get("/sun", operation_id="getDaylight", summary=SUMMARY, description=DESCRIPTION)
async def get_sun(request: Request, lat: Lat, lon: Lon, date: Day = None) -> Daylight:
    claims = request.state.apiable_claims
    scopes.check(claims, "GET", "/sun")
    answer = daylight(date, lat, lon)
    # Only a good answer costs credits. A 422 is free.
    reporter.record(claims.azp, "GET /sun", credits=CALL_CREDITS, consumer_id=claims.consumer_id)
    return answer
