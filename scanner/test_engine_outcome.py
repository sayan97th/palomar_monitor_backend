"""
Tests for EngineOutcome — telling "this engine found nothing" apart from
"this engine never answered".

Written after the 2026-08-26 acme scan, where the DataForSEO ChatGPT
scraper timed out on all three keywords and the scan still scored as though
ChatGPT had been asked and cited nobody. The scan reported success. Nothing
recorded that a quarter of the engines had failed, so the resulting dip would
have read on the trend line as a genuine decline in visibility.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from ai_engines import ENGINES, EngineOutcome, query_engines
from scorer import compute_aio_score
from types import SimpleNamespace


# ── EngineOutcome bookkeeping ─────────────────────────────────────────────────

def test_responded_lists_only_engines_that_succeeded():
    o = EngineOutcome()
    o.record_ok("claude")
    o.record_failure("chatgpt")
    assert o.responded(["chatgpt", "claude"]) == ["claude"]


def test_one_success_is_enough_to_count_as_responding():
    # Three keywords, two failures and one success: the engine is reachable,
    # so its zero-citation keywords are real zeros and belong in the score.
    o = EngineOutcome()
    o.record_failure("chatgpt")
    o.record_failure("chatgpt")
    o.record_ok("chatgpt")
    assert o.responded(["chatgpt"]) == ["chatgpt"]
    assert o.failed_only(["chatgpt"]) == []


def test_failed_only_means_never_once_answered():
    o = EngineOutcome()
    o.record_failure("chatgpt")
    o.record_failure("chatgpt")
    o.record_ok("claude")
    assert o.failed_only(ENGINES) == ["chatgpt"]


def test_responded_preserves_the_given_engine_order():
    # The scorer divides by this list; a wobbling order would make scores
    # jitter between scans for no reason.
    o = EngineOutcome()
    for e in ENGINES:
        o.record_ok(e)
    assert o.responded(ENGINES) == list(ENGINES)


def test_untouched_engine_neither_responded_nor_failed():
    o = EngineOutcome()
    o.record_ok("claude")
    assert "chatgpt" not in o.responded(ENGINES)
    assert "chatgpt" not in o.failed_only(ENGINES)


# ── the scoring consequence ───────────────────────────────────────────────────

def _cites(n, engine="claude"):
    return [{"ai_engine": engine, "citation_type": "direct"} for _ in range(n)]


def test_a_failed_engine_must_not_drag_the_score_down():
    """The regression this file exists for.

    Same citations, same keywords. Scoring against all four engines when only
    one answered punishes the customer for an upstream outage.
    """
    kws = [{"keyword": "k1", "aio_presence": True},
           {"keyword": "k2", "aio_presence": True}]
    cites = _cites(4)

    as_if_all_answered = compute_aio_score(cites, kws, engines=ENGINES)
    only_responders = compute_aio_score(cites, kws, engines=["claude"])

    assert only_responders["score"] > as_if_all_answered["score"], (
        "excluding engines that never answered must not lower the score"
    )


def test_scoring_is_unchanged_when_every_engine_answers():
    kws = [{"keyword": "k1", "aio_presence": True}]
    cites = _cites(4)
    o = EngineOutcome()
    for e in ENGINES:
        o.record_ok(e)
    assert (compute_aio_score(cites, kws, engines=o.responded(ENGINES))
            == compute_aio_score(cites, kws, engines=ENGINES))


# ── wiring through query_engines (stub path, no network) ──────────────────────

def test_query_engines_records_outcomes_on_the_stub_path():
    cfg = SimpleNamespace(
        use_stubs=True, brand_type="general", brand_name="Test",
        dataforseo_login=None, dataforseo_password=None, anthropic_api_key=None,
    )
    o = EngineOutcome()
    query_engines(["seo agency"], "97thfloor.com", {}, cfg, engines=ENGINES, outcome=o)
    # Stubs cannot fail, so every entitled engine must count as having answered
    # — otherwise stub-mode scans would score against an empty denominator.
    assert o.responded(ENGINES) == list(ENGINES)
    assert o.failed_only(ENGINES) == []


def test_outcome_is_optional():
    cfg = SimpleNamespace(
        use_stubs=True, brand_type="general", brand_name="Test",
        dataforseo_login=None, dataforseo_password=None, anthropic_api_key=None,
    )
    # Existing callers pass no outcome; that must keep working.
    assert query_engines(["seo agency"], "97thfloor.com", {}, cfg) is not None


# ── "no AI answer" is not "the brand was not cited" ───────────────────────────
#
# Added 2026-08-31, after the first real pull-model scan on acme. Google
# shows AI Overviews selectively, so a SERP request can succeed and simply
# contain none. record_ok fired anyway, so the engine sat in the scoring
# denominator contributing pairs the brand never had a chance to win. Four
# keywords across three "responded" engines gave 12 possible pairs against 2
# citations; if only Claude actually answered, the honest denominator was 4.
# The difference is most of the gap between a 25 and a passable score.

def test_a_successful_call_with_no_ai_answer_is_not_an_answer():
    o = EngineOutcome()
    o.record_ok("google_ai_overviews")
    o.record_silent("google_ai_overviews")

    assert o.responded(["google_ai_overviews"]) == ["google_ai_overviews"]
    # ...but it answered nothing, so it must not be scored against.
    assert o.answered(["google_ai_overviews"]) == []
    assert o.silent_only(["google_ai_overviews"]) == ["google_ai_overviews"]
    assert o.answered_pairs(["google_ai_overviews"]) == 0


def test_silent_only_excludes_an_engine_that_answered_at_least_once():
    o = EngineOutcome()
    for _ in range(3):
        o.record_ok("google_ai_mode")
        o.record_silent("google_ai_mode")
    o.record_ok("google_ai_mode")
    o.record_answer("google_ai_mode")

    assert o.silent_only(["google_ai_mode"]) == []
    assert o.answered(["google_ai_mode"]) == ["google_ai_mode"]
    # Only the pair that carried an answer counts.
    assert o.answered_pairs(["google_ai_mode"]) == 1


def test_answered_pairs_is_the_citation_rate_denominator():
    # The acme shape: 4 keywords, Claude answered all 4, both Google
    # surfaces returned SERPs with no AI Overview, 2 citations from Claude.
    o = EngineOutcome()
    for _ in range(4):
        o.record_ok("claude")
        o.record_answer("claude")
        o.record_ok("google_ai_overviews")
        o.record_silent("google_ai_overviews")
        o.record_ok("google_ai_mode")
        o.record_silent("google_ai_mode")

    engines = ["claude", "google_ai_overviews", "google_ai_mode"]
    scored = o.answered(engines)
    assert scored == ["claude"]

    kws = [{"keyword": f"k{i}"} for i in range(4)]
    cites = [{"ai_engine": "claude", "citation_type": "direct"},
             {"ai_engine": "claude", "citation_type": "direct"}]

    honest = compute_aio_score(cites, kws, engines=scored,
                               answered_pairs=o.answered_pairs(scored))
    charged = compute_aio_score(cites, kws, engines=engines)

    # 2 citations over 4 real chances, not over 12 imagined ones.
    assert honest["sub_scores"]["citation_rate"] == 50
    assert charged["sub_scores"]["citation_rate"] == 17
    assert honest["score"] > charged["score"]


def test_omitting_answered_pairs_keeps_the_old_denominator():
    # Every existing caller and test relies on this fallback meaning exactly
    # what it always meant.
    kws = [{"keyword": "a"}, {"keyword": "b"}]
    cites = [{"ai_engine": "claude", "citation_type": "direct"}]
    r = compute_aio_score(cites, kws, engines=["claude", "chatgpt"])
    assert r["sub_scores"]["citation_rate"] == 25


# ── the WIRING, not just the bookkeeping ──────────────────────────────────────
#
# The four tests above pin EngineOutcome and the scorer, and all of them pass
# even if _citations_for_keyword calls record_answer unconditionally — which is
# precisely the bug. These call the real code path with a SERP that carries no
# ai_overview element, the way DataForSEO returns one when Google chose not to
# show an AI answer.

_SERP_WITHOUT_AI_OVERVIEW = [{"items": [
    {"type": "organic", "url": "https://example.com", "rank_absolute": 1},
    {"type": "people_also_ask", "items": [{"title": "who makes the best van"}]},
]}]

_SERP_WITH_AI_OVERVIEW = [{"items": [
    {"type": "ai_overview", "markdown": "Ford makes good vans.",
     "items": [{"type": "ai_overview_reference",
                "domain": "ford.com", "url": "https://ford.com/vans",
                "title": "Ford Vans"}]},
]}]


def _dfs_cfg():
    return SimpleNamespace(
        use_stubs=False, brand_type="general", brand_name="Ford",
        dataforseo_login="u", dataforseo_password="p", anthropic_api_key=None,
        request_timeout=30,
    )


def test_a_serp_with_no_ai_overview_records_silent_not_answered(monkeypatch):
    import ai_engines as ae
    monkeypatch.setattr(ae, "_serp_organic", lambda kw, cfg: _SERP_WITHOUT_AI_OVERVIEW)
    monkeypatch.setattr(ae, "_serp_ai_mode", lambda kw, cfg: _SERP_WITHOUT_AI_OVERVIEW)

    o = EngineOutcome()
    engines = ["google_ai_overviews", "google_ai_mode"]
    ae._citations_for_keyword("best work van", "best work van?", "ford.com", {},
                              _dfs_cfg(), True, engines=engines, outcome=o)

    assert o.responded(engines) == engines        # the calls did succeed
    assert o.answered(engines) == []              # but nothing answered
    assert o.answered_pairs(engines) == 0
    assert sorted(o.silent_only(engines)) == sorted(engines)


def test_a_serp_with_an_ai_overview_records_answered(monkeypatch):
    import ai_engines as ae
    monkeypatch.setattr(ae, "_serp_organic", lambda kw, cfg: _SERP_WITH_AI_OVERVIEW)
    monkeypatch.setattr(ae, "_serp_ai_mode", lambda kw, cfg: _SERP_WITH_AI_OVERVIEW)

    o = EngineOutcome()
    engines = ["google_ai_overviews", "google_ai_mode"]
    ae._citations_for_keyword("best work van", "best work van?", "ford.com", {},
                              _dfs_cfg(), True, engines=engines, outcome=o)

    assert sorted(o.answered(engines)) == sorted(engines)
    assert o.answered_pairs(engines) == 2
    assert o.silent_only(engines) == []


def test_a_failed_serp_request_is_neither_answered_nor_silent(monkeypatch):
    # A transport failure must stay distinguishable from both "answered" and
    # "answered with no AI block" — three states, not two.
    import ai_engines as ae
    monkeypatch.setattr(ae, "_serp_organic", lambda kw, cfg: None)
    monkeypatch.setattr(ae, "_serp_ai_mode", lambda kw, cfg: None)

    o = EngineOutcome()
    engines = ["google_ai_overviews", "google_ai_mode"]
    ae._citations_for_keyword("best work van", "best work van?", "ford.com", {},
                              _dfs_cfg(), True, engines=engines, outcome=o)

    assert o.responded(engines) == []
    assert o.answered(engines) == []
    assert o.silent_only(engines) == []
    assert sorted(o.failed_only(engines)) == sorted(engines)


# ── scan_health: what the customer is told ────────────────────────────────────

# Every SEO signal present, so these tests assert on ENGINE health only.
# _scan_health takes this positionally on purpose: an optional argument could be
# forgotten by a future caller and the SEO half would die silently.
_SEO_OK = {"page_speed": 50, "seo_audit": 80, "ranks_measured": 4, "ranks_total": 4}


def test_scan_health_names_a_dead_engine_and_marks_the_scan_partial():
    from run_scan import _scan_health
    o = EngineOutcome()
    for _ in range(4):
        o.record_ok("claude"); o.record_answer("claude")
        o.record_failure("chatgpt")

    h = _scan_health(["claude", "chatgpt"], o, _SEO_OK)
    assert h["partial"] is True
    assert h["engines_failed"] == ["ChatGPT"]
    assert h["engines_scored"] == ["Claude"]
    assert any("ChatGPT did not respond" in w for w in h["warnings"])


def test_scan_health_separates_no_ai_answer_from_a_failure():
    from run_scan import _scan_health
    o = EngineOutcome()
    for _ in range(4):
        o.record_ok("google_ai_overviews"); o.record_silent("google_ai_overviews")
        o.record_ok("claude"); o.record_answer("claude")

    h = _scan_health(["google_ai_overviews", "claude"], o, _SEO_OK)
    assert h["engines_failed"] == []
    assert h["engines_no_answer"] == ["Google AI Overviews"]
    assert any("no AI answer" in w for w in h["warnings"])


def test_a_clean_scan_produces_no_warnings():
    from run_scan import _scan_health
    o = EngineOutcome()
    for _ in range(4):
        o.record_ok("claude"); o.record_answer("claude")

    h = _scan_health(["claude"], o, _SEO_OK)
    assert h["partial"] is False
    assert h["warnings"] == []


# ── the monitor must not call a partial scan clean ────────────────────────────

def _monitor_cfg():
    # A webhook MUST be set. post_monitor_report returns immediately without one,
    # so a test that asserts on its output while leaving it None passes no matter
    # what the code does -- the first version of these tests did exactly that.
    return SimpleNamespace(
        customer_id="acme", brand_domain="ford.com",
        license_tier="premium", slack_monitor_webhook="https://hooks.invalid/x",
        brand_type="general", brand_name="Ford", site_url="https://ford.com",
        use_stubs=False, aio_weight=0.6, seo_weight=0.4,
    )


def _payload_with(health):
    return {
        "scores": {"overall": 25, "aio": 25, "seo": 26, "trend": "stable"},
        "citations": [{"ai_engine": "claude", "citation_type": "direct",
                       "cited_url": "https://ford.com"}] * 3,
        "keywords": [{"keyword": "k", "rank_position": 4}],
        "tasks": [{"task_type": "content"}, {"task_type": "technical"}],
        "scan_health": health,
    }


def _run_monitor(monkeypatch, health):
    """Returns (posted_text_or_None, stdout)."""
    import io, contextlib
    import run_scan as rs
    posted = {}
    monkeypatch.setattr(rs, "_post_slack", lambda url, text: posted.setdefault("text", text))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rs.post_monitor_report(_monitor_cfg(), _payload_with(health), success=True)
    return posted.get("text"), buf.getvalue()


def test_monitor_reports_a_scan_with_a_dead_engine(monkeypatch):
    # The scan that prompted this: real scores, real citations, and one engine
    # that never answered. It was reported as "healthy + clean (no issues)".
    text, out = _run_monitor(monkeypatch, {
        "partial": True, "engines_failed": ["ChatGPT"], "engines_no_answer": [],
        "warnings": ["ChatGPT did not respond."],
    })
    assert text is not None, "a scan with a dead engine must be reported"
    assert "ChatGPT did not respond at all" in text
    assert "DEGRADED" in text
    assert "healthy + clean" not in out


def test_no_ai_answer_alone_does_not_raise_an_alarm(monkeypatch):
    # Google withholding an AI Overview is normal. It belongs in the record and
    # out of the denominator, but it is not a reason to page anyone.
    text, out = _run_monitor(monkeypatch, {
        "partial": True, "engines_failed": [], "engines_no_answer": ["Google AI Overviews"],
        "warnings": ["Google AI Overviews returned no AI answer."],
    })
    assert text is None
    assert "healthy + clean" in out


def test_monitor_still_stays_quiet_on_a_genuinely_clean_scan(monkeypatch):
    text, out = _run_monitor(monkeypatch, {
        "partial": False, "engines_failed": [], "engines_no_answer": [],
        "warnings": [],
    })
    assert text is None
    assert "healthy + clean" in out
