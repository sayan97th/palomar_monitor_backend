"""
DataForSEO access check — confirms whether THIS account can use the AI
Optimization (LLM Responses) API, using only FREE, read-only production calls.
No paid calls are made. Sandbox always returns 200 regardless of real access,
so this deliberately hits PRODUCTION.

  set -a; . ./.env.local; set +a; .venv/bin/python scanner/check_dataforseo_access.py
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request

# Force PRODUCTION — access can't be verified against the free sandbox.
BASE = "https://api.dataforseo.com"
LOGIN = os.environ.get("DATAFORSEO_LOGIN")
PASSWORD = os.environ.get("DATAFORSEO_PASSWORD")


def get(path: str) -> dict | None:
    url = f"{BASE}/{path.lstrip('/')}"
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization",
                   "Basic " + base64.b64encode(f"{LOGIN}:{PASSWORD}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            print(f"  HTTP {e.code} (non-JSON)")
            return None
    except Exception as e:
        print(f"  transport error: {e}")
        return None


def main():
    if not LOGIN or not PASSWORD:
        sys.exit("Set DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD first.")

    print(f"PRODUCTION access check @ {BASE}  (free, read-only calls only)\n")

    # 1) Account snapshot — balance + limits. Free.
    print("── appendix/user_data (account balance/limits) ──")
    ud = get("/v3/appendix/user_data")
    if ud:
        try:
            res = ud["tasks"][0]["result"][0]
            money = res.get("money", {})
            print(f"  balance: {money.get('balance')} {res.get('price', {})}")
            print(f"  total spent: {money.get('total')}   limits: {res.get('limits')}")
            # Surface any AI-optimization-related rate/limit keys if present.
            blob = json.dumps(res).lower()
            print(f"  mentions 'ai_optimization' in account data: "
                  f"{'YES' if 'ai_optimization' in blob else 'no'}")
            print(f"  mentions 'llm' in account data: "
                  f"{'YES' if 'llm' in blob else 'no'}")
        except Exception as e:
            print(f"  couldn't parse user_data: {e}\n  raw: {json.dumps(ud)[:400]}")

    # 2) Can we reach the LLM Responses API on production? models list is free.
    for slug in ("chat_gpt", "gemini"):
        print(f"\n── ai_optimization/{slug}/llm_responses/models (reachability) ──")
        m = get(f"/v3/ai_optimization/{slug}/llm_responses/models")
        if not m:
            continue
        sc = m.get("status_code")
        msg = m.get("status_message")
        print(f"  top status_code: {sc} ({msg})")
        try:
            t0 = m["tasks"][0]
            print(f"  task status_code: {t0.get('status_code')} ({t0.get('status_message')})")
            n = len(t0.get("result") or [])
            print(f"  models returned: {n}")
            if sc == 20000 and t0.get("status_code") == 20000 and n:
                print("  => REACHABLE: account can query this API's metadata.")
            else:
                print("  => NOT reachable / access issue — see status message above.")
        except Exception as e:
            print(f"  couldn't parse: {e}  raw: {json.dumps(m)[:300]}")

    print("\nNote: reachable metadata is a strong signal but not 100% proof you can "
          "run a paid response. The only definitive test is one real live call "
          "(~fraction of a cent), gated behind a daily spending cap.")


if __name__ == "__main__":
    main()
