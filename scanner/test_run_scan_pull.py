"""
Tests for how the scanner reads its submission.

WHY THE NORMALISATION TESTS MATTER MOST: the keyword string is the join key for
citations, keyword_history and task dedup. If the submit path normalises it even
slightly differently, a customer's history silently splits in two — "Apple  Vision
Pro" and "apple vision pro" become separate keywords, the trend line resets, and
nothing errors.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import run_scan  # noqa: E402


# ── Keyword normalisation ─────────────────────────────────────────────────────

def test_keywords_are_lowercased_and_whitespace_collapsed():
    rows = run_scan._keyword_rows_from_submit({"keywords": [
        {"keyword": "  Apple   VISION  Pro "},
    ]})
    assert rows == [{"keyword": "apple vision pro", "custom_query": ""}]


def test_duplicate_keywords_collapse_keeping_the_first():
    rows = run_scan._keyword_rows_from_submit({"keywords": [
        {"keyword": "vision pro", "custom_query": "first"},
        {"keyword": "Vision  Pro", "custom_query": "second"},
    ]})
    assert len(rows) == 1
    assert rows[0]["custom_query"] == "first"


def test_blank_and_malformed_keyword_rows_are_dropped():
    rows = run_scan._keyword_rows_from_submit({"keywords": [
        {"keyword": ""},
        {"keyword": "   "},
        {"custom_query": "no keyword at all"},
        "not even a dict",
        {"keyword": "real one"},
    ]})
    assert rows == [{"keyword": "real one", "custom_query": ""}]


def test_custom_query_is_trimmed_and_optional():
    rows = run_scan._keyword_rows_from_submit({"keywords": [
        {"keyword": "a", "custom_query": "  which laptop?  "},
        {"keyword": "b"},
    ]})
    assert rows[0]["custom_query"] == "which laptop?"
    assert rows[1]["custom_query"] == ""


def test_missing_keywords_key_yields_no_rows():
    assert run_scan._keyword_rows_from_submit({}) == []


# ── Competitors ───────────────────────────────────────────────────────────────

def test_competitor_map_matches_the_old_ingest_shape():
    m = run_scan._competitor_map_from_submit({"competitors": [
        {"name": "Meta", "id": "1", "domain": "https://www.Meta.com/quest"},
    ]})
    assert m == {"Meta": {"id": "1", "domain": "meta.com"}}


def test_a_competitor_without_an_id_is_dropped():
    # The citation row references the competitor record by id; the scanner
    # cannot invent one, so a row without it is unusable rather than partially
    # usable.
    m = run_scan._competitor_map_from_submit({"competitors": [
        {"name": "NoId", "domain": "x.com"},
        {"name": "", "id": "2"},
        {"name": "Good", "id": "3", "domain": "good.com"},
    ]})
    assert list(m) == ["Good"]


def test_competitor_domain_may_be_absent():
    m = run_scan._competitor_map_from_submit({"competitors": [
        {"name": "Meta", "id": "1"},
    ]})
    assert m["Meta"]["domain"] == ""


# ── Scan config / persona ─────────────────────────────────────────────────────

def test_scan_config_keys_match_what_persona_expects():
    # persona.resolve_prompts reads these exact keys, so the names must not drift.
    cfg = run_scan._scan_config_from_submit({
        "scan_mode": "explore",
        "persona_role": "IT director",
        "persona_problem": "vendor sprawl",
        "persona_segment": "US mid-market",
    })
    assert cfg == {
        "scan_mode": "explore",
        "persona_role": "IT director",
        "persona_problem": "vendor sprawl",
        "persona_segment": "US mid-market",
    }


def test_scan_config_defaults_to_empty_strings():
    cfg = run_scan._scan_config_from_submit({})
    assert set(cfg) == {"scan_mode", "persona_role", "persona_problem", "persona_segment"}
    assert all(v == "" for v in cfg.values())


# ── Brand drift: the submission is the source of truth ───────────────────────
#
# A customer who edited their brand in Scan Settings must not have the dashboard
# filtering on the new domain while the scanner scans and stamps the old one.

class _Cfg:
    """Minimal stand-in for CustomerConfig: only the fields brand drift touches."""

    def __init__(self, **kw):
        self.customer_id = "acme"
        self.brand_domain = "old.com"
        self.site_url = "https://old.com"
        self.brand_type = "general"
        self.brand_name = "Old Co"
        self.license_tier = "premium"
        self.__dict__.update(kw)


def test_a_changed_brand_domain_wins_over_the_customer_file():
    cfg = _Cfg()
    changed = run_scan._apply_submission_to_config(cfg, {"brand_domain": "new.com"})
    assert cfg.brand_domain == "new.com"
    assert changed == {"brand_domain": "new.com"}


def test_the_brand_domain_is_normalised_on_the_way_in():
    cfg = _Cfg()
    run_scan._apply_submission_to_config(cfg, {"brand_domain": "https://WWW.New.com/products/"})
    # Must match what config.normalize_domain would have produced, or the stamp
    # and the dashboard filter disagree again by a different route.
    assert cfg.brand_domain == "new.com"


def test_all_four_brand_fields_follow_the_submission():
    cfg = _Cfg()
    changed = run_scan._apply_submission_to_config(cfg, {
        "brand_domain": "new.com",
        "site_url": "https://new.com/product",
        "brand_type": "saas",
        "brand_name": "New Co",
    })
    assert cfg.site_url == "https://new.com/product"
    assert cfg.brand_type == "saas"
    assert cfg.brand_name == "New Co"
    assert set(changed) == {"brand_domain", "site_url", "brand_type", "brand_name"}


def test_an_unchanged_brand_reports_no_changes():
    # No pointless customer file write on every scan.
    cfg = _Cfg()
    changed = run_scan._apply_submission_to_config(cfg, {
        "brand_domain": "old.com",
        "site_url": "https://old.com",
        "brand_type": "general",
        "brand_name": "Old Co",
    })
    assert changed == {}


def test_absent_or_blank_fields_do_not_wipe_existing_values():
    cfg = _Cfg()
    run_scan._apply_submission_to_config(cfg, {"brand_domain": "old.com",
                                               "site_url": "", "brand_name": None})
    assert cfg.site_url == "https://old.com"
    assert cfg.brand_name == "Old Co"


def test_a_submission_cannot_change_the_license_tier():
    # Honouring it here would hand out premium for free.
    cfg = _Cfg(license_tier="free")
    run_scan._apply_submission_to_config(cfg, {"brand_domain": "old.com",
                                               "license_tier": "premium"})
    assert cfg.license_tier == "free"
