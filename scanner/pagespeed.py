"""
Google PageSpeed Insights client — returns page speed and on-page SEO scores.

Fetches both the Lighthouse performance score and the Lighthouse SEO audit
score (mobile strategy) in a single API call. The SEO audit checks things
like meta descriptions, canonical tags, link text, robots.txt, and structured
data — actual on-page SEO signals rather than just load speed.

No cost; 25,000 requests/day free tier. API key optional but recommended.

Retries the mobile lab call a few times — PSI "Something went wrong" errors are
often transient on heavy sites. Returns None for any score it genuinely cannot
measure after retries; the caller treats None as "unavailable" and never
substitutes a placeholder value.
"""

import time
import requests
from config import CustomerConfig

PAGESPEED_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
_MAX_ATTEMPTS = 3
_STUB_SCORES = (70, 70)  # only used in cfg.use_stubs local-test mode

# Note shown on the dashboard when page speed couldn't be measured at all. Keep
# each under 255 chars (the scores.page_speed_note column cap). The default
# covers the most common cause — pages too large/slow for Lighthouse to finish
# within the analysis window — and points the user at the actionable fix.
_DEFAULT_NOTE = (
    "Lighthouse couldn't analyze this page — most often because it's too large "
    "or slow to load. Try a more specific URL (e.g. a single product or landing "
    "page) in Settings → Site URL, then re-scan."
)
# Map Lighthouse runtimeError codes to friendlier, actionable guidance. Codes
# not listed here fall back to _DEFAULT_NOTE.
_RUNTIME_ERROR_NOTES = {
    "ERRORED_DOCUMENT_REQUEST": "Lighthouse couldn't load this page (the request errored). Check the URL is reachable and not behind a login or firewall.",
    "FAILED_DOCUMENT_REQUEST":  "Lighthouse couldn't load this page (the request failed). Check the URL is reachable and not behind a login or firewall.",
    "DNS_FAILURE":              "Lighthouse couldn't resolve this domain. Check the Site URL in Settings is spelled correctly.",
    "NO_FCP":                   "Lighthouse loaded the page but it never rendered visible content in time — usually a page that's too heavy or blocked by scripts. Try a more specific URL in Settings.",
    "NO_DCL":                   "Lighthouse loaded the page but it never finished loading in time — usually a page that's too heavy. Try a more specific URL in Settings.",
    "NOT_HTML":                 "The Site URL doesn't return an HTML page, so Lighthouse can't analyze it. Point Settings → Site URL at a normal web page.",
    "PROTOCOL_TIMEOUT":         "Lighthouse timed out — the page is too large or slow to analyze. Try a more specific URL (e.g. a single product page) in Settings.",
}


def _note_for(code: str = None) -> str:
    """Pick the dashboard-facing explanation for a page-speed failure."""
    return _RUNTIME_ERROR_NOTES.get(code, _DEFAULT_NOTE)


def get_site_health(cfg: CustomerConfig) -> tuple:
    """
    Fetch PageSpeed Insights scores for the customer's site (mobile strategy —
    the SEO-relevant view, since Google ranks on mobile-first indexing).

    Returns (page_speed_score, seo_audit_score, page_speed_note):
      - page_speed_score / seo_audit_score: int 0-100 when measured, or None
        when PageSpeed could not produce that score after retries.
      - page_speed_note: a short, user-facing explanation of why page speed
        couldn't be measured, or None when it was measured fine. The caller
        forwards it to the dashboard so users see *why* the signal is missing.
    Callers MUST treat a None score as "unavailable" and never substitute a number.
    """
    if cfg.use_stubs:
        return _STUB_SCORES + (None,)

    params = {
        "url":      cfg.site_url,
        "strategy": "mobile",
        "category": ["performance", "seo"],
    }
    if cfg.google_api_key:
        params["key"] = cfg.google_api_key

    last_err = "unknown error"
    last_error_code = None  # Lighthouse runtimeError code, when the API gave one
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = requests.get(PAGESPEED_URL, params=params, timeout=90)
            if not resp.ok:
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            else:
                body = resp.json()
                runtime_error = body.get("lighthouseResult", {}).get("runtimeError", {})
                if runtime_error.get("code") and runtime_error["code"] != "NO_ERROR":
                    last_error_code = runtime_error["code"]
                    last_err = f"Lighthouse: {runtime_error.get('message', last_error_code)}"
                else:
                    categories = body.get("lighthouseResult", {}).get("categories", {})
                    raw_perf = categories.get("performance", {}).get("score")
                    raw_seo  = categories.get("seo", {}).get("score")
                    if raw_perf is None and raw_seo is None:
                        last_err = "no score data in response"
                    else:
                        page_speed = round(float(raw_perf) * 100) if raw_perf is not None else None
                        seo_audit  = round(float(raw_seo)  * 100) if raw_seo  is not None else None
                        print(f"[pagespeed] {cfg.site_url} — speed={page_speed} seo={seo_audit} (attempt {attempt})")
                        # Even on success a single category can be missing; only
                        # attach a note when page speed itself is unavailable.
                        note = _note_for(last_error_code) if page_speed is None else None
                        return page_speed, seo_audit, note
        except Exception as e:
            # A requests connection error quotes the full URL, which holds the key,
            # and last_err goes to scan.log.
            last_err = str(e).replace(cfg.google_api_key, "***") if cfg.google_api_key else str(e)

        print(f"[pagespeed] attempt {attempt}/{_MAX_ATTEMPTS} failed for {cfg.site_url}: {last_err}")
        if attempt < _MAX_ATTEMPTS:
            time.sleep(2 * attempt)  # backoff: 2s, then 4s

    print(f"[pagespeed] all {_MAX_ATTEMPTS} attempts failed for {cfg.site_url}: {last_err} — reporting unavailable")
    return None, None, _note_for(last_error_code)
