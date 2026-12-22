"""
Palomar Monitor by 97th Floor, scanner entry point.

The API server starts this as a subprocess for each scan. Everything the scan
needs (keywords, competitors, score history, persona answers, open tasks for
dedup) arrives in the submission file, and the result is written to --output,
where the server collects it.

    python run_scan.py --customer-file customer.json --submit submit.json --output result.json

Local environment (PALOMAR_MONITOR_ENV=local): the customer is read from local/customer.json
and the submission from LOCAL_SUBMIT_FILE, and the payload is printed:

    PALOMAR_MONITOR_ENV=local python run_scan.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

import environment
import dataforseo
import ai_engines
import persona
import scorer
import task_generator
import pagespeed
from config import CustomerConfig, update_customer, send_alert, normalize_domain


# ── Scan pipeline ──────────────────────────────────────────────────────────────

def _keyword_rows_from_submit(submit: dict) -> list:
    """Normalise the submitted keyword list.

    Lowercase, collapse internal whitespace, drop blanks, de-duplicate keeping
    first occurrence. It has to stay identical: the keyword string is the join
    key for citations, keyword_history and task dedup, so a change in casing or
    spacing here silently splits a customer's history in two.
    """
    seen = set()
    rows = []
    for r in (submit.get('keywords') or []):
        raw = (r.get('keyword') or '') if isinstance(r, dict) else ''
        kw = ' '.join(raw.lower().split())
        if not kw or kw in seen:
            continue
        seen.add(kw)
        rows.append({'keyword': kw, 'custom_query': (r.get('custom_query') or '').strip()})
    return rows


def _competitor_map_from_submit(submit: dict) -> dict:
    """{name: {id, domain}}.

    The id comes from the submission because the citation rows reference the
    competitor record by it; the scanner cannot invent one. Domains are
    normalised for the same reason keywords are.
    """
    out = {}
    for c in (submit.get('competitors') or []):
        name = (c.get('name') or '').strip()
        competitor_id = str(c.get('id') or '').strip()
        if not name or not competitor_id:
            continue
        out[name] = {'id': competitor_id, 'domain': normalize_domain(c.get('domain', ''))}
    return out


def _scan_config_from_submit(submit: dict) -> dict:
    """The customer-editable scan settings, previously read back out of the
    instance via the /scanner/v1/scan-flag route. Same keys, so
    persona.resolve_prompts needs no change."""
    return {
        'scan_mode':       submit.get('scan_mode', ''),
        'persona_role':    submit.get('persona_role', ''),
        'persona_problem': submit.get('persona_problem', ''),
        'persona_segment': submit.get('persona_segment', ''),
    }


def _apply_submission_to_config(cfg: CustomerConfig, submit: dict) -> dict:
    """Let the submitted values win for anything the customer can edit.

    The application properties are the only place the customer can edit these,
    and the customer file is a cache of them. Without this, a customer who changed
    their brand domain in Scan Settings would have the scanner scan and stamp the
    old brand while the dashboard filters on the new one, which leaves the dashboard
    blank with no error. Same for site_url, brand_type and brand_name. Returns the
    changes so the caller can write them back and keep the Slack monitor report honest.

    NOT license_tier. That comes from the customer file only, so a submission
    cannot grant itself premium.
    """
    changed = {}

    domain = normalize_domain(submit.get('brand_domain') or '')
    if domain and domain != cfg.brand_domain:
        print(f"[run_scan] brand_domain {cfg.brand_domain!r} -> {domain!r} (from the submission)")
        cfg.brand_domain = domain
        changed['brand_domain'] = domain

    for attr, key in (('site_url', 'site_url'),
                      ('brand_type', 'brand_type'),
                      ('brand_name', 'brand_name')):
        val = submit.get(key)
        if val is None or val == '':
            continue
        if getattr(cfg, attr, None) != val:
            print(f"[run_scan] {attr} -> {val!r} (from the submission)")
            setattr(cfg, attr, val)
            changed[key] = val

    return changed


_ENGINE_LABELS = {
    "chatgpt":              "ChatGPT",
    "claude":               "Claude",
    "google_ai_overviews":  "Google AI Overviews",
    "google_ai_mode":       "Google AI Mode",
    "gemini":               "Gemini",
}


def _scan_health(active_engines: list, outcome, seo: dict) -> dict:
    """What went wrong this scan, phrased for a customer admin.

    Two failure modes, deliberately kept apart, because they mean opposite
    things and the old code showed neither:

      failed        - the engine never answered. Its keywords were excluded
                      from scoring, so the score is measured over fewer
                      engines than the customer is paying for.
      no AI answer  - the call succeeded and the surface carried no AI answer
                      (Google shows AI Overviews selectively). Also excluded,
                      but it is normal rather than broken.

    `partial` is what the dashboard keys its banner off: true means this score
    is not comparable, like for like, with a clean one.

    ── Why SEO availability belongs here too ───────────────────────────────────
    `seo` is REQUIRED, not optional, and that is deliberate: an optional
    parameter can be silently forgotten by a future caller and the feature dies
    without a single test going red. Missing it is a TypeError.

    It carries {page_speed, seo_audit, ranks_measured, ranks_total}. All three
    signals can be unavailable, and when they are, compute_seo_score DROPS the
    component and re-normalizes the rest — correct for the score, but it means
    the number is computed over a different component set than a clean scan.
    That is the literal definition of `partial` above, and until now the field
    only ever considered the AI engines. A scan where PageSpeed timed out could
    move the SEO score by a third and still report itself clean.
    """
    failed = outcome.failed_only(active_engines) if outcome else []
    silent = outcome.silent_only(active_engines) if outcome else []
    scored = outcome.answered(active_engines) if outcome else list(active_engines)

    def label(names):
        return ", ".join(_ENGINE_LABELS.get(n, n) for n in names)

    warnings = []
    if failed:
        warnings.append(
            f"{label(failed)} did not respond, so this score is measured "
            f"without {'it' if len(failed) == 1 else 'them'}."
        )
    if silent:
        warnings.append(
            f"{label(silent)} returned no AI answer for any keyword this scan, "
            f"so {'it was' if len(silent) == 1 else 'they were'} excluded from scoring."
        )
    # Page speed and the SEO audit come from ONE PageSpeed call with
    # category=[performance, seo], so in practice they are both-or-neither.
    # Handled separately anyway, because the scorer treats them independently
    # and a future change could make them arrive separately too.
    speed_missing = seo.get("page_speed") is None
    audit_missing = seo.get("seo_audit") is None
    if speed_missing and audit_missing:
        warnings.append(
            "Page speed and technical SEO could not be measured this scan, so "
            "this score is not directly comparable with a complete one."
        )
    elif speed_missing:
        warnings.append(
            "Page speed could not be measured this scan, so it is excluded "
            "from the SEO score."
        )
    elif audit_missing:
        warnings.append(
            "Technical SEO could not be measured this scan, so it is excluded "
            "from the SEO score."
        )

    # Ranks that were never looked up. NOT the same as ranking nowhere, which
    # is a real result and is scored as a zero — see compute_seo_score.
    ranks_total = seo.get("ranks_total") or 0
    ranks_missed = ranks_total - (seo.get("ranks_measured") or 0)
    if ranks_missed > 0:
        warnings.append(
            f"Search rankings could not be checked for {ranks_missed} of "
            f"{ranks_total} keyword(s), so they are excluded from the SEO "
            f"score rather than counted as unranked."
        )

    seo_degraded = speed_missing or audit_missing or ranks_missed > 0

    return {
        "partial":           bool(failed or silent or seo_degraded),
        "engines_scored":    [_ENGINE_LABELS.get(e, e) for e in scored],
        "engines_failed":    [_ENGINE_LABELS.get(e, e) for e in failed],
        "engines_no_answer": [_ENGINE_LABELS.get(e, e) for e in silent],
        "seo_signals_missing": seo_degraded,
        "warnings":          warnings,
    }


def build_payload(cfg: CustomerConfig, submit: dict) -> dict:
    """
    Run the full scan pipeline for a single customer and return the assembled
    result payload.

    `submit` holds every input: keywords, competitors, score history, the persona
    answers and scan mode, and the open tasks used for dedup.
    """
    print(f"\n{'='*60}")
    print(f"Palomar Monitor Scan — {cfg.customer_id}")
    print(f"Domain: {cfg.brand_domain}")
    print(f"Stub mode: {cfg.use_stubs}  |  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    print(f"{'='*60}\n")

    # ── 1. Read context from the submission ───────────────────────────────────
    # Brand first: the submission is authoritative for anything the customer can
    # edit. Applying it BEFORE the pipeline runs matters — brand_domain is read in
    # 20 places, from the crawler through citation matching to the payload stamp,
    # and a half-applied brand would scan one domain and stamp another.
    brand_changes   = _apply_submission_to_config(cfg, submit)
    if brand_changes:
        # Write back immediately, not after the scan. If the scan then fails, the
        # customer file should still reflect what the customer actually configured.
        try:
            update_customer(cfg.customer_id, brand_changes)
        except Exception as e:
            # Not fatal: cfg is already correct in memory, so THIS scan is right.
            # But say so, because the drift will simply recur next scan.
            print(f"[run_scan] WARNING: could not persist brand changes "
                  f"{sorted(brand_changes)} for {cfg.customer_id}: {e}")

    competitor_map  = _competitor_map_from_submit(submit)
    score_history   = [int(h) for h in (submit.get('score_history') or [])]
    keyword_rows    = _keyword_rows_from_submit(submit)
    scan_config     = _scan_config_from_submit(submit)

    # ── License tier enforcement ───────────────────────────────────────────────
    is_premium = cfg.license_tier == 'premium'
    keyword_limit    = 50 if is_premium else 5
    competitor_limit = 10 if is_premium else 0
    # Free tier is limited to a single AI surface (Store pricing table); premium
    # gets all engines. This list drives BOTH which engines are queried and the
    # scoring denominators, so a free user is scored fairly on what they receive.
    active_engines = ai_engines.ENGINES if is_premium else ai_engines.FREE_ENGINES
    if not is_premium:
        print(f"[run_scan] Tier 'free': engines limited to {active_engines}")

    if len(keyword_rows) > keyword_limit:
        print(f"[run_scan] Tier '{cfg.license_tier}': capping keywords {len(keyword_rows)} → {keyword_limit}")
        keyword_rows = keyword_rows[:keyword_limit]

    active_keywords = [r["keyword"] for r in keyword_rows]
    custom_queries  = {r["keyword"]: r["custom_query"] for r in keyword_rows if r.get("custom_query")}

    if competitor_limit == 0:
        print(f"[run_scan] Tier 'free': competitor tracking disabled")
        competitor_map = {}
    elif len(competitor_map) > competitor_limit:
        print(f"[run_scan] Tier 'premium': capping competitors {len(competitor_map)} → {competitor_limit}")
        competitor_map = dict(list(competitor_map.items())[:competitor_limit])

    competitor_domains = {
        name: data["domain"]
        for name, data in competitor_map.items()
        if data.get("domain")
    }

    print(f"[run_scan] {len(competitor_map)} competitors | {len(score_history)} prior scores | {len(active_keywords)} active keywords")

    # ── 2. DataForSEO — enrich active keywords ────────────────────────────────
    print("\n[run_scan] Step 2: Fetching search rank data from DataForSEO...")
    ahrefs_data = dataforseo.get_keyword_data(active_keywords, cfg)

    keywords_payload = []
    for kw_text in active_keywords:
        data  = ahrefs_data.get(kw_text, {})
        entry = {"keyword": kw_text}
        if data.get("rank_position") is not None:
            entry["rank_position"] = data["rank_position"]
        # Whether the rank was actually LOOKED UP, as distinct from looked up
        # and not found. The scorer needs it to tell a real zero from an
        # outage; see compute_seo_score. Defaults True everywhere, so a keyword
        # missing this field keeps scoring the harsher, pre-existing way rather
        # than silently inflating.
        entry["rank_measured"] = data.get("rank_measured", True)
        if data.get("keyword_difficulty") is not None:
            entry["keyword_difficulty"] = data["keyword_difficulty"]
        if data.get("monthly_volume") is not None:
            entry["monthly_volume"] = data["monthly_volume"]
        keywords_payload.append(entry)

    # ── 3. AI engines — query for citations ───────────────────────────────────
    # One prompt per keyword per engine, resolved custom_query > persona-generated
    # > generic template (persona.resolve_prompts / PERSONA_PROMPTS_SPEC.md).
    print("\n[run_scan] Step 3: Querying AI engines for citations...")
    prompts = persona.resolve_prompts(cfg, active_keywords, custom_queries,
                                      competitor_domains, scan_config)
    engine_outcome = ai_engines.EngineOutcome()
    raw_citations = ai_engines.query_engines(
        keywords=active_keywords,
        target_domain=cfg.brand_domain,
        competitors=competitor_domains,
        cfg=cfg,
        prompts=prompts,
        engines=active_engines,
        outcome=engine_outcome,
    )

    # Score against the engines that actually ANSWERED, not the ones we were
    # entitled to ask. An engine that timed out was not queried in any
    # meaningful sense, and counting it in the denominator silently lowers the
    # customer's score — which the trend line then reports as a real decline.
    # Same reasoning the free-tier subset already relies on.
    responded_engines = engine_outcome.responded(active_engines)
    dead_engines = engine_outcome.failed_only(active_engines)
    if dead_engines:
        print(f"[run_scan] PARTIAL SCAN — no response from {dead_engines}; "
              f"scoring against {responded_engines}")

    # A successful request is not an answer. Google returns a perfectly healthy
    # SERP with no AI Overview in it whenever it decides not to show one, and
    # scoring that as "the brand was not cited" charges the customer for a
    # question nobody asked. Score against the engines that actually produced an
    # AI answer, and count only those (keyword x engine) pairs.
    scored_engines = engine_outcome.answered(active_engines)
    silent_engines = engine_outcome.silent_only(active_engines)
    if silent_engines:
        print(f"[run_scan] NO AI ANSWER from {silent_engines} on any keyword — "
              f"excluded from scoring (this is not the same as being uncited)")

    if not responded_engines:
        # Every engine failed. Recording a score here would write a near-zero
        # data point that looks like a catastrophic visibility collapse and
        # would poison the trend permanently. Fail the scan instead.
        raise RuntimeError(
            f"No AI engine responded this scan (asked: {active_engines}). "
            f"Refusing to record a score from zero successful engines."
        )

    if not scored_engines:
        # Every engine answered the phone and none of them said anything. Same
        # reasoning as above: a score built on zero real answers is not a low
        # score, it is no measurement, and writing it poisons the trend.
        raise RuntimeError(
            f"No AI engine produced an answer this scan (responded: {responded_engines}). "
            f"Refusing to record a score from zero answers."
        )

    scored_pairs = engine_outcome.answered_pairs(scored_engines)
    print(f"[run_scan] Scoring against {scored_engines} over {scored_pairs} answered pair(s)")

    citations_payload = []
    for c in raw_citations:
        entry = {k: v for k, v in c.items() if not k.startswith("_")}
        competitor_name = c.get("_competitor_name")
        if competitor_name and competitor_name in competitor_map:
            entry["competitor_id"] = competitor_map[competitor_name]["id"]
        citations_payload.append(entry)

    # ── 4. Score ───────────────────────────────────────────────────────────────
    print("\n[run_scan] Step 4: Computing scores...")
    domain_rating              = dataforseo.get_domain_rating(cfg)
    page_speed, seo_audit, page_speed_note = pagespeed.get_site_health(cfg)

    scorer_keywords = []
    for kw in keywords_payload:
        aio_present = any(
            cfg.brand_domain in c.get("cited_url", "")
            for c in citations_payload
            if _citation_matches_keyword(c, kw["keyword"])
        )
        scorer_keywords.append({
            "keyword":       kw["keyword"],
            "rank_position": kw.get("rank_position"),
            "aio_presence":  aio_present,
        })
        kw["aio_presence"] = aio_present

    scores = scorer.score_scan(
        citations=[c for c in citations_payload if cfg.brand_domain in c.get("cited_url", "")],
        keywords=scorer_keywords,
        score_history=score_history,
        cfg=cfg,
        domain_rating=domain_rating,
        page_speed=page_speed,
        seo_audit=seo_audit,
        engines=scored_engines,
        answered_pairs=scored_pairs,
    )

    # ── 5. Generate tasks ─────────────────────────────────────────────────────
    print("\n[run_scan] Step 5: Generating recommended tasks...")
    # Dedup input comes from the submission. The dedup key is
    # (task_type, keyword-parsed-out-of-the-description-prose), so it stays here
    # with the regex that parses it.
    existing_tasks  = [
        t for t in (submit.get('open_tasks') or [])
        if isinstance(t, dict) and t.get('task_type')
    ]
    tasks_payload   = task_generator.generate_tasks(
        citations=citations_payload,
        keywords=keywords_payload,
        scores=scores,
        score_history=score_history,
        competitor_map=competitor_map,
        cfg=cfg,
        existing_tasks=existing_tasks,
    )

    # ── 6b. Per-keyword history rollup (trajectory sparklines) ──────────────────
    # One lightweight record per keyword this scan for the keyword history table
    # (never wiped, unlike citations) so the Keywords tab can chart each keyword over
    # time: brand citation count, AIO presence, and search rank. Brand citations =
    # citations for this keyword with NO competitor_id (competitor rows carry one).
    # Keyword Trajectory is a PREMIUM-only feature (Store pricing table), so free
    # tier accrues no history rows — the Keywords tab gates the panel client-side too.
    keyword_history_payload = []
    if is_premium:
        for kw in keywords_payload:
            kw_text = kw["keyword"]
            brand_cites = sum(
                1 for c in citations_payload
                if c.get("source_keyword") == kw_text and not c.get("competitor_id")
            )
            entry = {
                "keyword":              kw_text,
                "brand_citation_count": brand_cites,
                "aio_present":          bool(kw.get("aio_presence")),
            }
            if kw.get("rank_position") is not None:
                entry["search_rank"] = kw["rank_position"]
            keyword_history_payload.append(entry)

    # ── 6. Assemble payload ────────────────────────────────────────────────────
    # Drop any sub-scores PageSpeed couldn't measure (None) so the
    # API leaves those columns empty — the dashboard then shows "Unavailable"
    # instead of a fabricated number, and the SEO score was already re-weighted
    # to exclude them.
    scores_payload = {k: v for k, v in scores.items() if v is not None}
    # When page speed couldn't be measured, carry the human-readable reason so
    # the dashboard can explain *why* the signal is missing (e.g. page too big).
    if page_speed is None and page_speed_note:
        scores_payload["page_speed_note"] = page_speed_note

    payload = {
        "scan_date":            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scores":               scores_payload,
        "brand_domain":         normalize_domain(cfg.brand_domain),  # stamped onto score + task rows by the API
        # Tier self-heal: the customer file is the authoritative tier (this is what
        # the scan-time caps enforce), and every scan mirrors it to the application.
        "license_tier":         cfg.license_tier,
        "_existing_task_count": len(existing_tasks),  # monitor metadata, ignored by the API
        # What did NOT work this scan, in words a customer admin can act on.
        # Without this the dashboard cannot tell a three-engine score from a
        # four-engine one: the numbers arrive identical and the trend line
        # compares them as though they measured the same thing.
        "scan_health":          _scan_health(active_engines, engine_outcome, {
            "page_speed":     page_speed,
            "seo_audit":      seo_audit,
            "ranks_measured": sum(1 for k in keywords_payload
                                  if k.get("rank_measured", True)),
            "ranks_total":    len(keywords_payload),
        }),
    }
    if keywords_payload:
        payload["keywords"] = keywords_payload
    if citations_payload:
        payload["citations"] = citations_payload
    if tasks_payload:
        payload["tasks"] = tasks_payload
    if keyword_history_payload:
        payload["keyword_history"] = keyword_history_payload

    print(f"\n[run_scan] Payload summary:")
    print(f"  Scores:             {scores}")
    print(f"  Keywords (active):  {len(keywords_payload)}")
    print(f"  Citations:          {len(citations_payload)}")
    print(f"  Tasks generated:    {len(tasks_payload)}")
    print(f"  Keyword history:    {len(keyword_history_payload)}")

    return payload


def _citation_matches_keyword(citation: dict, keyword: str) -> bool:
    """Persona-generated questions usually don't contain the literal keyword, so
    match on the source_keyword stamp first; the query-substring check remains as
    a fallback for rows produced before the stamp existed."""
    source = citation.get("source_keyword", "")
    if source:
        return source.lower() == keyword.lower()
    return keyword.lower() in citation.get("query", "").lower()


def _post_slack(webhook_url: str, text: str):
    """Post a message to Slack via incoming webhook."""
    if not webhook_url:
        return
    try:
        body = json.dumps({"text": text}).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f"[monitor] Slack post failed: {e}")


def _scan_needs_report(success: bool, is_healthy: bool, anomalies: list[str]) -> bool:
    """Whether a scan warrants a #palomar-monitor post. Healthy, clean scans stay
    SILENT so the channel scales to many customers without per-scan spam — we only
    surface scans that need attention: failures, degraded scans, or any non-benign
    anomaly. 'Real data …' anomalies are benign explanations (e.g. low presence on
    one engine, real zero-rank) and do not, on their own, warrant a report."""
    if not success or not is_healthy:
        return True
    return any(not a.startswith("Real data") for a in anomalies)


def post_monitor_report(cfg: CustomerConfig, payload: dict | None, success: bool, error_msg: str = "", existing_task_count: int = 0):
    """
    Analyze the scan payload and post a health report to #palomar-monitor.
    Called after every scan attempt, but only POSTS when the scan needs attention
    (see _scan_needs_report) — healthy, clean scans are logged locally and skipped
    so the channel stays signal-rich as the customer base grows. Hard failures also
    fire an SNS alert separately (see run_customer).
    """
    if not cfg.slack_monitor_webhook:
        return

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    anomalies = []
    suggestions = []

    if not success or payload is None:
        status_line = f"*Scan Status:* SCAN FAILED ✗\n*Error:* {error_msg or 'Unknown error'}"
        report = (
            f"*Palomar Monitor Daily Monitor — {today}*\n\n"
            f"{status_line}\n"
            f"*Brand:* {cfg.brand_domain} ({cfg.brand_type})\n\n"
            f"*Improvement Note:* Skipped — scan not healthy."
        )
        _post_slack(cfg.slack_monitor_webhook, report)
        return

    scores      = payload.get("scores", {})
    keywords    = payload.get("keywords", [])
    citations   = payload.get("citations", [])
    tasks       = payload.get("tasks", [])

    overall     = scores.get("overall")
    aio         = scores.get("aio")
    seo         = scores.get("seo")
    trend       = scores.get("trend", "unknown")

    # ── Engine coverage ────────────────────────────────────────────────────────
    engines_seen = set(c.get("ai_engine", "") for c in citations)
    expected_engines = {"chatgpt", "claude", "google_ai_overviews", "google_ai_mode"}
    missing_engines = expected_engines - engines_seen

    # ── Anomaly: scores suspicious ─────────────────────────────────────────────
    if overall is None or aio is None or seo is None:
        anomalies.append("Possible error — one or more scores are null (scorer may have failed).")
    elif overall == aio == seo:
        anomalies.append(f"Possible error — all three scores identical ({overall}). Scorer may not be differentiating AIO vs SEO signals.")

    # ── Anomaly: no citations ──────────────────────────────────────────────────
    if not citations:
        anomalies.append("Possible error — zero citations returned. AI engines may have failed or brand has no AI presence yet.")
    elif len(citations) < 3:
        anomalies.append(f"Real data (possibly) — only {len(citations)} citation(s). Brand may have limited AI visibility, or engines returned sparse results this run.")

    # ── Anomaly: engines that FAILED or never answered ─────────────────────────
    #
    # This reads the scan's own record of what happened rather than inferring it
    # from the results, which is why it exists. "chatgpt returned no citations"
    # used to be classified as "Real data — brand may simply have low presence
    # on chatgpt" — a benign explanation that suppressed the report entirely. On
    # 2026-08-31 that sentence was printed while the DataForSEO ChatGPT scraper
    # had returned HTTP 500 on all four keywords. The engine had not found the
    # brand absent; it had never been asked. A monitor that cannot tell those
    # apart reports "healthy" on a scan that half ran.
    health = (payload or {}).get("scan_health") or {}
    for engine in health.get("engines_failed") or []:
        anomalies.append(
            f"Possible error — {engine} did not respond at all this scan. "
            f"The score was computed without it."
        )
    for engine in health.get("engines_no_answer") or []:
        anomalies.append(
            f"Real data — {engine} returned no AI answer for any keyword. "
            f"Excluded from scoring rather than counted as an absence."
        )
    if health and health.get("seo_signals_missing"):
        anomalies.append(
            "Possible error — an SEO signal was unavailable, so the SEO score "
            "is computed over fewer components than a clean scan."
        )

    # ── Anomaly: missing engines ───────────────────────────────────────────────
    for engine in missing_engines:
        other_engines_ok = len(engines_seen - {engine}) > 0
        if other_engines_ok:
            anomalies.append(f"Real data — {engine} returned no citations but other engines did. Brand may simply have low presence on {engine}.")
        else:
            anomalies.append(f"Possible error — {engine} returned no citations and no other engines returned results either. May be a broader pipeline failure.")

    # ── Anomaly: keyword ranks all zero ───────────────────────────────────────
    active_kw = [k for k in keywords if k.get("active") is not False]
    ranked_kw = [k for k in active_kw if k.get("rank_position") and k["rank_position"] > 0]
    if active_kw and not ranked_kw:
        if citations:
            anomalies.append("Real data (likely) — all keyword search ranks are 0 or missing, but AI citations came back normally. Ahrefs rank data may not have returned or brand is not ranking for these terms.")
        else:
            anomalies.append("Possible error — zero keyword ranks AND zero citations. Broad data failure likely.")

    # ── Anomaly: placeholder competitors ──────────────────────────────────────
    competitors_with_citations = set(c.get("competitor_id", "") for c in citations if c.get("competitor_id"))
    # Check for placeholder-looking domains in competitor names from citations
    placeholder_signals = [c for c in citations if any(p in c.get("cited_url", "") for p in ["example.com", "alpha", "beta", "gamma"])]
    if placeholder_signals:
        anomalies.append("Configuration issue — placeholder competitor domains (example.com/alpha/beta/gamma) detected in citations. Update competitors in Scan Settings to real domains.")

    # ── Anomaly: task quality ──────────────────────────────────────────────────
    if tasks:
        task_types = [t.get("task_type") for t in tasks]
        if len(set(task_types)) == 1 and len(tasks) > 2:
            anomalies.append(f"Possible issue — all {len(tasks)} tasks are the same type ({task_types[0]}). Task generator may not be diversifying recommendations.")
    elif not tasks and existing_task_count == 0:
        anomalies.append("Possible issue — no tasks generated and no existing open tasks. Task generator may not have found actionable signals.")

    # ── Health determination ───────────────────────────────────────────────────
    hard_failures = [a for a in anomalies if a.startswith("Possible error")]
    # A partial scan is never "healthy", whatever the numbers look like. The
    # anomalies above already add a hard failure for each dead engine; this
    # makes the rule explicit so a future benign-sounding rewording of those
    # strings cannot quietly restore the old behaviour.
    # ⛔ DELIBERATELY NARROWER THAN THE CUSTOMER-FACING `partial`, AND NOT AN
    # OVERSIGHT. `partial` is true when an engine returned no AI answer, which
    # is NORMAL — Google shows AI Overviews selectively — and is worth telling
    # the customer without paging us about it. Same for an unavailable SEO
    # signal: it raises an anomaly above, which is enough to post a report via
    # _scan_needs_report, but it does not make the scan DEGRADED. Only a dead
    # engine does that. Tried widening this to health["partial"] on 2026-09-25;
    # it correctly broke test_no_ai_answer_alone_does_not_raise_an_alarm.
    partial_scan = bool(health.get("engines_failed"))
    is_healthy = (success and not hard_failures and not partial_scan
                  and citations and overall is not None)

    status_icon = "✓ HEALTHY" if is_healthy else "⚠ DEGRADED"
    if not success:
        status_icon = "✗ SCAN FAILED"

    # ── Improvement suggestions (only if healthy) ──────────────────────────────
    improvement_note = "Skipped — scan not healthy."
    if is_healthy:
        signals = []
        if aio is not None and aio < 40:
            signals.append(f"AIO score is low ({aio}/100) — consider expanding content that directly answers the questions AI engines are citing competitors for.")
        if missing_engines:
            signals.append(f"No citations from {', '.join(missing_engines)} — review whether content is structured in a way those engines can surface.")
        if ranked_kw and active_kw:
            low_rank = [k for k in ranked_kw if k.get("rank_position", 0) > 20]
            if len(low_rank) > len(ranked_kw) / 2:
                signals.append(f"{len(low_rank)} of {len(ranked_kw)} ranking keywords are outside the top 20 — prioritize SEO for those terms to improve AI citation likelihood.")
        if seo is not None and aio is not None and seo > aio + 20:
            signals.append(f"SEO score ({seo}) significantly outpaces AIO score ({aio}) — the site ranks well but AI engines aren’t citing it. Focus on answer-style content and structured data.")
        if seo is not None and aio is not None and aio > seo + 20:
            signals.append(f"AIO score ({aio}) significantly outpaces SEO score ({seo}) — AI engines cite the brand but organic rankings lag. Technical SEO and link building could close the gap.")

        if signals:
            improvement_note = " ".join(signals[:2])  # max 2 signals to keep it focused
        else:
            improvement_note = "No improvements flagged today — data looks clean."

    # ── Assemble report ────────────────────────────────────────────────────────
    aio_pct    = f"{aio}/100" if aio is not None else "N/A"
    seo_pct    = f"{seo}/100" if seo is not None else "N/A"
    overall_pct = f"{overall}/100" if overall is not None else "N/A"

    brand_citations   = [c for c in citations if not c.get("competitor_id")]
    comp_citations    = [c for c in citations if c.get("competitor_id")]
    high_impact_tasks = [t for t in tasks if t.get("impact_estimate") == "high"]

    aio_present_count = sum(1 for k in active_kw if k.get("aio_presence"))

    anomaly_text = "\n".join(f"• {a}" for a in anomalies) if anomalies else "None detected."

    report = (
        f"*Palomar Monitor Daily Monitor — {today}*\n"
        f"*Brand:* {cfg.brand_domain} ({cfg.brand_type})\n\n"
        f"*Scan Status:* {status_icon}\n"
        f"*Premium Tier:* Active\n\n"
        f"*Data Summary:*\n"
        f"• Keywords tracked: {len(active_kw)} | AIO present: {aio_present_count}\n"
        f"• Brand citations: {len(brand_citations)} | Competitor citations: {len(comp_citations)}\n"
        f"• Engines covered: {', '.join(sorted(engines_seen)) or 'none'}\n"
        f"• Scores: Overall {overall_pct} | AIO {aio_pct} | SEO {seo_pct} | Trend: {trend}\n"
        f"• Tasks generated: {len(tasks)}{' (0 new — existing open tasks suppressed duplicates)' if not tasks and existing_task_count > 0 else ''} | High impact open: {len(high_impact_tasks)}\n\n"
        f"*Anomalies:*\n{anomaly_text}\n\n"
        f"*Improvement Note:* {improvement_note}"
    )

    if not _scan_needs_report(success, is_healthy, anomalies):
        print(f"[monitor] Scan healthy + clean for {cfg.customer_id} — Slack report suppressed (no issues)")
        return

    _post_slack(cfg.slack_monitor_webhook, report)
    print(f"[monitor] Issue report posted to Slack for {cfg.customer_id} ({status_icon})")


def run_customer(cfg: CustomerConfig, submit: dict, output_path: str = '') -> bool:
    """
    Run a full scan for a single customer. Returns True on success, False on failure.

    The payload goes to output_path, where the API server collects it, or to stdout
    when there is no output_path.
    """
    try:
        payload = build_payload(cfg, submit)

        if output_path:
            with open(output_path, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh, indent=2)
            print(f"[run_scan] payload written to {output_path}")
            # Stub data must never reach the real monitoring channel.
            if not cfg.use_stubs:
                post_monitor_report(cfg, payload, success=True,
                                    existing_task_count=payload.get("_existing_task_count", 0))
        else:
            print(json.dumps(payload, indent=2))
        return True

    except Exception as e:
        error_msg = f"Scan failed for customer '{cfg.customer_id}': {e}"
        print(f"[run_scan] ERROR: {error_msg}")
        send_alert(
            subject=f"Palomar Monitor scan failed: {cfg.customer_id}",
            message=f"{error_msg}\n\nCustomer: {cfg.customer_id}\nTime: {datetime.now(timezone.utc).isoformat()}",
        )
        if not cfg.use_stubs:
            post_monitor_report(cfg, None, success=False, error_msg=str(e))
        return False


# ── Manual-scan quota ───────────────────────────────────────────────────────
# Premium customers may trigger manual ("Run Scan Now") scans, but every scan
# costs real DataForSEO/Anthropic spend, so they're rate-limited two ways:
#   • a 24-hour cooldown between consecutive manual scans, AND
#   • a rolling cap of 4 manual scans in any trailing 30 days.
# Free tier cannot trigger manual scans at all. Weekly cron + first-setup scans
# are NOT manual and bypass all of this.
MANUAL_SCAN_COOLDOWN_HOURS = 24
MANUAL_SCAN_WINDOW_DAYS     = 30
MANUAL_SCAN_MAX_PER_WINDOW  = 4


def _recent_manual_scans(cfg) -> list[str]:
    """Manual-scan timestamps within the trailing window, oldest→newest (ISO).
    Falls back to the legacy single `last_manual_scan_at` field for rows written
    before manual_scan_history existed."""
    hist = list(cfg.manual_scan_history or [])
    if not hist and cfg.last_manual_scan_at:
        hist = [cfg.last_manual_scan_at]
    cutoff = datetime.now(timezone.utc) - timedelta(days=MANUAL_SCAN_WINDOW_DAYS)
    kept = []
    for ts in hist:
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt >= cutoff:
            kept.append(dt.isoformat())
    return sorted(kept)


def _manual_scan_gate(cfg) -> tuple[bool, str]:
    """Returns (allowed, reason). Enforces, in order: premium-only, the 24h
    cooldown, then the rolling 4-per-30-days cap."""
    if cfg.license_tier != 'premium':
        return False, "free_tier"
    recent = _recent_manual_scans(cfg)
    if recent:
        last_dt = datetime.fromisoformat(recent[-1])
        if datetime.now(timezone.utc) - last_dt < timedelta(hours=MANUAL_SCAN_COOLDOWN_HOURS):
            return False, "cooldown"
    if len(recent) >= MANUAL_SCAN_MAX_PER_WINDOW:
        return False, "monthly_cap"
    return True, "ok"


def _record_manual_scan(customer_id: str, cfg, extra: dict | None = None) -> None:
    """Append now to the rolling history (pruned to the window) and keep
    last_manual_scan_at in sync. `extra` merges in path-specific fields
    (e.g. clearing the manual_scan_requested flag)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    attrs = {
        "last_manual_scan_at": now_iso,
        "manual_scan_history": _recent_manual_scans(cfg) + [now_iso],
    }
    if extra:
        attrs.update(extra)
    update_customer(customer_id, attrs)


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Palomar Monitor by 97th Floor, Scanner")
    parser.add_argument("--customer-file", default="",
                        help="Customer JSON. Defaults to LOCAL_CUSTOMER_FILE")
    parser.add_argument("--submit", default=environment.resolveScannerPath(
                            os.environ.get("LOCAL_SUBMIT_FILE", "")),
                        help="Path to a JSON file holding the submission (keywords, "
                             "competitors, score_history, persona answers, open_tasks). "
                             "Defaults to LOCAL_SUBMIT_FILE")
    parser.add_argument("--output", default="",
                        help="Write the payload to this JSON file instead of printing it")
    args = parser.parse_args()

    if not args.submit:
        parser.error("--submit is required when LOCAL_SUBMIT_FILE is not set")
    with open(args.submit) as fh:
        submission = json.load(fh)

    c = CustomerConfig.fromLocalFile(args.customer_file)
    sys.exit(0 if run_customer(c, submission, output_path=args.output) else 1)
