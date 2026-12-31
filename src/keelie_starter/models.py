"""What the site reads from Keelie. Only the fields it uses; Keelie may send more.

The reference for every field is Keelie's contract, `openapi/keelie.json`. Money is an integer of
minor units. Credits are decimal strings. Neither is ever a float.
"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

SubscriptionStatus = Literal["pending", "active", "past_due", "suspended", "canceled"]


class KeelieModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class CreditPack(KeelieModel):
    credits: int
    price: int


class AutoReloadSuggestion(KeelieModel):
    """The level and the pack that the plan suggests for the automatic top-up."""

    default_threshold: int
    default_pack: int


class Pricing(KeelieModel):
    fee: int
    credits_per_period: int
    period: str = "month"
    credit_packs: list[CreditPack] = []
    # Whether the plan's unused credits stay into the next month.
    credit_rollover: bool = False
    auto_reload: AutoReloadSuggestion | None = None


class PlanScope(KeelieModel):
    scope: str


class Plan(KeelieModel):
    id: str
    product_id: str
    name: str
    status: str
    currency: str
    pricing: Pricing
    scopes: list[PlanScope] = []
    # The same for every version of a plan. A new price is a new version, with an id of its own.
    plan_family_id: str | None = None

    @property
    def family(self) -> str:
        return self.plan_family_id or self.id


class PlanPage(KeelieModel):
    items: list[Plan]
    next_cursor: str | None = None


class Product(KeelieModel):
    id: str
    name: str
    resource: str | None = None


class Org(KeelieModel):
    id: str
    name: str
    issuer: str


class SubjectSubscription(KeelieModel):
    id: str
    plan_id: str
    status: SubscriptionStatus


class Agent(KeelieModel):
    """An agent that a person connected, by the name it gives itself."""

    id: str
    name: str
    connected_at: str


class AgentPage(KeelieModel):
    items: list[Agent]


class Subject(KeelieModel):
    id: str
    display_name: str
    external_ref: str | None = None
    subscriptions: list[SubjectSubscription] = []


class SubjectPage(KeelieModel):
    items: list[Subject]
    next_cursor: str | None = None


AutoReloadState = Literal["ok", "pending", "failed", "action_required"]
LedgerEntryType = Literal["grant", "expiry", "topup", "burn", "adjustment", "refund"]


class AutoReloadSettings(KeelieModel):
    threshold: int
    pack: int
    # The most credits Keelie buys by itself in a UTC month. Only the automatic top-ups count,
    # and the usage limit (`spend_cap`) does not bound them. None from a Keelie that has none.
    monthly_limit: int | None = None


class PlanNotice(KeelieModel):
    """A new price that the Provider announced. The plan is the subscription's `pending_plan_id`."""

    # The first month on the new plan, YYYY-MM in UTC.
    month: str
    # True when the subscription ends as `month` starts, unless the customer accepts first.
    acceptance_required: bool
    accepted_at: str | None = None


class Subscription(KeelieModel):
    id: str
    subject_id: str
    plan_id: str
    status: SubscriptionStatus
    credit_balance: str
    scopes: list[str] = []
    # The last month whose fee is paid, YYYY-MM in UTC. None on a plan with no fee.
    paid_period: str | None = None
    # The plan it moves to: at the start of next month, or in the month of `plan_notice`.
    pending_plan_id: str | None = None
    # Set when the Provider announced the move. None when the customer asked for it.
    plan_notice: PlanNotice | None = None
    # True after `:cancel`: it ends at the end of this month.
    cancel_at_period_end: bool = False
    # Credits used this UTC month, and the Consumer's own usage limit (None: no limit).
    spent_this_month: str = "0"
    spend_cap: str | None = None
    spend_alert_percent: int = 80
    spend_alert_reached: bool = False
    # Used `spend_alert_percent` of the credits, or none are left. False from a Keelie without it.
    credits_alert_reached: bool = False
    auto_reload: AutoReloadSettings | None = None
    auto_reload_state: AutoReloadState = "ok"
    auto_reload_card_saved: bool = False
    # Why the automatic top-up buys nothing this month, though it is on. None: it can buy.
    auto_reload_paused: str | None = None
    created_at: str | None = None

    @property
    def limit_percent(self) -> Decimal:
        """How much of the usage limit is used. Above 100 when calls ran past it."""
        if self.spend_cap is None:
            return Decimal(0)
        cap = Decimal(self.spend_cap)
        return Decimal(self.spent_this_month) * 100 / cap if cap else Decimal(100)

    @property
    def limit_reached(self) -> bool:
        """No token and no call until next month, or a higher limit. More credits do not help."""
        return self.spend_cap is not None and Decimal(self.spent_this_month) >= Decimal(
            self.spend_cap
        )

    @property
    def out_of_credits(self) -> bool:
        return self.credits_alert_reached and Decimal(self.credit_balance) <= 0


class LedgerEntry(KeelieModel):
    """One change to a balance. The ledger explains every credit, oldest first."""

    id: str
    entry_type: LedgerEntryType
    amount: str
    balance_after: str
    stripe_ref: str | None = None
    # True on a top-up that Keelie's automatic top-up bought, not the user.
    auto_top_up: bool = False
    created_at: str


class LedgerPage(KeelieModel):
    items: list[LedgerEntry]
    next_cursor: str | None = None


class UsageCounter(KeelieModel):
    """The use of one credential in one month."""

    credential_id: str
    client_id: str
    subscription_id: str
    period: str
    unit: str
    count: str
    cost_accrued: str


class UsageCounterPage(KeelieModel):
    items: list[UsageCounter]
    next_cursor: str | None = None


class Credential(KeelieModel):
    id: str
    client_id: str
    subscription_id: str
    status: str
    created_at: str
    revoked_at: str | None = None
    # After a revoke, tokens made before it still work until this time.
    tokens_expire_by: str | None = None


class IssuedCredential(KeelieModel):
    client_id: str
    # Shown to the Consumer once, in one response. Never stored, never logged.
    client_secret: str


class CredentialCreated(Credential):
    credential: IssuedCredential | None = None


class Payment(KeelieModel):
    """The answer of `:pay` (SubscriptionPaymentRead), `:top-up` (TopUpRead) or `:upgrade`
    (SubscriptionUpgradeRead)."""

    amount_minor: int
    currency: str
    credits: int
    publishable_key: str
    free: bool = False
    period: str | None = None
    stripe_account: str | None = None
    # Stripe's client secret for this payment. It goes to the browser for Stripe.js only.
    client_secret: str | None = None


class CheckoutPage(KeelieModel):
    """The answer of `:check-out-top-up` (CheckoutTopUpRead), `:check-out-pay`
    (SubscriptionCheckoutRead), `:check-out-upgrade` (SubscriptionCheckoutUpgradeRead) or
    `:check-out-card` (CheckoutCardRead): a pack, the month's fee, an upgrade or a card on
    Stripe's own page."""

    # None when the month is free: there is no page to pay on.
    checkout_session_id: str | None = None
    # Stripe's page. None once the session is complete or expired, or when the month is free.
    url: str | None = None
    status: str | None = None
    # None on a card page: saving a card adds no credits.
    credits: int = 0
    free: bool = False


class TokenInfo(KeelieModel):
    """Where a Consumer's credential mints, and the audience its tokens carry."""

    issuer: str
    token_endpoint: str
    resource: str
