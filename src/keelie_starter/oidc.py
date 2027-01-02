"""Sign-in through the Provider's own OpenID Connect provider.

The site is a confidential client of that login, with the authorization code flow and PKCE. It
asks for `openid email profile`, checks the ID token, and keeps the person's `sub`. The `sub`
becomes the site's user id, and so the Consumer's `external_ref` in Keelie. When the Provider
connects the same login to Keelie (`PUT /orgs/{orgId}/consumer-sign-in`), Keelie finds the
Consumer by that `sub`, and an agent such as Claude can act for the person.

The token is checked with PyJWT, never by hand: the signature against the issuer's key set, and
`iss`, `aud`, `exp` and the `nonce` of this login.
"""

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

# How long the discovery document and the key set are kept before they are read again.
CACHE_SECONDS = 3600
# Clock skew allowed on the ID token's times.
LEEWAY_SECONDS = 60
SIGNING_ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]


class SignInError(Exception):
    """The login did not finish. The message is safe to log, and never holds a token."""


@dataclass(frozen=True)
class Start:
    """What the site keeps between sending the person away and their return."""

    url: str
    state: str
    nonce: str
    verifier: str


@dataclass(frozen=True)
class Person:
    sub: str
    email: str | None
    name: str | None


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class OidcClient:
    def __init__(
        self,
        issuer: str,
        client_id: str,
        client_secret: str,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.client_id = client_id
        self._secret = client_secret
        self._http = http or httpx.AsyncClient(timeout=10)
        self._metadata: dict[str, Any] | None = None
        self._metadata_at = 0.0
        self._keys: jwt.PyJWKSet | None = None
        self._keys_at = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def metadata(self) -> dict[str, Any]:
        if self._metadata is None or time.monotonic() - self._metadata_at > CACHE_SECONDS:
            answer = await self._http.get(f"{self.issuer}/.well-known/openid-configuration")
            if answer.status_code != 200:
                raise SignInError(f"discovery answered {answer.status_code}")
            metadata = answer.json()
            if metadata.get("issuer", "").rstrip("/") != self.issuer:
                raise SignInError("discovery names another issuer")
            self._metadata, self._metadata_at = metadata, time.monotonic()
        return self._metadata

    async def start(self, redirect_uri: str, sign_up: bool = False) -> Start:
        """The address to send the person to, and the values to keep until they return."""
        metadata = await self.metadata()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
        }
        if sign_up:
            # The login opens on its sign-up form. `prompt=create` is OpenID Connect's way, and a
            # login that knows it says so in its discovery. Auth0 doesn't: it has `screen_hint`.
            # A login that knows neither shows its sign-in form, which links to sign-up.
            if "create" in (metadata.get("prompt_values_supported") or []):
                query["prompt"] = "create"
            else:
                query["screen_hint"] = "signup"
        url = f"{metadata['authorization_endpoint']}?{urlencode(query)}"
        return Start(url, state, nonce, verifier)

    async def finish(self, code: str, redirect_uri: str, nonce: str, verifier: str) -> Person:
        """Swap the code for tokens, and check the ID token."""
        metadata = await self.metadata()
        answer = await self._http.post(
            metadata["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "client_id": self.client_id,
                "client_secret": self._secret,
            },
        )
        if answer.status_code != 200:
            raise SignInError(f"token endpoint answered {answer.status_code}")
        id_token = answer.json().get("id_token")
        if not isinstance(id_token, str):
            raise SignInError("no ID token in the answer")
        claims = await self._verify(id_token, metadata)
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise SignInError("the ID token's nonce is not this login's")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise SignInError("the ID token has no sub")
        email = claims.get("email") if isinstance(claims.get("email"), str) else None
        name = claims.get("name") if isinstance(claims.get("name"), str) else None
        return Person(sub, email, name)

    async def logout_url(self, post_logout_redirect_uri: str) -> str | None:
        """Where to end the person's session at the login too, if the login says where."""
        endpoint = (await self.metadata()).get("end_session_endpoint")
        if not endpoint:
            return None
        query = {"client_id": self.client_id, "post_logout_redirect_uri": post_logout_redirect_uri}
        return f"{endpoint}?{urlencode(query)}"

    async def _verify(self, id_token: str, metadata: dict[str, Any]) -> dict[str, Any]:
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
            key = (await self._key_set(metadata, refresh=False)).get(kid) if kid else None
            if key is None:
                # A new key at the login: read the key set once more.
                keys = await self._key_set(metadata, refresh=True)
                key = keys[kid] if kid else keys.keys[0]
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key,
                algorithms=SIGNING_ALGORITHMS,
                audience=self.client_id,
                issuer=metadata["issuer"],
                leeway=LEEWAY_SECONDS,
                options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            )
        except (jwt.PyJWTError, KeyError, IndexError) as error:
            raise SignInError(f"the ID token is not valid: {type(error).__name__}") from error
        return claims

    async def _key_set(self, metadata: dict[str, Any], refresh: bool) -> "_Keys":
        if refresh or self._keys is None or time.monotonic() - self._keys_at > CACHE_SECONDS:
            answer = await self._http.get(metadata["jwks_uri"])
            if answer.status_code != 200:
                raise SignInError(f"key set answered {answer.status_code}")
            self._keys, self._keys_at = jwt.PyJWKSet.from_dict(answer.json()), time.monotonic()
        return _Keys(self._keys)


class _Keys:
    """The key set, looked up by `kid`. Keys that are not for signatures are left out."""

    def __init__(self, keys: jwt.PyJWKSet) -> None:
        self.keys = [k for k in keys.keys if k.public_key_use in (None, "sig")]

    def get(self, kid: str) -> jwt.PyJWK | None:
        return next((k for k in self.keys if k.key_id == kid), None)

    def __getitem__(self, kid: str) -> jwt.PyJWK:
        key = self.get(kid)
        if key is None:
            raise KeyError(kid)
        return key
