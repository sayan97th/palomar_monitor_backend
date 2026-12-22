"""
compute_trend — the one number a customer reads as a verdict.

WHY THIS FILE EXISTS. compute_trend had NO tests, and shipped as a bare
`delta > 0 -> improving, delta < 0 -> declining`. With no threshold and no
notion of whether the two scores were measured the same way, it produced the
most misleading output this product is capable of: a confident "declining"
caused entirely by our own data pipeline. Observed on an unchanged site, 26 to
9, because Lighthouse answered one scan and not the next.

The absence of tests is the reason it survived. A function this small and this
load-bearing should have been pinned from the start.
"""
from scorer import compute_trend, _TREND_MIN_DELTA


# ── noise must not be reported as a direction ─────────────────────────────────

def test_a_one_point_move_is_not_a_trend():
    # AI engines are non-deterministic; the same keywords can return a slightly
    # different citation set on an unchanged site. A 1-point move is that.
    assert compute_trend(51, [50]) == "stable"
    assert compute_trend(49, [50]) == "stable"


def test_a_move_at_the_threshold_is_reported():
    d = _TREND_MIN_DELTA
    assert compute_trend(50 + d, [50]) == "improving"
    assert compute_trend(50 - d, [50]) == "declining"


def test_a_move_just_below_the_threshold_is_not():
    d = _TREND_MIN_DELTA
    assert compute_trend(50 + d - 1, [50]) == "stable"
    assert compute_trend(50 - d + 1, [50]) == "stable"


def test_a_large_real_move_still_reports():
    assert compute_trend(80, [40]) == "improving"
    assert compute_trend(40, [80]) == "declining"


# ── a score measured differently cannot be differenced ────────────────────────

def test_an_incomparable_scan_declines_to_name_a_direction():
    # This is the 26 -> 9 case. compute_seo_score drops a component it could
    # not measure and re-normalizes, so the score is computed over a different
    # component set than the previous one. Naming a direction there reports our
    # own data availability as the customer's performance.
    assert compute_trend(9, [26], comparable=False) == "stable"


def test_incomparable_suppresses_even_a_huge_apparent_move():
    # The bigger the artifact, the more confident the wrong answer would look.
    assert compute_trend(95, [10], comparable=False) == "stable"
    assert compute_trend(10, [95], comparable=False) == "stable"


def test_comparable_is_the_default_so_callers_cannot_silently_opt_out():
    # If the default were False, forgetting to pass it would quietly kill the
    # feature rather than fail loudly.
    assert compute_trend(60, [40]) == "improving"


# ── first scan ────────────────────────────────────────────────────────────────

def test_the_first_scan_has_nothing_to_compare_against():
    assert compute_trend(50, []) == "stable"
    assert compute_trend(50, [], comparable=False) == "stable"


# ── the value stays inside what the API will accept ───────────────────────────

def test_every_result_is_a_value_the_api_validates():
    # scanner-handler.ts pins VALID_TRENDS = improving | stable | declining.
    # A new label here would be rejected by the ingest and lose the whole page.
    valid = {"improving", "stable", "declining"}
    cases = [(51, [50], True), (40, [80], True), (9, [26], False),
             (50, [], True), (80, [40], True)]
    for score, hist, comp in cases:
        assert compute_trend(score, hist, comparable=comp) in valid


# ── the wiring, not just the function ─────────────────────────────────────────
#
# ⛔ EVERY TEST ABOVE CALLS compute_trend DIRECTLY, SO ALL OF THEM WOULD STILL
# PASS IF score_scan FORGOT TO PASS comparable AT ALL. That is the shape this
# project keeps getting caught by: a suite that guards the function and not the
# call site reads exactly like one that guards both. These go through
# score_scan, the way run_scan does.

from scorer import score_scan

_CITATIONS = [{"citation_type": "direct", "ai_engine": "claude", "keyword": "k"}]
_KEYWORDS = [{"keyword": "k", "rank_position": 5}]


def _trend_via_score_scan(history, page_speed, seo_audit):
    return score_scan(
        citations=_CITATIONS, keywords=_KEYWORDS, score_history=history,
        domain_rating=50, page_speed=page_speed, seo_audit=seo_audit,
        engines=["claude"], answered_pairs=1,
    )["trend"]


def test_score_scan_suppresses_the_trend_when_pagespeed_is_missing():
    # The real 26 -> 9 shape: Lighthouse answered last scan and not this one.
    full = _trend_via_score_scan([50], page_speed=80, seo_audit=80)
    degraded = _trend_via_score_scan([50], page_speed=None, seo_audit=80)
    assert degraded == "stable", (
        "a scan missing PageSpeed is computed over a different component set "
        "and must not be differenced against one that had it"
    )
    # And prove the fixture can move at all, so the assertion above is not
    # passing because nothing ever changes.
    assert full != "stable"


def test_score_scan_suppresses_the_trend_when_the_seo_audit_is_missing():
    assert _trend_via_score_scan([50], page_speed=80, seo_audit=None) == "stable"


def test_score_scan_reports_a_direction_when_every_signal_answered():
    assert _trend_via_score_scan([10], page_speed=80, seo_audit=80) == "improving"
    assert _trend_via_score_scan([95], page_speed=80, seo_audit=80) == "declining"
