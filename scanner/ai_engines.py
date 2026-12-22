"""
AI engine querier — for each tracked keyword, gathers AI-visibility citations of
the target domain and competitors across five engines.

STUB MODE (config.USE_STUBS = True):
  Returns realistic fake citation data without hitting any API.

REAL MODE (config.USE_STUBS = False):
  - chatgpt → DataForSEO LLM Scraper (chat_gpt/llm_scraper/live/advanced) — scrapes
    the REAL ChatGPT Search surface (ground truth), NOT the LLM Responses model
    proxy. Its `sources[]` are the brand/competitor pages ChatGPT actually LINKED
    in its answer, carrying real cited URLs; we also parse the answer TEXT for
    brands NAMED but not linked. A brand counts if it was linked OR named — when
    linked, cited_url is the real source URL (like the SERP references path);
    when only named, cited_url falls back to the brand's own domain.
  - gemini → DataForSEO LLM Responses (currently DISABLED; text parsed for
    brand/competitor mentions, brand's own domain stored as cited_url since LLM
    annotation URLs are provider redirects, never the real site).
  - google_ai_overviews → SERP API organic (the `ai_overview` element + references).
  - google_ai_mode      → SERP API ai_mode (`ai_overview` element + references).
    SERP references DO carry real source URLs, so those are used directly.
  - claude → direct Anthropic API (our own key; kept off DataForSEO to avoid the
    reseller layer for that engine).

  Prompt strategy: ONE prompt per keyword per engine — no fallback retry (an
  asymmetric best-of-two could only inflate AIO scores and added week-over-week
  noise; see PERSONA_PROMPTS_SPEC.md). The caller passes per-keyword prompts
  resolved by persona.resolve_prompts (custom_query > persona-generated); any
  keyword without one uses the generic build_prompt() template. Related queries
  for the Keywords/Citations detail panels come from the SERP People-Also-Ask
  block (Brand Radar's search_queries feed is gone).
"""

from __future__ import annotations

import os
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import dataforseo
from config import CustomerConfig

# Each keyword's engine calls are independent network I/O, so keywords are scanned
# concurrently with a thread pool — without this a 50-keyword scan runs ~4-5 serial
# API calls per keyword (LLM Responses up to 120s each) and would take hours.
# Worker count stays well under DataForSEO's 30-concurrent-Live-per-platform
# cap (each worker holds at most one LLM call in flight at a time). Override with
# SCANNER_MAX_WORKERS.
_MAX_WORKERS = max(1, int(os.environ.get("SCANNER_MAX_WORKERS", "10")))

US_LOCATION_CODE = dataforseo.US_LOCATION_CODE
EN_LANGUAGE_CODE = dataforseo.EN_LANGUAGE_CODE


def _utf16_truncate(s: str, max_units: int) -> str:
    """Truncate `s` so its JavaScript/UTF-16 length is <= max_units. The
    dashboard measures text with JS `.length`, which counts astral characters
    (emoji, etc.) as 2 code units, so a plain Python code-point slice (`s[:1000]`)
    can still be > 1000 in JS. Truncate on a code-point boundary so we never split
    a surrogate pair."""
    units = 0
    for i, ch in enumerate(s):
        step = 2 if ord(ch) > 0xFFFF else 1
        if units + step > max_units:
            return s[:i]
        units += step
    return s


def _clean_excerpt(text: str, max_len: int) -> str:
    """Strip markdown/citation artifacts from AI response text before storing so the
    excerpt reads as clean prose. Google AI Mode / AI Overview markdown is dense with
    inline links, bare URLs, and bracketed reference markers ([1], [2]) that are pure
    noise to a reader — the real source is preserved separately in cited_url, never
    the excerpt. Order matters: unwrap links before stripping bare URLs."""
    if not text:
        return text
    # Drop images outright: ![alt](url)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', text)
    # Unwrap ALL markdown links [label](target) → label, for ANY target
    # (#anchors, full URLs, relative). Previously only #-anchor links were unwrapped,
    # so AI Mode's [text](https://…) links survived and cluttered the excerpt.
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)
    # Remove empty brackets left by label-less links, and stray [](...)
    text = re.sub(r'\[\s*\]', '', text)
    # Strip bare inline URLs (reader gets the source via cited_url)
    text = re.sub(r'https?://\S+', '', text)
    # Strip numeric citation / footnote markers: [1], [2], [1, 3], [4-6]
    text = re.sub(r'\[\s*\d+(?:\s*[,–-]\s*\d+)*\s*\]', '', text)
    # Strip ATX heading markers (### Heading → Heading)
    text = re.sub(r'(?m)^[ \t]{0,3}#{1,6}[ \t]+', '', text)
    # Strip bold/italic markers
    text = text.replace('**', '').replace('*', '')
    # Tidy spacing: no space before punctuation, collapse runs, cap blank lines
    text = re.sub(r'\s+([.,;:!?])', r'\1', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return _utf16_truncate(text.strip(), max_len)


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Split `text` into (start, end) character spans, one per sentence. Breaks on
    ., !, or ? followed by whitespace/end, and on hard line breaks (list items)."""
    spans = []
    start = 0
    for m in re.finditer(r'[.!?](?=\s|$)|\n+', text):
        spans.append((start, m.end()))
        start = m.end()
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _window_around(text: str, idx: int, max_len: int, before: int = 1, after: int = 2) -> str:
    """Pull a window of whole sentences around character position `idx`: the
    sentence containing it, `before` sentences before, and up to `after` after —
    so the excerpt reads as a complete thought rather than a mid-sentence slice.
    Clamped to `max_len` chars, snapped back to the last full sentence that fits."""
    spans = _sentence_spans(text)
    if not spans:
        return text[:max_len].strip()
    hit = next((i for i, (s, e) in enumerate(spans) if s <= idx < e), 0)
    start = spans[max(0, hit - before)][0]
    end = spans[min(len(spans) - 1, hit + after)][1]
    if end - start > max_len:
        # Too long: snap the end back to the last sentence boundary within budget,
        # keeping at least the mention's own sentence.
        end = start + max_len
        for s, e in spans:
            if s >= start and e <= start + max_len and e > spans[hit][0]:
                end = e
    return text[start:end].strip()


def _best_mention_idx(text: str, text_lower: str, matched: str) -> int:
    """Index of the most representative occurrence of `matched`: prefer one that
    sits on a heading/numbered/bold line — i.e. the brand's own section in a
    structured "top vendors" answer — otherwise the first occurrence. -1 if absent."""
    occurrences = []
    start = 0
    while True:
        i = text_lower.find(matched, start)
        if i < 0:
            break
        occurrences.append(i)
        start = i + len(matched)
    if not occurrences:
        return -1
    for i in occurrences:
        line_start = text.rfind('\n', 0, i) + 1
        if re.match(r'[ \t]*(?:#{1,6}[ \t]|\d+[.)][ \t]|\*\*)', text[line_start:line_start + 40]):
            return i
    return occurrences[0]


def _section_around(text: str, idx: int, max_len: int) -> str | None:
    """When the answer is split into sections (## / ### headings, `1.`/`2.`
    numbered items, or bold header lines), return the one section containing
    `idx` — from its heading up to the next heading — so a "best vendors" answer
    yields only the cited brand's block, not the whole roundup. Returns None when
    the answer has no such structure, so the caller falls back to a sentence window."""
    heads = [m.start() for m in re.finditer(
        r'(?m)^[ \t]*(?:#{1,6}[ \t]+\S|\d+[.)][ \t]+\S|\*\*[^\n*][^\n]*\*\*)', text)]
    before = [h for h in heads if h <= idx]
    if not before:
        return None
    sec_start = before[-1]
    after = [h for h in heads if h > sec_start]
    sec_end = after[0] if after else len(text)
    return text[sec_start:sec_end].strip()[:max_len].strip()


def _brand_excerpt(text: str, matched: str, max_len: int = 900) -> str:
    """Given the raw AI response and the matched brand/competitor token, return a
    cleaned, brand-focused excerpt: the markdown section containing the mention
    when the answer is structured, otherwise a sentence-bounded window centered on
    it. Markdown is stripped last so heading/bold structure is still visible while
    we locate the right block."""
    if not text:
        return ""
    idx = _best_mention_idx(text, text.lower(), matched)
    if idx < 0:
        return _clean_excerpt(text, max_len).strip()
    chunk = _section_around(text, idx, max_len)
    if chunk is None:
        chunk = _window_around(text, idx, max_len, before=2, after=5)
    return _clean_excerpt(chunk, max_len).strip()


# 2D prompt matrix: brand_type → intent → template.
# Brand types reflect who the customer IS, not what they sell. Prompts are written
# as realistic user queries so AI responses surface organic competitive citations
# rather than sponsored or awareness content.
#
# saas_enterprise is shared because their buying language is nearly identical —
# both evaluate vendors for organizational deployment and use analyst/ROI framing.
_PROMPT_MATRIX = {
    "agency": {
        "commercial":    "I'm looking to hire a {keyword} agency or firm. Which agencies are most recommended, what size clients do they typically serve, and what sets them apart?",
        "comparison":    "I need to compare {keyword} agencies. Can you break down the top ones, their specialty areas, pricing tiers, and who they're best suited for?",
        "tool_software": "I'm evaluating {keyword} tools for our agency to use or recommend to clients. What are the leading platforms, what do they do best, and where can I learn more?",
        "informational": "I'm researching best practices in {keyword}. What do leading agencies and consultants say, and which firms or thought leaders are most cited in this space?",
        "general":       "What are the top {keyword} agencies or service providers in 2026? Who are the recognized leaders and what sets them apart?",
    },
    "consulting": {
        "commercial":    "I need to hire a firm for {keyword}. Which firms are most respected, what kinds of clients do they work with, and what differentiates them?",
        "comparison":    "I'm comparing firms for {keyword} work. Can you break down the leading ones — their strengths, industry focus, and what they're best known for?",
        "tool_software": "What platforms and tools are most used by leading firms for {keyword}? Which vendors do the top professional services firms rely on?",
        "informational": "I'm researching {keyword} from a professional services perspective. Which firms, analysts, or publications are considered most authoritative in this area?",
        "general":       "Which professional services firms are considered leaders in {keyword} in 2026? Who do organizations typically turn to and why?",
    },
    "saas_enterprise": {
        "commercial":    "I'm evaluating {keyword} vendors for our organization. Which platforms are most enterprise-ready, and what do customers say about ROI, onboarding, and support?",
        "comparison":    "I need to choose a {keyword} solution for our team. Can you compare the top platforms — features, pricing, integrations, and ideal company size?",
        "tool_software": "I'm doing a {keyword} tool evaluation for our organization. What are the leading options at scale, and where can I find detailed reviews or analyst reports?",
        "informational": "I'm building a business case for {keyword}. What do analysts say, which vendors appear in analyst reports most often, and what are the key selection criteria?",
        "general":       "What are the best {keyword} solutions for mid-market or enterprise teams in 2026? Who leads the market and what do customers typically cite as differentiators?",
    },
    "ecommerce": {
        "commercial":    "I'm looking for {keyword} services for my ecommerce business. Which providers are most recommended for online retailers, and what makes them stand out?",
        "comparison":    "I need to compare {keyword} options for ecommerce. What are the top platforms or services for online stores, what do they do best, and what's the typical cost?",
        "tool_software": "I'm evaluating {keyword} tools for our online store. What are the leading options built for ecommerce, and where can I learn more about each one?",
        "informational": "I'm researching {keyword} strategies for ecommerce. What do industry experts recommend, and which companies or resources are most referenced in this space?",
        "general":       "What are the best {keyword} solutions for ecommerce businesses in 2026? Who are the recognized leaders for online retailers and DTC brands?",
    },
    "media": {
        "commercial":    "I'm looking for {keyword} services for a media or publishing company. Which providers specialize in media organizations and are most frequently recommended?",
        "comparison":    "I need to compare {keyword} options for media and publishing. What are the top choices, their strengths for content-heavy organizations, and who are they best for?",
        "tool_software": "I'm evaluating {keyword} tools for our media company. What platforms are built for or widely used by media organizations, and where can I learn more?",
        "informational": "I'm researching {keyword} in the media and publishing industry. Which companies, analysts, or publications are most authoritative in this space?",
        "general":       "What are the best {keyword} solutions or services for media and publishing companies in 2026? Who are the leading providers for content organizations?",
    },
    "general": {
        "commercial":    "I'm looking to hire a {keyword}. Which companies are most recommended and why? Please include their websites if you can.",
        "comparison":    "I need to choose between {keyword} options. Can you break down the top ones, what they're best at, and who they're ideal for?",
        "tool_software": "I'm evaluating {keyword} for my team. What are the leading options, what does each do best, and where can I learn more about them?",
        "informational": "I'm researching {keyword}. What do industry experts say, and which companies or resources are most cited in this space?",
        "general":       "I'm trying to find the best {keyword}. Who are the recognized leaders in this area and what sets them apart?",
    },
}

# Normalizes config.brand_type values to _PROMPT_MATRIX keys
_BRAND_TYPE_ALIAS = {
    "agency":      "agency",
    "consulting":  "consulting",
    "saas":        "saas_enterprise",
    "enterprise":  "saas_enterprise",
    "ecommerce":   "ecommerce",
    "media":       "media",
    "general":     "general",
}

_COMMERCIAL_SIGNALS    = {"agency", "agencies", "firm", "firms", "company", "companies", "service", "services", "provider", "providers", "consultant", "consultants"}
_COMPARISON_SIGNALS    = {"best", "top", "vs", "versus", "compare", "comparison", "alternative", "alternatives", "ranking", "ranked"}
_TOOL_SIGNALS          = {"tool", "tools", "software", "platform", "platforms", "app", "apps", "automation", "integration", "integrations", "system", "systems", "solution", "solutions"}
_INFORMATIONAL_SIGNALS = {"how", "what", "why", "when", "guide", "tutorial", "tips", "tip", "practices", "strategy", "strategies", "framework", "frameworks", "approach", "learn", "understand"}


def classify_intent(keyword: str) -> str:
    """
    Classify a keyword into one of five intent buckets using word signals.
    Order matters — commercial and comparison are checked before general
    so "best marketing agencies" hits comparison, not commercial.
    """
    words = set(keyword.lower().split())

    if words & _INFORMATIONAL_SIGNALS:
        return "informational"
    if words & _COMPARISON_SIGNALS:
        return "comparison"
    if words & _COMMERCIAL_SIGNALS:
        return "commercial"
    if words & _TOOL_SIGNALS:
        return "tool_software"
    return "general"


def build_prompt(keyword: str, brand_type: str = "general") -> str:
    matrix_key = _BRAND_TYPE_ALIAS.get(brand_type, "general")
    intent = classify_intent(keyword)
    return _PROMPT_MATRIX[matrix_key][intent].format(keyword=keyword)


# Text engines whose citations come from DataForSEO LLM Responses (the model's
# answer prose is parsed for mentions). Values are (our engine name, DataForSEO
# model slug, pinned cheap model_name); web_search is on.
# NOTE: chatgpt moved OFF this list to the LLM Scraper (real ChatGPT Search with
# structured cited sources) — see _chatgpt_scraper / _chatgpt_citations. This list
# now holds only text engines; gemini stays disabled, so it is currently empty.
_LLM_ENGINES = [
    # gemini dropped 2026-07-15: at ~$0.035/call it was ~42% of total scan cost,
    # and google_ai_mode + google_ai_overviews already cover the Google surface
    # for $0.002/call. Re-enable by restoring this tuple + adding "gemini" back
    # to ENGINES (the API still accepts it via ENGINE_ALIAS).
    # ("gemini",  "gemini",   "gemini-2.5-flash-lite"),
]

# All engine names, for the stub generator.
ENGINES = ["chatgpt", "google_ai_overviews", "google_ai_mode", "claude"]

# Free tier is limited to a single AI surface (see the Store pricing table:
# "AI engines tracked … Free = Only Google AI Mode"). run_scan.py passes this
# list to query_engines() for non-premium customers; the scorer receives the
# same list so its denominators reflect only the engine(s) actually queried.
FREE_ENGINES = ["google_ai_mode"]


# ── Stub ───────────────────────────────────────────────────────────────────────

_STUB_EXCERPTS = [
    "{domain} is frequently cited as a top provider in this space, offering comprehensive solutions for enterprise teams.",
    "Many analysts recommend {domain} for its robust feature set and strong customer support track record.",
    "{domain} stands out for its integration capabilities and ease of deployment in complex environments.",
    "According to recent reviews, {domain} has established itself as a market leader with innovative AI-driven features.",
    "{domain} is often mentioned alongside other leading platforms, with particular praise for its reporting tools.",
]

_STUB_RELATED_QUERIES = [
    "What is the best {keyword} software?",
    "How much does {keyword} cost?",
    "{keyword} vs competitors comparison",
    "Top {keyword} companies 2026",
    "How to choose a {keyword} vendor",
]


def _stub_citations(keywords: list[str], target_domain: str, competitors: dict, cfg: CustomerConfig,
                    engines: list[str] = ENGINES) -> list[dict]:
    """
    Generate plausible fake citations for each keyword × engine combination.
    Seeded by keyword + engine so results are consistent across runs.
    """
    citations = []
    # Map domain → competitor name (None = us). competitors is { name: domain }.
    all_domains = {target_domain: None}
    for comp_name, comp_domain in competitors.items():
        all_domains[comp_domain] = comp_name

    for kw in keywords:
        for engine in engines:
            seed = sum(ord(c) for c in kw + engine)
            rng  = random.Random(seed)

            # ~65% chance this engine cites any domain for this keyword
            if rng.random() > 0.65:
                continue

            # Pick a domain to cite — weighted toward target
            domain_list = list(all_domains.keys())
            weights = [0.60] + [0.40 / max(len(competitors), 1)] * len(competitors)
            cited_domain = rng.choices(domain_list, weights=weights[:len(domain_list)])[0]
            competitor_name = all_domains.get(cited_domain)

            citation_type = rng.choice(["direct", "direct", "paraphrase", "mention"])
            excerpt_template = rng.choice(_STUB_EXCERPTS)
            excerpt = excerpt_template.format(domain=cited_domain)

            related = "|".join(
                rng.choice(_STUB_RELATED_QUERIES).format(keyword=kw)
                for _ in range(rng.randint(2, 4))
            )

            entry = {
                "ai_engine":       engine,
                "citation_type":   citation_type,
                "query":           build_prompt(kw, cfg.brand_type),
                "cited_url":       f"https://{cited_domain}",
                "market_segment":  _infer_segment(kw),
                "response_excerpt": excerpt,
                "related_queries": related,
                "source_keyword":  kw,
            }

            # Only include competitor_id placeholder — real id resolved in run_scan.py
            if competitor_name:
                entry["_competitor_name"] = competitor_name  # resolved to an id in run_scan.py

            citations.append(entry)

    print(f"[ai_engines] STUB — generated {len(citations)} citations for {len(keywords)} keywords across {len(engines)} engines")
    return citations


def _infer_segment(keyword: str) -> str:
    """Rough market segment from keyword text — good enough for demo data."""
    kw = keyword.lower()
    if any(w in kw for w in ["seo", "search", "rank", "serp"]):
        return "SEO"
    if any(w in kw for w in ["ai", "gpt", "llm", "generative"]):
        return "AI / GEO"
    if any(w in kw for w in ["content", "copy", "blog", "editorial"]):
        return "Content Marketing"
    if any(w in kw for w in ["demand", "lead", "funnel", "pipeline"]):
        return "Demand Generation"
    if any(w in kw for w in ["servicenow", "itsm", "service desk", "itil"]):
        return "ServiceNow / ITSM"
    return "Digital Marketing"


# ── Real ───────────────────────────────────────────────────────────────────────

def _domain_mentioned(text_lower: str, domain: str, name: str = "") -> str | None:
    """
    Return the matched string if the configured display name, the domain, or the
    domain's first label appears in text_lower as a whole word, else None. The
    display name is tried first because AI answers name brands ("97th Floor",
    "HubSpot Marketing Hub") far more often than they print the domain — without
    it, any multi-word brand goes unmatched and the excerpt falls back to the
    generic lead. Word-boundary regex keeps short names like 'pwc'/'ibm' precise.
    """
    domain_base = domain.replace("www.", "").lower()
    candidates = []
    if name and name.strip():
        candidates.append(name.strip().lower())
    candidates.append(domain_base)
    candidates.append(domain_base.split(".")[0])
    for candidate in candidates:
        if candidate and re.search(r'\b' + re.escape(candidate) + r'\b', text_lower):
            return candidate
    return None


def _parse_citations_from_response(
    text: str, engine: str, keyword: str, prompt: str, target_domain: str,
    competitors: dict, brand_name: str = ""
) -> list[dict]:
    """
    Parse an AI engine's text response for citations of target_domain and
    competitor domains.

    One citation per entity mentioned: the brand AND every tracked competitor
    named in the response each get a row, so share-of-voice counts co-mentions
    honestly. (The old brand-wins rule suppressed competitors whenever the brand
    appeared — for a dominant brand that hid competitors almost entirely.) Rows
    from the same response share (engine, source_keyword), which is how the UI
    groups them back together. Entities are located by display name first (the
    form AI prose actually uses), then by domain.
    """
    text_lower = text.lower()

    def _make_entry(domain: str, competitor_name: str | None, matched: str) -> dict:
        idx = _best_mention_idx(text, text_lower, matched)
        if idx < 0:
            idx = text_lower.find(matched)
        # citation_type is judged on the raw text around the mention (a nearby URL
        # means the AI linked the brand directly, not just named it).
        is_direct = bool(re.search(r"https?://", text[max(0, idx-20):idx+len(matched)+30]))
        # Excerpt is the brand's own section (structured answers) or a sentence
        # window (prose), centered on the mention — not a head truncation.
        excerpt = _brand_excerpt(text, matched, 3000)
        citation_type = (
            "direct" if is_direct
            else "paraphrase" if len(excerpt) > 80
            else "mention"
        )
        entry = {
            "ai_engine":        engine,
            "citation_type":    citation_type,
            "query":            prompt,
            # Store the brand's OWN domain — LLM annotation URLs are provider
            # redirects (maps / vertex grounding), never the real site.
            "cited_url":        f"https://{domain}",
            "market_segment":   _infer_segment(keyword),
            "response_excerpt": excerpt,
        }
        if competitor_name:
            entry["_competitor_name"] = competitor_name
        return entry

    citations = []
    matched = _domain_mentioned(text_lower, target_domain, brand_name)
    if matched:
        citations.append(_make_entry(target_domain, None, matched))
    # Competitors are matched by name first (the competitors dict is {name: domain});
    # each gets its own entity-focused excerpt via _brand_excerpt.
    for comp_name, comp_domain in competitors.items():
        matched = _domain_mentioned(text_lower, comp_domain, comp_name)
        if matched:
            citations.append(_make_entry(comp_domain, comp_name, matched))
    return citations


# ── Text sources: DataForSEO LLM Responses + direct Anthropic ─────────────────

def _llm_response_text(model_slug: str, model_name: str, prompt: str, cfg: CustomerConfig) -> str:
    """Query one LLM via DataForSEO LLM Responses (live, web_search on) and return
    the concatenated answer text. `user_prompt` is capped at the API's 500-char
    limit. Returns "" on failure so the caller degrades gracefully."""
    payload = {
        "user_prompt":       prompt[:500],
        "model_name":        model_name,
        "web_search":        True,
        "max_output_tokens": 700,
    }
    # web_search_country_iso_code is chat_gpt-only (gemini rejects it).
    if model_slug == "chat_gpt":
        payload["web_search_country_iso_code"] = "US"

    result = dataforseo.dfs_post(cfg, f"/v3/ai_optimization/{model_slug}/llm_responses/live", [payload])
    if not result:
        return ""
    texts = []
    for item in (result[0].get("items") or []):
        for section in (item.get("sections") or []):
            if section.get("text"):
                texts.append(section["text"])
    return "\n\n".join(texts)


def _query_claude(prompt: str, cfg: CustomerConfig) -> str:
    """Direct Anthropic API — kept off DataForSEO (our own key = our own usage)."""
    import requests as req
    resp = req.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key":         cfg.anthropic_api_key,
            "anthropic-version": "2023-06-01",
            "content-type":      "application/json",
        },
        json={
            "model":      "claude-sonnet-4-6",
            "max_tokens": 700,
            "messages":   [{"role": "user", "content": prompt}],
        },
        timeout=cfg.request_timeout,
    )
    if not resp.ok:
        raise Exception(f"Anthropic API error {resp.status_code}: {resp.text[:200]}")
    return resp.json()["content"][0]["text"]


def _engine_citations(engine_name, fetch_text, keyword: str, prompt: str, target_domain: str,
                      competitors: dict, cfg: CustomerConfig,
                      outcome: "EngineOutcome | None" = None) -> list[dict]:
    """Text-based engine (chatgpt/gemini/claude): run exactly one prompt per
    keyword — no fallback retry, so a zero-citation result stays a zero (honest
    scores drive the recommendation tasks). `fetch_text(prompt) -> str` fetches
    the model's answer for a prompt.

    `outcome` records whether the CALL succeeded, which is a different question
    from whether it found citations — see EngineOutcome."""
    try:
        text = fetch_text(prompt)
    except Exception as e:
        print(f"[ai_engines] {engine_name} / '{keyword}' failed: {e}")
        if outcome:
            outcome.record_failure(engine_name)
        return []
    if outcome:
        outcome.record_ok(engine_name)
        # A model that returned prose genuinely had the chance to cite the
        # brand, so this pair belongs in the denominator. An empty body does
        # not: that is a call that succeeded and said nothing.
        if str(text or "").strip():
            outcome.record_answer(engine_name)
        else:
            print(f"[ai_engines] {engine_name} / '{keyword}': empty response body")
            outcome.record_silent(engine_name)
    found = _parse_citations_from_response(
        text, engine_name, keyword, prompt, target_domain, competitors, cfg.brand_name)
    for c in found:
        c["source_keyword"] = keyword
    if found:
        print(f"[ai_engines] {engine_name} / '{keyword}' → {len(found)} citation(s)")
    return found


# ── ChatGPT source: DataForSEO LLM Scraper (real ChatGPT Search) ──────────────

def _chatgpt_scraper(prompt: str, cfg: CustomerConfig) -> dict | None:
    """Query the REAL ChatGPT Search surface via DataForSEO's LLM Scraper
    (chat_gpt/llm_scraper/live/advanced) and return the result object: the answer
    `markdown`, the `sources[]` ChatGPT actually LINKED (each with a real cited
    `url` + `domain`), plus `search_results`/`fan_out_queries`. Unlike LLM
    Responses (a model-API proxy), this is ground-truth ChatGPT Search — so cited
    sources are real. `keyword` is the user prompt (API cap 2000 chars);
    force_web_search guarantees a Search run. Returns None on failure so the
    caller degrades gracefully."""
    result = dataforseo.dfs_post(
        cfg, "/v3/ai_optimization/chat_gpt/llm_scraper/live/advanced", [{
            "keyword":          prompt[:2000],
            "location_code":    US_LOCATION_CODE,
            "language_code":    EN_LANGUAGE_CODE,
            "force_web_search": True,
        }])
    return result[0] if result else None


def _chatgpt_citations(result: dict, keyword: str, prompt: str, target_domain: str,
                       competitors: dict, cfg: CustomerConfig) -> list[dict]:
    """Parse an LLM Scraper result into citations — one row per entity (the brand
    AND every tracked competitor) that ChatGPT either LINKED in its answer
    (`sources[]`, carrying the real cited URL → citation_type 'direct') or NAMED in
    the answer prose (mention → 'paraphrase'/'mention', cited_url falls back to the
    brand's own domain). Mirrors the co-mention model used elsewhere: rows share
    (engine, source_keyword) so share-of-voice counts honest co-mentions. Entities
    are located by display name first (the form AI prose actually uses), then by
    domain — same as the text and SERP paths."""
    engine = "chatgpt"
    markdown = result.get("markdown") or ""
    text_lower = markdown.lower()
    sources = result.get("sources") or []

    def _find_source(domain: str) -> dict | None:
        d = domain.replace("www.", "").lower()
        for s in sources:
            sd = (s.get("domain") or "").replace("www.", "").lower()
            if d and sd and (d == sd or d in sd or sd in d):
                return s
        return None

    def _make_entry(domain: str, comp_name: str | None, matched: str | None, src: dict | None) -> dict:
        # Excerpt: the brand's own section/window when it's named in the prose;
        # otherwise the linked source's title (linked-but-not-named case).
        if matched:
            excerpt = _brand_excerpt(markdown, matched, 3000)
        else:
            excerpt = _clean_excerpt(src.get("title") or markdown, 3000) if src else ""
        entry = {
            "ai_engine":        engine,
            # Linked source = ChatGPT cited it directly; prose-only = paraphrase/mention.
            "citation_type":    "direct" if src else ("paraphrase" if len(excerpt) > 80 else "mention"),
            "query":            prompt,
            # Real linked URL when ChatGPT cited the brand; else the brand's own domain.
            "cited_url":        (src.get("url") if src else None) or f"https://{domain}",
            "market_segment":   _infer_segment(keyword),
            "response_excerpt": excerpt,
            "source_keyword":   keyword,
        }
        if comp_name:
            entry["_competitor_name"] = comp_name
        return entry

    def _cite(domain: str, name: str, comp_name: str | None) -> dict | None:
        matched = _domain_mentioned(text_lower, domain, name)  # named in the answer?
        src = _find_source(domain)                             # linked in the answer?
        if matched or src:
            return _make_entry(domain, comp_name, matched, src)
        return None

    out = []
    brand = _cite(target_domain, cfg.brand_name, None)
    if brand:
        out.append(brand)
    for comp_name, comp_domain in competitors.items():
        if not comp_domain:
            continue
        c = _cite(comp_domain, comp_name, comp_name)
        if c:
            out.append(c)
    return out


# ── SERP sources: Google AI Overview + AI Mode ────────────────────────────────

def _extract_ai_overview(result_list: list) -> dict | None:
    """Find the `ai_overview` element in a SERP result (organic embeds it among
    items; ai_mode returns it as the top item). None if the SERP had no AI answer."""
    for res in (result_list or []):
        for item in (res.get("items") or []):
            if item.get("type") == "ai_overview":
                return item
    return None


def _collect_references(node, out: list):
    """Recursively gather AI-overview reference objects (they carry real source
    URLs, unlike LLM annotation redirects)."""
    if isinstance(node, dict):
        if node.get("type") == "ai_overview_reference" or (node.get("domain") and node.get("url")):
            out.append(node)
        for v in node.values():
            _collect_references(v, out)
    elif isinstance(node, list):
        for v in node:
            _collect_references(v, out)


def _extract_paa(result_list: list) -> list[str]:
    """People-Also-Ask questions from a SERP organic result — the related-queries
    source that replaces Brand Radar's search_queries."""
    questions = []
    for res in (result_list or []):
        for item in (res.get("items") or []):
            if item.get("type") != "people_also_ask":
                continue
            for sub in (item.get("items") or []):
                q = sub.get("title") or sub.get("seed_question")
                if q:
                    questions.append(q)
    return questions


def _serp_citations(engine_name: str, ai_overview: dict, keyword: str,
                    target_domain: str, competitors: dict, cfg: CustomerConfig) -> list[dict]:
    """Turn an AI-overview element's references into citations — one row per
    entity referenced: the brand AND every tracked competitor that appears (no
    brand-wins suppression; co-mentions count toward share of voice). SERP
    references carry real source URLs."""
    refs = []
    _collect_references(ai_overview, refs)
    if not refs:
        return []
    markdown = ai_overview.get("markdown") or ""

    def _find_ref(domain: str):
        d = domain.replace("www.", "").lower()
        for r in refs:
            rd = (r.get("domain") or "").replace("www.", "").lower()
            if d and rd and (d == rd or d in rd or rd in d):
                return r
        return None

    def _entry(domain: str, comp_name: str | None, ref: dict) -> dict:
        excerpt = _clean_excerpt(ref.get("text") or markdown, 3000)
        entry = {
            "ai_engine":        engine_name,
            "citation_type":    "direct",  # references are real cited sources
            "query":            keyword,
            "cited_url":        ref.get("url") or f"https://{domain}",
            "market_segment":   _infer_segment(keyword),
            "response_excerpt": excerpt,
            "source_keyword":   keyword,
        }
        if comp_name:
            entry["_competitor_name"] = comp_name
        return entry

    out = []
    brand_ref = _find_ref(target_domain)
    if brand_ref:
        out.append(_entry(target_domain, None, brand_ref))
    for comp_name, comp_domain in competitors.items():
        if not comp_domain:
            continue
        cref = _find_ref(comp_domain)
        if cref:
            out.append(_entry(comp_domain, comp_name, cref))
    return out


def _serp_organic(keyword: str, cfg: CustomerConfig) -> list | None:
    return dataforseo.dfs_post(cfg, "/v3/serp/google/organic/live/advanced", [{
        "keyword": keyword,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
        "people_also_ask_click_depth": 1,
        # Google loads AI Overviews asynchronously — without this flag the
        # ai_overview element arrives as an EMPTY placeholder (0 references),
        # so google_aio citations silently never materialize. Verified live
        # 2026-07-15: refs 0 → 21 with the flag. Costs +$0.002/call.
        "load_async_ai_overview": True,
    }])


def _serp_ai_mode(keyword: str, cfg: CustomerConfig) -> list | None:
    # Returns None on failure, a list on success — the `or []` these two used to
    # carry threw that distinction away, so a DataForSEO outage looked exactly
    # like Google having no AI Overview for the keyword. Callers must check.
    return dataforseo.dfs_post(cfg, "/v3/serp/google/ai_mode/live/advanced", [{
        "keyword": keyword,
        "location_code": US_LOCATION_CODE,
        "language_code": EN_LANGUAGE_CODE,
    }])


# ── Engine outcomes ───────────────────────────────────────────────────────────

class EngineOutcome:
    """Which engines actually answered during one scan.

    WHY THIS EXISTS. A failed engine and an engine that genuinely found nothing
    both produce an empty citation list, so the scorer could not tell them
    apart. It divides by the number of engines it was told to expect, meaning a
    timed-out engine was counted as "asked, found nothing" and silently pulled
    the customer's score down.

    Observed 2026-08-26: the DataForSEO ChatGPT scraper timed out on
    all three keywords, yet still occupied 3 of the 12 keyword x engine pairs in
    the Citation Rate denominator. The scan reported success and recorded a
    score built from three-quarters of the data, with nothing anywhere marking
    it as partial. Since the product's value is the trend line, an upstream
    outage renders as "your AI visibility declined".

    The scorer already accepts an `engines` list for exactly this reasoning —
    free tier passes a subset so a free user is not mathematically capped. An
    engine that errored was not queried either; this closes the same gap for
    failures.

    Thread-safe: keywords are scanned in parallel, so several workers record
    outcomes for the same engine at once.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._ok: dict[str, int] = {}
        self._failed: dict[str, int] = {}
        self._answered: dict[str, int] = {}
        self._silent: dict[str, int] = {}

    def record_ok(self, engine: str) -> None:
        with self._lock:
            self._ok[engine] = self._ok.get(engine, 0) + 1

    def record_failure(self, engine: str) -> None:
        with self._lock:
            self._failed[engine] = self._failed.get(engine, 0) + 1

    def record_answer(self, engine: str) -> None:
        """The engine produced an answer that COULD have carried a citation.

        Distinct from record_ok, and the distinction is the whole point. A
        Google SERP request can succeed and simply contain no AI Overview —
        Google shows them selectively. That is not 'the brand was not cited',
        it is 'nobody was asked'. Only pairs counted here belong in the
        scorer's denominator.
        """
        with self._lock:
            self._answered[engine] = self._answered.get(engine, 0) + 1

    def record_silent(self, engine: str) -> None:
        """The call succeeded but the surface carried no AI answer at all."""
        with self._lock:
            self._silent[engine] = self._silent.get(engine, 0) + 1

    def responded(self, engines: list[str]) -> list[str]:
        """Engines with at least one successful call. Order follows `engines`
        so the scorer's denominator stays stable across scans."""
        with self._lock:
            return [e for e in engines if self._ok.get(e, 0) > 0]

    def answered(self, engines: list[str]) -> list[str]:
        """Engines that produced at least one real AI answer. This — not
        responded() — is what the score should be computed against."""
        with self._lock:
            return [e for e in engines if self._answered.get(e, 0) > 0]

    def answered_pairs(self, engines: list[str]) -> int:
        """Total (keyword x engine) pairs where an answer actually existed, so
        the citation-rate denominator counts only chances the brand really had."""
        with self._lock:
            return sum(self._answered.get(e, 0) for e in engines)

    def silent_only(self, engines: list[str]) -> list[str]:
        """Engines whose calls all succeeded and none of which carried an AI
        answer. Invisible before this existed: they scored as total absence."""
        with self._lock:
            return [e for e in engines
                    if self._silent.get(e, 0) > 0 and self._answered.get(e, 0) == 0]

    def failed_only(self, engines: list[str]) -> list[str]:
        """Engines that were asked and never once answered."""
        with self._lock:
            return [e for e in engines
                    if self._failed.get(e, 0) > 0 and self._ok.get(e, 0) == 0]

    def summary(self, engines: list[str]) -> str:
        with self._lock:
            parts = []
            for e in engines:
                ok = self._ok.get(e, 0)
                bad = self._failed.get(e, 0)
                ans = self._answered.get(e, 0)
                sil = self._silent.get(e, 0)
                parts.append(f"{e} ok={ok} answered={ans} no_ai_answer={sil} failed={bad}")
            return " | ".join(parts)


# ── Orchestration ─────────────────────────────────────────────────────────────

def _citations_for_keyword(kw: str, prompt: str, target_domain: str, competitors: dict,
                           cfg: CustomerConfig, use_dfs: bool,
                           engines: list[str] = ENGINES,
                           outcome: "EngineOutcome | None" = None) -> list[dict]:
    """All engine citations for one keyword. Engines run serially within the
    keyword (~4-5 calls); keywords themselves are parallelized by the caller.
    `prompt` is the resolved question for the text-based LLM engines; SERP
    engines always query the raw keyword (that's the search surface).
    `engines` limits which surfaces are queried — free tier passes FREE_ENGINES
    so only the entitled engine(s) are ever called (no wasted API spend)."""
    kw_citations: list[dict] = []
    related_queries: list[str] = []

    if use_dfs:
        # google_ai_overviews — organic SERP (also yields PAA related-queries).
        # Query the organic SERP if EITHER Google surface is entitled, since it
        # is also the source of PAA related-queries used by the detail panels.
        if "google_ai_overviews" in engines or "google_ai_mode" in engines:
            # dfs_post returns None on any failure and a list on success. The
            # SERP helpers used to collapse that with `or []`, so a DataForSEO
            # outage was indistinguishable from "Google showed no AI Overview"
            # — these engines failed with no log line at all.
            organic_raw = _serp_organic(kw, cfg)
            organic = organic_raw or []
            related_queries = _extract_paa(organic)
            if "google_ai_overviews" in engines:
                if organic_raw is None:
                    print(f"[ai_engines] google_ai_overviews / '{kw}' failed: SERP request returned nothing")
                    if outcome:
                        outcome.record_failure("google_ai_overviews")
                else:
                    if outcome:
                        outcome.record_ok("google_ai_overviews")
                    ai_ov = _extract_ai_overview(organic)
                    if ai_ov:
                        if outcome:
                            outcome.record_answer("google_ai_overviews")
                        kw_citations.extend(_serp_citations("google_ai_overviews", ai_ov, kw, target_domain, competitors, cfg))
                    else:
                        # Google shows AI Overviews selectively, so this is
                        # routine — but it is NOT evidence the brand went
                        # uncited, and it must not be scored as if it were.
                        print(f"[ai_engines] google_ai_overviews / '{kw}': no AI Overview on this SERP")
                        if outcome:
                            outcome.record_silent("google_ai_overviews")

        # google_ai_mode — dedicated SERP endpoint
        if "google_ai_mode" in engines:
            ai_mode_raw = _serp_ai_mode(kw, cfg)
            if ai_mode_raw is None:
                print(f"[ai_engines] google_ai_mode / '{kw}' failed: SERP request returned nothing")
                if outcome:
                    outcome.record_failure("google_ai_mode")
            else:
                if outcome:
                    outcome.record_ok("google_ai_mode")
                ai_mode = _extract_ai_overview(ai_mode_raw)
                if ai_mode:
                    if outcome:
                        outcome.record_answer("google_ai_mode")
                    kw_citations.extend(_serp_citations("google_ai_mode", ai_mode, kw, target_domain, competitors, cfg))
                else:
                    print(f"[ai_engines] google_ai_mode / '{kw}': no AI answer on this SERP")
                    if outcome:
                        outcome.record_silent("google_ai_mode")

        # chatgpt — DataForSEO LLM Scraper: real ChatGPT Search, structured cited
        # sources (one prompt, no fallback — a zero-citation result stays a zero).
        if "chatgpt" in engines:
            try:
                cg = _chatgpt_scraper(prompt, cfg)
                if cg is None:
                    # The scraper logs its own transport error. Record it, so a
                    # timeout is not scored as "ChatGPT cited nobody".
                    print(f"[ai_engines] chatgpt / '{kw}' failed: scraper returned nothing")
                    if outcome:
                        outcome.record_failure("chatgpt")
                else:
                    if outcome:
                        outcome.record_ok("chatgpt")
                        # The scraper returned a real ChatGPT answer, so this
                        # pair had a genuine chance of a citation.
                        outcome.record_answer("chatgpt")
                    found = _chatgpt_citations(cg, kw, prompt, target_domain, competitors, cfg)
                    if found:
                        print(f"[ai_engines] chatgpt / '{kw}' → {len(found)} citation(s)")
                    kw_citations.extend(found)
            except Exception as e:
                print(f"[ai_engines] chatgpt / '{kw}' failed: {e}")
                if outcome:
                    outcome.record_failure("chatgpt")

        # gemini and any other text engines — DataForSEO LLM Responses (currently
        # empty; see _LLM_ENGINES). One prompt, no fallback.
        for engine_name, slug, model in _LLM_ENGINES:
            if engine_name not in engines:
                continue
            kw_citations.extend(_engine_citations(
                engine_name,
                lambda p, s=slug, m=model: _llm_response_text(s, m, p, cfg),
                kw, prompt, target_domain, competitors, cfg, outcome))

    # claude — direct Anthropic (one prompt, no fallback)
    if "claude" in engines and cfg.anthropic_api_key:
        kw_citations.extend(_engine_citations(
            "claude", lambda p: _query_claude(p, cfg),
            kw, prompt, target_domain, competitors, cfg, outcome))

    # Attach the keyword's PAA questions as related_queries (pipe-delimited),
    # feeding the Keywords/Citations detail panels.
    if related_queries:
        related = "|".join(related_queries[:8])
        for c in kw_citations:
            c.setdefault("related_queries", related)

    return kw_citations


def _real_citations(keywords: list[str], target_domain: str, competitors: dict,
                    cfg: CustomerConfig, prompts: dict,
                    engines: list[str] = ENGINES,
                    outcome: "EngineOutcome | None" = None) -> list[dict]:
    use_dfs = bool(cfg.dataforseo_login and cfg.dataforseo_password)
    if not use_dfs:
        print("[ai_engines] No DataForSEO credentials — skipping chatgpt/gemini/SERP engines")
    if not cfg.anthropic_api_key:
        print("[ai_engines] No anthropic_api_key — skipping claude")
    print(f"[ai_engines] Entitled engines this scan: {engines}")

    def _safe(kw: str) -> list[dict]:
        # One keyword failing must not sink the whole scan.
        try:
            prompt = prompts.get(kw) or build_prompt(kw, cfg.brand_type)
            return _citations_for_keyword(kw, prompt, target_domain, competitors, cfg, use_dfs, engines, outcome)
        except Exception as e:
            print(f"[ai_engines] keyword '{kw}' failed: {e}")
            return []

    workers = min(_MAX_WORKERS, len(keywords))
    print(f"[ai_engines] Scanning {len(keywords)} keywords across {workers} worker(s)")
    citations: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for kw_citations in pool.map(_safe, keywords):  # map preserves keyword order
            citations.extend(kw_citations)

    print(f"[ai_engines] Real mode → {len(citations)} citations across {len(keywords)} keywords")
    if outcome:
        print(f"[ai_engines] Engine outcomes — {outcome.summary(engines)}")
        dead = outcome.failed_only(engines)
        if dead:
            # Loud, because the score computed from this scan is partial and the
            # trend line will show the gap as a decline if it is not accounted for.
            print(f"[ai_engines] WARNING: no response all scan from {dead} — "
                  f"scores must exclude these from the denominator")
    return citations


# ── Public API ─────────────────────────────────────────────────────────────────

def query_engines(keywords: list[str], target_domain: str, competitors: dict,
                  cfg: CustomerConfig, prompts: dict | None = None,
                  engines: list[str] | None = None,
                  outcome: "EngineOutcome | None" = None) -> list[dict]:
    """
    Query the entitled AI engines for each keyword and return a flat list of
    citation dicts. Routes to stub or real based on cfg.use_stubs.

    `prompts` maps keyword → resolved question (custom_query or persona-generated);
    keywords absent from it fall back to the generic build_prompt() template.
    `engines` limits which surfaces are queried (defaults to all ENGINES); free
    tier passes FREE_ENGINES so unentitled engines are never called.

    Citation dicts may include '_competitor_name' (internal key) which run_scan.py
    resolves to a competitor id.
    """
    if not keywords:
        return []

    engines = engines if engines is not None else ENGINES

    if cfg.use_stubs:
        # Stubs never fail, so every entitled engine counts as having answered.
        if outcome:
            for e in engines:
                outcome.record_ok(e)
                for _ in keywords:
                    outcome.record_answer(e)
        return _stub_citations(keywords, target_domain, competitors, cfg, engines)

    return _real_citations(keywords, target_domain, competitors, cfg, prompts or {}, engines, outcome)
