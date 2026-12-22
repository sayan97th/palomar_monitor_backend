"""
Persona-driven prompt generation (see PERSONA_PROMPTS_SPEC.md).

Builds an ideal-customer persona from the three onboarding wizard answers and
generates one natural buyer-voiced question per tracked keyword. Replaces the
generic researcher-style build_prompt() renderings as the primary prompt source.

Prompt precedence (resolve_prompts):
    customer custom_query  >  persona-generated question  >  generic build_prompt()

Scan modes:
    track   — generate once, freeze, reuse verbatim weekly (precise deltas)
    explore — regenerate every scan, previous questions passed in with an
              instruction to phrase differently (broader discovery)

Hard rule — no brand leakage: a generated question must never contain the
customer's brand or any tracked competitor name (a question naming the brand
rigs the measurement). Enforced in the generation instructions AND by a
post-check; offenders are regenerated once, then fall back to the generic
prompt for that keyword.

Storage (customer record, via config.update_customer):
    persona            — structured persona JSON
    persona_answers    — the raw wizard answers the persona was built from
    generated_prompts  — { keyword: question } for the current baseline
    prompts_generated_at — ISO timestamp of the last generation run
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import requests

from config import CustomerConfig, update_customer

# Same model family the scanner already uses for the claude engine. Persona
# build + question generation are single cheap calls (~$0.01 / ~$0.03).
_MODEL = "claude-sonnet-4-6"

_ANSWER_KEYS = ("persona_role", "persona_problem", "persona_segment")

VALID_SCAN_MODES = ("track", "explore")


# ── Anthropic helper ───────────────────────────────────────────────────────────

def _claude_json(cfg: CustomerConfig, system: str, user: str, max_tokens: int = 1500) -> dict | None:
    """One Anthropic call that must return a JSON object. Returns the parsed
    dict, or None on any failure so callers degrade to the generic prompts."""
    try:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key":         cfg.anthropic_api_key,
                "anthropic-version": "2023-06-01",
                "content-type":      "application/json",
            },
            json={
                "model":      _MODEL,
                "max_tokens": max_tokens,
                "system":     system,
                "messages":   [{"role": "user", "content": user}],
            },
            timeout=max(cfg.request_timeout, 60),
        )
        if not resp.ok:
            print(f"[persona] Anthropic API error {resp.status_code}: {resp.text[:200]}")
            return None
        text = resp.json()["content"][0]["text"]
        # Models occasionally wrap JSON in a code fence despite instructions.
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            print(f"[persona] No JSON object in response: {text[:200]}")
            return None
        return json.loads(match.group(0))
    except Exception as e:
        print(f"[persona] Claude call failed: {e}")
        return None


# ── Persona build ──────────────────────────────────────────────────────────────

def _brand_key(cfg: CustomerConfig) -> str:
    """The brand identity the persona is built against, as one comparable string.

    Both fields go into build_persona, so either changing means the persona is
    describing the wrong buyer. brand_type is included deliberately: switching
    the same domain from 'ecommerce' to 'enterprise' changes who the model
    imagines is buying, which is exactly the case a domain-only check misses.
    """
    return f"{cfg.brand_domain}|{cfg.brand_type}"


def build_persona(cfg: CustomerConfig, answers: dict, keywords: list[str]) -> dict | None:
    """Combine the three wizard answers with brand context into a structured
    persona. Deliberately NO vocabulary/style field — measurement cares what the
    persona needs and knows, not their diction (see spec §2)."""
    system = (
        "You build ideal-customer personas for marketing measurement. "
        "Respond with a single JSON object and nothing else. Keys: "
        '"role" (string), "goals" (list of strings), "pain_points" (list of strings), '
        '"buying_context" (string), "expertise_level" (string: novice|intermediate|expert). '
        "Do not include a vocabulary or writing-style field."
    )
    user = json.dumps({
        "brand_type":            cfg.brand_type,
        "brand_domain":          cfg.brand_domain,
        "who_buys":              answers.get("persona_role", ""),
        "problem_they_solve":    answers.get("persona_problem", ""),
        "market_segment_region": answers.get("persona_segment", ""),
        "tracked_keywords":      keywords[:50],
    })
    persona = _claude_json(cfg, system, user, max_tokens=800)
    if persona and isinstance(persona.get("role"), str):
        return persona
    return None


# ── Brand-leak check ───────────────────────────────────────────────────────────

def _leak_terms(cfg: CustomerConfig, competitors: dict) -> list[str]:
    """Every brand/competitor token a generated question must not contain:
    display names, domains, and each domain's first label."""
    terms = []
    for name, domain in [(cfg.brand_name, cfg.brand_domain)] + list(competitors.items()):
        if name and name.strip():
            terms.append(name.strip().lower())
        d = (domain or "").replace("www.", "").lower()
        if d:
            terms.append(d)
            label = d.split(".")[0]
            # Skip ultra-short/generic labels that would false-positive
            # (e.g. a competitor at "seo.com" must not ban the word "seo").
            if len(label) >= 4 and label not in _GENERIC_LABELS:
                terms.append(label)
    return [t for t in terms if t]


# Domain labels too generic to treat as brand mentions.
_GENERIC_LABELS = {
    "shop", "store", "blog", "news", "mail", "info", "corp", "group", "team",
    "search", "cloud", "digital", "online", "global",
}


def leaks_brand(question: str, leak_terms: list[str]) -> str | None:
    """Return the first leaked term found in `question`, else None."""
    q = question.lower()
    for term in leak_terms:
        if re.search(r"\b" + re.escape(term) + r"\b", q):
            return term
    return None


# ── Question generation ────────────────────────────────────────────────────────

def _generation_call(cfg: CustomerConfig, persona: dict, keywords: list[str],
                     previous: dict | None, leak_terms: list[str]) -> dict:
    """One Claude call: persona + keyword list → {keyword: question}. Returns {}
    on failure. Never raises."""
    system = (
        "You write realistic search/AI-assistant questions in the voice of a specific buyer persona. "
        "For each keyword you receive, write ONE natural question that persona would actually ask an "
        "AI assistant when the keyword's topic matters to them commercially. The question must invite "
        "recommendations of specific companies, tools, or providers where that fits the keyword's intent. "
        "HARD RULE: never mention any specific brand, company, product, or domain name in a question — "
        "especially not any of these: " + (", ".join(sorted(set(leak_terms))) or "(none)") + ". "
        "Questions must read as brand-blind buyer questions. "
        'Respond with a single JSON object mapping each keyword EXACTLY as given to its question. No other keys, no commentary.'
    )
    payload: dict = {"persona": persona, "keywords": keywords}
    if previous:
        payload["previous_questions"] = {k: previous[k] for k in keywords if k in previous}
        payload["instruction"] = (
            "These keywords were asked with previous_questions last scan. Phrase each new question "
            "genuinely differently — different angle, framing, or context, not a synonym swap — while "
            "staying true to the persona and keyword intent."
        )
    result = _claude_json(cfg, system, json.dumps(payload),
                          max_tokens=min(200 * max(len(keywords), 1) + 300, 8000))
    if not isinstance(result, dict):
        return {}
    return {k: v.strip() for k, v in result.items()
            if isinstance(v, str) and v.strip() and k in keywords}


def generate_questions(cfg: CustomerConfig, persona: dict, keywords: list[str],
                       competitors: dict, previous: dict | None = None) -> dict:
    """Generate one buyer-voiced question per keyword, enforcing the no-brand-
    leakage rule with a post-check + one regeneration pass. Keywords that still
    fail (or that generation missed) are simply absent from the result — the
    caller falls back to the generic prompt for those."""
    if not keywords:
        return {}
    leak_terms = _leak_terms(cfg, competitors)
    questions = _generation_call(cfg, persona, keywords, previous, leak_terms)

    # Post-check: regenerate any question containing a tracked brand string.
    leaked = {kw for kw, q in questions.items() if leaks_brand(q, leak_terms)}
    missing = [kw for kw in keywords if kw not in questions]
    retry = sorted(leaked) + missing
    if retry:
        print(f"[persona] Regenerating {len(retry)} question(s) (leaked: {len(leaked)}, missing: {len(missing)})")
        second = _generation_call(cfg, persona, retry, previous, leak_terms)
        for kw, q in second.items():
            if not leaks_brand(q, leak_terms):
                questions[kw] = q
        # Anything still leaking after the retry is dropped entirely.
        for kw in list(questions):
            term = leaks_brand(questions[kw], leak_terms)
            if term:
                print(f"[persona] Dropping question for '{kw}' — still contains '{term}'")
                del questions[kw]

    # Questions feed citation rows' `query` field, capped at 500 chars by the
    # scan payload validation (and DataForSEO's user_prompt limit).
    return {kw: q[:500] for kw, q in questions.items()}


# ── Orchestration ──────────────────────────────────────────────────────────────

def _answers_present(answers: dict) -> bool:
    return any((answers or {}).get(k, "").strip() for k in _ANSWER_KEYS)


def resolve_prompts(cfg: CustomerConfig, keywords: list[str], custom_queries: dict,
                    competitors: dict, scan_config: dict) -> dict:
    """
    Decide the one prompt per keyword for this scan and return {keyword: prompt}.

    Precedence per keyword: custom_query > persona-generated > generic
    build_prompt() (applied by ai_engines when a keyword is absent here — this
    function returns only custom + generated entries).

    scan_config carries the customer-editable values from the application
    properties (persona_role/problem/segment, scan_mode); values in the customer
    record are the fallback. Persona/prompt state is persisted back to that record.
    """
    prompts = {kw: q for kw, q in (custom_queries or {}).items()
               if kw in keywords and q and q.strip()}

    # Merge answer sources: application properties win over the customer record.
    answers = dict(cfg.persona_answers or {})
    for k in _ANSWER_KEYS:
        v = (scan_config or {}).get(k, "")
        if isinstance(v, str) and v.strip():
            answers[k] = v.strip()

    scan_mode = (scan_config or {}).get("scan_mode") or cfg.scan_mode
    if scan_mode not in VALID_SCAN_MODES:
        scan_mode = "track"

    if not _answers_present(answers):
        print("[persona] No persona answers — using generic prompts")
        return prompts
    if not cfg.anthropic_api_key:
        print("[persona] No anthropic_api_key — using generic prompts")
        return prompts

    updates: dict = {}

    # Rebuild the persona when the answers changed, when the BRAND changed, or
    # when none is stored yet.
    #
    # The brand check is not decoration. build_persona sends brand_domain and
    # brand_type to the model, so the persona it returns describes a buyer of
    # that particular brand's product. Comparing only the three wizard answers
    # meant an agency that switched tracked brands — same "who buys / what
    # problem / what segment", different client — kept the old client's persona
    # and generated every question for the new client from it. The questions are
    # brand-blind by design, so nothing looked broken; the measurement was just
    # aimed at the wrong buyer.
    #
    # An EMPTY stored marker means a record written before this field existed.
    # That is treated as "unknown", not "changed": guessing "changed" would
    # rebuild the persona and reset a live baseline for no reason. The marker is
    # backfilled below so the next real change is caught.
    current_brand = _brand_key(cfg)
    stored_brand = cfg.persona_brand or ""
    brand_changed = bool(stored_brand) and stored_brand != current_brand

    persona = cfg.persona
    if not persona or answers != (cfg.persona_answers or {}) or brand_changed:
        if brand_changed:
            print(f"[persona] Brand changed ({stored_brand} -> {current_brand}) "
                  f"— rebuilding persona and clearing the question baseline")
        else:
            print("[persona] Building persona from wizard answers")
        persona = build_persona(cfg, answers, keywords)
        if persona:
            updates["persona"] = persona
            updates["persona_answers"] = answers
            updates["persona_brand"] = current_brand
            # A persona change invalidates the frozen question baseline.
            updates["generated_prompts"] = {}
        else:
            print("[persona] Persona build failed — using generic prompts")
            if updates:
                update_customer(cfg.customer_id, updates)
            return prompts
    elif stored_brand != current_brand:
        # Same persona, but the marker is missing or stale-but-equivalent.
        # Backfill it WITHOUT clearing anything: this is the pre-existing-record
        # case, and the whole point of treating empty as "unknown" is not to
        # reset a baseline we have no evidence changed.
        updates["persona_brand"] = current_brand

    stored = updates.get("generated_prompts", cfg.generated_prompts or {})
    needs_generation = [kw for kw in keywords if kw not in prompts]

    if scan_mode == "explore":
        # Regenerate every scan; previous questions passed for real diversity.
        # Custom queries are never rotated (they're excluded from needs_generation).
        generated = generate_questions(cfg, persona, needs_generation, competitors,
                                       previous=stored or None)
        merged = dict(stored)
        merged.update(generated)
    else:
        # Track: freeze — only fill keywords with no stored question yet.
        missing = [kw for kw in needs_generation if not stored.get(kw)]
        generated = generate_questions(cfg, persona, missing, competitors) if missing else {}
        merged = dict(stored)
        merged.update(generated)

    # `or updates` matters: the brand-marker backfill path sets only
    # persona_brand, and without it that write was computed and then dropped,
    # so the marker never landed and the next brand change went unnoticed
    # forever. Anything already staged in `updates` has to be persisted.
    if merged != (cfg.generated_prompts or {}) or "persona" in updates or updates:
        updates["generated_prompts"] = merged
        updates["prompts_generated_at"] = datetime.now(timezone.utc).isoformat()
        updates["scan_mode"] = scan_mode
        try:
            update_customer(cfg.customer_id, updates)
        except Exception as e:
            print(f"[persona] Failed to persist prompt state: {e}")

    for kw in needs_generation:
        if merged.get(kw):
            prompts[kw] = merged[kw]

    generic = [kw for kw in keywords if kw not in prompts]
    print(f"[persona] Prompts resolved — custom: {len([k for k in prompts if (custom_queries or {}).get(k)])}, "
          f"generated: {len(prompts) - len([k for k in prompts if (custom_queries or {}).get(k)])}, "
          f"generic fallback: {len(generic)} (mode: {scan_mode})")
    return prompts
