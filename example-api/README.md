# Daylight

The API behind keelie-starter's demo. It answers one question: when does the sun rise and set, at
this place, on this date? It computes the answer from NOAA's solar formulas, so it has no data
source and no third-party content.

It shows the Provider side of Keelie in one file, [`daylight/main.py`](daylight/main.py):

- The Keelie SDK checks each token **inside this process**, against the issuer's key set.
- It checks the scope on `GET /sun`: `sun:read`, or the `SCOPE` you set.
- It records the cost of each good answer, and reports usage to Keelie in batches.
- It refuses a Consumer with no credits left, or at their usage limit, with `402`. The SDK counts
  the credits down in this process. After a top-up, calls work again within seconds.
- Nothing goes through Keelie on the way. Keelie is not in the path of the call.

## Run it

You need a Provider in Keelie, and the SDK credential from its signup. Follow the
[SDK quickstart](https://github.com/apiable/keelie-sdk/blob/main/docs/quickstart.md), steps 1 and 2.
The credential can be a [key pair](https://keelie.io/docs/sdks/key-pair.md), so there is no secret to
pass on: set `KEELIE_SDK_KEY_FILE` in place of `KEELIE_SDK_CLIENT_SECRET`.

```bash
cd example-api
cp .env.example .env        # then fill it in
uv run --env-file .env uvicorn daylight.main:app --port 8090
```

The route sits under the path of `KEELIE_RESOURCE`. With `https://daylight.example.com/v1`, call
`http://127.0.0.1:8090/v1/sun`. The SDK checks the token on those paths only, so a route outside
them has no check.

The SDK needs https for your API and for the issuer. Test against a hosted Keelie.

## Sell it

1. Register the product in Keelie from the address of [`openapi.json`](openapi.json). Keelie reads
   it from a public `https` address only, such as this file's raw address on GitHub.
2. Set the product's `resource` to the address your Consumers call, the same as `KEELIE_RESOURCE`.
3. Make and publish plans with the scope `sun:read`. For another scope, set `SCOPE` to it.
4. Point keelie-starter at the product: `KEELIE_PRODUCT_ID` in its `.env`.

After a change to the route, run `uv run python export_openapi.py` and commit `openapi.json`.

## Test limits fast

Each good call costs `CREDITS_PER_CALL` credits, 1,000 unless set. A Provider sets the price of a
call in its own code, in the number it hands the SDK, and Keelie takes that off the balance.
Daylight charges 1,000 a call so that a credit is plainly not a call, and so a limit is reached
fast: a 100,000-credit pack lasts 100 calls. Set `CREDITS_PER_CALL=1` for one credit a call.
Then make the calls with a credential from the site:

```bash
CLIENT_ID=... CLIENT_SECRET=... TOKEN_URL=... API_URL=http://127.0.0.1:8090/v1 \
  uv run python test_calls.py 85
```

It reaches a monthly limit, the warning, an automatic top-up or an empty balance in seconds. The
SDK reports use in batches, so the site can take a minute to show it.

A `402` in its count is a call that the SDK refused: no credits are left, or the usage limit is
reached. The SDK learns what is left on the first call, so the first call or two of a new process
can pass.

## Check it

```bash
uv run ruff check . && uv run mypy && uv run pytest
```
