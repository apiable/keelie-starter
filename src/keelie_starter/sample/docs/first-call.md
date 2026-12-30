# Your first call

From a credential to the sunrise in Helsinki, in two steps.

You need a [plan](/plans) and a credential. Make one on your plan's Credentials page. That page also
shows these commands with your own values filled in.

## 1. Set your values

`TOKEN_URL` and `API_URL` are on the Credentials page too.

```bash
export CLIENT_ID="your client id"
export CLIENT_SECRET="your client secret"
export TOKEN_URL="the token endpoint"
export API_URL="https://daylight.example.com/v1"
```

> **Warning:** the client secret is shown once. Keep it on your server, never in a browser, an app or
> a repository.

## 2. Get a token and call

```bash tab="Terminal"
TOKEN=$(curl -s "$TOKEN_URL" -u "$CLIENT_ID:$CLIENT_SECRET" \
  -d grant_type=client_credentials \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')

curl -s "$API_URL/sun?lat=60.17&lon=24.94&date=2026-06-21" \
  -H "Authorization: Bearer $TOKEN"
```

```python tab="Python" title="sun.py"
import os

import httpx

token = (
    httpx.post(
        os.environ["TOKEN_URL"],
        auth=(os.environ["CLIENT_ID"], os.environ["CLIENT_SECRET"]),
        data={"grant_type": "client_credentials"},
    )
    .raise_for_status()
    .json()["access_token"]
)

answer = httpx.get(
    os.environ["API_URL"] + "/sun",
    params={"lat": 60.17, "lon": 24.94, "date": "2026-06-21"},
    headers={"Authorization": f"Bearer {token}"},
)
print(answer.raise_for_status().json())
```

```js tab="Node" title="sun.mjs"
const { CLIENT_ID, CLIENT_SECRET, TOKEN_URL, API_URL } = process.env;

const minted = await fetch(TOKEN_URL, {
  method: "POST",
  headers: { Authorization: "Basic " + btoa(`${CLIENT_ID}:${CLIENT_SECRET}`) },
  body: new URLSearchParams({ grant_type: "client_credentials" }),
});
if (!minted.ok) throw new Error(await minted.text());
const { access_token } = await minted.json();

const answer = await fetch(`${API_URL}/sun?lat=60.17&lon=24.94&date=2026-06-21`, {
  headers: { Authorization: `Bearer ${access_token}` },
});
console.log(await answer.json());
```

## The answer

```json
{
  "date": "2026-06-21",
  "latitude": 60.17,
  "longitude": 24.94,
  "sunrise": "2026-06-21T00:53:24Z",
  "sunset": "2026-06-21T19:49:43Z",
  "solar_noon": "2026-06-21T10:21:34Z",
  "day_length_seconds": 68179,
  "polar": null
}
```

Every time is in UTC. Leave `date` out for today. Inside the polar circles, `polar` is `"day"` or
`"night"` when the sun doesn't set or doesn't rise, and `sunrise` and `sunset` are `null`.

## What it costs

Each good answer costs 1,000 credits. A call that ends in an [error](errors.md) is free.
