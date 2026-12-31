# keelie-starter

**A Consumer website for an API that sells through [Keelie](https://apiable.io).** Clone it, set
your brand, and your customers can sign up, choose a plan, pay, and get a credential for your
API. You own the code.

It runs in two modes:

- **Demo mode.** No Keelie account and no Stripe account. An in-memory stand-in plays Keelie, and a
  button plays Stripe. Use it to see every page in five minutes.
- **Live mode.** Calls Keelie with a credential of its own. Payments go through Stripe.js
  into your own Stripe account.

> **Status: early.** Keelie is in development, and so is this starter. It is tested against
> Keelie's API version `2026-10-08`.

## See it in five minutes

You need [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/apiable/keelie-starter
cd keelie-starter
uv run keelie-starter
```

Open <http://127.0.0.1:8000>. Sign up, choose a plan, pay with the demo button, and create a
credential. Open **Docs** in the header for the demo's own documentation. Each of the three demo
plans shows one way to sell:

| Plan | What it shows |
|---|---|
| **Free** | No payment. The Consumer agrees to the terms and gets a credential at once. |
| **Pro** | A monthly fee. The Consumer agrees to the terms and pays, then the plan turns `active`. |
| **Pay as you go** | No fee. The Consumer agrees to the terms and buys packs of credits. |

## What a Consumer can do

1. **Sign up**, with an email and a password that this site keeps, or through your own OpenID Connect login (`OIDC_ISSUER`). Keelie never sees a password.
2. **Choose a plan** from the published plans of your product.
3. **Pay** the monthly fee, or **buy a pack** of credits, through Stripe.js.
4. **Get a credential**: a client ID and a client secret, shown once. **Revoke** it.
5. **Follow their use and balance**, set a usage limit, and turn on automatic top-up.
6. **Change plan or cancel.**
7. **See how to call your API** with it: the token address, the audience and a `curl` example.

## Go live

1. Sign up to Keelie, register your product from its OpenAPI file, then make and publish its plans.
   Your agent can do it: see [Set up with your agent](https://keelie.io/docs/set-up-with-your-agent).
   Or do it yourself with the [quickstart](https://keelie.io/docs/quickstart). If your agent signed
   you up already, don't sign up again: that makes a second company.
2. Protect your API with the [Keelie SDK](https://keelie.io/docs/sdks). For its `billing_url`, give
   this site's `/account`.
3. Make a credential for the site. It manages your customers and reads your plans, and it can't
   change your company, your products or your plans.
   - Make a key pair with the commands in
     [Sign in with a key pair](https://keelie.io/docs/sdks/key-pair.md), and name the file
     `keelie-site.pem`. Git ignores `.pem` files here. The private key stays on your server.
   - Ask your agent to call `createOrgCredential` on Keelie's MCP server with the public key and
     `"purpose": "site"`. Or send the same body to `POST /orgs/{orgId}/credentials` with your
     admin credential.
   - Copy `.env.example` to `.env`. Set `KEELIE_MODE=live`, `KEELIE_CLIENT_ID` to the `client_id`
     of the answer, `KEELIE_PRIVATE_KEY_FILE` to the path of the key, your org id and your product
     id. `KEELIE_API` and `KEELIE_TOKEN_URL` hold Keelie's addresses during its beta, `api.dev.keelie.io`.
     If your host gives secrets as variables, set `KEELIE_PRIVATE_KEY` to the key itself.
4. Set your brand: `SITE_NAME`, `SITE_TAGLINE`, `ACCENT_COLOR`, `COLOR_SCHEME`, `SCOPE_WORDS`. Say what your API does in `ABOUT_HEADING` and `ABOUT`. Set
   `API_EXAMPLE_PATH` to a call on your API. If your API does not answer at its audience, set
   `API_BASE_URL` to the address where it does answer. Set `API_EXAMPLE_RESPONSE` to what that
   call answers (the home page shows it), `CREDIT_WORDS` to what one credit buys, such as
   "1 API call = 1,000 credits", and `DOCS_URL` if your API has docs on another site. You can also
   [write them here](#your-docs).
   The monthly fee and packs are paid on Stripe Checkout. Set `CHECKOUT=site` to show the card
   form on your own site instead.
   Set `CREDENTIALS_PAGE=false` if your customers make no credential for their code. The site then
   has no Credentials pages, and `_get_started.html` and `_no_plan.html` need your own text.
5. Replace `templates/terms.html` with your terms, and set `TERMS_VERSION`. Until then the site
   shows a placeholder, and logs a warning when it starts. Say in your terms what happens to
   credits: those of a plan end with the month unless the plan rolls them over, packs stay, and
   both end with the plan.
6. Run it behind https: `uv run uvicorn keelie_starter.asgi:app --host 0.0.0.0 --port 8000`.

The site fails at startup if a live setting is missing, and names it.

## The rules this code keeps

Keep them when you change the code.

- **Every call to Keelie goes from the server.** The browser never calls Keelie. It never sees your
  credential or a Keelie token. Stripe.js gets three values: the publishable key, the account,
  and the client secret of one payment.
- **Every id from the browser is checked** against the logged-in user before Keelie is called. An
  id that is not theirs answers `404`.
- **Every write carries an Idempotency-Key made from the action**, so a double click on "Pay" or
  "Create credential" does the work once.
- **A payment is done when Keelie says so**, after Stripe's webhook. The site never marks a payment
  as paid.
- **Money is an integer of minor units. Credits are decimal strings.** Neither is ever a float.
- **No secret reaches the log**: not a private key, a client secret, a token or a password. The log holds ids and
  Keelie's `request_id`.
- **Errors are RFC 9457 problems.** The code branches on the problem type, shows `detail`, and
  logs `request_id`.

## Make it yours

| To change | Edit |
|---|---|
| Colours and type | `src/keelie_starter/static/site.css`, or `ACCENT_COLOR`, `ACCENT_INK` and `COLOR_SCHEME` |
| Pages and words | `src/keelie_starter/templates/` |
| The login | Set `OIDC_ISSUER` to use your own OpenID Connect login, such as Auth0, Okta, Entra ID or Keycloak. Then agents such as Claude can sign in for your customers: see [docs/agent-sign-in.md](docs/agent-sign-in.md). Without it, the site keeps its own email and password accounts (`app.py` and `db.py`). |
| The database | `src/keelie_starter/db.py`. SQLite keeps the starter to one file. |
| A call to Keelie | `src/keelie_starter/keelie.py`. The contract is the reference for every field. |

### Your own pages

Put your pages in a folder of your own and name it in `SITE_DIR`. You can then take a new version
of the starter without merging it into your changes.

| In the folder | What it does |
|---|---|
| `templates/home.html` | Replaces the starter's template with the same name. Any template works. |
| `templates/_brand.html`, `_nav.html`, `_head.html` | Your logo, extra links in the header, and extra tags in each page's head. |
| `templates/_account_top.html` | The top of the Account page, above the plans. Empty until you replace it. `agents` is an empty list while no agent is connected, so you can show how to connect one. |
| `templates/_agents_more.html` | The end of the card with the customer's connected agents, such as a link to connect another. |
| `templates/_overview_top.html`, `_get_started.html`, `_no_plan.html` | What a customer does first: the top of a plan's Overview, its "Get started" card, and the line a person with no plan reads. |
| `templates/pages/how-it-works.html` | A new page, at `/how-it-works`. It can't take an address the site uses. |
| `templates/pages/index.md` | A page for agents, at `/index.md`, sent as it is. |
| `docs/` | Your documentation, at `/docs`. See [Your docs](#your-docs). |
| `ai-catalog.json` | Your site's AI Catalog, at `/.well-known/ai-catalog.json` and `/.well-known/ard.json`. See [For agents that look at your domain](#for-agents-that-look-at-your-domain). |
| `static/logo.svg` | A file, at `/site/logo.svg`. A `favicon.svg` here replaces the starter's. |

For search engines, the site lists its public pages and your docs at `/sitemap.xml`, and names that list
in `/robots.txt`. A page in `templates/pages/` that has `<meta name="robots" content="noindex">` is
left out.

In demo mode, `DEMO_PLANS` shows your own plans before you publish them in Keelie.

### For agents that look at your domain

The Keelie SDK serves an AI Catalog of your plans from your API. An agent that only knows your
website looks there instead. Point it to the API with an `ai-catalog.json` in your `SITE_DIR`:

```json
{
  "specVersion": "1.0",
  "entries": [
    {
      "identifier": "urn:air:acme.com:catalog:api",
      "displayName": "Acme API",
      "description": "Weather forecasts for any place, sold by use.",
      "type": "application/ai-catalog+json",
      "url": "https://api.acme.com/.well-known/ai-catalog.json",
      "representativeQueries": ["Get tomorrow's forecast", "Will it rain in Helsinki?"]
    }
  ]
}
```

An entry can also be an MCP server or a registry. The formats are at
[ai-catalog.io](https://ai-catalog.io) and in the
[ARD specification](https://github.com/ards-project/ard-spec).

### Your docs

Write your API's documentation as Markdown in `docs/` of your `SITE_DIR`. The site serves it at
`/docs` with tabs, a sidebar, a search, code blocks with a copy button and links to the next page.
It needs no build step.

`docs/nav.toml` names the tabs, the groups and the pages, in the order a reader sees them:

```toml
[[tab]]
title = "Docs"

[[tab.group]]
title = "Get started"
pages = ["index.md", { file = "guides/first-call.md", title = "Your first call" }]
```

A page is GitHub's Markdown. It starts with `# Title`, and its first paragraph is its description.
Link to another page by its file, such as `[Errors](../api/errors.md#not-found)`. Four things look
better here:

| Write | You get |
|---|---|
| A fence such as ` ```python title="main.py" ` | A code block with that title |
| Fences one after the other, each with `tab="Python"`, `tab="Go"` | One block with tabs. The site remembers the reader's choice on every page. |
| A quote that starts with `**Note:**`, `**Caution:**` or `**Warning:**` | A callout |
| `<!-- cards -->` on the line before a list of `- [Title](page.md): What it is` | Cards |

Raw HTML is shown as text. Every page is also there as Markdown for agents, at the same address with
`.md`, and `/docs/llms.txt` lists them all.

The demo's pages are an example to start from. Copy them, and change the words:

```bash
cp -r src/keelie_starter/sample/docs path/to/your/site/
```

Only demo mode without a `SITE_DIR` shows them. A live site has a Docs link once it has pages of its own.

Check the links before you publish:

```bash
uv run python -m keelie_starter.docs path/to/your/site/docs
```

If your docs are on another site already, set `DOCS_URL` instead.

## Layout

| Path | What it holds |
|---|---|
| `src/keelie_starter/app.py` | The pages. |
| `src/keelie_starter/keelie.py` | The only module that calls Keelie. |
| `src/keelie_starter/demo.py` | The in-memory stand-in for Keelie, for demo mode and the tests. |
| `src/keelie_starter/db.py` | The site's own records: users, sessions, and the ids Keelie gave. |
| `src/keelie_starter/docs.py` | Your documentation: Markdown in, pages and a search index out. It also checks the links. |
| `src/keelie_starter/sample/docs/` | The demo's documentation: Daylight's first call, authentication and errors. |
| `src/keelie_starter/oidc.py` | Sign-in through your own OpenID Connect login, when `OIDC_ISSUER` is set. |
| `tests/` | The three purchase paths end to end, and the client against a fake transport. No network. |
| [`example-api/`](example-api/) | **Daylight**, the demo's API: sunrise and sunset, protected by the Keelie SDK. |

## Check it

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
```

## What it is not

- **Not in the path of your API calls.** Your Consumers call your API directly. The SDK in your
  API checks their tokens locally. This site only sells the access.
- **Not a sign-in for agents.** An agent can use a credential that a person pastes into it. For
  agents that connect by themselves through your sign-in, see
  [docs/agent-sign-in.md](docs/agent-sign-in.md).
- **Not a mailer.** The site shows a warning when credits run low, a limit is near or a price
  changes, and sends no email. To write to your customers, listen to
  [Keelie's webhooks](https://keelie.io/docs/operate/webhooks).
- **Not a full account system.** Its own accounts have no "forgot password" and no "delete my
  account". Add them, or use your own login with `OIDC_ISSUER`.

## Security

Report a vulnerability privately. See [SECURITY.md](SECURITY.md).

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 Apiable Oy.
