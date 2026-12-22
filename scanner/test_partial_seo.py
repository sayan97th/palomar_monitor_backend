"""
A scan missing an SEO signal must say so, not report itself clean.

WHY THIS FILE EXISTS. `partial` is documented as "this score is not comparable,
like for like, with a clean one" — and it only ever considered the AI engines.
compute_seo_score drops an unavailable component and re-normalizes the rest, so
a scan where PageSpeed timed out is computed over a different component set and
can move the SEO score by a third. It reported itself clean.

Observed frequency: PageSpeed failed all three attempts on 1 of 13 real scans.
Individual attempts fail far more often; the retry usually saves it.
"""
from run_scan import _scan_health


class _NoEngineTrouble:
    def failed_only(self, engines):  return []
    def silent_only(self, engines):  return []
    def answered(self, engines):     return list(engines)


OK = {"page_speed": 50, "seo_audit": 80, "ranks_measured": 4, "ranks_total": 4}


def _health(**over):
    seo = dict(OK); seo.update(over)
    return _scan_health(["claude"], _NoEngineTrouble(), seo)


def test_a_fully_measured_scan_is_not_partial():
    h = _health()
    assert h["partial"] is False
    assert h["seo_signals_missing"] is False
    assert h["warnings"] == []


def test_losing_both_pagespeed_signals_makes_the_scan_partial():
    # They come from one call with category=[performance, seo], so this is the
    # real-world shape: both or neither.
    h = _health(page_speed=None, seo_audit=None)
    assert h["partial"] is True
    assert h["seo_signals_missing"] is True
    assert any("not directly comparable" in w for w in h["warnings"])


def test_page_speed_alone_is_named_specifically():
    h = _health(page_speed=None)
    assert h["partial"] is True
    assert any(w.startswith("Page speed could not be measured") for w in h["warnings"])


def test_seo_audit_alone_is_named_specifically():
    h = _health(seo_audit=None)
    assert h["partial"] is True
    assert any(w.startswith("Technical SEO could not be measured") for w in h["warnings"])


def test_unchecked_rankings_make_the_scan_partial_and_say_how_many():
    h = _health(ranks_measured=1, ranks_total=4)
    assert h["partial"] is True
    assert any("3 of 4 keyword(s)" in w for w in h["warnings"])


def test_ranking_nowhere_is_not_a_partial_scan():
    # ⛔ THE DISTINCTION THIS WHOLE AREA TURNS ON. Every keyword was looked up
    # and none of them rank. That is a real result, scored as a zero, and the
    # scan is COMPLETE. Only a failed lookup is missing data.
    h = _health(ranks_measured=4, ranks_total=4)
    assert h["partial"] is False
    assert h["warnings"] == []


def test_a_scan_with_no_keywords_does_not_claim_missing_ranks():
    h = _health(ranks_measured=0, ranks_total=0)
    assert h["partial"] is False


def test_engine_and_seo_problems_both_appear():
    class Dead(_NoEngineTrouble):
        def failed_only(self, engines): return ["chatgpt"]
        def answered(self, engines):    return ["claude"]
    seo = dict(OK); seo["page_speed"] = None
    h = _scan_health(["claude", "chatgpt"], Dead(), seo)
    assert h["partial"] is True
    assert any("ChatGPT" in w for w in h["warnings"])
    assert any("Page speed" in w for w in h["warnings"])


def test_the_seo_argument_is_required_so_it_cannot_be_forgotten():
    # ★ An optional parameter could be dropped by a future caller and the SEO
    # half of this would die without a single test going red. Missing it is a
    # TypeError instead.
    import pytest
    with pytest.raises(TypeError):
        _scan_health(["claude"], _NoEngineTrouble())


def test_warnings_stay_inside_what_the_instance_accepts():
    # scanner-handler.ts caps scan_health.warnings at 10 entries of 500 chars.
    h = _scan_health(["claude"], _NoEngineTrouble(),
                     {"page_speed": None, "seo_audit": None,
                      "ranks_measured": 0, "ranks_total": 50})
    assert len(h["warnings"]) <= 10
    assert all(len(w) <= 500 for w in h["warnings"])
