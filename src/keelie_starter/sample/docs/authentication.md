# Authentication

Your code swaps its client ID and secret for a token, and sends the token with each call. This is
OAuth 2.0 `client_credentials`, so any OAuth library can do it.

## Get a token

```bash
curl -s "$TOKEN_URL" -u "$CLIENT_ID:$CLIENT_SECRET" -d grant_type=client_credentials
```

```json title="The answer, without the fields you don't need"
{
  "access_token": "eyJhbGciOi...",
  "expires_in": 1800,
  "token_type": "Bearer"
}
```

Send it in the `Authorization` header:

```text
Authorization: Bearer eyJhbGciOi...
```

## Keep it until it expires

Use one token for many calls. It lasts `expires_in` seconds, which can be less when your credits are
low. Read that field each time, and get a new token shortly before it ends.

## What a token allows

| Scope | Allows |
|---|---|
| `sun:read` | `GET /sun` |

Your plan sets the scopes. You don't ask for them.

## Change a secret

1. Make a second credential on the Credentials page.
2. Give it to your code.
3. Revoke the first one.

A secret that leaked? Revoke it first.
