"""The Consumer website of an API that sells through Keelie.

What Keelie does not do, this website does: its own login, the plan page, the payment page with
Stripe.js, and the credential page. Keelie supplies the API behind each page. The shape follows
Keelie's consumer-site guide, prompts 00 to 05:

- Every call to Keelie goes from this server. The browser never calls Keelie, and never sees the
  Provider's secret or a Keelie token.
- Every id the browser sends is checked against the logged-in user before Keelie is called.
- Every write to Keelie carries an Idempotency-Key made from the action, so a double click or a
  retry does the work once.
- A payment is done when Keelie says so, after Stripe's webhook. The site never marks it paid.
"""

import hashlib
import json
import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import FastAPI, Form, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from keelie_starter import display
from keelie_starter.config import Settings
from keelie_starter.db import BillingDetails, Database, Session, SubscriptionLink, User
from keelie_starter.demo import DEMO_ORG_ID, DEMO_PRODUCT_ID, DemoKeelie, own_plans
from keelie_starter.docs import Docs, Page
from keelie_starter.docs import load as load_docs
from keelie_starter.keelie import KeelieApi, KeelieClient, KeelieError, KeyPair, action_key
from keelie_starter.models import Agent, LedgerEntry, Payment, Plan, Subscription
from keelie_starter.oidc import OidcClient, SignInError

HERE = Path(__file__).parent
COOKIE = "site_session"
SAMPLE_DOCS = HERE / "sample" / "docs"
# The files whose change gives every page's styles and scripts a new address.
OWN_FILES = ("site.css", "docs.css", "docs.js", "site.js", "return.js")
NEEDS_CARD = 'Add a card first (Billing, Card: "Add a card"). Then turn this on.'
REPO_URL = "https://github.com/apiable/keelie-starter"
# The most packs a month the automatic top-up form offers, unless one is saved already.
MAX_PACKS_A_MONTH = 12

# In the starter's own terms.html, until you replace it.
TERMS_PLACEHOLDER = "This page is a placeholder from keelie-starter"

log = logging.getLogger("keelie_starter")


class LoginRequired(Exception):
    pass


class NotYours(Exception):
    """An id from the browser that is not the user's. Answered as 404, never as 403."""


def make_keelie(settings: Settings) -> KeelieApi:
    if settings.demo:
        demo = DemoKeelie(api_url=settings.demo_api_url)
        if settings.demo_plans:
            named = [(plan.name, plan.pricing) for plan in settings.demo_plans]
            demo.plans = {plan.id: plan for plan in own_plans(named, settings.demo_currency)}
        return demo
    key = settings.keelie_key
    return KeelieClient(
        settings.keelie_api,
        settings.keelie_token_url,
        settings.keelie_client_id,
        KeyPair(key, settings.keelie_token_url)
        if key
        else settings.keelie_client_secret.get_secret_value(),
    )


def make_oidc(settings: Settings) -> OidcClient | None:
    if not settings.oidc:
        return None
    return OidcClient(
        settings.oidc_issuer,
        settings.oidc_client_id,
        settings.oidc_client_secret.get_secret_value(),
    )


def create_app(
    settings: Settings | None = None,
    keelie: KeelieApi | None = None,
    db: Database | None = None,
    oidc: OidcClient | None = None,
) -> FastAPI:
    settings = settings or Settings()
    keelie = keelie or make_keelie(settings)
    db = db or Database(settings.database_path)
    oidc = oidc or make_oidc(settings)
    hasher = PasswordHasher()
    site_dir = Path(settings.site_dir) if settings.site_dir else None
    if site_dir and not site_dir.is_dir():
        raise ValueError(f"SITE_DIR is not a folder: {site_dir}")
    # Your own templates first, then the starter's.
    own = [site_dir / "templates"] if site_dir else []
    templates = Jinja2Templates(directory=[*own, HERE / "templates"])
    docs_dir = site_dir / "docs" if site_dir else None
    # The demo shows Daylight's sample docs. A live site never does: they aren't about your API.
    if settings.demo and not site_dir and not settings.docs_url:
        docs_dir = SAMPLE_DOCS
    docs = load_docs(docs_dir) if docs_dir and docs_dir.is_dir() else None
    for problem in docs.problems if docs else []:
        log.warning("docs: %s", problem)
    templates.env.globals.update(
        money=display.money,
        credits_text=display.credits_text,
        per_credit=display.per_credit,
        price=display.price,
        month_text=display.month_text,
        date_text=display.date_text,
        settings=settings,
        repo_url=REPO_URL,
        own_icon=bool(site_dir and (site_dir / "static" / "favicon.svg").is_file()),
        # A new stylesheet gets a new address, so no browser keeps the old one.
        oidc_sign_in=oidc is not None,
        # The Docs link: your own address, or the pages this site serves.
        docs_link=settings.docs_url or ("/docs" if docs else ""),
        css_version=hashlib.sha256(
            b"".join((HERE / "static" / name).read_bytes() for name in OWN_FILES)
        ).hexdigest()[:10],
    )
    org_id = DEMO_ORG_ID if settings.demo else settings.keelie_org_id
    product_id = DEMO_PRODUCT_ID if settings.demo else settings.keelie_product_id
    site_url = settings.site_url.rstrip("/")
    # Every Idempotency-Key is a UUIDv5 in this namespace, made from the user and the action.
    key_namespace = uuid.uuid5(uuid.NAMESPACE_URL, f"{site_url}/keelie-idempotency")

    if not settings.demo and templates.env.loader is not None:
        # Yours in SITE_DIR, or the starter's file with your text: only the placeholder warns.
        source, _, _ = templates.env.loader.get_source(templates.env, "terms.html")
        if TERMS_PLACEHOLDER in source:
            log.warning(
                "/terms still shows the starter's placeholder, and customers agree to that page "
                "before a plan starts. Replace templates/terms.html, and set TERMS_VERSION."
            )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.info(
            "%s starts in %s mode, with %s",
            settings.site_name,
            settings.keelie_mode,
            f"sign-in at {settings.oidc_issuer}" if oidc else "its own accounts",
        )
        yield
        await keelie.aclose()
        if oidc:
            await oidc.aclose()

    app = FastAPI(
        title=settings.site_name,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.keelie = keelie
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    if site_dir and (site_dir / "static").is_dir():
        app.mount("/site", StaticFiles(directory=str(site_dir / "static")), name="site")

    # Sessions, security headers and the log line.

    @app.middleware("http")
    async def session_and_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        token = request.cookies.get(COOKIE)
        request.state.session = db.session(token) or db.new_session(None)
        response = await call_next(request)
        current: Session = request.state.session
        if current.token != token:
            response.set_cookie(
                COOKIE,
                current.token,
                httponly=True,
                samesite="lax",
                secure=settings.secure_cookies,
                max_age=8 * 3600,
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        # The path only. Stripe adds the payment's client secret to the return URL's query string.
        log.info("%s %s %s", request.method, request.url.path, response.status_code)
        return response

    def page(
        request: Request, name: str, status_code: int = 200, **context: object
    ) -> HTMLResponse:
        session: Session = request.state.session
        user = db.user(session.user_id) if session.user_id else None
        return templates.TemplateResponse(
            request, name, {"user": user, "csrf": session.csrf, **context}, status_code=status_code
        )

    @app.exception_handler(LoginRequired)
    async def to_login(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(NotYours)
    async def not_yours(request: Request, exc: NotYours) -> Response:
        return page(
            request, "error.html", 404, title="Not found", detail="We couldn't find that page."
        )

    @app.exception_handler(KeelieError)
    async def keelie_error(request: Request, exc: KeelieError) -> Response:
        log.warning("keelie error %s %s request_id=%s", exc.status, exc.code, exc.request_id)
        status = exc.status if 400 <= exc.status < 500 else 502
        return page(
            request,
            "error.html",
            status,
            title="That didn't work",
            detail=exc.detail,
            request_id=exc.request_id,
        )

    def current_user(request: Request) -> User:
        session: Session = request.state.session
        user = db.user(session.user_id) if session.user_id else None
        if user is None:
            raise LoginRequired
        return user

    def check_csrf(request: Request, token: str) -> None:
        if not secrets.compare_digest(token, request.state.session.csrf):
            raise NotYours

    def owned(user: User, subscription_id: str) -> SubscriptionLink:
        """Every id from the browser is checked against the logged-in user before Keelie is called."""
        link = db.owned_subscription(user.id, subscription_id)
        if link is None:
            raise NotYours
        return link

    def payments_paused(request: Request, error: KeelieError) -> Response:
        log.error(
            "the Provider's Stripe account can't take payments: request_id=%s", error.request_id
        )
        return page(
            request,
            "error.html",
            503,
            title="Payments are paused",
            detail="We can't take payments right now. We've been told, and we're on it.",
            request_id=error.request_id,
        )

    async def ensure_subject(user: User) -> str | None:
        """Make the user's Keelie subject once. A failure is retried on the next page, same key."""
        if user.subject_id:
            return user.subject_id
        try:
            subject = await keelie.create_subject(user.display_name, user.id, user.subject_key)
        except KeelieError as error:
            if oidc and error.code == "entity-conflict":
                # Keelie knows this person already: their agent came first, or this site lost its
                # records. The login proved the `sub`, so the Consumer with it is theirs.
                found = await keelie.find_subject(user.id)
                if found:
                    db.set_subject(user.id, found.id)
                    log.info("subject %s found for user %s", found.id, user.id)
                    return found.id
            log.warning(
                "subject not made yet for user %s: %s request_id=%s",
                user.id,
                error.code,
                error.request_id,
            )
            return None
        db.set_subject(user.id, subject.id)
        log.info("subject %s made for user %s", subject.id, user.id)
        return subject.id

    async def agents_of(subject_id: str | None) -> list[Agent] | None:
        """The agents connected as this person. None when Keelie can't say: the page still shows,
        and says nothing about agents."""
        if subject_id is None:
            return None
        try:
            return await keelie.list_agents(subject_id)
        except KeelieError as error:
            log.warning("agents not read: %s request_id=%s", error.code, error.request_id)
            return None

    async def link_subscriptions(user: User, subject_id: str | None) -> None:
        """Show what the person subscribed to somewhere else, such as through their agent. Only
        with your own login: without it, every subscription starts on this site."""
        if oidc is None or subject_id is None:
            return
        known = {link.subscription_id for link in db.subscriptions(user.id)}
        for found in (await keelie.get_subject(subject_id)).subscriptions:
            if found.id not in known and found.status != "canceled":
                db.add_subscription(user.id, found.plan_id, found.id)

    async def published_plans() -> list[Plan]:
        return [p for p in await keelie.list_plans(product_id) if p.status == "published"]

    async def plans_of(user: User) -> dict[str, str]:
        """The user's subscriptions, by the plan on sale that each one belongs to.

        A new price is a new version of a plan. Someone on an earlier version keeps it, and Keelie
        refuses them a second subscription, so the version on sale leads to the one they have.
        """
        links = db.subscriptions(user.id)
        mine = {link.plan_id: link.subscription_id for link in links}
        plans = await keelie.list_plans(product_id)
        family = {plan.id: plan.family for plan in plans}
        for plan in plans:
            if plan.status != "published" or plan.id in mine:
                continue
            for link in links:
                if family.get(link.plan_id) == plan.family:
                    subscription = await keelie.get_subscription(link.subscription_id)
                    if subscription.status != "canceled":
                        mine[plan.id] = link.subscription_id
        return mine

    def next_page_for(subscription: Subscription, plan: Plan) -> str:
        sid = subscription.id
        pricing = plan.pricing
        if subscription.status == "past_due":
            return f"/subscriptions/{sid}/pay"
        if (
            subscription.status == "active"
            and pricing.credits_per_period == 0
            and pricing.credit_packs
        ):
            return f"/subscriptions/{sid}/top-up"
        return f"/subscriptions/{sid}"

    async def synced(user: User, link: SubscriptionLink) -> tuple[Subscription, Plan]:
        """The subscription and its plan as Keelie has them now.

        A plan change takes effect at the start of a month, inside Keelie. The site's own record
        follows it here, so the plans page knows which plan is the user's.
        """
        subscription = await keelie.get_subscription(link.subscription_id)
        if subscription.plan_id != link.plan_id:
            db.set_plan(user.id, link.subscription_id, subscription.plan_id)
        return subscription, await keelie.get_plan(subscription.plan_id)

    async def announced(subscription: Subscription) -> Plan | None:
        """The plan of a new price that the Provider announced, to show beside the one they have."""
        if subscription.plan_notice is None or subscription.pending_plan_id is None:
            return None
        return await keelie.get_plan(subscription.pending_plan_id)

    async def account_area(
        request: Request, subscription_id: str
    ) -> tuple[User, Subscription, Plan]:
        user = current_user(request)
        link = owned(user, subscription_id)
        subscription, plan = await synced(user, link)
        return user, subscription, plan

    # Home, signup and login.

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request) -> Response:
        session: Session = request.state.session
        user = db.user(session.user_id) if session.user_id else None
        if user is None:
            return page(
                request, "home.html", plans=await published_plans(), api_url=await api_url()
            )
        subject_id = await ensure_subject(user)
        await link_subscriptions(user, subject_id)
        rows = []
        for link in db.subscriptions(user.id):
            subscription, plan = await synced(user, link)
            pending = await announced(subscription)
            rows.append({"subscription": subscription, "plan": plan, "pending": pending})
        return page(
            request,
            "dashboard.html",
            subject_id=subject_id,
            rows=rows,
            agents=await agents_of(subject_id),
        )

    @app.get("/account")
    async def account(request: Request) -> Response:
        """One address for the account page, such as for `billing_url` in the Keelie SDK."""
        current_user(request)
        return RedirectResponse("/", status_code=303)

    @app.post("/agents/{agent_id}/disconnect")
    async def disconnect_agent(request: Request, agent_id: str, csrf: str = Form()) -> Response:
        """The agent gets no new token for this person. They can connect it again."""
        check_csrf(request, csrf)
        user = current_user(request)
        # Keelie looks among this person's own agents only, so another's is not found.
        if not user.subject_id:
            raise NotYours
        try:
            await keelie.disconnect_agent(user.subject_id, agent_id)
        except KeelieError as error:
            # Not connected any more: the outcome the person wanted.
            if error.code != "entity-not-found":
                raise
        return RedirectResponse("/", status_code=303)

    async def api_url() -> str:
        """The API's address for the home page: the audience its tokens carry."""
        try:
            return (await keelie.token_info(org_id, product_id)).resource
        except KeelieError as error:
            log.warning("no API address for the home page: %s", error.code)
            return settings.api_base_url.rstrip("/")

    @app.get("/terms", response_class=HTMLResponse)
    async def terms(request: Request) -> Response:
        return page(request, "terms.html")

    @app.get("/signup", response_class=HTMLResponse)
    async def signup_form(request: Request) -> Response:
        if oidc:
            return RedirectResponse("/auth/start?sign_up=1", status_code=303)
        return page(request, "signup.html")

    @app.post("/signup")
    async def signup(
        request: Request,
        csrf: str = Form(),
        email: str = Form(),
        password: str = Form(),
        display_name: str = Form(),
    ) -> Response:
        check_csrf(request, csrf)
        if oidc:
            raise NotYours
        email = email.strip().lower()
        display_name = display_name.strip()
        again = {"email": email, "display_name": display_name}
        if "@" not in email or len(password) < 12 or not display_name:
            error = "Use a real email, a name, and a password of 12 characters or more."
            return page(request, "signup.html", 422, error=error, **again)
        if db.user_by_email(email):
            error = "That email has an account. Log in instead."
            return page(request, "signup.html", 409, error=error, **again)
        user = db.create_user(email, hasher.hash(password), display_name, key_namespace)
        request.state.session = db.new_session(user.id, old_token=request.state.session.token)
        await ensure_subject(user)
        return RedirectResponse("/plans", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request) -> Response:
        if oidc:
            return RedirectResponse("/auth/start", status_code=303)
        return page(request, "login.html")

    @app.post("/login")
    async def login(
        request: Request, csrf: str = Form(), email: str = Form(), password: str = Form()
    ) -> Response:
        check_csrf(request, csrf)
        if oidc:
            raise NotYours
        user = db.user_by_email(email.strip().lower())
        try:
            if user is None:
                # Spend the same time as a real check, so the answer doesn't say who has an account.
                hasher.hash(password)
                raise VerificationError
            hasher.verify(user.password_hash, password)
        except (VerificationError, InvalidHashError):
            error = "That email and password don't match."
            return page(request, "login.html", 401, error=error, email=email)
        request.state.session = db.new_session(user.id, old_token=request.state.session.token)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    async def logout(request: Request, csrf: str = Form()) -> Response:
        if request.state.session.user_id is None:
            # Signed out already, in another tab or by an earlier click: this page's token is old.
            return RedirectResponse("/", status_code=303)
        check_csrf(request, csrf)
        request.state.session = db.new_session(None, old_token=request.state.session.token)
        if oidc:
            # End the session at the login too, so the next person on this browser signs in as
            # themselves. A login with no sign-out address keeps its session.
            try:
                url = await oidc.logout_url(f"{site_url}/")
            except (SignInError, httpx.HTTPError) as error:
                log.warning("no sign-out at the login: %s", error)
                url = None
            if url:
                return RedirectResponse(url, status_code=303)
        return RedirectResponse("/", status_code=303)

    @app.get("/logout")
    async def logout_address() -> Response:
        """The address typed or reloaded. Only the button signs out: a link on another site could
        open this address too."""
        return RedirectResponse("/", status_code=303)

    # Sign-in through the Provider's own OpenID Connect provider, when OIDC_ISSUER is set.

    callback_url = f"{site_url}/auth/callback"

    def sign_in_failed(request: Request) -> Response:
        return page(
            request,
            "error.html",
            502,
            title="Sign-in didn't finish",
            detail="We couldn't sign you in. Please try again.",
        )

    @app.get("/auth/start")
    async def auth_start(request: Request, sign_up: bool = False) -> Response:
        if oidc is None:
            raise NotYours
        try:
            start = await oidc.start(callback_url, sign_up=sign_up)
        except (SignInError, httpx.HTTPError) as error:
            log.warning("sign-in could not start: %s", error)
            return sign_in_failed(request)
        session: Session = request.state.session
        db.start_oidc_login(start.state, session.token, start.nonce, start.verifier)
        return RedirectResponse(start.url, status_code=303)

    @app.get("/auth/callback")
    async def auth_callback(
        request: Request, state: str = "", code: str = "", error: str = ""
    ) -> Response:
        if oidc is None:
            raise NotYours
        session: Session = request.state.session
        login = db.take_oidc_login(state, session.token) if state else None
        if login is None:
            # Not a login this browser started, or one that took too long. Start again.
            return RedirectResponse("/auth/start", status_code=303)
        if error or not code:
            log.info("the login answered %s", error or "no code")
            return RedirectResponse("/", status_code=303)
        nonce, verifier = login
        try:
            person = await oidc.finish(code, callback_url, nonce, verifier)
        except (SignInError, httpx.HTTPError) as failure:
            log.warning("sign-in did not finish: %s", failure)
            return sign_in_failed(request)
        new = db.user(person.sub) is None
        name = person.name or (person.email or "").split("@")[0] or "Developer"
        user = db.oidc_user(person.sub, person.email, name, key_namespace)
        request.state.session = db.new_session(user.id, old_token=session.token)
        await ensure_subject(user)
        log.info("user %s signed in through the login", user.id)
        return RedirectResponse("/plans" if new else "/", status_code=303)

    # Plans and the subscription (prompt 03).

    async def plans_view(
        request: Request, user: User, status: int = 200, error: str = ""
    ) -> Response:
        subject_id = await ensure_subject(user)
        await link_subscriptions(user, subject_id)
        return page(
            request,
            "plans.html",
            status,
            plans=await published_plans(),
            mine=await plans_of(user),
            held={link.plan_id for link in db.subscriptions(user.id)},
            subject_id=subject_id,
            error=error,
        )

    @app.get("/plans", response_class=HTMLResponse)
    async def plans_page(request: Request) -> Response:
        return await plans_view(request, current_user(request))

    @app.post("/subscribe")
    async def subscribe(
        request: Request, csrf: str = Form(), plan_id: str = Form(), agree: str = Form("")
    ) -> Response:
        check_csrf(request, csrf)
        user = current_user(request)
        plan = next((p for p in await published_plans() if p.id == plan_id), None)
        if plan is None:
            raise NotYours
        mine = await plans_of(user)
        if plan_id in mine:
            return RedirectResponse(f"/subscriptions/{mine[plan_id]}", status_code=303)
        # A plan with a monthly fee asks on its payment page. One without starts here.
        agreed = agree == settings.terms_version
        if not plan.pricing.fee and not agreed:
            return await plans_view(request, user, 422, "Tick the box to agree to the terms.")
        subject_id = await ensure_subject(user)
        if subject_id is None:
            detail = "We couldn't set up your account. Please try again in a minute."
            return page(request, "error.html", 503, title="Not ready yet", detail=detail)
        key = action_key(key_namespace, "subscribe", user.id, plan_id)
        try:
            subscription = await keelie.create_subscription(subject_id, plan_id, key)
        except KeelieError as error:
            if error.code == "entity-conflict":
                # Most often already on this plan, or on an earlier version of it. The type alone
                # can't say so: read the subject.
                subject = await keelie.get_subject(subject_id)
                versions = {
                    p.id for p in await keelie.list_plans(product_id) if p.family == plan.family
                }
                found = next(
                    (
                        s
                        for s in subject.subscriptions
                        if s.plan_id in versions and s.status != "canceled"
                    ),
                    None,
                )
                if found is None:
                    raise
                db.add_subscription(user.id, found.plan_id, found.id)
                if agreed:
                    db.add_consent(found.id, settings.terms_version)
                return RedirectResponse(f"/subscriptions/{found.id}", status_code=303)
            if error.code == "plan-not-published":
                log.warning("plan %s is not published, hidden", plan_id)
                return page(
                    request,
                    "error.html",
                    409,
                    title="That plan isn't available",
                    detail=error.detail,
                    request_id=error.request_id,
                )
            raise
        db.add_subscription(user.id, plan_id, subscription.id)
        if agreed:
            db.add_consent(subscription.id, settings.terms_version)
        log.info("subscription %s (%s) for user %s", subscription.id, subscription.status, user.id)
        return RedirectResponse(next_page_for(subscription, plan), status_code=303)

    @app.get("/subscriptions/{subscription_id}", response_class=HTMLResponse)
    async def subscription_page(request: Request, subscription_id: str) -> Response:
        _, subscription, plan = await account_area(request, subscription_id)
        pending = (
            await keelie.get_plan(subscription.pending_plan_id)
            if subscription.pending_plan_id
            else None
        )
        return page(
            request,
            "subscription.html",
            tab="overview",
            agents=await agents_of(subscription.subject_id),
            subscription=subscription,
            plan=plan,
            pending=pending,
            next_month=display.month_text(next_month()),
            next_credits=next_credits(subscription, plan),
        )

    # Usage: the ledger, read from Keelie.

    @app.get("/subscriptions/{subscription_id}/usage", response_class=HTMLResponse)
    async def usage_page(request: Request, subscription_id: str) -> Response:
        _, subscription, plan = await account_area(request, subscription_id)
        entries = await keelie.ledger(subscription_id)
        month = datetime.now(UTC).strftime("%Y-%m")
        counters = await keelie.usage_counters(subscription_id, month)
        return page(
            request,
            "usage.html",
            tab="usage",
            subscription=subscription,
            plan=plan,
            days=daily_use(entries),
            activity=activity(entries),
            counters=counters,
            month=month,
        )

    # Billing: payments, the automatic top-up, the usage limit and the billing details.

    @app.get("/subscriptions/{subscription_id}/billing", response_class=HTMLResponse)
    async def billing_page(request: Request, subscription_id: str) -> Response:
        user, subscription, plan = await account_area(request, subscription_id)
        return await billing(request, user, subscription, plan)

    async def billing(
        request: Request,
        user: User,
        subscription: Subscription,
        plan: Plan,
        status_code: int = 200,
        **context: object,
    ) -> Response:
        packs = {pack.credits: pack.price for pack in plan.pricing.credit_packs}
        bought = [
            e for e in reversed(await keelie.ledger(subscription.id)) if e.entry_type == "topup"
        ]
        payments = [{"entry": e, "price": packs.get(int(Decimal(e.amount)))} for e in bought]
        # A limit to offer the user: the pack they bought last, or what their plan grants.
        smallest = min(packs, default=None)
        suggestion: tuple[int, str] | None
        if bought:
            suggestion = (int(Decimal(bought[0].amount)), "the size of your last pack")
        elif plan.pricing.credits_per_period:
            suggestion = (plan.pricing.credits_per_period, "what your plan gives you each month")
        elif smallest:
            suggestion = (smallest, "the size of the smallest pack")
        else:
            suggestion = None
        # How many packs a month the automatic top-up may buy: what it has, or three to start.
        auto = subscription.auto_reload
        packs_a_month = 3
        if auto is not None and auto.monthly_limit is not None:
            packs_a_month = max(1, auto.monthly_limit // auto.pack)
        return page(
            request,
            "billing.html",
            status_code,
            tab="billing",
            subscription=subscription,
            plan=plan,
            payments=payments,
            suggestion=suggestion,
            packs_a_month=packs_a_month,
            packs_a_month_choices=sorted({*range(1, MAX_PACKS_A_MONTH + 1), packs_a_month}),
            saved=request.query_params.get("saved", ""),
            next_month=display.month_text(next_month()),
            # One "Add a card" click: a double click sends the same, so it gets the same page.
            card_attempt=secrets.token_hex(8),
            **({"details": db.billing_details(user.id)} | context),
        )

    @app.post("/subscriptions/{subscription_id}/card")
    async def add_card(
        request: Request, subscription_id: str, csrf: str = Form(), attempt: str = Form()
    ) -> Response:
        """Send the Consumer to Stripe's own page to save a card. They pay nothing. Stripe sends
        them back to the return page, which waits for Keelie to record the card."""
        check_csrf(request, csrf)
        user = current_user(request)
        owned(user, subscription_id)
        if len(attempt) != 16 or any(c not in "0123456789abcdef" for c in attempt):
            raise NotYours
        return_path = f"/subscriptions/{subscription_id}/return?kind=card"
        try:
            page = await keelie.check_out_card(
                subscription_id,
                success_url=f"{site_url}{return_path}",
                cancel_url=f"{site_url}/subscriptions/{subscription_id}/billing",
                key=action_key(key_namespace, "card", subscription_id, attempt),
            )
        except KeelieError as error:
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info("card page started for %s", subscription_id)
        return RedirectResponse(page.url or return_path, status_code=303)

    @app.post("/subscriptions/{subscription_id}/limit")
    async def set_limit(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        spend_cap: str = Form(""),
        alert_percent: int = Form(80),
    ) -> Response:
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        cap = spend_cap.replace(",", "").replace(" ", "")
        if (cap and not cap.isdigit()) or not 1 <= alert_percent <= 99:
            error = "Use a whole number of credits, or leave it empty for no limit."
            return await billing(request, user, subscription, plan, 422, limit_error=error)
        await keelie.update_subscription(
            subscription_id,
            {"spend_cap": cap or None, "spend_alert_percent": alert_percent},
        )
        return RedirectResponse(
            f"/subscriptions/{subscription_id}/billing?saved=limit#limit", status_code=303
        )

    @app.post("/subscriptions/{subscription_id}/auto-top-up")
    async def set_auto_top_up(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        turn: str = Form(),
        threshold: int = Form(0),
        pack: int = Form(0),
        packs_a_month: int = Form(3),
        agree: str = Form(""),
    ) -> Response:
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        back = RedirectResponse(
            f"/subscriptions/{subscription_id}/billing?saved=auto#auto-top-up", status_code=303
        )
        if turn == "off":
            await keelie.update_subscription(subscription_id, {"auto_reload": None})
            return back
        sold = {p.credits for p in plan.pricing.credit_packs}
        if pack not in sold or threshold < 0 or not 1 <= packs_a_month <= 1000:
            raise NotYours
        if agree != settings.terms_version:
            error = "Tick the box to agree to automatic charges."
            return await billing(request, user, subscription, plan, 422, auto_error=error)
        db.add_consent(subscription_id, f"auto-top-up:{settings.terms_version}")
        # Keelie never buys more than this in a month by itself. The usage limit is apart.
        wanted: dict[str, object] = {
            "threshold": threshold,
            "pack": pack,
            "monthly_limit": pack * packs_a_month,
            "consent_ref": settings.terms_version,
        }
        try:
            await keelie.update_subscription(subscription_id, {"auto_reload": wanted})
        except KeelieError as error:
            # Keelie's detail is written for the Provider's developers. Say it in the user's words.
            if error.code == "auto-reload-not-ready":
                words = NEEDS_CARD
                if subscription.auto_reload_card_saved:
                    words = "Allow at least one pack a month."
                return await billing(request, user, subscription, plan, 409, auto_error=words)
            if error.code == "pack-not-sold":
                words = "That pack isn't for sale any more. Choose another."
                return await billing(request, user, subscription, plan, 409, auto_error=words)
            raise
        return back

    @app.post("/subscriptions/{subscription_id}/billing-details")
    async def set_billing_details(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        company: str = Form(""),
        address: str = Form(""),
        country: str = Form(""),
        vat_id: str = Form(""),
    ) -> Response:
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        details = BillingDetails(
            company=company.strip()[:200],
            address=address.strip()[:500],
            country=country.strip().upper()[:3],
            vat_id=vat_id.replace(" ", "").upper()[:20],
        )
        if details.country and not (
            details.country.isascii() and details.country.isalpha() and len(details.country) == 2
        ):
            error = "Use the two-letter country code, such as FI or DE."
            return await billing(
                request, user, subscription, plan, 422, details_error=error, details=details
            )
        db.set_billing_details(user.id, details)
        return RedirectResponse(
            f"/subscriptions/{subscription_id}/billing?saved=details#details", status_code=303
        )

    # The plan: change it from next month, or cancel at the end of this one.

    @app.get("/subscriptions/{subscription_id}/plan", response_class=HTMLResponse)
    async def plan_page(request: Request, subscription_id: str) -> Response:
        user, subscription, plan = await account_area(request, subscription_id)
        return await plan_view(request, user, subscription, plan)

    async def plan_view(
        request: Request,
        user: User,
        subscription: Subscription,
        plan: Plan,
        status_code: int = 200,
        error: str | None = None,
    ) -> Response:
        others = [
            p
            for p in await published_plans()
            if p.id != plan.id
            and p.currency == plan.currency
            and (p.id == subscription.pending_plan_id or not dearer_version(subscription, plan, p))
        ]
        return page(
            request,
            "plan.html",
            status_code,
            tab="plan",
            subscription=subscription,
            plan=plan,
            others=others,
            upgrades=upgrade_costs(subscription, plan, others),
            # They charge the card more from next month, so they need a tick.
            dearer={o.id for o in others if charges_more(subscription, plan, o)},
            pending=await announced(subscription),
            # Plans that cost nothing more: they start today with nothing to pay.
            free_moves={o.id for o in others if o.pricing.fee == plan.pricing.fee},
            pending_id=subscription.pending_plan_id,
            next_month=display.month_text(next_month()),
            error=error,
        )

    def upgrade_costs(subscription: Subscription, plan: Plan, others: list[Plan]) -> dict[str, str]:
        """What moving to each dearer plan costs today, by plan id: the difference of the fees for
        the days left, before any tax. Keelie works out the same figure, and charges it. Empty
        when the subscription can't upgrade now: not active, or this month's fee not paid."""
        now = datetime.now(UTC)
        paid = plan.pricing.fee == 0 or subscription.paid_period == now.strftime("%Y-%m")
        if subscription.status != "active" or subscription.cancel_at_period_end or not paid:
            return {}
        return {
            other.id: display.money(
                display.rest_of_month(other.pricing.fee - plan.pricing.fee, now), other.currency
            )
            for other in others
            if other.pricing.fee > plan.pricing.fee
            # The same fee and no monthly credits: Keelie moves it now, for nothing.
            or (other.pricing.fee == plan.pricing.fee and other.pricing.credits_per_period == 0)
        }

    def dearer_version(subscription: Subscription, plan: Plan, other: Plan) -> bool:
        """Whether `other` is a later version of the customer's own plan that costs more and gives
        nothing more. They keep the price they have, so the site doesn't offer it as an upgrade."""
        return (
            other.family == plan.family
            and charges_more(subscription, plan, other)
            and other.pricing.credits_per_period <= plan.pricing.credits_per_period
            and {one.scope for one in other.scopes} <= {one.scope for one in plan.scopes}
        )

    def charges_more(subscription: Subscription, plan: Plan, other: Plan) -> bool:
        """Whether Keelie would charge the card more on `other` by itself: a higher fee, or a
        dearer pack for the automatic top-up. Keelie then asks for the customer's consent."""
        if other.pricing.fee > plan.pricing.fee:
            return True
        if subscription.auto_reload is None:
            return False
        pack = subscription.auto_reload.pack
        now, new = (
            next((one.price for one in p.pricing.credit_packs if one.credits == pack), None)
            for p in (plan, other)
        )
        return now is not None and new is not None and new > now

    @app.post("/subscriptions/{subscription_id}/accept-plan-change")
    async def accept_plan_change(
        request: Request, subscription_id: str, csrf: str = Form(), agree: str = Form("")
    ) -> Response:
        """The customer accepts the new price that the Provider announced."""
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        if agree != settings.terms_version:
            error = "Tick the box to accept the new price."
            return await plan_view(request, user, subscription, plan, 422, error)
        try:
            await keelie.accept_plan_change(subscription_id, settings.terms_version)
        except KeelieError as error:
            if error.code == "plan-change-not-allowed":
                # Called off since the page was made. The page says what holds now.
                user, subscription, plan = await account_area(request, subscription_id)
                gone = "This price change isn't planned any more."
                return await plan_view(request, user, subscription, plan, 409, gone)
            raise
        db.add_consent(subscription_id, settings.terms_version)
        log.info("new price accepted for %s", subscription_id)
        return RedirectResponse(f"/subscriptions/{subscription_id}/plan", status_code=303)

    @app.post("/subscriptions/{subscription_id}/change-plan")
    async def change_plan(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        plan_id: str = Form(),
        agree: str = Form(""),
    ) -> Response:
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        allowed = {p.id: p for p in await published_plans() if p.currency == plan.currency}
        if plan_id != plan.id and plan_id not in allowed:
            raise NotYours
        consent = None
        if plan_id != plan.id and charges_more(subscription, plan, allowed[plan_id]):
            if agree != settings.terms_version:
                error = "Tick the box to agree to the terms."
                return await plan_view(request, user, subscription, plan, 422, error)
            consent = settings.terms_version
            db.add_consent(subscription_id, consent)
        try:
            await keelie.change_plan(subscription_id, plan_id, consent)
        except KeelieError as error:
            if error.code in {
                "subscription-not-active",
                "entity-conflict",
                "plan-change-not-allowed",
            }:
                return await plan_view(request, user, subscription, plan, 409, error.detail)
            raise
        log.info("plan change for %s: %s", subscription_id, plan_id)
        return RedirectResponse(f"/subscriptions/{subscription_id}/plan", status_code=303)

    @app.post("/subscriptions/{subscription_id}/upgrade")
    async def upgrade(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        plan_id: str = Form(),
        agree: str = Form(""),
    ) -> Response:
        """Move to a dearer plan now. Keelie charges the difference for the rest of the month,
        and moves the plan once Stripe says it is paid."""
        check_csrf(request, csrf)
        user, subscription, plan = await account_area(request, subscription_id)
        target = next((p for p in await published_plans() if p.id == plan_id), None)
        if target is None or target.currency != plan.currency:
            raise NotYours
        if agree != settings.terms_version:
            error = "Tick the box to agree to the terms."
            return await plan_view(request, user, subscription, plan, 422, error)
        db.add_consent(subscription_id, settings.terms_version)
        month = datetime.now(UTC).strftime("%Y-%m")
        # One key per subscription, plan, month and terms: a double click upgrades once.
        key = action_key(
            key_namespace, "upgrade", subscription_id, plan_id, month, settings.terms_version
        )
        return_path = f"/subscriptions/{subscription_id}/return?kind=upgrade&plan={plan_id}"
        try:
            if settings.checkout == "stripe":
                checkout_page = await keelie.check_out_upgrade(
                    subscription_id,
                    plan_id,
                    settings.terms_version,
                    success_url=f"{site_url}{return_path}",
                    cancel_url=f"{site_url}/subscriptions/{subscription_id}/plan",
                    key=key,
                )
                log.info("upgrade on checkout for %s: %s", subscription_id, plan_id)
                return RedirectResponse(checkout_page.url or return_path, status_code=303)
            payment = await keelie.upgrade(subscription_id, plan_id, settings.terms_version, key)
        except KeelieError as error:
            if error.code in {
                "subscription-not-active",
                "entity-conflict",
                "plan-change-not-allowed",
                "tax-address-required",
            }:
                return await plan_view(request, user, subscription, plan, 409, error.detail)
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info("upgrade started for %s: %s, free=%s", subscription_id, plan_id, payment.free)
        if payment.free:
            return RedirectResponse(return_path, status_code=303)
        return checkout(request, subscription_id, payment, kind="upgrade", n=None, plan=target)

    @app.post("/subscriptions/{subscription_id}/cancel")
    async def cancel(request: Request, subscription_id: str, csrf: str = Form()) -> Response:
        check_csrf(request, csrf)
        await account_area(request, subscription_id)
        await keelie.cancel(subscription_id)
        log.info("cancel for %s", subscription_id)
        return RedirectResponse(f"/subscriptions/{subscription_id}/plan", status_code=303)

    # Payment: the monthly fee and packs (prompt 04).

    @app.get("/subscriptions/{subscription_id}/pay", response_class=HTMLResponse)
    async def pay_form(request: Request, subscription_id: str) -> Response:
        user = current_user(request)
        link = owned(user, subscription_id)
        subscription = await keelie.get_subscription(subscription_id)
        if subscription.status != "past_due":
            return RedirectResponse(f"/subscriptions/{subscription_id}", status_code=303)
        plan = await keelie.get_plan(link.plan_id)
        return page(request, "pay.html", subscription=subscription, plan=plan)

    @app.post("/subscriptions/{subscription_id}/pay")
    async def pay(
        request: Request, subscription_id: str, csrf: str = Form(), agree: str = Form("")
    ) -> Response:
        check_csrf(request, csrf)
        user = current_user(request)
        link = owned(user, subscription_id)
        plan = await keelie.get_plan(link.plan_id)
        if agree != settings.terms_version:
            subscription = await keelie.get_subscription(subscription_id)
            error = "Tick the box to agree to the terms."
            return page(request, "pay.html", 422, subscription=subscription, plan=plan, error=error)
        db.add_consent(subscription_id, settings.terms_version)
        month = datetime.now(UTC).strftime("%Y-%m")
        if settings.checkout == "stripe":
            return await stripe_checkout_pay(request, subscription_id, month)
        # One key per subscription, month and terms: a double click or a retry pays once.
        key = action_key(key_namespace, "pay", subscription_id, month, settings.terms_version)
        try:
            payment = await keelie.pay(subscription_id, settings.terms_version, key)
        except KeelieError as error:
            if error.code == "nothing-to-pay":
                return RedirectResponse(f"/subscriptions/{subscription_id}", status_code=303)
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info(
            "payment started for %s: period %s, free=%s",
            subscription_id,
            payment.period,
            payment.free,
        )
        if payment.free:
            return RedirectResponse(
                f"/subscriptions/{subscription_id}/return?kind=pay", status_code=303
            )
        return checkout(request, subscription_id, payment, kind="pay", n=None, plan=plan)

    @app.get("/subscriptions/{subscription_id}/top-up", response_class=HTMLResponse)
    async def top_up_form(request: Request, subscription_id: str) -> Response:
        user = current_user(request)
        link = owned(user, subscription_id)
        subscription = await keelie.get_subscription(subscription_id)
        plan = await keelie.get_plan(link.plan_id)
        n = db.top_up_count(subscription_id)
        # Sent here to turn on automatic top-up: saving the card is what they came for, so the
        # box starts ticked. Everywhere else it starts empty: a saved card needs a clear yes.
        for_auto = request.query_params.get("for") == "auto-top-up"
        return page(
            request,
            "top_up.html",
            tab="",
            subscription=subscription,
            plan=plan,
            n=n,
            save_ticked=for_auto and not subscription.auto_reload_card_saved,
        )

    @app.post("/subscriptions/{subscription_id}/top-up")
    async def top_up(
        request: Request,
        subscription_id: str,
        csrf: str = Form(),
        credits: int = Form(),
        n: int = Form(),
        save_card: str = Form(""),
    ) -> Response:
        check_csrf(request, csrf)
        user = current_user(request)
        link = owned(user, subscription_id)
        plan = await keelie.get_plan(link.plan_id)
        if credits not in {pack.credits for pack in plan.pricing.credit_packs}:
            raise NotYours
        if n < 0 or n > db.top_up_count(subscription_id):
            raise NotYours
        if db.top_up(subscription_id, n) is None:
            subscription = await keelie.get_subscription(subscription_id)
            db.start_top_up(subscription_id, n, credits, subscription.credit_balance)
        # The nth purchase of this pack: a double click sends the same n, so the same key.
        key = action_key(key_namespace, "top-up", subscription_id, str(n), str(credits))
        if settings.checkout == "stripe":
            return await stripe_checkout(request, subscription_id, credits, n, save_card == "yes")
        try:
            payment = await keelie.top_up(subscription_id, credits, save_card == "yes", key)
        except KeelieError as error:
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info("top-up %s started for %s: %s credits", n, subscription_id, credits)
        return checkout(request, subscription_id, payment, kind="top-up", n=n, plan=plan)

    async def stripe_checkout(
        request: Request, subscription_id: str, credits: int, n: int, save_card: bool
    ) -> Response:
        """Send the Consumer to Stripe's own page for the pack. Stripe sends them back to the
        return page, which waits for Keelie to add the credits, or to the packs if they go back.
        """
        return_path = f"/subscriptions/{subscription_id}/return?" + urlencode(
            {"kind": "top-up", "n": str(n)}
        )
        # Its own key: on Keelie, the same key on another call is another request.
        key = action_key(key_namespace, "checkout", subscription_id, str(n), str(credits))
        try:
            page = await keelie.check_out_top_up(
                subscription_id,
                credits,
                save_card,
                success_url=f"{site_url}{return_path}",
                cancel_url=f"{site_url}/subscriptions/{subscription_id}/top-up",
                key=key,
            )
        except KeelieError as error:
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info("checkout %s started for %s: %s credits", n, subscription_id, credits)
        # No page: this click's payment is done already, so show where it stands.
        return RedirectResponse(page.url or return_path, status_code=303)

    async def stripe_checkout_pay(request: Request, subscription_id: str, month: str) -> Response:
        """Send the Consumer to Stripe's own page for the month's fee. Keelie keeps one payable
        page a month, so a second click, or a click after the card form, cannot pay twice."""
        return_path = f"/subscriptions/{subscription_id}/return?kind=pay"
        key = action_key(
            key_namespace, "check-out-pay", subscription_id, month, settings.terms_version
        )
        try:
            page = await keelie.check_out_pay(
                subscription_id,
                settings.terms_version,
                success_url=f"{site_url}{return_path}",
                cancel_url=f"{site_url}/subscriptions/{subscription_id}/pay",
                key=key,
            )
        except KeelieError as error:
            if error.code == "nothing-to-pay":
                return RedirectResponse(f"/subscriptions/{subscription_id}", status_code=303)
            if error.code == "payments-not-ready":
                return payments_paused(request, error)
            raise
        log.info("checkout of the fee started for %s: free=%s", subscription_id, page.free)
        # No page: the month is free, or paid already, so show where it stands.
        return RedirectResponse(page.url or return_path, status_code=303)

    def checkout(
        request: Request,
        subscription_id: str,
        payment: Payment,
        kind: str,
        n: int | None,
        plan: Plan,
    ) -> Response:
        """The Stripe.js page. The browser gets the publishable key, the account and the client
        secret of this one payment. Nothing else."""
        query = {"kind": kind} if n is None else {"kind": kind, "n": str(n)}
        if kind == "upgrade":
            # The return page waits for this plan: the upgrade's sign that it is paid.
            query["plan"] = plan.id
        response = page(
            request,
            "checkout.html",
            plan=plan,
            kind=kind,
            subscription_id=subscription_id,
            stripe={
                "publishable_key": payment.publishable_key,
                "stripe_account": payment.stripe_account,
                "client_secret": payment.client_secret,
            },
            amount=display.money(payment.amount_minor, payment.currency),
            credits=payment.credits,
            return_url=f"{site_url}/subscriptions/{subscription_id}/return?{urlencode(query)}",
            return_path=f"/subscriptions/{subscription_id}/return?{urlencode(query)}",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/subscriptions/{subscription_id}/return", response_class=HTMLResponse)
    async def payment_return(
        request: Request,
        subscription_id: str,
        kind: str = "pay",
        n: int | None = None,
        plan: str | None = None,
    ) -> Response:
        user = current_user(request)
        owned(user, subscription_id)
        query = {"kind": kind} if n is None else {"kind": kind, "n": str(n)}
        if plan is not None:
            query["plan"] = plan
        if "payment_intent_client_secret" in request.query_params:
            # Stripe puts the client secret in the return URL. Drop it from the address bar at once.
            return RedirectResponse(
                f"/subscriptions/{subscription_id}/return?{urlencode(query)}", status_code=303
            )
        state_url = f"/subscriptions/{subscription_id}/state?{urlencode(query)}"
        return page(
            request, "return.html", subscription_id=subscription_id, state_url=state_url, kind=kind
        )

    @app.get("/subscriptions/{subscription_id}/state")
    async def payment_state(
        request: Request, subscription_id: str, kind: str = "pay", n: int | None = None
    ) -> Response:
        """What the return page polls: our server reads Keelie, the browser reads us."""
        user = current_user(request)
        link = owned(user, subscription_id)
        subscription = await keelie.get_subscription(subscription_id)
        done = subscription.status == "active"
        note = ""
        if kind == "pay" and done:
            # A first month holds the share of the days left in it, so fewer credits than the plan
            # says. Without a reason next to it, the balance looks like a mistake.
            full = (await keelie.get_plan(link.plan_id)).pricing.credits_per_period
            if Decimal(subscription.credit_balance) < full:
                note = (
                    "Your first month holds the share of the days left in it. "
                    f"On the 1st you get the full {display.credits_text(full)}."
                )
        if kind == "card":
            done = subscription.auto_reload_card_saved
        if kind == "upgrade":
            done = subscription.plan_id == request.query_params.get("plan")
        if kind == "top-up" and n is not None:
            started = db.top_up(subscription_id, n)
            done = started is not None and Decimal(subscription.credit_balance) > Decimal(
                started.balance_before
            )
        return JSONResponse(
            {
                "done": done,
                "status": subscription.status,
                "balance": display.credits_text(subscription.credit_balance),
                "note": note,
            }
        )

    if settings.demo:

        @app.post("/demo/subscriptions/{subscription_id}/confirm-payment")
        async def demo_confirm_payment(
            request: Request, subscription_id: str, csrf: str = Form(), return_path: str = Form()
        ) -> Response:
            """Demo mode only: plays Stripe and its webhook, then goes where Stripe would."""
            check_csrf(request, csrf)
            user = current_user(request)
            owned(user, subscription_id)
            if not return_path.startswith(f"/subscriptions/{subscription_id}/return?"):
                raise NotYours
            if isinstance(keelie, DemoKeelie):
                keelie.confirm_payment(subscription_id)
            return RedirectResponse(return_path, status_code=303)

        @app.get("/demo/checkout/{session_id}", response_class=HTMLResponse)
        async def demo_stripe_checkout(request: Request, session_id: str) -> Response:
            """Demo mode only: plays Stripe's Checkout page."""
            user = current_user(request)
            if not isinstance(keelie, DemoKeelie) or session_id not in keelie.checkouts:
                raise NotYours
            demo = keelie.checkouts[session_id]
            link = owned(user, demo.subscription_id)
            return page(
                request,
                "checkout.html",
                plan=await keelie.get_plan(demo.plan_id or link.plan_id),
                kind=demo.kind,
                subscription_id=demo.subscription_id,
                stripe=None,
                amount=display.money(demo.amount_minor, demo.currency),
                credits=demo.credits,
                return_url=demo.success_url,
                return_path=demo.success_url.removeprefix(site_url),
            )

    # The credential page (prompt 05).

    @app.get("/subscriptions/{subscription_id}/credentials", response_class=HTMLResponse)
    async def credentials_page(request: Request, subscription_id: str) -> Response:
        if not settings.credentials_page:
            raise NotYours
        user, subscription, plan = await account_area(request, subscription_id)
        credentials = [
            await keelie.get_credential(link.id)
            for link in db.credentials(user.id, subscription_id)
        ]
        return page(
            request,
            "credentials.html",
            tab="credentials",
            subscription=subscription,
            plan=plan,
            credentials=credentials,
            n=db.credential_count(subscription_id),
            token=await keelie.token_info(org_id, product_id),
        )

    @app.post("/subscriptions/{subscription_id}/credentials")
    async def create_credential(
        request: Request, subscription_id: str, csrf: str = Form(), n: int = Form()
    ) -> Response:
        if not settings.credentials_page:
            raise NotYours
        check_csrf(request, csrf)
        user = current_user(request)
        owned(user, subscription_id)
        subscription = await keelie.get_subscription(subscription_id)
        if subscription.status != "active":
            return RedirectResponse(f"/subscriptions/{subscription_id}", status_code=303)
        if n < 0 or n > db.credential_count(subscription_id):
            raise NotYours
        # The nth credential of this subscription: a double click sends the same n.
        key = action_key(key_namespace, "credential", subscription_id, str(n))
        created, replayed = await keelie.create_credential(subscription_id, key)
        db.add_credential(created.id, user.id, subscription_id, created.client_id)
        log.info("credential %s for %s (replayed=%s)", created.id, subscription_id, replayed)
        response = page(
            request,
            "credential_created.html",
            subscription=subscription,
            created=created,
            # The secret goes into this one response and nowhere else.
            secret=created.credential.client_secret if created.credential else None,
            token=await keelie.token_info(org_id, product_id),
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/credentials/{credential_id}/revoke")
    async def revoke_credential(
        request: Request, credential_id: str, csrf: str = Form()
    ) -> Response:
        check_csrf(request, csrf)
        user = current_user(request)
        link = db.owned_credential(user.id, credential_id)
        if link is None:
            raise NotYours
        try:
            await keelie.revoke_credential(credential_id)
        except KeelieError as error:
            # Revoked already: the outcome the Consumer wanted.
            if error.code != "entity-conflict":
                raise
        return RedirectResponse(
            f"/subscriptions/{link.subscription_id}/credentials", status_code=303
        )

    # Your own pages, last, so none of them can take an address the site needs.

    def add_page(name: str) -> None:
        async def own_page(request: Request) -> Response:
            return page(request, f"pages/{name}.html")

        app.add_api_route(f"/{name}", own_page, response_class=HTMLResponse, name=f"page-{name}")

    for path in sorted((site_dir / "templates" / "pages").glob("*.html")) if site_dir else []:
        add_page(path.stem)

    # Your documentation, from the Markdown in `docs/`. Each page is there as Markdown too, for agents.

    def add_docs(docs: Docs) -> None:
        index = docs.search_index()
        listing = docs.llms_txt(settings.site_name, site_url)
        by_file = {each.file: each for each in docs.pages}

        def markdown(each: Page) -> Response:
            # The same text as the page, so search engines are told which of the two to list. Not
            # `noindex`: the web tool of some agents opens only pages that a search index holds.
            page_url = f"{site_url}{each.url}"
            return Response(
                each.markdown,
                media_type="text/markdown",
                headers={"Link": f'<{page_url}>; rel="canonical"'},
            )

        async def docs_page(request: Request, path: str = "") -> Response:
            if path.endswith(".md") and path in by_file:
                return markdown(by_file[path])
            # An index page's address with ".md": the links in the file are relative to its own folder.
            if (
                path.endswith(".md")
                and (index_file := path.removesuffix(".md") + "/index.md") in by_file
            ):
                return RedirectResponse(f"/docs/{index_file}", status_code=301)
            place = docs.places.get(f"/docs/{path}" if path else "/docs")
            if place is None:
                raise NotYours
            return page(request, "docs.html", docs=docs, place=place)

        async def docs_search() -> Response:
            return Response(index, media_type="application/json")

        async def docs_listing() -> Response:
            return Response(listing, media_type="text/markdown")

        app.add_api_route("/docs/search.json", docs_search, name="docs-search")
        app.add_api_route("/docs/llms.txt", docs_listing, name="docs-llms")
        app.add_api_route("/docs", docs_page, response_class=HTMLResponse, name="docs")
        app.add_api_route(
            "/docs/{path:path}", docs_page, response_class=HTMLResponse, name="docs-page"
        )

    if docs:
        add_docs(docs)

    # A page for agents: `templates/pages/index.md` is served as it is, at /index.md. Search indexes
    # may keep it: the web tool of some agents, Codex's too, opens only pages that are in one.

    def add_markdown(path: Path) -> None:
        text = path.read_text(encoding="utf-8")

        async def own_markdown() -> Response:
            return Response(text, media_type="text/markdown")

        app.add_api_route(f"/{path.name}", own_markdown, name=f"markdown-{path.stem}")

    for path in sorted((site_dir / "templates" / "pages").glob("*.md")) if site_dir else []:
        add_markdown(path)

    # For search engines: the pages that anyone can open. A page of your own that says `noindex`
    # is left out.

    listed = ["/", "/terms"]
    for path in sorted((site_dir / "templates" / "pages").glob("*.html")) if site_dir else []:
        if "noindex" not in path.read_text(encoding="utf-8"):
            listed.append(f"/{path.stem}")
    listed += [each.url for each in docs.pages] if docs else []
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(
            f"  <url><loc>{escape(site_url + quote(each))}</loc></url>\n"
            for each in dict.fromkeys(listed)
        )
        + "</urlset>\n"
    )

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap_xml() -> Response:
        return Response(sitemap, media_type="application/xml")

    # For agents: what this domain offers, as an AI Catalog. Some look at one address, some at the
    # other, so both have the same file.

    catalog = read_catalog(site_dir) if site_dir else None
    if catalog:

        async def ai_catalog() -> Response:
            return Response(
                catalog,
                media_type="application/ai-catalog+json",
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "public, max-age=300",
                },
            )

        for address in ("ai-catalog.json", "ard.json"):
            app.add_api_route(f"/.well-known/{address}", ai_catalog, name=address)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> Response:
        # `/auth/` only starts a sign-in. Every other private page sends a visitor there.
        lines = ["User-agent: *", "Disallow: /auth/", "", f"Sitemap: {site_url}/sitemap.xml"]
        if catalog:
            lines.append(f"Agentmap: {site_url}/.well-known/ard.json")
        return PlainTextResponse("\n".join(lines) + "\n")

    return app


def read_catalog(site_dir: Path) -> str | None:
    """Your AI Catalog, `ai-catalog.json`, or None. A broken file stops the start."""
    path = site_dir / "ai-catalog.json"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    try:
        entries = json.loads(text)["entries"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{path} is not an AI Catalog: it needs JSON with `entries`") from error
    if not isinstance(entries, list):
        raise ValueError(f"{path} is not an AI Catalog: `entries` is not a list")
    return text


def next_month() -> str:
    now = datetime.now(UTC)
    return f"{now.year + 1}-01" if now.month == 12 else f"{now.year}-{now.month + 1:02d}"


def next_credits(subscription: Subscription, plan: Plan) -> int | None:
    """What the plan gives on the 1st of next month. None when it gives none, or when the
    subscription ends, changes or waits for a payment before that."""
    if (
        subscription.status != "active"
        or subscription.cancel_at_period_end
        or subscription.pending_plan_id
    ):
        return None
    return plan.pricing.credits_per_period or None


def daily_use(entries: list[LedgerEntry], days: int = 30) -> list[dict[str, object]]:
    """Credits used on each of the last `days` UTC days, oldest first, for the bar chart."""
    today = datetime.now(UTC).date()
    used: dict[str, Decimal] = {}
    for entry in entries:
        if entry.entry_type == "burn":
            day = entry.created_at[:10]
            used[day] = used.get(day, Decimal(0)) - Decimal(entry.amount)
    rows: list[dict[str, object]] = []
    top = max(used.values(), default=Decimal(0))
    for back in range(days - 1, -1, -1):
        day = (today - timedelta(days=back)).isoformat()
        amount = used.get(day, Decimal(0))
        share = int(amount * 100 / top) if top > 0 else 0
        rows.append({"day": day, "credits": amount, "share": max(share, 2 if amount else 0)})
    return rows


def activity(entries: list[LedgerEntry], limit: int = 60) -> list[dict[str, object]]:
    """The ledger, newest first, with each day's use on one line rather than one per call."""
    rows: list[dict[str, object]] = []
    for entry in reversed(entries):
        if entry.entry_type == "burn":
            day = entry.created_at[:10]
            last = rows[-1] if rows else None
            if last and last["type"] == "burn" and last["day"] == day:
                last["amount"] = Decimal(str(last["amount"])) + Decimal(entry.amount)
                last["calls"] = int(str(last["calls"])) + 1
                continue
            rows.append(
                {
                    "type": "burn",
                    "day": day,
                    "amount": Decimal(entry.amount),
                    "calls": 1,
                    "balance_after": entry.balance_after,
                    "created_at": entry.created_at,
                }
            )
        else:
            rows.append(
                {
                    "type": entry.entry_type,
                    "auto": entry.auto_top_up,
                    "day": entry.created_at[:10],
                    "amount": Decimal(entry.amount),
                    "calls": 0,
                    "balance_after": entry.balance_after,
                    "created_at": entry.created_at,
                }
            )
        if len(rows) >= limit:
            break
    return rows
