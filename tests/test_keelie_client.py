"""The HTTP client for Keelie, against a fake transport. No network."""

import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from keelie_starter.keelie import API_VERSION, KeelieClient, KeelieError, KeyPair

TOKEN_URL = "https://keelie.test/realms/keelie/protocol/openid-connect/token"
PLAN = {
    "id": "p1",
    "product_id": "prod",
    "name": "Free",
    "status": "published",
    "currency": "usd",
    "pricing": {"fee": 0, "credits_per_period": 10},
    "scopes": [{"scope": "sun:read", "capability_ids": []}],
}


class Keelie:
    """A scripted Keelie: a queue of answers for each path, and a log of what was sent."""

    def __init__(self) -> None:
        self.answers: dict[str, list[httpx.Response]] = {}
        self.sent: list[httpx.Request] = []
        self.mints = 0
        self.mint_requests: list[httpx.Request] = []

    def on(self, path: str, *answers: httpx.Response) -> None:
        self.answers.setdefault(path, []).extend(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            self.mints += 1
            self.mint_requests.append(request)
            return httpx.Response(
                200, json={"access_token": f"token-{self.mints}", "expires_in": 300}
            )
        self.sent.append(request)
        queue = self.answers.get(request.url.path, [])
        return queue.pop(0) if queue else httpx.Response(404)


@pytest.fixture
def keelie() -> Keelie:
    return Keelie()


@pytest.fixture
def client(keelie: Keelie) -> KeelieClient:
    return KeelieClient(
        "https://keelie.test",
        TOKEN_URL,
        "admin",
        "admin-secret",
        transport=httpx.MockTransport(keelie),
        retry_wait=0,
    )


def problem(status: int, code: str) -> httpx.Response:
    return httpx.Response(
        status,
        json={
            "type": f"https://keelie.io/problems/{code}",
            "detail": "Readable words.",
            "request_id": "req-1",
        },
        headers={"Content-Type": "application/problem+json"},
    )


async def test_every_call_pins_the_version_and_carries_the_key(
    client: KeelieClient, keelie: Keelie
) -> None:
    keelie.on(
        "/subjects",
        httpx.Response(201, json={"id": "s1", "display_name": "Ada", "subscriptions": []}),
    )
    subject = await client.create_subject("Ada", "user-1", "key-1")
    assert subject.id == "s1"
    (sent,) = keelie.sent
    assert sent.headers["X-API-Version"] == API_VERSION
    assert sent.headers["Idempotency-Key"] == "key-1"
    assert sent.headers["Authorization"] == "Bearer token-1"
    assert json.loads(sent.content) == {"display_name": "Ada", "external_ref": "user-1"}


async def test_a_401_mints_again_once(client: KeelieClient, keelie: Keelie) -> None:
    keelie.on("/plans/p1", httpx.Response(401), httpx.Response(200, json=PLAN))
    plan = await client.get_plan("p1")
    assert plan.name == "Free"
    assert keelie.mints == 2
    assert keelie.sent[-1].headers["Authorization"] == "Bearer token-2"


async def test_a_5xx_is_retried_with_the_same_key(client: KeelieClient, keelie: Keelie) -> None:
    created = {
        "id": "sub",
        "subject_id": "s1",
        "plan_id": "p1",
        "status": "active",
        "credit_balance": "10",
    }
    keelie.on("/subscriptions", httpx.Response(503), httpx.Response(201, json=created))
    subscription = await client.create_subscription("s1", "p1", "key-2")
    assert subscription.status == "active"
    assert [r.headers["Idempotency-Key"] for r in keelie.sent] == ["key-2", "key-2"]


async def test_a_write_without_a_key_is_not_retried(client: KeelieClient, keelie: Keelie) -> None:
    keelie.on("/credentials/c1:revoke", httpx.Response(503), httpx.Response(200))
    with pytest.raises(KeelieError):
        await client.revoke_credential("c1")
    assert len(keelie.sent) == 1


async def test_a_problem_is_read_by_its_type(client: KeelieClient, keelie: Keelie) -> None:
    keelie.on("/subscriptions/x:pay", problem(409, "nothing-to-pay"))
    with pytest.raises(KeelieError) as raised:
        await client.pay("x", "2026-11-23", "key-3")
    assert raised.value.code == "nothing-to-pay"
    assert raised.value.detail == "Readable words."
    assert raised.value.request_id == "req-1"


async def test_the_plans_of_a_product_are_read_page_by_page(
    client: KeelieClient, keelie: Keelie
) -> None:
    keelie.on(
        "/products/prod/plans",
        httpx.Response(200, json={"items": [PLAN], "next_cursor": "c2"}),
        httpx.Response(200, json={"items": [PLAN | {"id": "p2"}], "next_cursor": None}),
    )
    plans = await client.list_plans("prod")
    assert [p.id for p in plans] == ["p1", "p2"]
    assert keelie.sent[1].url.params["cursor"] == "c2"


async def test_the_token_address_comes_from_the_issuer_and_the_product(
    client: KeelieClient, keelie: Keelie
) -> None:
    issuer = "https://acme.keelie.test/realms/org-1"
    keelie.on(
        "/orgs/org-1", httpx.Response(200, json={"id": "org-1", "name": "Acme", "issuer": issuer})
    )
    keelie.on(
        "/products/prod",
        httpx.Response(
            200, json={"id": "prod", "name": "Daylight", "resource": "https://api.acme.test/v1"}
        ),
    )
    keelie.on(
        "/realms/org-1/.well-known/openid-configuration",
        httpx.Response(200, json={"token_endpoint": f"{issuer}/protocol/openid-connect/token"}),
    )
    info = await client.token_info("org-1", "prod")
    assert info.token_endpoint == f"{issuer}/protocol/openid-connect/token"
    assert info.resource == "https://api.acme.test/v1"
    # Cached for an hour: a second page reads nothing.
    await client.token_info("org-1", "prod")
    assert len(keelie.sent) == 3


async def test_a_product_with_no_address_gives_no_token_info(
    client: KeelieClient, keelie: Keelie
) -> None:
    keelie.on(
        "/orgs/org-1",
        httpx.Response(200, json={"id": "org-1", "name": "Acme", "issuer": "https://i"}),
    )
    keelie.on(
        "/products/prod",
        httpx.Response(200, json={"id": "prod", "name": "Daylight", "resource": None}),
    )
    with pytest.raises(KeelieError) as raised:
        await client.token_info("org-1", "prod")
    assert raised.value.code == "product-has-no-address"


async def test_find_subject_wants_the_whole_reference(client: KeelieClient, keelie: Keelie) -> None:
    def consumer(n: str, ref: str) -> dict[str, object]:
        return {"id": n, "display_name": n, "external_ref": ref, "subscriptions": []}

    first = {"items": [consumer("s1", "auth0|ab-old")], "next_cursor": "c2"}
    second = {"items": [consumer("s2", "auth0|ab")], "next_cursor": None}
    keelie.on("/subjects", httpx.Response(200, json=first), httpx.Response(200, json=second))
    found = await client.find_subject("auth0|ab")
    assert found is not None
    assert found.id == "s2"
    assert keelie.sent[0].url.params["q"] == "auth0|ab"
    assert keelie.sent[1].url.params["cursor"] == "c2"

    keelie.on("/subjects", httpx.Response(200, json=first | {"next_cursor": None}))
    assert await client.find_subject("auth0|ab") is None


async def test_agents_are_read_and_disconnected_under_their_consumer(
    client: KeelieClient, keelie: Keelie
) -> None:
    agent = {"id": "a1", "name": "Claude", "connected_at": "2026-12-30T08:00:00Z"}
    keelie.on("/subjects/s1/agents", httpx.Response(200, json={"items": [agent]}))
    keelie.on("/subjects/s1/agents/a1", httpx.Response(204))
    assert [each.name for each in await client.list_agents("s1")] == ["Claude"]
    await client.disconnect_agent("s1", "a1")
    assert (keelie.sent[1].method, keelie.sent[1].url.path) == ("DELETE", "/subjects/s1/agents/a1")
    # An id from a form stays one part of the path.
    with pytest.raises(KeelieError):
        await client.disconnect_agent("s1", "../../s2")
    assert keelie.sent[2].url.raw_path == b"/subjects/s1/agents/..%2F..%2Fs2"


def pem(key: ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


async def test_a_key_pair_signs_a_new_statement_for_each_token(keelie: Keelie) -> None:
    private = ec.generate_private_key(ec.SECP256R1())
    client = KeelieClient(
        "https://keelie.test",
        TOKEN_URL,
        "site",
        KeyPair(pem(private), TOKEN_URL),
        transport=httpx.MockTransport(keelie),
        retry_wait=0,
    )
    # The first token is refused, so the client mints a second one.
    keelie.on("/plans/p1", problem(401, "unauthorized"), httpx.Response(200, json=PLAN))

    assert (await client.get_plan("p1")).id == "p1"

    used = set()
    for request in keelie.mint_requests:
        assert "Authorization" not in request.headers
        form = dict(httpx.QueryParams(request.content.decode()))
        assert form["grant_type"] == "client_credentials"
        assert form["client_id"] == "site"
        assert "client_secret" not in form
        assert jwt.get_unverified_header(form["client_assertion"])["kid"] == "k1"
        claims = jwt.decode(
            form["client_assertion"],
            private.public_key(),
            algorithms=["ES256"],
            audience="https://keelie.test/realms/keelie",
            issuer="site",
        )
        assert claims["sub"] == "site"
        assert claims["exp"] - claims["iat"] == 60
        used.add(claims["jti"])
    # Keelie refuses a statement it has seen.
    assert len(used) == 2


def test_a_key_that_keelie_does_not_take_is_refused_at_the_start() -> None:
    for text in ("not a key", pem(ec.generate_private_key(ec.SECP384R1()))):
        with pytest.raises(ValueError, match="private key"):
            KeyPair(text, TOKEN_URL)
    with pytest.raises(ValueError, match="KEELIE_TOKEN_URL"):
        KeyPair(pem(ec.generate_private_key(ec.SECP256R1())), "https://keelie.test/token")
    KeyPair(pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)), TOKEN_URL)
