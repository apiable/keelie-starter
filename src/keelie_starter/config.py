"""The site's settings. This is the only module that reads the environment.

In `demo` mode the site runs with no Keelie account: an in-memory stand-in plays Keelie, and a
button plays Stripe. In `live` mode it calls Keelie with the Provider's site credential, which
it reads here and nowhere else.
"""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from keelie_starter.models import Pricing

LIVE_REQUIRED = (
    "keelie_api",
    "keelie_token_url",
    "keelie_client_id",
    "keelie_org_id",
    "keelie_product_id",
)


class DemoPlan(BaseModel):
    name: str
    pricing: Pricing


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    keelie_mode: Literal["demo", "live"] = "demo"

    # Live mode only. The Provider's site credential (README, "Go live"). It can manage every
    # Consumer, so keep this server as locked down as your own admin tools. It signs in with one of
    # three: the path of its private key, the private key itself, for a host that gives secrets as
    # variables, or a client secret.
    keelie_api: str = ""
    keelie_token_url: str = ""
    keelie_client_id: str = ""
    keelie_private_key_file: str = ""
    keelie_private_key: SecretStr = SecretStr("")
    keelie_client_secret: SecretStr = SecretStr("")
    keelie_org_id: str = ""
    keelie_product_id: str = ""

    # The website itself.
    site_url: str = "http://127.0.0.1:8000"
    site_name: str = "Daylight API"
    site_tagline: str = "Sunrise, sunset and day length for any place on Earth, on any date."
    accent_color: str = Field("#b45309", pattern=r"^#[0-9a-fA-F]{6}$")
    # The text on an accent-coloured button. Use a dark colour with a light accent.
    accent_ink: str = Field("#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    # Light or dark. "auto" follows the visitor's system setting.
    color_scheme: Literal["auto", "light", "dark"] = "auto"
    # "keelie" is Keelie's own colours, for keelie.io only. Your site keeps "neutral".
    palette: Literal["neutral", "keelie"] = "neutral"
    database_path: str = "site.db"

    # A folder with your own pages, so you can take a new version of the starter without merging it
    # into them (README, "Your own pages"). `templates/` replaces the starter's templates by name,
    # `templates/pages/` adds pages, and `static/` is served at /site/. Empty uses only the
    # starter's own.
    site_dir: str = ""

    # Whether a customer makes credentials for their code here. Turn it off when your customers use
    # your product in another way, such as through an agent only.
    credentials_page: bool = True

    # The version of your terms. A Consumer agrees to this exact string before a plan starts.
    terms_version: str = "2026-11-23"

    # What your API does, for the home page: a heading and a few points, each a title and a line.
    # In .env, ABOUT is JSON: [{"title": "...", "text": "..."}]. An empty list hides the section.
    about_heading: str = "Everything about the sun's day, from one call"
    about: list[dict[str, str]] = [
        {
            "title": "Sunrise and sunset",
            "text": "Times in UTC for any latitude and longitude, to the second.",
        },
        {
            "title": "Day length and solar noon",
            "text": "How long the sun is up, and when it stands highest in the sky.",
        },
        {
            "title": "Any date",
            "text": "Past or future. Plan next June's shoot, or check last winter's light.",
        },
        {
            "title": "Polar day and night",
            "text": "Inside the polar circles, the answer says when the sun doesn't rise or set.",
        },
        {
            "title": "Computed, not looked up",
            "text": "From NOAA's solar formulas. No data source, so no gaps and no third-party terms.",
        },
        {
            "title": "One GET, plain JSON",
            "text": "One route, one answer. Any HTTP client in any language can call it.",
        },
    ]

    # Your own words for each scope of your plans. Keelie names a scope; you explain it.
    scope_words: dict[str, str] = {
        "sun:read": "Read sunrise, sunset and day length for any place and date",
    }

    # Where a Consumer pays the monthly fee and packs: "stripe" sends them to Stripe Checkout,
    # which asks for the card or a wallet, the billing address and a VAT ID. "site" shows the card
    # form here.
    checkout: Literal["stripe", "site"] = "stripe"

    # What one credit buys, in your customers' words. Shown next to every price.
    credit_words: str = "1 API call = 1,000 credits"

    # Your API's documentation, if it is on another site. Empty links the pages of `docs/` in
    # SITE_DIR, if you have them, and hides the link if you don't. The demo has sample pages.
    docs_url: str = ""

    # An example call for the home page and the "how to use" box: a path on your API.
    api_example_path: str = "/sun?lat=60.17&lon=24.94"

    # What that call answers, shown on the home page. Empty hides it.
    api_example_response: str = (
        "{\n"
        '  "date": "2026-12-21",\n'
        '  "latitude": 60.17,\n'
        '  "longitude": 24.94,\n'
        '  "sunrise": "2026-12-21T07:23:27Z",\n'
        '  "sunset": "2026-12-21T13:12:40Z",\n'
        '  "solar_noon": "2026-12-21T10:18:04Z",\n'
        '  "day_length_seconds": 20953,\n'
        '  "polar": null\n'
        "}"
    )

    # Where the example call goes. Leave it empty when your API answers at the token's audience.
    # Set it when it does not, such as an API that runs on your own machine.
    api_base_url: str = ""

    # Demo mode only: the address shown for the API, since there is no product to read it from.
    demo_api_url: str = "https://daylight.example.com/v1"
    # Demo mode only: your own plans, to see them before you publish them in Keelie. Each one is a
    # `name` and Keelie's `pricing`. Money is in minor units, so 1900 is €19. Empty shows
    # Daylight's.
    demo_plans: list[DemoPlan] = []
    demo_currency: str = Field("usd", pattern=r"^[a-z]{3}$")

    # Sign-in through your own OpenID Connect provider, such as Auth0, Okta, Entra ID or Keycloak.
    # Leave OIDC_ISSUER empty and the site keeps its own email and password accounts. Set it, and
    # the site sends people to that login instead. Use the same login you connect to Keelie
    # (docs/agent-sign-in.md): then the person's `sub` is the Consumer's `external_ref`, and an
    # agent such as Claude can connect for them.
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def live_needs_keelie(self) -> Self:
        if self.keelie_mode == "live":
            missing = [name.upper() for name in LIVE_REQUIRED if not getattr(self, name)]
            ways = {
                "KEELIE_PRIVATE_KEY_FILE": self.keelie_private_key_file,
                "KEELIE_PRIVATE_KEY": self.keelie_private_key.get_secret_value(),
                "KEELIE_CLIENT_SECRET": self.keelie_client_secret.get_secret_value(),
            }
            given = [name for name, value in ways.items() if value]
            if not given:
                missing.append("KEELIE_PRIVATE_KEY_FILE (or KEELIE_CLIENT_SECRET)")
            if missing:
                raise ValueError(f"KEELIE_MODE=live needs {', '.join(missing)}")
            if len(given) > 1:
                raise ValueError(f"Set only one of {', '.join(given)}")
        return self

    @model_validator(mode="after")
    def oidc_is_whole(self) -> Self:
        if self.oidc_issuer:
            missing = [] if self.oidc_client_id else ["OIDC_CLIENT_ID"]
            if not self.oidc_client_secret.get_secret_value():
                missing.append("OIDC_CLIENT_SECRET")
            if missing:
                raise ValueError(f"OIDC_ISSUER needs {', '.join(missing)}")
            if not self.oidc_issuer.startswith("https://"):
                raise ValueError("OIDC_ISSUER must be an https address")
        return self

    @property
    def keelie_key(self) -> str | None:
        """The private key the site signs in to Keelie with, or None when it has a client secret."""
        if self.keelie_private_key_file:
            return Path(self.keelie_private_key_file).read_text(encoding="utf-8")
        # A host that keeps a variable on one line writes each line break as \n.
        return self.keelie_private_key.get_secret_value().replace("\\n", "\n") or None

    @property
    def oidc(self) -> bool:
        return bool(self.oidc_issuer)

    @property
    def demo(self) -> bool:
        return self.keelie_mode == "demo"

    @property
    def secure_cookies(self) -> bool:
        return self.site_url.startswith("https://")
