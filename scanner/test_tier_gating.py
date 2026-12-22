"""
Unit tests for free/premium tier gating added 2026-07-23:
  • scorer denominators adapt to the entitled-engine list (free = 1 engine)
  • query_engines only queries entitled engines (stub path)
  • manual-scan quota: premium-only, 24h cooldown, rolling 4-per-30-days cap
"""

import sys
import os
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))

from ai_engines import ENGINES, FREE_ENGINES, query_engines
from scorer import compute_aio_score
from run_scan import _recent_manual_scans, _manual_scan_gate


def _now_minus(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


# ── Scorer: denominators track the entitled engines ──────────────────────────

def test_engine_coverage_full_on_free_single_engine():
    # One keyword, one google_ai_mode citation. On free (1 engine) coverage=100;
    # on the full 4-engine list the same citation is only 25% coverage.
    cites = [{"ai_engine": "google_ai_mode", "citation_type": "direct"}]
    kws = [{"keyword": "k"}]
    free = compute_aio_score(cites, kws, engines=FREE_ENGINES)
    full = compute_aio_score(cites, kws, engines=ENGINES)
    assert free["sub_scores"]["engine_coverage"] == 100
    assert full["sub_scores"]["engine_coverage"] == 25


def test_citation_rate_not_capped_for_free():
    # 1 keyword × 1 entitled engine = 1 possible pair; 1 citation → 100% rate.
    cites = [{"ai_engine": "google_ai_mode", "citation_type": "direct"}]
    kws = [{"keyword": "k"}]
    free = compute_aio_score(cites, kws, engines=FREE_ENGINES)
    full = compute_aio_score(cites, kws, engines=ENGINES)
    assert free["sub_scores"]["citation_rate"] == 100
    assert full["sub_scores"]["citation_rate"] == 25


def test_default_engines_unchanged():
    # Omitting `engines` must behave exactly as before (all 4 engines).
    cites = [{"ai_engine": "google_ai_mode", "citation_type": "direct"}]
    kws = [{"keyword": "k"}]
    assert compute_aio_score(cites, kws) == compute_aio_score(cites, kws, engines=ENGINES)


# ── query_engines only touches entitled engines (stub path) ───────────────────

def test_stub_free_yields_only_entitled_engine():
    cfg = SimpleNamespace(use_stubs=True, brand_type="general", brand_domain="97thfloor.com")
    cites = query_engines(["seo agency", "ai visibility"], "97thfloor.com", {}, cfg,
                          engines=FREE_ENGINES)
    assert cites, "expected some stub citations"
    assert {c["ai_engine"] for c in cites} == {"google_ai_mode"}


def test_stub_premium_can_span_all_engines():
    cfg = SimpleNamespace(use_stubs=True, brand_type="general", brand_domain="97thfloor.com")
    cites = query_engines(["seo agency", "ai visibility", "ppc", "content"], "97thfloor.com", {}, cfg)
    assert {c["ai_engine"] for c in cites} <= set(ENGINES)
    assert len({c["ai_engine"] for c in cites}) > 1


# ── Manual-scan quota gate ────────────────────────────────────────────────────

def test_free_tier_cannot_manual_scan():
    cfg = SimpleNamespace(license_tier="free", manual_scan_history=[], last_manual_scan_at=None)
    assert _manual_scan_gate(cfg) == (False, "free_tier")


def test_cooldown_blocks_within_24h():
    cfg = SimpleNamespace(license_tier="premium",
                          manual_scan_history=[_now_minus(hours=2)], last_manual_scan_at=None)
    assert _manual_scan_gate(cfg) == (False, "cooldown")


def test_monthly_cap_blocks_fifth_in_window():
    # 4 scans in the last 30 days, none within 24h → cap hit, cooldown clear.
    cfg = SimpleNamespace(license_tier="premium", last_manual_scan_at=None,
                          manual_scan_history=[_now_minus(days=d) for d in (2, 5, 10, 20)])
    assert _manual_scan_gate(cfg) == (False, "monthly_cap")


def test_allows_when_under_cap_and_past_cooldown():
    cfg = SimpleNamespace(license_tier="premium", last_manual_scan_at=None,
                          manual_scan_history=[_now_minus(days=d) for d in (2, 10, 25)])
    assert _manual_scan_gate(cfg) == (True, "ok")


def test_recent_prunes_outside_window():
    # A 40-day-old scan falls outside the 30-day window and must not count.
    cfg = SimpleNamespace(license_tier="premium", last_manual_scan_at=None,
                          manual_scan_history=[_now_minus(days=40)] + [_now_minus(days=d) for d in (2, 5, 10)])
    recent = _recent_manual_scans(cfg)
    assert len(recent) == 3  # 40-day-old dropped
    # 3 in window, oldest scan 2 days ago (>24h) → allowed
    assert _manual_scan_gate(cfg) == (True, "ok")


def test_legacy_last_manual_scan_at_still_counts():
    # Rows written before manual_scan_history existed only have last_manual_scan_at.
    cfg = SimpleNamespace(license_tier="premium", manual_scan_history=[],
                          last_manual_scan_at=_now_minus(hours=1))
    assert _manual_scan_gate(cfg) == (False, "cooldown")
