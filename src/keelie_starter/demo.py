"""A stand-in for Keelie, in memory, for `KEELIE_MODE=demo` and for the tests.

It answers like Keelie on the paths this site uses: the same models, the same problem codes, and
an Idempotency-Key that does the work once. It is not Keelie. It mints no token, takes no payment
and forgets everything when the process stops. A button on the checkout page plays Stripe.
"""

import calendar
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from keelie_starter.keelie import Json, KeelieError
from keelie_starter.models import (
    Agent,
    AutoReloadSettings,
    AutoReloadState,
    CheckoutPage,
    Credential,
    CredentialCreated,
    CreditPack,
    IssuedCredential,
    LedgerEntry,
    LedgerEntryType,
    Payment,
    Plan,
    PlanNotice,
    PlanScope,
    Pricing,
    Subject,
    SubjectSubscription,
    Subscription,
    SubscriptionStatus,
    TokenInfo,
    UsageCounter,
)

DEMO_PRODUCT_ID = "00000000-0000-7000-8000-00000000da11"
DEMO_ORG_ID = "00000000-0000-7000-8000-0000000000de"


def demo_plans() -> list[Plan]:
    """Three plans, one of each shape a Provider sells: free, a monthly fee, and packs only."""

    def plan(n: int, name: str, pricing: Pricing) -> Plan:
        return Plan(
            id=f"00000000-0000-7000-8000-00000000010{n}",
            product_id=DEMO_PRODUCT_ID,
            name=name,
            status="published",
            currency="usd",
            pricing=pricing,
            scopes=[PlanScope(scope="sun:read")],
        )

    return [
        plan(1, "Free", Pricing(fee=0, credits_per_period=1_000)),
        plan(
            2,
            "Pro",
            Pricing(
                fee=900,
                credits_per_period=100_000,
                credit_packs=[CreditPack(credits=50_000, price=500)],
            ),
        ),
        plan(
            3,
            "Pay as you go",
            Pricing(
                fee=0,
                credits_per_period=0,
                credit_packs=[
                    CreditPack(credits=10_000, price=200),
                    CreditPack(credits=100_000, price=1_500),
                ],
            ),
        ),
    ]


def own_plans(named: list[tuple[str, Pricing]], currency: str) -> list[Plan]:
    """The plans of `DEMO_PLANS`, published."""
    return [
        Plan(
            id=f"00000000-0000-7000-8000-0000000002{n:02d}",
            product_id=DEMO_PRODUCT_ID,
            name=name,
            status="published",
            currency=currency,
            pricing=pricing,
        )
        for n, (name, pricing) in enumerate(named, start=1)
    ]


@dataclass
class _Sub:
    id: str
    subject_id: str
    plan_id: str
    status: SubscriptionStatus
    balance: Decimal
    scopes: list[str]
    paid_period: str | None = None
    pending_plan_id: str | None = None
    plan_notice: PlanNotice | None = None
    cancel_at_period_end: bool = False
    spent: Decimal = Decimal(0)
    spend_cap: Decimal | None = None
    spend_alert_percent: int = 80
    auto_reload: AutoReloadSettings | None = None
    card_saved: bool = False
    # Why keelie's automatic top-up buys nothing now (`auto_reload_paused`). The demo never sets
    # it by itself: a test sets it to see the page.
    paused: str | None = None
    # How the last automatic charge went. The demo never sets it; a test can.
    auto_reload_state: AutoReloadState = "ok"
    created_at: str = field(default_factory=lambda: _now())
    ledger: list[LedgerEntry] = field(default_factory=list)


def rest_of_month(amount: int, now: datetime) -> int:
    """Keelie's share of a whole month for the days left, today included, rounded down."""
    days = calendar.monthrange(now.year, now.month)[1]
    return amount * (days - now.day + 1) // days


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _text(number: Decimal) -> str:
    return f"{number.normalize():f}"


@dataclass
class _Cred:
    id: str
    client_id: str
    subscription_id: str
    created_at: str
    revoked_at: str | None = None


@dataclass
class _Pending:
    kind: str
    credits: int
    save_card: bool = False
    # The plan an upgrade moves to.
    plan_id: str | None = None


@dataclass
class DemoCheckout:
    """A pack or a month's fee on the stand-in for Stripe's page: what it charges, and where it
    goes after."""

    subscription_id: str
    credits: int
    amount_minor: int
    currency: str
    success_url: str
    cancel_url: str
    complete: bool = False
    kind: str = "top-up"
    # The plan an upgrade moves to.
    plan_id: str | None = None


@dataclass
class DemoKeelie:
    """Implements `KeelieApi`. Every id it makes is a fresh UUID."""

    api_url: str = "https://daylight.example.com/v1"
    plans: dict[str, Plan] = field(default_factory=lambda: {p.id: p for p in demo_plans()})
    subjects: dict[str, Subject] = field(default_factory=dict)
    # The agents connected as each subject. The demo has no login for an agent, so none ever comes.
    agents: dict[str, list[Agent]] = field(default_factory=dict)
    subscriptions: dict[str, _Sub] = field(default_factory=dict)
    credentials: dict[str, _Cred] = field(default_factory=dict)
    # The answer each Idempotency-Key got the first time, so a retry gets it again.
    _subject_replies: dict[str, Subject] = field(default_factory=dict)
    _id_replies: dict[str, str] = field(default_factory=dict)
    _payment_replies: dict[str, Payment] = field(default_factory=dict)
    _pending: dict[str, _Pending] = field(default_factory=dict)
    # Each stand-in Checkout page, by its session id, and the session each key made.
    checkouts: dict[str, DemoCheckout] = field(default_factory=dict)
    _checkout_replies: dict[str, str] = field(default_factory=dict)

    async def aclose(self) -> None:
        return None

    @staticmethod
    def _id() -> str:
        return str(uuid.uuid4())

    def _sub(self, subscription_id: str) -> _Sub:
        sub = self.subscriptions.get(subscription_id)
        if sub is None:
            raise KeelieError(404, "entity-not-found", "No such subscription.", None)
        return sub

    def _read(self, sub: _Sub) -> Subscription:
        limit = sub.spend_cap
        reached = limit is not None and (
            limit == 0 or sub.spent * 100 >= limit * sub.spend_alert_percent
        )
        # The credits after the last grant or top-up. A top-up that works by itself comes before zero.
        had = next(
            (Decimal(e.balance_after) for e in reversed(sub.ledger) if e.entry_type != "burn"),
            Decimal(0),
        )
        left = Decimal(0)
        if sub.auto_reload is None or not sub.card_saved or sub.paused:
            left = had * (100 - sub.spend_alert_percent) / 100
        return Subscription(
            id=sub.id,
            subject_id=sub.subject_id,
            plan_id=sub.plan_id,
            status=sub.status,
            credit_balance=_text(sub.balance),
            scopes=sub.scopes,
            paid_period=sub.paid_period,
            pending_plan_id=sub.pending_plan_id,
            plan_notice=sub.plan_notice,
            cancel_at_period_end=sub.cancel_at_period_end,
            spent_this_month=_text(sub.spent),
            spend_cap=None if sub.spend_cap is None else _text(sub.spend_cap),
            spend_alert_percent=sub.spend_alert_percent,
            spend_alert_reached=reached,
            credits_alert_reached=sub.balance <= left,
            auto_reload=sub.auto_reload,
            auto_reload_state=sub.auto_reload_state,
            auto_reload_card_saved=sub.card_saved,
            auto_reload_paused=sub.paused if sub.auto_reload else None,
            created_at=sub.created_at,
        )

    def _move(
        self,
        sub: _Sub,
        entry_type: LedgerEntryType,
        amount: Decimal,
        stripe_ref: str | None,
        *,
        auto_top_up: bool = False,
    ) -> None:
        sub.balance += amount
        sub.ledger.append(
            LedgerEntry(
                id=self._id(),
                entry_type=entry_type,
                amount=_text(amount),
                balance_after=_text(sub.balance),
                stripe_ref=stripe_ref,
                auto_top_up=auto_top_up,
                created_at=_now(),
            )
        )

    def auto_top_up(self, subscription_id: str, credits: int) -> None:
        """What Keelie's automatic top-up does once its payment succeeds. Tests only: the demo
        runs no worker."""
        sub = self._sub(subscription_id)
        self._move(sub, "topup", Decimal(credits), f"pi_demo_{self._id()}", auto_top_up=True)

    def use(self, subscription_id: str, credits: int) -> None:
        """What the SDK's usage report does to Keelie. Demo mode and the tests only."""
        sub = self._sub(subscription_id)
        sub.spent += credits
        self._move(sub, "burn", Decimal(-credits), None)

    async def create_subject(self, display_name: str, external_ref: str, key: str) -> Subject:
        if (seen := self._subject_replies.get(key)) is not None:
            return seen
        if await self.find_subject(external_ref) is not None:
            raise KeelieError(
                409,
                "entity-conflict",
                "Another Consumer of this Provider has this external_ref.",
                None,
            )
        subject = Subject(id=self._id(), display_name=display_name, external_ref=external_ref)
        self.subjects[subject.id] = subject
        self._subject_replies[key] = subject
        return subject

    async def get_subject(self, subject_id: str) -> Subject:
        subject = self.subjects.get(subject_id)
        if subject is None:
            raise KeelieError(404, "entity-not-found", "No such subject.", None)
        mine = [
            SubjectSubscription(id=s.id, plan_id=s.plan_id, status=s.status)
            for s in self.subscriptions.values()
            if s.subject_id == subject_id
        ]
        return subject.model_copy(update={"subscriptions": mine})

    async def list_agents(self, subject_id: str) -> list[Agent]:
        return list(self.agents.get(subject_id, []))

    async def disconnect_agent(self, subject_id: str, agent_id: str) -> None:
        held = self.agents.get(subject_id, [])
        self.agents[subject_id] = [agent for agent in held if agent.id != agent_id]
        if len(self.agents[subject_id]) == len(held):
            raise KeelieError(404, "entity-not-found", "No such agent.", None)

    async def find_subject(self, external_ref: str) -> Subject | None:
        for subject in self.subjects.values():
            if subject.external_ref == external_ref:
                return await self.get_subject(subject.id)
        return None

    async def list_plans(self, product_id: str) -> list[Plan]:
        return [p for p in self.plans.values() if p.product_id == product_id]

    async def get_plan(self, plan_id: str) -> Plan:
        plan = self.plans.get(plan_id)
        if plan is None:
            raise KeelieError(404, "entity-not-found", "No such plan.", None)
        return plan

    async def create_subscription(self, subject_id: str, plan_id: str, key: str) -> Subscription:
        if (seen := self._id_replies.get(key)) is not None:
            return self._read(self._sub(seen))
        plan = await self.get_plan(plan_id)
        if plan.status != "published":
            raise KeelieError(409, "plan-not-published", "That plan is not on sale.", None)
        if any(
            s.subject_id == subject_id
            and s.status != "canceled"
            and self.plans[s.plan_id].family == plan.family
            for s in self.subscriptions.values()
        ):
            raise KeelieError(409, "entity-conflict", "Already subscribed to that plan.", None)
        status: SubscriptionStatus = "past_due" if plan.pricing.fee > 0 else "active"
        scopes = [s.scope for s in plan.scopes]
        sub = _Sub(self._id(), subject_id, plan_id, status, Decimal(0), scopes)
        if plan.pricing.fee == 0 and plan.pricing.credits_per_period:
            self._move(sub, "grant", Decimal(plan.pricing.credits_per_period), None)
        self.subscriptions[sub.id] = sub
        self._id_replies[key] = sub.id
        return self._read(sub)

    async def get_subscription(self, subscription_id: str) -> Subscription:
        return self._read(self._sub(subscription_id))

    def announce(self, subscription_id: str, plan_id: str, month: str, *, business: bool) -> None:
        """What a Provider does with `:announce-plan-change`. Not part of a site's API."""
        sub = self._sub(subscription_id)
        sub.pending_plan_id = plan_id
        sub.plan_notice = PlanNotice(month=month, acceptance_required=not business)

    async def accept_plan_change(self, subscription_id: str, consent_ref: str) -> Subscription:
        sub = self._sub(subscription_id)
        if sub.plan_notice is None:
            raise KeelieError(422, "plan-change-not-allowed", "No plan change waits.", None)
        if sub.plan_notice.accepted_at is None:
            sub.plan_notice = sub.plan_notice.model_copy(update={"accepted_at": _now()})
        return self._read(sub)

    async def change_plan(
        self, subscription_id: str, plan_id: str, consent_ref: str | None = None
    ) -> Subscription:
        sub = self._sub(subscription_id)
        if sub.status != "active":
            raise KeelieError(409, "subscription-not-active", "Only an active plan changes.", None)
        if plan_id == sub.plan_id:
            if sub.plan_notice is not None:
                raise KeelieError(
                    422, "plan-change-not-allowed", "The Provider announced this change.", None
                )
            sub.pending_plan_id = None
            return self._read(sub)
        now, new = await self.get_plan(sub.plan_id), await self.get_plan(plan_id)
        if (
            new.status != "published"
            or new.product_id != now.product_id
            or new.currency != now.currency
        ):
            raise KeelieError(422, "plan-change-not-allowed", "You can't move to that plan.", None)
        if any(
            s.subject_id == sub.subject_id and s.plan_id == plan_id and s.status != "canceled"
            for s in self.subscriptions.values()
        ):
            raise KeelieError(409, "entity-conflict", "You're on that plan already.", None)
        if new.pricing.fee > now.pricing.fee and consent_ref is None:
            raise KeelieError(422, "plan-change-not-allowed", "Send `consent_ref`.", None)
        sub.pending_plan_id = plan_id
        sub.plan_notice = None
        return self._read(sub)

    async def cancel(self, subscription_id: str) -> Subscription:
        sub = self._sub(subscription_id)
        if sub.status == "active":
            sub.cancel_at_period_end = True
        else:
            sub.status = "canceled"
        return self._read(sub)

    async def update_subscription(self, subscription_id: str, patch: Json) -> Subscription:
        sub = self._sub(subscription_id)
        if "spend_cap" in patch:
            cap = patch["spend_cap"]
            sub.spend_cap = None if cap is None else Decimal(str(cap))
        if "spend_alert_percent" in patch:
            sub.spend_alert_percent = int(str(patch["spend_alert_percent"]))
        if "auto_reload" in patch:
            wanted = patch["auto_reload"]
            if wanted is None:
                sub.auto_reload = None
            else:
                settings = AutoReloadSettings.model_validate(wanted)
                plan = await self.get_plan(sub.plan_id)
                if settings.pack not in {p.credits for p in plan.pricing.credit_packs}:
                    raise KeelieError(422, "pack-not-sold", "The plan sells no such pack.", None)
                # As Keelie: no `monthly_limit` takes the usage limit, and a pack must fit.
                limit = settings.monthly_limit
                if limit is None and sub.spend_cap is not None:
                    limit = int(sub.spend_cap)
                if not sub.card_saved or limit is None or settings.pack > limit:
                    raise KeelieError(
                        409,
                        "auto-reload-not-ready",
                        "Save a card, and send a monthly limit with room for one pack.",
                        None,
                    )
                sub.auto_reload = settings.model_copy(update={"monthly_limit": limit})
        return self._read(sub)

    async def ledger(self, subscription_id: str) -> list[LedgerEntry]:
        return list(self._sub(subscription_id).ledger)

    async def usage_counters(self, subscription_id: str, period: str) -> list[UsageCounter]:
        sub = self._sub(subscription_id)
        if not sub.spent:
            return []
        mine = [c for c in self.credentials.values() if c.subscription_id == subscription_id]
        if not mine:
            return []
        # The demo puts all use on the first credential.
        first = mine[0]
        return [
            UsageCounter(
                credential_id=first.id,
                client_id=first.client_id,
                subscription_id=subscription_id,
                period=period,
                unit="request",
                count=_text(sub.spent),
                cost_accrued=_text(sub.spent),
            )
        ]

    def _payment(self, plan: Plan, amount: int, credits: int, *, free: bool = False) -> Payment:
        return Payment(
            amount_minor=amount,
            currency=plan.currency,
            credits=credits,
            free=free,
            publishable_key="pk_demo",
            client_secret=None if free else f"demo_secret_{secrets.token_hex(8)}",
            period=datetime.now(UTC).strftime("%Y-%m"),
        )

    async def pay(self, subscription_id: str, consent_ref: str, key: str) -> Payment:
        if (seen := self._payment_replies.get(key)) is not None:
            return seen
        sub = self._sub(subscription_id)
        if sub.status != "past_due":
            raise KeelieError(409, "nothing-to-pay", "Nothing is due.", None)
        plan = await self.get_plan(sub.plan_id)
        credits = plan.pricing.credits_per_period
        payment = self._payment(plan, plan.pricing.fee, credits)
        self._pending[sub.id] = _Pending("pay", credits)
        self._payment_replies[key] = payment
        return payment

    async def top_up(
        self, subscription_id: str, credits: int, save_card: bool, key: str
    ) -> Payment:
        if (seen := self._payment_replies.get(key)) is not None:
            return seen
        sub = self._sub(subscription_id)
        plan = await self.get_plan(sub.plan_id)
        pack = next((p for p in plan.pricing.credit_packs if p.credits == credits), None)
        if pack is None:
            raise KeelieError(422, "validation-error", "That plan has no such pack.", None)
        payment = self._payment(plan, pack.price, credits)
        self._pending[sub.id] = _Pending("top-up", credits, save_card)
        self._payment_replies[key] = payment
        return payment

    async def check_out_top_up(
        self,
        subscription_id: str,
        credits: int,
        save_card: bool,
        success_url: str,
        cancel_url: str,
        key: str,
    ) -> CheckoutPage:
        session_id = self._checkout_replies.get(key)
        if session_id is None:
            sub = self._sub(subscription_id)
            plan = await self.get_plan(sub.plan_id)
            pack = next((p for p in plan.pricing.credit_packs if p.credits == credits), None)
            if pack is None:
                raise KeelieError(422, "pack-not-sold", "That plan has no such pack.", None)
            session_id = f"cs_demo_{secrets.token_hex(8)}"
            self.checkouts[session_id] = DemoCheckout(
                subscription_id=sub.id,
                credits=credits,
                amount_minor=pack.price,
                currency=plan.currency,
                success_url=success_url,
                cancel_url=cancel_url,
            )
            self._pending[sub.id] = _Pending("top-up", credits, save_card)
            self._checkout_replies[key] = session_id
        page = self.checkouts[session_id]
        return CheckoutPage(
            checkout_session_id=session_id,
            url=None if page.complete else f"/demo/checkout/{session_id}",
            status="complete" if page.complete else "open",
            credits=page.credits,
        )

    async def check_out_card(
        self, subscription_id: str, success_url: str, cancel_url: str, key: str
    ) -> CheckoutPage:
        session_id = self._checkout_replies.get(key)
        if session_id is None:
            sub = self._sub(subscription_id)
            if sub.status != "active":
                raise KeelieError(
                    409, "subscription-not-active", "Only an active plan saves a card.", None
                )
            plan = await self.get_plan(sub.plan_id)
            session_id = f"cs_demo_{secrets.token_hex(8)}"
            self.checkouts[session_id] = DemoCheckout(
                subscription_id=sub.id,
                credits=0,
                amount_minor=0,
                currency=plan.currency,
                success_url=success_url,
                cancel_url=cancel_url,
                kind="card",
            )
            self._pending[sub.id] = _Pending("card", 0, True)
            self._checkout_replies[key] = session_id
        page = self.checkouts[session_id]
        return CheckoutPage(
            checkout_session_id=session_id,
            url=None if page.complete else f"/demo/checkout/{session_id}",
            status="complete" if page.complete else "open",
        )

    async def check_out_pay(
        self,
        subscription_id: str,
        consent_ref: str,
        success_url: str,
        cancel_url: str,
        key: str,
    ) -> CheckoutPage:
        session_id = self._checkout_replies.get(key)
        if session_id is None:
            sub = self._sub(subscription_id)
            # One page a month: an open one is answered again, as Keelie does.
            session_id = next(
                (
                    sid
                    for sid, page in self.checkouts.items()
                    if page.subscription_id == sub.id and page.kind == "pay" and not page.complete
                ),
                None,
            )
            if session_id is None:
                if sub.status != "past_due":
                    raise KeelieError(409, "nothing-to-pay", "Nothing is due.", None)
                plan = await self.get_plan(sub.plan_id)
                session_id = f"cs_demo_{secrets.token_hex(8)}"
                self.checkouts[session_id] = DemoCheckout(
                    subscription_id=sub.id,
                    credits=plan.pricing.credits_per_period,
                    amount_minor=plan.pricing.fee,
                    currency=plan.currency,
                    success_url=success_url,
                    cancel_url=cancel_url,
                    kind="pay",
                )
                self._pending[sub.id] = _Pending("pay", plan.pricing.credits_per_period)
            self._checkout_replies[key] = session_id
        page = self.checkouts[session_id]
        return CheckoutPage(
            checkout_session_id=session_id,
            url=None if page.complete else f"/demo/checkout/{session_id}",
            status="complete" if page.complete else "open",
            credits=page.credits,
        )

    async def _upgrade_cost(self, sub: _Sub, plan_id: str) -> tuple[Plan, int, int]:
        """The checks of Keelie's `:upgrade`, and what it costs and adds now."""
        if sub.status != "active":
            raise KeelieError(409, "subscription-not-active", "Only an active plan upgrades.", None)
        now, new = await self.get_plan(sub.plan_id), await self.get_plan(plan_id)
        if (
            new.id == now.id
            or new.status != "published"
            or new.product_id != now.product_id
            or new.currency != now.currency
            or new.pricing.fee < now.pricing.fee
            # The same fee moves now only into a plan with no credits each period, as Keelie.
            or (new.pricing.fee == now.pricing.fee and new.pricing.credits_per_period > 0)
        ):
            raise KeelieError(
                422, "plan-change-not-allowed", "You can't upgrade to that plan.", None
            )
        today = datetime.now(UTC)
        amount = rest_of_month(new.pricing.fee - now.pricing.fee, today)
        gained = max(new.pricing.credits_per_period - now.pricing.credits_per_period, 0)
        return new, amount, rest_of_month(gained, today)

    async def upgrade(
        self, subscription_id: str, plan_id: str, consent_ref: str, key: str
    ) -> Payment:
        if (seen := self._payment_replies.get(key)) is not None:
            return seen
        sub = self._sub(subscription_id)
        new, amount, credits = await self._upgrade_cost(sub, plan_id)
        if amount == 0:
            # Nothing to pay: Keelie moves the plan at once, and saves no card.
            self._move_now(sub, plan_id, credits)
            payment = self._payment(new, 0, credits, free=True)
        else:
            payment = self._payment(new, amount, credits)
            self._pending[sub.id] = _Pending("upgrade", credits, plan_id=plan_id)
        self._payment_replies[key] = payment
        return payment

    def _move_now(self, sub: _Sub, plan_id: str, credits: int) -> None:
        sub.plan_id = plan_id
        sub.pending_plan_id = None
        if credits:
            self._move(sub, "grant", Decimal(credits), None)
        sub.paid_period = datetime.now(UTC).strftime("%Y-%m")

    async def check_out_upgrade(
        self,
        subscription_id: str,
        plan_id: str,
        consent_ref: str,
        success_url: str,
        cancel_url: str,
        key: str,
    ) -> CheckoutPage:
        session_id = self._checkout_replies.get(key)
        if session_id is None:
            sub = self._sub(subscription_id)
            new, amount, credits = await self._upgrade_cost(sub, plan_id)
            if amount == 0:
                # Nothing to pay: no page, and the plan moves at once.
                self._move_now(sub, plan_id, credits)
                return CheckoutPage(checkout_session_id=None, url=None, credits=credits)
            session_id = f"cs_demo_{secrets.token_hex(8)}"
            self.checkouts[session_id] = DemoCheckout(
                subscription_id=sub.id,
                credits=credits,
                amount_minor=amount,
                currency=new.currency,
                success_url=success_url,
                cancel_url=cancel_url,
                kind="upgrade",
                plan_id=plan_id,
            )
            self._pending[sub.id] = _Pending("upgrade", credits, plan_id=plan_id)
            self._checkout_replies[key] = session_id
        page = self.checkouts[session_id]
        return CheckoutPage(
            checkout_session_id=session_id,
            url=None if page.complete else f"/demo/checkout/{session_id}",
            status="complete" if page.complete else "open",
            credits=page.credits,
        )

    def confirm_payment(self, subscription_id: str) -> None:
        """What Stripe's webhook does to Keelie, in the real thing. Demo mode only."""
        pending = self._pending.pop(subscription_id, None)
        if pending is None:
            return
        sub = self._sub(subscription_id)
        stripe_ref = f"pi_demo_{secrets.token_hex(8)}"
        if pending.kind == "card":
            # A card saved for nothing: no payment, no credits.
            sub.card_saved = True
        elif pending.kind == "pay":
            self._move(sub, "grant", Decimal(pending.credits), None)
            sub.status = "active"
            sub.paid_period = datetime.now(UTC).strftime("%Y-%m")
        elif pending.kind == "upgrade" and pending.plan_id is not None:
            # Keelie moves the plan only once Stripe says the difference is paid.
            sub.plan_id = pending.plan_id
            sub.pending_plan_id = None
            self._move(sub, "grant", Decimal(pending.credits), None)
            sub.paid_period = datetime.now(UTC).strftime("%Y-%m")
            sub.card_saved = True
        else:
            self._move(sub, "topup", Decimal(pending.credits), stripe_ref)
            sub.card_saved = sub.card_saved or pending.save_card
        for page in self.checkouts.values():
            if page.subscription_id == subscription_id:
                page.complete = True

    async def create_credential(
        self, subscription_id: str, key: str
    ) -> tuple[CredentialCreated, bool]:
        if (seen := self._id_replies.get(key)) is not None:
            # Keelie replays the answer, but never the secret a second time.
            return self._created(self.credentials[seen], None), True
        sub = self._sub(subscription_id)
        cred = _Cred(
            id=self._id(),
            client_id=f"demo-{secrets.token_hex(6)}",
            subscription_id=sub.id,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self.credentials[cred.id] = cred
        self._id_replies[key] = cred.id
        secret = f"demo-secret-{secrets.token_urlsafe(24)}"
        return self._created(cred, secret), False

    def _created(self, cred: _Cred, secret: str | None) -> CredentialCreated:
        issued = (
            IssuedCredential(client_id=cred.client_id, client_secret=secret) if secret else None
        )
        return CredentialCreated(**self._credential(cred).model_dump(), credential=issued)

    @staticmethod
    def _credential(cred: _Cred) -> Credential:
        return Credential(
            id=cred.id,
            client_id=cred.client_id,
            subscription_id=cred.subscription_id,
            status="revoked" if cred.revoked_at else "active",
            created_at=cred.created_at,
            revoked_at=cred.revoked_at,
        )

    async def get_credential(self, credential_id: str) -> Credential:
        cred = self.credentials.get(credential_id)
        if cred is None:
            raise KeelieError(404, "entity-not-found", "No such credential.", None)
        return self._credential(cred)

    async def revoke_credential(self, credential_id: str) -> None:
        cred = self.credentials.get(credential_id)
        if cred is None:
            raise KeelieError(404, "entity-not-found", "No such credential.", None)
        if cred.revoked_at:
            raise KeelieError(409, "entity-conflict", "Already revoked.", None)
        cred.revoked_at = datetime.now(UTC).isoformat(timespec="seconds")

    async def token_info(self, org_id: str, product_id: str) -> TokenInfo:
        issuer = f"https://demo.keelie.example/realms/{DEMO_ORG_ID}"
        return TokenInfo(
            issuer=issuer,
            token_endpoint=f"{issuer}/protocol/openid-connect/token",
            resource=self.api_url,
        )
