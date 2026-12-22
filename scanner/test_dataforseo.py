"""
DataForSEO probe harness — Phase 1 (SANDBOX, free) exploration for the Ahrefs
Brand Radar replacement. See memory project_dataforseo_eval for the plan.

WHAT THIS DOES
  Hits the DataForSEO endpoints Palomar Monitor would use, prints a compact structural
  summary of each response, and dumps the full JSON to the scratchpad for
  inspection. It is a throwaway exploration tool, not part of the scanner.

SAFE BY DEFAULT
  - Talks to sandbox.dataforseo.com → dummy data, $0 cost, no draw on the shared
    account's balance, and no shared task-queue footprint (Live methods only).
  - Reads credentials from env vars so they never appear in code or the transcript.
  - Never rotates the API password or changes any account setting (read-only calls).

USAGE
  export DATAFORSEO_LOGIN='...'          # your DataForSEO API login (email)
  export DATAFORSEO_PASSWORD='...'       # the *API password* (Dashboard → API Access),
                                         #   NOT your account/dashboard password
  python3 scanner/test_dataforseo.py

  Phase 2 (real data, only AFTER the account owner sets a daily spending cap):
  export DATAFORSEO_BASE='https://api.dataforseo.com'   # flip off sandbox
  python3 scanner/test_dataforseo.py
"""

from __future__ import annotations  # keep `X | None` hints working on Python 3.9

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime

BASE = os.environ.get("DATAFORSEO_BASE", "https://sandbox.dataforseo.com").rstrip("/")
LOGIN = os.environ.get("DATAFORSEO_LOGIN")
PASSWORD = os.environ.get("DATAFORSEO_PASSWORD")

# Scratchpad for full JSON dumps (session-isolated; not in the repo).
OUT_DIR = os.environ.get(
    "DATAFORSEO_OUT_DIR",
    "/tmp/dataforseo"
)

# Standard US / English targeting used across all probes.
LOCATION_CODE = 2840   # United States
LANGUAGE_CODE = "en"

IS_SANDBOX = "sandbox." in BASE


def _auth_header() -> str:
    raw = f"{LOGIN}:{PASSWORD}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def call(method: str, path: str, payload=None) -> dict | None:
    """Make one DataForSEO call, print a structural summary, dump full JSON.
    Returns the parsed response dict (or None on transport failure)."""
    url = f"{BASE}/{path.lstrip('/')}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", _auth_header())
    req.add_header("Content-Type", "application/json")

    print(f"\n{'='*78}\n{method} {path}")
    if payload is not None:
        print(f"  request: {json.dumps(payload)[:300]}")

    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        status = e.code
    except Exception as e:
        print(f"  !! transport error: {e}")
        return None

    try:
        obj = json.loads(body)
    except json.JSONDecodeError:
        print(f"  HTTP {status} — non-JSON body: {body[:300]}")
        return None

    # DataForSEO wraps everything: top-level status_code + tasks[].
    top_sc = obj.get("status_code")
    top_msg = obj.get("status_message")
    cost = obj.get("cost")
    print(f"  HTTP {status} | status_code {top_sc} ({top_msg}) | cost ${cost}")

    tasks = obj.get("tasks") or []
    if tasks:
        t0 = tasks[0]
        print(f"  task[0] status_code {t0.get('status_code')} ({t0.get('status_message')})")
        _print_tree(t0.get("result"), label="task[0].result")
    else:
        _print_tree(obj, label="(no tasks[])")

    _dump(path, obj)
    return obj


def _print_tree(node, label="", depth=0, max_depth=6):
    """Compact recursive key/type tree so we see SHAPE, not a giant blob."""
    pad = "  " + "  " * depth
    if depth == 0 and label:
        print(f"  {label}:")
        pad = "    "
    if depth > max_depth:
        print(f"{pad}… (deeper)")
        return
    if isinstance(node, dict):
        for k, v in node.items():
            print(f"{pad}{k}: {_scalar(v)}")
            if isinstance(v, (dict, list)):
                _print_tree(v, depth=depth + 1, max_depth=max_depth)
    elif isinstance(node, list):
        print(f"{pad}[{len(node)} item(s)]" + (" — showing [0]:" if node else ""))
        if node:
            _print_tree(node[0], depth=depth + 1, max_depth=max_depth)
    else:
        print(f"{pad}{_scalar(node)}")


def _scalar(v) -> str:
    if isinstance(v, dict):
        return f"{{dict: {len(v)} keys}}"
    if isinstance(v, list):
        return f"[list: {len(v)}]"
    if isinstance(v, str):
        s = v.replace("\n", " ")
        return f'"{s[:80]}"' + ("…" if len(s) > 80 else "")
    return repr(v)


def _dump(path: str, obj: dict):
    os.makedirs(OUT_DIR, exist_ok=True)
    name = path.strip("/").replace("/", "__") + ".json"
    fp = os.path.join(OUT_DIR, name)
    with open(fp, "w") as f:
        json.dump(obj, f, indent=2)
    print(f"  → full JSON: {fp}")


# ── Probes (each maps to a piece Palomar Monitor needs) ──────────────────────────────

def probe_llm_models(model_slug: str) -> str | None:
    """List valid model_name values for an engine. Returns the first one.
    The models are the `result` array directly (not nested under result[0].items)."""
    obj = call("GET", f"/v3/ai_optimization/{model_slug}/llm_responses/models")
    try:
        result = obj["tasks"][0]["result"] or []
        names = [it.get("model_name") for it in result if it.get("model_name")]
        print(f"  available {model_slug} models: {names[:8]}{' …' if len(names) > 8 else ''}")
        return names[0] if names else None
    except Exception:
        return None


def probe_llm_response(model_slug: str, model_name: str):
    """chatgpt / gemini citation source — replaces Brand Radar ai-responses.
    Response text at result[0].items[0].sections[0].text; cited URLs at
    .annotations; related queries at result[0].fan_out_queries."""
    payload = {
        "user_prompt": "What are the best enterprise SEO agencies in 2026? "
                       "Please name specific companies and their websites.",
        "model_name": model_name,
        "web_search": True,  # required before web_search_country_iso_code is accepted
    }
    # web_search_country_iso_code is chat_gpt-only; gemini rejects it as invalid.
    if model_slug == "chat_gpt":
        payload["web_search_country_iso_code"] = "US"
    else:
        # max_output_tokens is rejected by reasoning models (o-series); the sandbox's
        # first chat_gpt model is one. Safe to send for gemini's flash models.
        payload["max_output_tokens"] = 700
    call("POST", f"/v3/ai_optimization/{model_slug}/llm_responses/live", [payload])


def probe_ai_mode():
    """google_ai_mode — SERP API. markdown + items[].ai_overview.items[].references."""
    call("POST", "/v3/serp/google/ai_mode/live/advanced", [{
        "keyword": "best enterprise seo agency",
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
    }])


def probe_organic_ai_overview():
    """google_ai_overviews — the ai_overview element inside organic SERP results."""
    call("POST", "/v3/serp/google/organic/live/advanced", [{
        "keyword": "best enterprise seo agency",
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
        "people_also_ask_click_depth": 1,  # surfaces PAA — candidate related-queries source
    }])


def probe_search_volume():
    """Keyword monthly volume — replaces ahrefs Keywords Explorer volume."""
    call("POST", "/v3/keywords_data/google_ads/search_volume/live", [{
        "keywords": ["enterprise seo agency", "seo software", "ai visibility tracker"],
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
    }])


def probe_keyword_difficulty():
    """Keyword difficulty — replaces ahrefs difficulty."""
    call("POST", "/v3/dataforseo_labs/google/bulk_keyword_difficulty/live", [{
        "keywords": ["enterprise seo agency", "seo software", "ai visibility tracker"],
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
    }])


def probe_domain_rank():
    """Domain Rank Overview — replaces ahrefs Domain Rating + gives rank/traffic."""
    call("POST", "/v3/dataforseo_labs/google/domain_rank_overview/live", [{
        "target": "97thfloor.com",
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
    }])


def probe_ranked_keywords():
    """Actual organic rank positions for our domain — replaces ahrefs Site Explorer."""
    call("POST", "/v3/dataforseo_labs/google/ranked_keywords/live", [{
        "target": "97thfloor.com",
        "location_code": LOCATION_CODE,
        "language_code": LANGUAGE_CODE,
        "limit": 10,
    }])


def main():
    if not LOGIN or not PASSWORD:
        sys.exit("Set DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD env vars first "
                 "(see the docstring at the top of this file).")

    banner = "SANDBOX (free, dummy data)" if IS_SANDBOX else "*** LIVE — REAL SPEND ***"
    print(f"DataForSEO probe @ {datetime.utcnow().isoformat()}Z")
    print(f"base: {BASE}   mode: {banner}")
    if not IS_SANDBOX:
        print("!! You are hitting the LIVE API on a SHARED account. Ensure a daily "
              "spending cap is set before continuing. Ctrl-C now to abort.")

    # AI visibility (Brand Radar replacement)
    gpt_model = probe_llm_models("chat_gpt") or "gpt-4.1"
    probe_llm_response("chat_gpt", gpt_model)
    gem_model = probe_llm_models("gemini") or "gemini-2.5-flash"
    probe_llm_response("gemini", gem_model)
    probe_ai_mode()
    probe_organic_ai_overview()

    # SEO signals (ahrefs.py replacement)
    probe_search_volume()
    probe_keyword_difficulty()
    probe_domain_rank()
    probe_ranked_keywords()

    print(f"\n{'='*78}\nDone. Full JSON dumps in: {OUT_DIR}")


if __name__ == "__main__":
    main()


# ── retrying a task DataForSEO says to retry ──────────────────────────────────
#
# Their ChatGPT LLM Scraper returned HTTP 500 with a well-formed body — outer
# status_code 20000 "Ok.", task status_code 50401 — on every call for two days.
# 50401 is documented as "our system failed to process a live-mode task in 120
# seconds; please try setting a task one more time". We were not trying again,
# and the log truncated at 200 characters, immediately before the status_message
# that says so.

class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.text = str(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _task_body(task_code, result=None):
    return {
        "status_code": 20000, "status_message": "Ok.", "cost": 0, "time": "0 sec.",
        "tasks": [{"status_code": task_code, "status_message": "msg", "result": result}],
    }


def _cfg():
    from types import SimpleNamespace
    return SimpleNamespace(dataforseo_login="u", dataforseo_password="p", request_timeout=30)


def test_a_50401_is_retried_and_can_succeed(monkeypatch):
    import dataforseo as dfs
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeResp(500, _task_body(50401))
        return _FakeResp(200, _task_body(20000, [{"ok": True}]))

    monkeypatch.setattr(dfs.requests, "post", fake_post)
    monkeypatch.setattr(dfs.time, "sleep", lambda s: None)

    out = dfs.dfs_post(_cfg(), "/v3/x", [{}])
    assert out == [{"ok": True}]
    assert calls["n"] == 2


def test_retries_are_bounded_and_then_give_up(monkeypatch):
    import dataforseo as dfs
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        return _FakeResp(500, _task_body(50401))

    monkeypatch.setattr(dfs.requests, "post", fake_post)
    monkeypatch.setattr(dfs.time, "sleep", lambda s: None)

    assert dfs.dfs_post(_cfg(), "/v3/x", [{}]) is None
    # Bounded: one attempt plus _MAX_TASK_RETRIES, never an open loop against a
    # paid API that is refusing the work.
    assert calls["n"] == dfs._MAX_TASK_RETRIES + 1


def test_a_client_error_is_not_retried(monkeypatch):
    # 40501 means our request was wrong. Retrying it just spends money getting
    # the same answer.
    import dataforseo as dfs
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        return _FakeResp(200, _task_body(40501))

    monkeypatch.setattr(dfs.requests, "post", fake_post)
    monkeypatch.setattr(dfs.time, "sleep", lambda s: None)

    assert dfs.dfs_post(_cfg(), "/v3/x", [{}]) is None
    assert calls["n"] == 1


def test_the_failure_log_carries_the_task_status_message(monkeypatch):
    import io, contextlib
    import dataforseo as dfs
    body = _task_body(40501)
    body["tasks"][0]["status_message"] = "Invalid Field: 'keyword'"

    monkeypatch.setattr(dfs.requests, "post", lambda *a, **k: _FakeResp(500, body))
    monkeypatch.setattr(dfs.time, "sleep", lambda s: None)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dfs.dfs_post(_cfg(), "/v3/x", [{}])
    # The whole point: the message that explains the failure must survive into
    # the log, not be cut off by a slice.
    assert "Invalid Field" in buf.getvalue()
