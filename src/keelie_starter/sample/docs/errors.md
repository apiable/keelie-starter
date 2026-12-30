# Errors

What each status means, and what to do about it. A call that ends in an error costs no credits.

| Status | Why | What to do |
|---|---|---|
| `401` | No token, or one that isn't good | [Get a new token](authentication.md#get-a-token), then try once more. |
| `402` | [Nothing left to spend](#402) | Buy credits or raise your limit. Don't retry before that. |
| `403` | The token doesn't allow this call | Choose a [plan](/plans) that does. |
| `404` | No such address | Check the path. The only one is `/sun`. |
| `422` | [A value isn't right](#422) | Fix the value that the answer names. |

`401` and `403` have no body. The reason is in the `WWW-Authenticate` header.

## 402

`reason` says why, and `billing_url` is where a person can fix it. An agent can pass it on.

```json title="402 Payment Required"
{
  "title": "Payment required",
  "status": 402,
  "detail": "There are no credits left. Buy credits, then try again.",
  "reason": "credits",
  "billing_url": "https://daylight.example.com"
}
```

| `reason` | Meaning |
|---|---|
| `credits` | You have no credits left. |
| `spend_limit` | You reached the monthly limit you set. |
| `subscription_inactive` | Your plan was canceled, or a payment failed. |

After you buy credits, calls work again within seconds.

## 422

`loc` names the value, and `msg` says what is wrong with it.

```json title="422, for lat=91"
{
  "detail": [
    {
      "type": "less_than_equal",
      "loc": ["query", "lat"],
      "msg": "Input should be less than or equal to 90",
      "input": "91",
      "ctx": { "le": 90.0 }
    }
  ]
}
```

## No token

The token endpoint has errors of its own:

| Status | `error` | Why |
|---|---|---|
| `401` | `invalid_client` or `unauthorized_client` | The client ID or secret is wrong, or the credential was revoked. |
| `400` | `unauthorized_client` | The credential is good, but there is nothing to spend: no credits, a limit, or a plan that isn't active. |
