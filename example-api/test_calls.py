"""Make N calls to Daylight with one credential, to use credits fast while you test.

    CLIENT_ID=... CLIENT_SECRET=... uv run python test_calls.py 85

Run it from a shell where the credential is set, for example from a file you `source`. It never
prints the secret. Each good call costs CREDITS_PER_CALL credits on the Daylight API you call.
The SDK reports use in batches, so the balance on the site can take a minute to catch up.
Settings, all from the environment:

    CLIENT_ID, CLIENT_SECRET  a credential made on the site's Credentials page
    TOKEN_URL                 the token endpoint the Credentials page shows
    API_URL                   where Daylight answers, such as http://127.0.0.1:8097
"""

import os
import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        print("Usage: uv run python test_calls.py N", file=sys.stderr)
        return 2
    calls = int(sys.argv[1])
    missing = [
        name
        for name in ("CLIENT_ID", "CLIENT_SECRET", "TOKEN_URL", "API_URL")
        if not os.environ.get(name)
    ]
    if missing:
        print(f"Set {', '.join(missing)} first.", file=sys.stderr)
        return 2
    api = os.environ["API_URL"].rstrip("/")
    with httpx.Client(timeout=20) as http:
        token = ""
        counts: dict[int, int] = {}
        for n in range(calls):
            # Keelie refuses a new token at zero balance or at the monthly limit, but a token
            # already made works until it expires. A fresh token every 10 calls shows the refusal.
            if n % 10 == 0:
                minted = http.post(
                    os.environ["TOKEN_URL"],
                    auth=(os.environ["CLIENT_ID"], os.environ["CLIENT_SECRET"]),
                    data={"grant_type": "client_credentials"},
                )
                if minted.status_code != 200:
                    reason = minted.json().get("error_description", "") if minted.content else ""
                    print(f"Stopped after {n} calls: no new token ({minted.status_code}). {reason}")
                    break
                token = minted.json()["access_token"]
            answer = http.get(
                f"{api}/sun",
                params={"lat": 60.17, "lon": 24.94},
                headers={"Authorization": f"Bearer {token}"},
            )
            counts[answer.status_code] = counts.get(answer.status_code, 0) + 1
    if counts:
        summary = ", ".join(f"{count} x {status}" for status, count in sorted(counts.items()))
        print(f"Made {sum(counts.values())} calls: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
