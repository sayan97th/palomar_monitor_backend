"""
DataForSEO client — SEO signals for the scanner (keyword volume/difficulty/rank,
domain authority). Replaces the Ahrefs SEO integration (formerly ahrefs.py).

Also exposes the shared low-level client (`dfs_post`) that ai_engines.py uses for
the AI-visibility calls (LLM Responses + SERP AI), so all DataForSEO traffic goes
through one auth/error path.

STUB MODE (cfg.use_stubs = True): realistic fake data, no API calls.

REAL MODE: HTTP Basic auth (cfg.dataforseo_login : cfg.dataforseo_password).
  - Volume:      keywords_data/google_ads/search_volume/live
  - Difficulty:  dataforseo_labs/google/bulk_keyword_difficulty/live
  - Rank:        dataforseo_labs/google/ranked_keywords/live (bulk) + SERP fallback
  - Authority:   backlinks/bulk_ranks/live (0-1000 rank, scaled to 0-100)
  Docs: https://docs.dataforseo.com/v3/
"""

from __future__ import annotations

import base64
import os
import random
import time

import requests
from config import CustomerConfig

# Production host. Overridable via env for local/sandbox testing
# (https://sandbox.dataforseo.com returns free dummy data).
DFS_BASE = os.environ.get("DATAFORSEO_BASE", "https://api.dataforseo.com").rstrip("/")

# US / English targeting, matching the previous Ahrefs "country=us" behavior.
US_LOCATION_CODE = 2840
EN_LANGUAGE_CODE = "en"


# ── Low-level client ─────────────────────────────────────────────────────────

def _auth_header(cfg: CustomerConfig) -> str:
    raw = f"{cfg.dataforseo_login}:{cfg.dataforseo_password}".encode()
    return "Basic " + base64.b64encode(raw).decode()


# Task-level codes DataForSEO documents as "try again" rather than "you did
# something wrong". Retrying anything else just spends money on the same answer.
#   50401 - live-mode task not processed within their 120s limit
#   50303 - API update in progress, retry in a few minutes
_RETRYABLE_TASK_CODES = {50401, 50303}

# Deliberately small. This retries a task that FAILED, which is a different thing
# from re-prompting an engine that answered and did not mention the brand — that
# stays forbidden, because fishing for a citation until one appears is how a
# scanner starts reporting what you want to hear.
_MAX_TASK_RETRIES = 2
_RETRY_BACKOFF_S = 2


def _task_error_code(resp) -> int | None:
    """The per-task status code in a DataForSEO response, whatever the HTTP
    status. Their ChatGPT scraper returns HTTP 500 with a perfectly well-formed
    body whose outer status_code is 20000 and whose TASK carries the real error,
    so reading only the HTTP status tells you nothing about what went wrong."""
    try:
        body = resp.json()
    except ValueError:
        return None
    task = (body.get("tasks") or [{}])[0]
    code = task.get("status_code")
    return code if isinstance(code, int) else None


def _describe_failure(path: str, resp) -> str:
    """The full task status_message, not the first 200 characters of raw JSON.

    The old log line was `resp.text[:200]`, which cut off immediately before
    status_message — so nine identical ChatGPT failures over two days showed a
    bare code and nothing that explained it. Truncating a diagnostic just short
    of the diagnosis has now cost this project two separate afternoons.
    """
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}, non-JSON body: {resp.text[:500]}"
    task = (body.get("tasks") or [{}])[0]
    return (
        f"HTTP {resp.status_code} | api status {body.get('status_code')} "
        f"{body.get('status_message')!r} | task status {task.get('status_code')} "
        f"{task.get('status_message')!r} | cost {body.get('cost')} time {body.get('time')!r}"
    )


def dfs_post(cfg: CustomerConfig, path: str, tasks: list) -> list | None:
    """POST a DataForSEO task array and return the first task's `result` list.

    DataForSEO wraps responses as {status_code, tasks:[{status_code, result}]}
    and often returns HTTP 200 even for per-task errors, so both levels are
    checked — and their ChatGPT scraper returns HTTP 500 with a valid body, so
    the task level is checked even when the HTTP status is a failure.
    Returns None (and logs) on any failure so callers can degrade gracefully.
    """
    url = f"{DFS_BASE}/{path.lstrip('/')}"

    for attempt in range(_MAX_TASK_RETRIES + 1):
        try:
            resp = requests.post(
                url,
                headers={"Authorization": _auth_header(cfg), "Content-Type": "application/json"},
                json=tasks,
                timeout=cfg.request_timeout,
            )
        except Exception as e:
            print(f"[dataforseo] POST {path} transport error: {e}")
            return None

        code = _task_error_code(resp)
        retryable = code in _RETRYABLE_TASK_CODES
        last = attempt >= _MAX_TASK_RETRIES

        if retryable and not last:
            print(f"[dataforseo] POST {path} task status {code} — retrying "
                  f"({attempt + 1}/{_MAX_TASK_RETRIES}). {_describe_failure(path, resp)}")
            time.sleep(_RETRY_BACKOFF_S * (attempt + 1))
            continue

        if not resp.ok:
            print(f"[dataforseo] POST {path} failed: {_describe_failure(path, resp)}")
            return None

        try:
            body = resp.json()
        except ValueError:
            print(f"[dataforseo] POST {path} non-JSON: {resp.text[:500]}")
            return None

        if body.get("status_code") != 20000:
            print(f"[dataforseo] POST {path} status {body.get('status_code')}: {body.get('status_message')}")
            return None
        task = (body.get("tasks") or [{}])[0]
        if task.get("status_code") != 20000:
            print(f"[dataforseo] POST {path} task status {task.get('status_code')}: {task.get('status_message')}")
            return None
        return task.get("result") or []

    return None


# ── Stub ─────────────────────────────────────────────────────────────────────

def _stub_keyword_data(keywords: list[str]) -> dict:
    result = {}
    for kw in keywords:
        rng = random.Random(sum(ord(c) for c in kw))
        result[kw] = {
            "rank_position":      rng.randint(1, 80),
            "rank_measured":      True,
            "keyword_difficulty": rng.randint(5, 90),
            "monthly_volume":     rng.choice([200, 400, 600, 900, 1200, 1800, 2500, 4000]),
        }
    return result


# ── Real: keyword volume + difficulty + rank ──────────────────────────────────

def _fetch_volume(keywords: list[str], cfg: CustomerConfig) -> dict:
    """Monthly search volume via Google Ads search_volume. Returns {kw: volume|None}."""
    out = {kw: None for kw in keywords}
    result = dfs_post(cfg, "/v3/keywords_data/google_ads/search_volume/live", [{
        "keywords": keywords,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
    }])
    for row in (result or []):
        kw = row.get("keyword")
        if kw in out:
            out[kw] = row.get("search_volume")
    return out


def _fetch_difficulty(keywords: list[str], cfg: CustomerConfig) -> dict:
    """Keyword difficulty via DataForSEO Labs. Returns {kw: difficulty|None}."""
    out = {kw: None for kw in keywords}
    result = dfs_post(cfg, "/v3/dataforseo_labs/google/bulk_keyword_difficulty/live", [{
        "keywords": keywords,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
    }])
    for res in (result or []):
        for row in (res.get("items") or []):
            kw = row.get("keyword")
            if kw in out:
                out[kw] = row.get("keyword_difficulty")
    return out


def _fetch_ranks(keywords: list[str], cfg: CustomerConfig) -> dict:
    """Organic rank position for the brand domain.

    Primary: one bulk ranked_keywords call for the domain, matched against tracked
    keywords (cheap). Fallback: per-keyword SERP lookup for tracked keywords not in
    the bulk result (large domains whose tracked terms sit outside the top 1000).
    Returns {kw: (rank_position|None, measured)}. See _serp_rank_for_keyword
    for why the second value exists.
    """
    # (rank, measured). Default unmeasured: nothing has been looked up yet.
    out: dict = {kw: (None, False) for kw in keywords}
    if not cfg.brand_domain:
        return out

    kw_by_norm = {kw.lower().strip(): kw for kw in keywords}

    # --- Primary: bulk ranked_keywords for the domain ---
    result = dfs_post(cfg, "/v3/dataforseo_labs/google/ranked_keywords/live", [{
        "target": cfg.brand_domain,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
        "limit": 1000,
    }])
    for res in (result or []):
        for item in (res.get("items") or []):
            kw = ((item.get("keyword_data") or {}).get("keyword") or "").lower().strip()
            if kw not in kw_by_norm:
                continue
            serp_item = (item.get("ranked_serp_element") or {}).get("serp_item") or {}
            pos = serp_item.get("rank_absolute")
            if pos is not None:
                try:
                    out[kw_by_norm[kw]] = (int(pos), True)
                except (TypeError, ValueError):
                    pass
    matched = sum(1 for rank, _ in out.values() if rank is not None)
    print(f"[dataforseo] ranked_keywords matched {matched}/{len(keywords)} tracked keywords")

    # --- Fallback: per-keyword SERP for the misses ---
    # A keyword missing from the bulk result is NOT measured. The bulk call is
    # capped at the domain's top 1000 keywords, so absence there means "not in
    # the top 1000", not "does not rank". Only the SERP lookup can settle it.
    missed = [kw for kw in keywords if out[kw][0] is None]
    if missed:
        print(f"[dataforseo] {len(missed)} keyword(s) not in bulk ranks — SERP fallback")
        domain_check = cfg.brand_domain.replace("www.", "").lower()
        for kw in missed:
            out[kw] = _serp_rank_for_keyword(kw, domain_check, cfg)
            time.sleep(0.2)

    unmeasured = [kw for kw, (_, ok) in out.items() if not ok]
    if unmeasured:
        print(f"[dataforseo] rank UNMEASURED for {len(unmeasured)}/{len(keywords)} "
              f"keyword(s) — lookup failed, not scored as zero")
    return out


def _serp_rank_for_keyword(keyword: str, domain_check: str,
                           cfg: CustomerConfig) -> tuple[int | None, bool]:
    """Find the brand domain's organic position in one keyword's SERP.

    Returns (rank, measured). THE SECOND VALUE IS THE POINT.

    "No rank" has two completely different meanings and this function used to
    return None for both: the SERP came back and the domain is not in it (a
    real zero, and exactly what the product exists to report), or the lookup
    failed and we know nothing. Scoring the second as a zero charges the
    customer up to 60% of their SEO score for a DataForSEO outage.

    dfs_post already tells them apart — it returns None on any failure and a
    list (possibly empty) on success. Callers threw that away with `result or
    []`, which is where the information was lost.
    """
    result = dfs_post(cfg, "/v3/serp/google/organic/live/advanced", [{
        "keyword": keyword,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
    }])
    if result is None:
        return None, False
    for res in result:
        for item in (res.get("items") or []):
            if item.get("type") != "organic":
                continue
            url = (item.get("url") or item.get("domain") or "").lower()
            if domain_check in url:
                pos = item.get("rank_absolute")
                if pos is not None:
                    try:
                        return int(pos), True
                    except (TypeError, ValueError):
                        return None, True
    # The SERP answered and the domain is not in it. Measured, and the answer
    # is "you do not rank" — which must keep scoring as a zero.
    return None, True


def _real_keyword_data(keywords: list[str], cfg: CustomerConfig) -> dict:
    volume     = _fetch_volume(keywords, cfg)
    difficulty = _fetch_difficulty(keywords, cfg)
    ranks      = _fetch_ranks(keywords, cfg)
    return {
        kw: {
            "rank_position":      ranks.get(kw, (None, True))[0],
            "rank_measured":      ranks.get(kw, (None, True))[1],
            "keyword_difficulty": difficulty.get(kw),
            "monthly_volume":     volume.get(kw),
        }
        for kw in keywords
    }


# ── Real: domain authority ────────────────────────────────────────────────────

def get_domain_rating(cfg: CustomerConfig) -> int:
    """Domain authority as 0-100. DataForSEO's backlinks `rank` is 0-1000, so it's
    scaled by /10. Returns 50 (neutral) on stubs or any failure — same fallback the
    Ahrefs client used, so the scorer's DA input is never None."""
    if cfg.use_stubs or not cfg.brand_domain:
        return 50

    result = dfs_post(cfg, "/v3/backlinks/bulk_ranks/live", [{"targets": [cfg.brand_domain]}])
    for res in (result or []):
        for row in (res.get("items") or []):
            rank = row.get("rank")
            if rank is not None:
                try:
                    dr = max(0, min(100, round(int(rank) / 10)))
                    print(f"[dataforseo] Domain authority for {cfg.brand_domain}: {dr} (rank {rank}/1000)")
                    return dr
                except (TypeError, ValueError):
                    pass
    print(f"[dataforseo] Domain authority unavailable for {cfg.brand_domain} — using 50")
    return 50


# ── Public API (matches the former ahrefs.py contract) ────────────────────────

def get_keyword_data(keywords: list[str], cfg: CustomerConfig) -> dict:
    """Return {keyword: {rank_position, rank_measured, keyword_difficulty, monthly_volume}}.
    Routes to stub or real based on cfg.use_stubs."""
    if not keywords:
        return {}
    if cfg.use_stubs:
        print(f"[dataforseo] STUB — fake data for {len(keywords)} keywords")
        return _stub_keyword_data(keywords)
    print(f"[dataforseo] Fetching real data for {len(keywords)} keywords")
    return _real_keyword_data(keywords, cfg)
