"""The app with its settings, with no network: a call with no token stops before the key set."""

import asyncio
import importlib
import sys
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi import FastAPI

from daylight.keelie_auth import sdk_credential

ISSUER = "https://api.example.com/realms/keelie"
SETTINGS = {
    "KEELIE_URL": "https://api.example.com",
    "KEELIE_TOKEN_URL": f"{ISSUER}/protocol/openid-connect/token",
    "KEELIE_ISSUER": "https://acme.example.com/realms/acme",
    "KEELIE_ORG_ID": "00000000-0000-0000-0000-000000000000",
    "KEELIE_SDK_CLIENT_ID": "client",
    "KEELIE_SDK_CLIENT_SECRET": "secret",
}


def app_at(monkeypatch: pytest.MonkeyPatch, resource: str) -> FastAPI:
    for name, value in {**SETTINGS, "KEELIE_RESOURCE": resource}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delitem(sys.modules, "daylight.main", raising=False)
    app: FastAPI = importlib.import_module("daylight.main").app
    return app


def status(app: FastAPI, path: str) -> int:
    async def get() -> int:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return (await client.get(path, params={"lat": 60, "lon": 25})).status_code

    return asyncio.run(get())


@pytest.mark.parametrize(
    ("resource", "served", "gone", "refused"),
    [
        ("https://daylight.example.com/v1", "/v1/sun", "/sun", 404),
        ("https://daylight.example.com", "/sun", "/v1/sun", 401),
    ],
)
def test_the_route_is_under_the_resource_and_needs_a_token(
    monkeypatch: pytest.MonkeyPatch, resource: str, served: str, gone: str, refused: int
) -> None:
    app = app_at(monkeypatch, resource)
    assert status(app, served) == 401
    assert status(app, gone) == refused


def test_a_key_pair_signs_in_with_no_secret(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    file = tmp_path / "sdk.pem"
    file.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    env = {**SETTINGS, "KEELIE_SDK_CLIENT_SECRET": "", "KEELIE_SDK_KEY_FILE": str(file)}
    form = sdk_credential(env)._form()
    assert "client_secret" not in form
    claims = jwt.decode(
        form["client_assertion"], key.public_key(), algorithms=["ES256"], audience=ISSUER
    )
    assert claims["iss"] == claims["sub"] == "client"


@pytest.mark.parametrize(("key_file", "secret"), [("", ""), ("key.pem", "secret")])
def test_one_way_to_sign_in(key_file: str, secret: str) -> None:
    env = {**SETTINGS, "KEELIE_SDK_KEY_FILE": key_file, "KEELIE_SDK_CLIENT_SECRET": secret}
    with pytest.raises(ValueError, match="set one of"):
        sdk_credential(env)
