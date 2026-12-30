"""Sends a token of the SDK credential with each request to Keelie.

Adapted from the Keelie SDK quickstart. The SDK holds no credential of its own, so the client it is
given carries it: a key pair, or a client secret.
"""

import time
import uuid
from collections.abc import Generator, Mapping
from pathlib import Path

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key

TOKEN_PATH = "/protocol/openid-connect/token"  # noqa: S105 - an address, not a secret
# The name of the key in the key set that Keelie holds.
KID = "k1"


class KeyPair:
    """Signs the short statement that gets a token. Keelie holds the public key only."""

    def __init__(self, private_key: bytes, audience: str) -> None:
        key = load_pem_private_key(private_key, password=None)
        if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1):
            self._algorithm = "ES256"
        elif isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048:
            self._algorithm = "RS256"
        else:
            raise ValueError("the key must be EC P-256, or RSA of 2048 bits or more")
        self._key = key
        self._audience = audience

    def form(self, client_id: str) -> dict[str, str]:
        now = int(time.time())
        claims = {
            "iss": client_id,
            "sub": client_id,
            "aud": self._audience,
            "jti": str(uuid.uuid4()),  # new for each mint: the issuer refuses a replay
            "iat": now,
            "exp": now + 60,
        }
        return {
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": jwt.encode(
                claims, self._key, self._algorithm, headers={"kid": KID}
            ),
        }


class SdkCredential(httpx.Auth):
    requires_response_body = True

    def __init__(self, token_url: str, client_id: str, proof: KeyPair | str) -> None:
        """`proof` is the key pair, or the client secret."""
        self._token_url = token_url
        self._client_id = client_id
        self._proof = proof
        self._token = ""
        self._expires_at = 0.0

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if time.monotonic() >= self._expires_at:
            yield from self._mint()
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401:
            yield from self._mint()
            request.headers["Authorization"] = f"Bearer {self._token}"
            yield request

    def _form(self) -> dict[str, str]:
        proof = (
            self._proof.form(self._client_id)
            if isinstance(self._proof, KeyPair)
            else {"client_secret": self._proof}
        )
        return {"grant_type": "client_credentials", "client_id": self._client_id, **proof}

    def _mint(self) -> Generator[httpx.Request, httpx.Response]:
        response = yield httpx.Request("POST", self._token_url, data=self._form())
        response.raise_for_status()
        body = response.json()
        self._token = body["access_token"]
        # Mint again before the token expires.
        lifetime = body["expires_in"]
        self._expires_at = time.monotonic() + max(lifetime - 30, lifetime / 2)


def sdk_credential(env: Mapping[str, str]) -> SdkCredential:
    """The SDK credential of the settings: a key pair or a client secret, never both."""
    token_url = env["KEELIE_TOKEN_URL"]
    key_file = env.get("KEELIE_SDK_KEY_FILE", "")
    secret = env.get("KEELIE_SDK_CLIENT_SECRET", "")
    if bool(key_file) == bool(secret):
        raise ValueError("set one of KEELIE_SDK_KEY_FILE and KEELIE_SDK_CLIENT_SECRET")
    if not key_file:
        return SdkCredential(token_url, env["KEELIE_SDK_CLIENT_ID"], secret)
    # The audience is Keelie's issuer, which the token address starts with.
    audience = env.get("KEELIE_SDK_AUDIENCE", "") or token_url.removesuffix(TOKEN_PATH)
    key_pair = KeyPair(Path(key_file).read_bytes(), audience)
    return SdkCredential(token_url, env["KEELIE_SDK_CLIENT_ID"], key_pair)
