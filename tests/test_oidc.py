"""Sign-in through the Provider's own OpenID Connect provider, against a stand-in login."""

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from keelie_starter.app import create_app
from keelie_starter.config import Settings
from keelie_starter.db import Database
from keelie_starter.demo import DemoKeelie
from keelie_starter.keelie import KeelieError
from keelie_starter.models import Agent
from keelie_starter.oidc import OidcClient

from .conftest import csrf_of

ISSUER = "https://login.test/realms/demo"
CLIENT_ID = "daylight-site"
SECRET = "site-secret"
SUB = "5b1f6c2e-9d4a-4c1e-8f7a-1a2b3c4d5e6f"


@dataclass
class Login:
    """A stand-in OpenID Connect provider: discovery, keys, and a token endpoint."""

    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    codes: dict[str, str] = field(default_factory=dict)  # code -> nonce
    token_forms: list[dict[str, list[str]]] = field(default_factory=list)
    sub: str = SUB
    email: str | None = "grace@example.com"
    wrong_nonce: bool = False
    prompts: list[str] | None = None  # prompt_values_supported, when the login names them

    def jwks(self) -> dict[str, Any]:
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**public, "kid": "k1", "use": "sig", "alg": "RS256"}]}

    def id_token(self, nonce: str) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": self.sub,
            "iat": now,
            "exp": now + 300,
            "nonce": "other" if self.wrong_nonce else nonce,
            "name": "Grace",
        }
        if self.email:
            claims["email"] = self.email
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
                    "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
                    "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
                    "end_session_endpoint": f"{ISSUER}/protocol/openid-connect/logout",
                    **({"prompt_values_supported": self.prompts} if self.prompts else {}),
                },
            )
        if path.endswith("/certs"):
            return httpx.Response(200, json=self.jwks())
        if path.endswith("/token"):
            form = parse_qs(request.content.decode())
            self.token_forms.append(form)
            nonce = self.codes.pop(form["code"][0], None)
            if nonce is None or form["client_secret"] != [SECRET]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": self.id_token(nonce)})
        return httpx.Response(404)

    def approve(self, authorize_url: str) -> str:
        """What the login does when the person signs in: a code for this nonce."""
        query = parse_qs(urlparse(authorize_url).query)
        code = f"code-{len(self.codes)}"
        self.codes[code] = query["nonce"][0]
        return code


@pytest.fixture
def login() -> Login:
    return Login()


@pytest.fixture
def keelie() -> DemoKeelie:
    return DemoKeelie()


@pytest.fixture
def app(keelie: DemoKeelie, login: Login) -> FastAPI:
    settings = Settings(
        keelie_mode="demo",
        database_path=":memory:",
        site_url="http://site.test",
        oidc_issuer=ISSUER,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret=SECRET,
        _env_file=None,
    )
    oidc = OidcClient(
        ISSUER,
        CLIENT_ID,
        SECRET,
        http=httpx.AsyncClient(transport=httpx.MockTransport(login.handle)),
    )
    return create_app(settings, keelie, Database(":memory:"), oidc)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as c:
        yield c


async def sign_in(client: httpx.AsyncClient, login: Login) -> httpx.Response:
    start = await client.get("/auth/start")
    authorize = start.headers["location"]
    state = parse_qs(urlparse(authorize).query)["state"][0]
    return await client.get(f"/auth/callback?state={state}&code={login.approve(authorize)}")


async def test_login_and_signup_go_to_the_providers_login(client: httpx.AsyncClient) -> None:
    login = await client.get("/login")
    assert login.status_code == 303
    assert login.headers["location"] == "/auth/start"
    start = await client.get("/auth/start")
    url = urlparse(start.headers["location"])
    query = parse_qs(url.query)
    assert url.netloc == "login.test"
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == ["http://site.test/auth/callback"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["openid email profile"]
    assert "prompt" not in query

    signup = await client.get("/signup")
    assert signup.headers["location"] == "/auth/start?sign_up=1"
    # Auth0 names no `create`, and ignores it. Its own parameter opens the sign-up form.
    start = await client.get("/auth/start?sign_up=1")
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["screen_hint"] == ["signup"]
    assert "prompt" not in query


async def test_signup_asks_for_the_standard_prompt_where_the_login_has_it(
    client: httpx.AsyncClient, login: Login
) -> None:
    login.prompts = ["none", "login", "create"]
    start = await client.get("/auth/start?sign_up=1")
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["prompt"] == ["create"]
    assert "screen_hint" not in query


async def test_the_persons_sub_is_the_user_and_the_external_ref(
    client: httpx.AsyncClient, login: Login, keelie: DemoKeelie
) -> None:
    keelie.create_subject = AsyncMock(wraps=keelie.create_subject)  # type: ignore[method-assign]
    answer = await sign_in(client, login)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/plans"
    keelie.create_subject.assert_awaited_once()
    call = keelie.create_subject.await_args
    assert call is not None
    assert call.args[1] == SUB
    # PKCE: the verifier went to the token endpoint, with the secret in the form body.
    assert "code_verifier" in login.token_forms[0]
    home = await client.get("/")
    assert "Log out" in home.text

    # The second sign-in finds the same user.
    await client.post("/logout", data={"csrf": csrf_of(home.text)})
    again = await sign_in(client, login)
    assert again.headers["location"] == "/"
    keelie.create_subject.assert_awaited_once()


async def test_a_callback_this_browser_did_not_start_is_refused(
    app: FastAPI, client: httpx.AsyncClient, login: Login
) -> None:
    start = await client.get("/auth/start")
    authorize = start.headers["location"]
    state = parse_qs(urlparse(authorize).query)["state"][0]
    code = login.approve(authorize)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://site.test") as other:
        answer = await other.get(f"/auth/callback?state={state}&code={code}")
    assert answer.headers["location"] == "/auth/start"
    assert login.token_forms == []


async def test_an_id_token_for_another_login_is_refused(
    client: httpx.AsyncClient, login: Login
) -> None:
    login.wrong_nonce = True
    answer = await sign_in(client, login)
    assert answer.status_code == 502
    assert "Log out" not in (await client.get("/")).text


async def test_the_password_forms_are_closed(client: httpx.AsyncClient, login: Login) -> None:
    await sign_in(client, login)
    page = await client.get("/")
    answer = await client.post(
        "/login", data={"csrf": csrf_of(page.text), "email": "a@b.c", "password": "x" * 12}
    )
    assert answer.status_code == 404


async def test_logout_ends_the_session_at_the_login_too(
    client: httpx.AsyncClient, login: Login
) -> None:
    await sign_in(client, login)
    home = await client.get("/")
    answer = await client.post("/logout", data={"csrf": csrf_of(home.text)})
    location = urlparse(answer.headers["location"])
    assert location.path.endswith("/protocol/openid-connect/logout")
    assert parse_qs(location.query)["post_logout_redirect_uri"] == ["http://site.test/"]


def test_oidc_settings_must_be_whole() -> None:
    with pytest.raises(ValueError, match="OIDC_CLIENT_SECRET"):
        Settings(oidc_issuer=ISSUER, oidc_client_id=CLIENT_ID, _env_file=None)
    with pytest.raises(ValueError, match="https"):
        Settings(
            oidc_issuer="http://login.test",
            oidc_client_id=CLIENT_ID,
            oidc_client_secret=SECRET,
            _env_file=None,
        )


async def test_a_person_their_agent_signed_up_first_finds_their_plan(
    client: httpx.AsyncClient, login: Login, keelie: DemoKeelie
) -> None:
    """The agent made the Consumer and its subscription in Keelie. This site has neither."""
    subject = await keelie.create_subject("Agent sign-up", SUB, "agent-1")
    free = next(p for p in keelie.plans.values() if p.name == "Free")
    subscription = await keelie.create_subscription(subject.id, free.id, "agent-2")

    await sign_in(client, login)
    home = await client.get("/")
    assert f"/subscriptions/{subscription.id}" in home.text
    assert (await client.get(f"/subscriptions/{subscription.id}")).status_code == 200
    # Nobody was made twice.
    assert len(keelie.subjects) == 1
    assert len(keelie.subscriptions) == 1


async def test_a_plan_the_agent_adds_later_shows_too(
    client: httpx.AsyncClient, login: Login, keelie: DemoKeelie
) -> None:
    await sign_in(client, login)
    subject = await keelie.find_subject(SUB)
    assert subject is not None
    free = next(p for p in keelie.plans.values() if p.name == "Free")
    subscription = await keelie.create_subscription(subject.id, free.id, "agent-2")
    assert f"/subscriptions/{subscription.id}" in (await client.get("/plans")).text


async def test_a_person_sees_their_agents_and_disconnects_one(
    client: httpx.AsyncClient, login: Login, keelie: DemoKeelie
) -> None:
    await sign_in(client, login)
    assert "connected agent" not in (await client.get("/")).text
    [subject] = keelie.subjects.values()
    claude, cursor, other = (
        Agent(id=agent_id, name=name, connected_at="2026-12-30T08:00:00Z")
        for agent_id, name in (
            ("agent-1", "Claude"),
            ("agent-2", "<b>Cursor</b>"),
            ("agent-other", "Codex"),
        )
    )
    keelie.agents = {subject.id: [claude, cursor], "someone-else": [other]}

    both = (await client.get("/")).text
    assert "Your connected agents</h2>" in both
    assert "&lt;b&gt;Cursor" in both
    assert "<b>Cursor" not in both
    assert "Codex" not in both

    refused = await client.post("/agents/agent-1/disconnect", data={"csrf": "no"})
    assert refused.status_code == 404
    csrf = both.split('name="csrf" value="')[1].split('"')[0]
    # The second is a second click. The last is another person's agent, and stays.
    for agent_id in ("agent-2", "agent-2", "agent-other"):
        done = await client.post(f"/agents/{agent_id}/disconnect", data={"csrf": csrf})
        assert (done.status_code, done.headers["location"]) == (303, "/")
    assert "Your connected agent: Claude</h2>" in (await client.get("/")).text
    await client.post("/agents/agent-1/disconnect", data={"csrf": csrf})
    assert keelie.agents == {subject.id: [], "someone-else": [other]}
    assert "connected agent" not in (await client.get("/")).text


async def test_the_account_page_shows_when_keelie_cant_say_which_agents(
    client: httpx.AsyncClient,
    login: Login,
    keelie: DemoKeelie,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await sign_in(client, login)
    down = AsyncMock(side_effect=KeelieError(503, "issuer-unavailable", None, None))
    monkeypatch.setattr(keelie, "list_agents", down)
    account = await client.get("/")
    assert account.status_code == 200
    assert "connected agent" not in account.text


async def test_a_part_of_someones_reference_is_not_them(
    client: httpx.AsyncClient, login: Login, keelie: DemoKeelie
) -> None:
    other = await keelie.create_subject("Someone else", f"{SUB}-other", "other-1")
    await sign_in(client, login)
    found = await keelie.find_subject(SUB)
    assert found is not None
    assert found.id != other.id


async def test_a_second_logout_from_an_old_page_goes_home(
    client: httpx.AsyncClient, login: Login
) -> None:
    await sign_in(client, login)
    form = {"csrf": csrf_of((await client.get("/")).text)}
    await client.post("/logout", data=form)
    again = await client.post("/logout", data=form)
    assert (again.status_code, again.headers["location"]) == (303, "/")


async def test_the_logout_address_goes_home_and_signs_nobody_out(
    client: httpx.AsyncClient, login: Login
) -> None:
    await sign_in(client, login)
    answer = await client.get("/logout")
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert "Log out" in (await client.get("/")).text


async def test_logout_with_a_wrong_token_signs_nobody_out(
    client: httpx.AsyncClient, login: Login
) -> None:
    await sign_in(client, login)
    assert (await client.post("/logout", data={"csrf": "wrong"})).status_code == 404
    assert "Log out" in (await client.get("/")).text
