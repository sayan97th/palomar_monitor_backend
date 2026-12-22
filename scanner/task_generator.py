"""
Palomar Monitor task generator — analyzes scan results and produces recommended
action items for the dashboard.

Rules:
  - content_update:    keyword has zero brand citations across all engines
  - seo_optimization:  competitor cited more than brand for a keyword, or poor rank
  - ai_optimization:   AIO score below threshold
  - technical_audit:   overall score dropped significantly vs last scan

Deduplication: tasks are only generated if no open/in_progress task of the
same type + keyword already exists (checked against existing_tasks).

After rules fire, a single Claude (Haiku) call rewrites the description and
recommendation for each task with fresh, data-specific prose. Falls back to
static text if the API call fails.
"""

import json
from config import CustomerConfig

# AIO score below this triggers an aio_improvement task
AIO_LOW_THRESHOLD = 30

# SEO score below this triggers a seo_score_low task
SEO_LOW_THRESHOLD = 40

# Score must drop by at least this much to trigger a score_drop task
SCORE_DROP_THRESHOLD = 10

# Rank position above this triggers an seo_improvement task
RANK_POOR_THRESHOLD = 50


def generate_tasks(
    citations: list[dict],
    keywords: list[dict],
    scores: dict,
    score_history: list[int],
    competitor_map: dict,
    cfg: CustomerConfig,
    existing_tasks: list[dict],
) -> list[dict]:
    """
    Analyze scan results and return a list of task dicts ready for the payload.
    Skips tasks that already exist as open/in_progress.
    """
    tasks = []
    open_task_keys = _build_open_task_keys(existing_tasks)

    brand_citations  = [c for c in citations if cfg.brand_domain in c.get("cited_url", "")]
    comp_citations   = [c for c in citations if cfg.brand_domain not in c.get("cited_url", "")]

    # ── content_gap: keywords with zero brand citations ────────────────────────
    cited_keywords = set()
    for c in brand_citations:
        query = c.get("query", "").lower()
        for kw in keywords:
            if kw["keyword"].lower() in query:
                cited_keywords.add(kw["keyword"].lower())

    uncited = [
        kw for kw in keywords
        if kw["keyword"].lower() not in cited_keywords
        and ("content_update", kw["keyword"].lower()) not in open_task_keys
    ]

    if uncited:
        high_priority = [kw for kw in uncited if kw.get("priority") in ("critical", "high")]
        kw_list = ", ".join(f"'{kw['keyword']}'" for kw in uncited[:8])
        if len(uncited) > 8:
            kw_list += f" and {len(uncited) - 8} more"
        tasks.append({
            "task_type":       "content_update",
            "impact_estimate": "high" if high_priority else "medium",
            "state":           "open",
            "description":     (
                f"Your brand was not mentioned by any AI engine for {len(uncited)} tracked "
                f"keyword{'s' if len(uncited) > 1 else ''}: {kw_list}. "
                f"When buyers research these topics in ChatGPT or Google AI Overviews, your brand doesn't appear."
            ),
            "recommendation":  (
                f"Publish authoritative, question-answering content for each of these topics. "
                f"Focus on directly answering the questions buyers ask so AI engines have clear, citable content to reference. "
                f"Prioritize keywords with the highest search volume and strategic importance first."
            ),
            "_context": {
                "uncited_count": len(uncited),
                "uncited_keywords": [
                    {"keyword": kw["keyword"], "monthly_volume": kw.get("monthly_volume")}
                    for kw in uncited[:8]
                ],
                "total_keywords_tracked": len(keywords),
                "engines_checked": ["chatgpt", "google_ai_overviews", "google_ai_mode", "claude"],
            },
        })

    # ── competitor_threat: competitor cited more than brand for a keyword ───────
    for kw in keywords:
        kw_text   = kw["keyword"].lower()
        brand_count = sum(
            1 for c in brand_citations
            if kw_text in c.get("query", "").lower()
        )
        for comp_name in competitor_map:
            comp_domain = competitor_map[comp_name].get("domain", "")
            comp_count  = sum(
                1 for c in comp_citations
                if kw_text in c.get("query", "").lower()
                and comp_domain in c.get("cited_url", "")
            )
            if comp_count > brand_count:
                key = ("seo_optimization", kw_text)
                if key not in open_task_keys:
                    tasks.append({
                        "task_type":      "seo_optimization",
                        "impact_estimate": "high",
                        "state":          "open",
                        "description":    (
                            f"{comp_name} is cited {comp_count}x vs your {brand_count}x when AI engines answer questions about '{kw['keyword']}'. "
                            f"When a buyer asks ChatGPT or Google about this topic, {comp_name} gets the mention — your brand doesn't. "
                            f"Over time this shifts brand preference before a buyer ever visits a website."
                        ),
                        "recommendation": (
                            f"Analyze {comp_name}'s content for '{kw['keyword']}' to identify what makes it authoritative. "
                            f"Create deeper, more comprehensive coverage of the topic on your own site — focus on answering follow-up questions, "
                            f"adding original data or expert perspective, and earning links from industry sources that AI engines trust."
                        ),
                        "_context": {
                            "keyword": kw["keyword"],
                            "competitor_name": comp_name,
                            "competitor_domain": comp_domain,
                            "competitor_citations": comp_count,
                            "brand_citations": brand_count,
                        },
                    })
                    break  # one task per keyword even if multiple competitors

    # ── aio_improvement: AIO score below threshold ─────────────────────────────
    aio_score = scores.get("aio", 100)
    if aio_score < AIO_LOW_THRESHOLD:
        key = ("ai_optimization", "")
        if key not in open_task_keys:
            tasks.append({
                "task_type":      "ai_optimization",
                "impact_estimate": "high" if aio_score < 15 else "medium",
                "state":          "open",
                "description":    (
                    f"Your AI Overview presence score is {aio_score}/100, which is below the recommended threshold of {AIO_LOW_THRESHOLD}. "
                    f"AI Overviews appear above organic search results and are increasingly the first thing buyers read. "
                    f"A low score means your brand is largely absent from these results — competitors with stronger AI presence capture buyer attention before organic listings are even seen."
                ),
                "recommendation": (
                    f"Identify the questions buyers ask most in your space and create or update content that answers them directly and completely. "
                    f"Structure pages with clear headings, concise answers in the first paragraph, and supporting detail below. "
                    f"AI engines favor content that is comprehensive, well-sourced, and structured to answer a specific question — not keyword-stuffed landing pages."
                ),
                "_context": {
                    "aio_score": aio_score,
                    "threshold": AIO_LOW_THRESHOLD,
                    "brand_citation_count": len(brand_citations),
                    "total_citation_count": len(citations),
                },
            })

    # ── seo_score_low: overall SEO score is poor ──────────────────────────────
    seo_score = scores.get("seo", 100)
    if seo_score < SEO_LOW_THRESHOLD:
        key = ("seo_optimization", "")
        if key not in open_task_keys:
            tasks.append({
                "task_type":      "seo_optimization",
                "impact_estimate": "high" if seo_score < 20 else "medium",
                "state":          "open",
                "description":    (
                    f"Your overall SEO score is {seo_score}/100, well below the recommended threshold of {SEO_LOW_THRESHOLD}. "
                    f"A low SEO score means your pages are missing foundational signals that both search engines and AI systems rely on — "
                    f"page authority, keyword optimization, and crawlability. "
                    f"This limits how often your brand appears in organic results and AI-generated answers."
                ),
                "recommendation": (
                    f"Run a comprehensive SEO audit covering technical health (crawl errors, page speed, mobile usability), "
                    f"on-page optimization (title tags, meta descriptions, header structure), and content quality. "
                    f"Focus first on your highest-traffic pages — lifting their SEO signals raises both organic rankings "
                    f"and the likelihood of AI engines citing your content."
                ),
                "_context": {
                    "seo_score": seo_score,
                    "threshold": SEO_LOW_THRESHOLD,
                    "overall_score": scores.get("overall"),
                    "aio_score": scores.get("aio"),
                },
            })

    # ── score_drop: significant overall score decline ──────────────────────────
    current_score = scores.get("overall", 0)
    if score_history:
        previous_score = score_history[0]
        drop = previous_score - current_score
        if drop >= SCORE_DROP_THRESHOLD:
            key = ("technical_audit", "")
            if key not in open_task_keys:
                tasks.append({
                    "task_type":      "technical_audit",
                    "impact_estimate": "high" if drop >= 20 else "medium",
                    "state":          "open",
                    "description":    (
                        f"Your overall visibility score dropped {drop} points since the last scan ({previous_score} → {current_score}). "
                        f"A drop of this size usually means content was removed or de-indexed, keyword rankings slipped, "
                        f"AI engine citation patterns shifted, or a technical issue (crawl errors, page speed regression) reduced your footprint."
                    ),
                    "recommendation": (
                        f"Run a site audit to check for crawl errors, broken links, or pages that recently lost traffic. "
                        f"Compare the current scan's keyword rankings and citation counts against the previous scan to pinpoint which area drove the decline — "
                        f"then prioritize fixing the highest-volume keywords or most-cited pages first."
                    ),
                    "_context": {
                        "previous_score": previous_score,
                        "current_score": current_score,
                        "drop": drop,
                        "seo_score": scores.get("seo"),
                        "aio_score": scores.get("aio"),
                    },
                })

    # ── seo_improvement: poor keyword ranking ─────────────────────────────────
    for kw in keywords:
        rank = kw.get("rank_position")
        if rank is not None and rank > RANK_POOR_THRESHOLD:
            key = ("seo_optimization", kw["keyword"].lower())
            if key not in open_task_keys:
                tasks.append({
                    "task_type":      "seo_optimization",
                    "impact_estimate": "medium",
                    "state":          "open",
                    "description":    (
                        f"'{kw['keyword']}' is ranking at position {rank} in organic search results. "
                        f"Pages beyond position 10 receive less than 1% of clicks for most queries — at position {rank}, "
                        f"virtually no organic traffic reaches your site for this term. "
                        f"Competitors ranking on page one are capturing all the intent."
                    ),
                    "recommendation": (
                        f"Audit the top-ranking pages for '{kw['keyword']}' and identify content gaps: depth, freshness, structured data, and internal linking. "
                        f"Strengthen your page's topical authority by expanding coverage, earning relevant backlinks, "
                        f"and ensuring the page directly answers the query intent in the first 100 words."
                    ),
                    "_context": {
                        "keyword": kw["keyword"],
                        "rank_position": rank,
                        "monthly_volume": kw.get("monthly_volume"),
                        "keyword_difficulty": kw.get("keyword_difficulty"),
                    },
                })

    # Sort by impact (high → medium → low) and cap at 5 per scan
    IMPACT_ORDER = {"high": 0, "medium": 1, "low": 2}
    tasks.sort(key=lambda t: IMPACT_ORDER.get(t.get("impact_estimate", "low"), 2))
    tasks = tasks[:5]

    # AI-enrich task copy with fresh, data-specific prose (falls back to static text on failure)
    tasks = _ai_enrich_tasks(tasks, cfg)

    print(f"[task_generator] Generated {len(tasks)} new task(s)")
    return tasks


def _ai_enrich_tasks(tasks: list[dict], cfg: CustomerConfig) -> list[dict]:
    """
    Call Claude Haiku to rewrite description + recommendation for each task with
    fresh, specific prose based on the actual scan data. Pops the internal _context
    field from every task regardless of whether the call succeeds.
    """
    # Always strip internal context before returning — never reaches the dashboard
    contexts = [t.pop("_context", {}) for t in tasks]

    if not getattr(cfg, "anthropic_api_key", None) or not tasks:
        return tasks

    try:
        import requests as _requests

        brand = cfg.brand_domain.replace("www.", "").split(".")[0].capitalize()

        briefs = [
            {
                "task_index": i,
                "task_type": t["task_type"],
                "impact": t.get("impact_estimate"),
                "data": ctx,
            }
            for i, (t, ctx) in enumerate(zip(tasks, contexts))
        ]

        prompt = (
            f"You are writing action items for {brand} ({cfg.brand_domain}) in an AI search visibility dashboard.\n\n"
            f"For each task below, write a `description` (2-3 sentences on what the data reveals, "
            f"referencing the specific numbers) and a `recommendation` (2-3 sentences on the single "
            f"most impactful action to take).\n\n"
            f"Write like a senior consultant giving frank advice — direct, specific, no filler. "
            f"Vary your sentence structure and word choice across tasks so nothing sounds templated.\n\n"
            f"Return a JSON array only, no explanation or markdown fences.\n"
            f'Schema: [{{"task_index": 0, "description": "...", "recommendation": "..."}}]\n\n'
            f"Tasks:\n{json.dumps(briefs, indent=2)}"
        )

        api_resp = _requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": cfg.anthropic_api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 1500,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=30,
        )
        if not api_resp.ok:
            raise RuntimeError(f"Anthropic API {api_resp.status_code}: {api_resp.text[:200]}")
        raw = api_resp.json()["content"][0]["text"].strip()
        # Strip markdown code fences if the model adds them despite instructions
        if raw.startswith("```"):
            raw = raw[raw.index("\n") + 1:]
            if "```" in raw:
                raw = raw[:raw.rindex("```")]

        enriched = json.loads(raw)
        by_index = {item["task_index"]: item for item in enriched if "task_index" in item}
        for i, t in enumerate(tasks):
            if i in by_index:
                t["description"]    = by_index[i].get("description", t["description"])
                t["recommendation"] = by_index[i].get("recommendation", t["recommendation"])

        print(f"[task_generator] AI-enriched {len(by_index)} task(s)")

    except Exception as e:
        print(f"[task_generator] AI enrichment failed (static fallback): {e}")

    return tasks


def _build_open_task_keys(existing_tasks: list[dict]) -> set:
    """
    Build a set of (task_type, keyword) keys from existing open/in_progress tasks
    to use for deduplication. Keyword is extracted from the description heuristically.
    """
    import re
    keys = set()
    for t in existing_tasks:
        task_type = t.get("task_type", "")
        desc      = t.get("description", "").lower()
        match = re.search(r"'([^']+)'", desc)
        keyword = match.group(1) if match else ""
        keys.add((task_type, keyword))
    return keys
