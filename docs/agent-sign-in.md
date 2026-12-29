# Let agents sign in for your customers

An agent such as Claude can use your API for one of your customers. The customer connects the
agent, signs in with the login they already have on your site, and agrees to what the agent asks
for. Keelie then gives the agent a token that spends that customer's credits.

For that, Keelie needs to send the person to **your login**, and your login must be an
**OpenID Connect provider**. Keelie never holds your customers' passwords. It reads one value back:
the person's `sub`.

## The one rule

**Your site and Keelie use the same login, and the person's `sub` is the Consumer's
`external_ref`.**

The starter keeps that rule for you when you set `OIDC_ISSUER`: the user's id is their `sub`, and
the site makes the Consumer with that id as its `external_ref`.

The site's own email and password accounts can't do this. Keelie can't send a person to them.
Switch before your first customers sign up: a user who signed up with a password has a site id as
their `external_ref`, not a `sub`, and their agent gets no token.

A person can start at either end. If their agent signed them up first, the site finds their
Consumer by that `external_ref` when they log in, and shows the plans they already have.

## Steps

1. **Make a client in your login** for the authorization code flow. It must be confidential, with
   a client secret. You can use one client for the site and Keelie, or one each. With Microsoft
   Entra ID, use one: Entra gives each app a different `sub` for the same person.
   - The site's redirect URI is `SITE_URL/auth/callback`. Its sign-out return is `SITE_URL/`.
   - The site asks for `openid email profile`. Keelie asks for `openid` only.
   - Both use PKCE with `S256`, and send the secret in the form body (`client_secret_post`).
2. **Point the site at it.** In `.env`, set `OIDC_ISSUER`, `OIDC_CLIENT_ID` and
   `OIDC_CLIENT_SECRET`. The site reads the rest from the issuer's discovery document. Restart it.
   **Log in** and **Sign up** now go to your login.
3. **Connect the same login to Keelie,** once, with your admin credential. The site's own
   credential can't do this:

   ```bash
   curl -X PUT "$KEELIE_API/orgs/$KEELIE_ORG_ID/consumer-sign-in" \
     -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
     -d '{"authorization_url": "...", "token_url": "...", "jwks_url": "...",
          "issuer": "...", "client_id": "...", "client_secret": "..."}'
   ```

   The answer holds `redirect_uris`. Add each one to the client in your login. Keelie's full
   guide is `docs/prompts/consumer-site/06-let-agents-connect.md` in the Keelie repository.
4. **Test it.** Sign up on your site and choose a plan. Then connect Claude to your API as that
   person. Expect your login first, then Keelie's consent page, then a token.

## The values for common logins

| Login | `issuer` | `authorization_url` | `token_url` | `jwks_url` |
|---|---|---|---|---|
| Auth0 | `https://{tenant}.auth0.com/` (with the `/`) | `{issuer}authorize` | `{issuer}oauth/token` | `{issuer}.well-known/jwks.json` |
| Okta | `https://{org}.okta.com/oauth2/default` | `{issuer}/v1/authorize` | `{issuer}/v1/token` | `{issuer}/v1/keys` |
| Microsoft Entra ID | `https://login.microsoftonline.com/{tenant}/v2.0` | `https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize` | `…/oauth2/v2.0/token` | `https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys` |
| Keycloak | `https://{host}/realms/{realm}` | `{issuer}/protocol/openid-connect/auth` | `{issuer}/protocol/openid-connect/token` | `{issuer}/protocol/openid-connect/certs` |

Check each value against your login's discovery document, at `{issuer}/.well-known/openid-configuration`.
It is the source of truth.

**Auth0.** Make a *Regular Web Application*. Under *Credentials*, set the authentication method to
*Client Secret (Post)*. Add the callback URLs, and the site's address to *Allowed Logout URLs*.
`sub` looks like `auth0|65f…`.

**Okta.** Make an *OIDC – Web Application* with the *Authorization Code* grant. Allow the client
secret in the request body (`client_secret_post`). Add the redirect URIs and the sign-out
redirect URI. Use your authorization server's issuer, not the org's, so the issuer above matches.

**Microsoft Entra ID.** Register one *Web* application for the site and Keelie together, and add
every redirect URI to it. Make a client secret under *Certificates & secrets*. Entra's `sub` is
different for each app, so two registrations would never match.

**Keycloak.** Make an *OpenID Connect* client with *Client authentication* on and *Standard flow*
on. Add the redirect URIs as *Valid redirect URIs*, and the site's address as a *Valid post logout
redirect URI*. Turn on *User registration* in the realm if people sign up there.

**Google.** Google is an OpenID Connect provider too, and its `sub` is the same for every app.
Its issuer is `https://accounts.google.com`. It is a good choice when your customers have no
account with you yet.

## The Daylight demo

The Daylight demo uses a Keycloak realm that Apiable runs for tests, `demo-login`. Anyone can sign
up there. Its users are deleted after 12 hours, so test accounts don't pile up. Don't use it for
real customers. Bring your own login.
