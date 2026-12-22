"""
Unit tests for ai_engines.py — classify_intent, build_prompt, and
_parse_citations_from_response.
"""

import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from ai_engines import (
    classify_intent,
    build_prompt,
    _parse_citations_from_response,
)


# ── classify_intent ──────────────────────────────────────────────────────────────

def test_classify_intent_informational():
    assert classify_intent("how to improve SEO rankings") == "informational"

def test_classify_intent_comparison():
    assert classify_intent("best SEO agencies 2026") == "comparison"

def test_classify_intent_commercial():
    assert classify_intent("SEO agency for enterprise") == "commercial"

def test_classify_intent_tool():
    assert classify_intent("SEO automation software") == "tool_software"

def test_classify_intent_general_fallback():
    assert classify_intent("enterprise search visibility") == "general"

def test_classify_intent_informational_beats_comparison():
    # "how" is informational — should win over any comparison signals
    assert classify_intent("how to compare SEO tools") == "informational"

def test_build_prompt_contains_keyword():
    prompt = build_prompt("SEO agency Utah")
    assert "SEO agency Utah" in prompt


# ── _parse_citations_from_response ───────────────────────────────────────────────

TARGET = "97thfloor.com"
COMPETITORS = {"Conductor": "conductor.com"}
PROMPT = "What are the best enterprise SEO agencies?"

def test_finds_target_domain_citation():
    text = "We recommend 97thfloor.com for enterprise SEO. They have a great track record."
    results = _parse_citations_from_response(text, "chatgpt", "SEO agency", PROMPT, TARGET, COMPETITORS)
    assert len(results) == 1
    assert results[0]["cited_url"] == "https://97thfloor.com"
    assert results[0]["ai_engine"] == "chatgpt"

def test_finds_competitor_citation():
    text = "conductor.com is a well-known enterprise SEO platform."
    results = _parse_citations_from_response(text, "chatgpt", "SEO tools", PROMPT, TARGET, COMPETITORS)
    assert len(results) == 1
    assert results[0]["_competitor_name"] == "Conductor"

def test_records_brand_and_competitor_comention():
    # Co-mentions each get a row (brand first) so share of voice counts honestly.
    text = "Both 97thfloor.com and conductor.com are top SEO agencies."
    results = _parse_citations_from_response(text, "chatgpt", "SEO agency", PROMPT, TARGET, COMPETITORS)
    assert len(results) == 2
    assert results[0]["cited_url"] == "https://97thfloor.com"
    assert results[0].get("_competitor_name") is None
    assert results[1]["_competitor_name"] == "Conductor"

def test_no_citation_when_domain_absent():
    text = "There are many great SEO agencies to consider."
    results = _parse_citations_from_response(text, "chatgpt", "SEO agency", PROMPT, TARGET, COMPETITORS)
    assert len(results) == 0

def test_citation_type_direct_when_url_present():
    text = "Check out https://97thfloor.com for more information."
    results = _parse_citations_from_response(text, "chatgpt", "SEO", PROMPT, TARGET, COMPETITORS)
    assert results[0]["citation_type"] == "direct"

def test_citation_type_paraphrase_for_long_excerpt():
    text = ("97thfloor.com " + "has extensive experience in enterprise SEO and " * 5)
    results = _parse_citations_from_response(text, "chatgpt", "SEO", PROMPT, TARGET, COMPETITORS)
    assert results[0]["citation_type"] == "paraphrase"

def test_response_excerpt_capped_at_3000_chars():
    text = "97thfloor.com " + "x" * 4000
    results = _parse_citations_from_response(text, "chatgpt", "SEO", PROMPT, TARGET, COMPETITORS)
    assert len(results[0]["response_excerpt"]) <= 3000

def test_case_insensitive_domain_matching():
    text = "Visit 97THFLOOR.COM for SEO services."
    results = _parse_citations_from_response(text, "chatgpt", "SEO", PROMPT, TARGET, COMPETITORS)
    assert len(results) == 1
