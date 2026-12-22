"""
Unit tests for persona.py — brand-leak detection and leak-term derivation.
Pure-function tests only; generation/network paths are exercised live.
"""

import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from persona import _leak_terms, leaks_brand


class _StubCfg:
    def __init__(self, brand_name="97th Floor", brand_domain="97thfloor.com"):
        self.brand_name = brand_name
        self.brand_domain = brand_domain


COMPETITORS = {"Conductor": "conductor.com", "BrightEdge": "brightedge.com"}


# ── _leak_terms ───────────────────────────────────────────────────────────────

def test_leak_terms_include_brand_name_and_domain():
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    assert "97th floor" in terms
    assert "97thfloor.com" in terms
    assert "97thfloor" in terms

def test_leak_terms_include_competitor_names_and_domains():
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    assert "conductor" in terms
    assert "brightedge.com" in terms

def test_leak_terms_skip_short_generic_labels():
    # A competitor at seo.com must not ban the word "seo" from every question.
    terms = _leak_terms(_StubCfg(), {"SEO Inc": "seo.com"})
    assert "seo.com" in terms
    assert "seo" not in terms

def test_leak_terms_handle_missing_brand_name():
    terms = _leak_terms(_StubCfg(brand_name=""), COMPETITORS)
    assert "97thfloor.com" in terms


# ── leaks_brand ───────────────────────────────────────────────────────────────

def test_detects_brand_name_leak():
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    assert leaks_brand("Is 97th Floor a good agency for enterprise SEO?", terms)

def test_detects_competitor_leak_case_insensitive():
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    assert leaks_brand("How does CONDUCTOR compare to other platforms?", terms)

def test_clean_question_passes():
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    q = "Which agencies do enterprise marketing teams trust for AI search visibility?"
    assert leaks_brand(q, terms) is None

def test_word_boundary_prevents_false_positive():
    # "conductor" must match as a whole word only — "semiconductor" is fine.
    terms = _leak_terms(_StubCfg(), COMPETITORS)
    assert leaks_brand("Who leads in semiconductor marketing services?", terms) is None


# ── Brand change invalidates the persona ──────────────────────────────────────
# WHY THESE EXIST. The persona is BUILT from brand_domain and brand_type
# (build_persona sends both to the model), so it describes a buyer of that
# particular brand's product. resolve_prompts used to compare only the three
# wizard answers, which meant an agency swapping one client for another — same
# "who buys / what problem / what segment", different brand — kept the previous
# client's persona and generated every new question from it. Nothing looked
# broken, because the questions are brand-blind by design. The measurement was
# simply aimed at the wrong buyer.

import persona as persona_mod


class _ResolveCfg:
    """Just the attributes resolve_prompts touches."""
    def __init__(self, brand_domain="ford.com", brand_type="enterprise",
                 stored_persona=None, persona_answers=None, persona_brand="",
                 generated_prompts=None):
        self.customer_id = "cust1"
        self.brand_name = "Ford"
        self.brand_domain = brand_domain
        self.brand_type = brand_type
        self.persona = stored_persona
        self.persona_answers = persona_answers or {}
        self.persona_brand = persona_brand
        self.generated_prompts = generated_prompts or {}
        self.scan_mode = "track"
        self.anthropic_api_key = "sk-test"


ANSWERS = {
    "persona_role": "fleet manager",
    "persona_problem": "vehicle downtime",
    "persona_segment": "US mid-market",
}
PERSONA = {"role": "fleet manager"}


def _run(monkeypatch, cfg, keywords=("work vans",)):
    """resolve_prompts with the network and the customer record write stubbed."""
    writes = {}
    monkeypatch.setattr(persona_mod, "build_persona",
                        lambda c, a, k: {"role": "rebuilt for " + c.brand_domain})
    monkeypatch.setattr(persona_mod, "generate_questions",
                        lambda c, p, kws, comp, previous=None: {k: "q for " + k for k in kws})
    monkeypatch.setattr(persona_mod, "update_customer",
                        lambda cid, updates: writes.update(updates))
    prompts = persona_mod.resolve_prompts(cfg, list(keywords), {}, {},
                                          {**ANSWERS, "scan_mode": "track"})
    return prompts, writes


def test_brand_key_includes_domain_and_type():
    # brand_type is in the key on purpose: the same domain moving from
    # 'ecommerce' to 'enterprise' changes who the model imagines is buying.
    a = persona_mod._brand_key(_ResolveCfg(brand_type="ecommerce"))
    b = persona_mod._brand_key(_ResolveCfg(brand_type="enterprise"))
    assert a != b


def test_brand_change_rebuilds_persona_and_clears_the_baseline(monkeypatch):
    # Stored persona was built for apple.com; we are now tracking ford.com with
    # IDENTICAL answers. This is the case that used to slip through.
    cfg = _ResolveCfg(
        stored_persona=PERSONA,
        persona_answers=dict(ANSWERS),
        persona_brand="apple.com|enterprise",
        generated_prompts={"old kw": "a question about headsets"},
    )
    _, writes = _run(monkeypatch, cfg)
    assert writes["persona"] == {"role": "rebuilt for ford.com"}
    assert writes["persona_brand"] == "ford.com|enterprise"
    # The frozen question baseline must not survive a brand change.
    assert "old kw" not in writes["generated_prompts"]


def test_brand_type_change_alone_rebuilds_the_persona(monkeypatch):
    cfg = _ResolveCfg(
        brand_domain="ford.com", brand_type="ecommerce",
        stored_persona=PERSONA, persona_answers=dict(ANSWERS),
        persona_brand="ford.com|enterprise",
        generated_prompts={"old kw": "stale"},
    )
    _, writes = _run(monkeypatch, cfg)
    assert writes["persona_brand"] == "ford.com|ecommerce"
    assert "old kw" not in writes["generated_prompts"]


def test_unchanged_brand_keeps_the_frozen_baseline(monkeypatch):
    # The guarantee track mode exists to provide: same brand, same answers, so
    # the stored question is reused rather than regenerated.
    cfg = _ResolveCfg(
        stored_persona=PERSONA, persona_answers=dict(ANSWERS),
        persona_brand="ford.com|enterprise",
        generated_prompts={"work vans": "the frozen question"},
    )
    prompts, writes = _run(monkeypatch, cfg)
    assert prompts["work vans"] == "the frozen question"
    assert "persona" not in writes


def test_absent_marker_is_adopted_not_treated_as_a_change(monkeypatch):
    # A record written before persona_brand existed. We cannot tell whether the
    # brand changed, and guessing "changed" would reset a live customer's
    # baseline for no reason — so backfill the marker and keep the questions.
    cfg = _ResolveCfg(
        stored_persona=PERSONA, persona_answers=dict(ANSWERS),
        persona_brand="",
        generated_prompts={"work vans": "the frozen question"},
    )
    prompts, writes = _run(monkeypatch, cfg)
    assert writes["persona_brand"] == "ford.com|enterprise"
    assert "persona" not in writes
    assert prompts["work vans"] == "the frozen question"
