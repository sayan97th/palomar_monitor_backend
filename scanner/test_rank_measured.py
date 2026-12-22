"""
"Not ranked" and "didn't find out" are different, and only one is a zero.

WHY THIS FILE EXISTS. compute_seo_score counted a missing rank as a literal
zero and gave it the full 40% ranking + 20% coverage weight. A DataForSEO
outage therefore cost a customer up to 60% of their SEO score, indistinguishable
from genuinely ranking nowhere. dfs_post had always told the two apart — None on
failure, a list on success — and every caller discarded it with `result or []`.

The fix must NOT be "drop ranking whenever there is no rank". See
test_a_brand_that_ranks_for_nothing_is_not_flattered for what that would do.
"""
import dataforseo as dfs
from scorer import compute_seo_score


def _kw(keyword, rank=None, measured=True):
    k = {"keyword": keyword, "rank_measured": measured}
    if rank is not None:
        k["rank_position"] = rank
    return k


# ── the distinction itself ────────────────────────────────────────────────────

def test_a_measured_absence_still_scores_zero():
    # The SERP was checked and the domain is not in it. That is the product
    # working: you do not rank, and the score says so.
    out = compute_seo_score([_kw("best work van", rank=None, measured=True)],
                            domain_rating=60, page_speed=30, seo_audit=85)
    assert out["sub_scores"]["ranking_score"] == 0
    assert out["sub_scores"]["coverage"] == 0
    assert out["score"] == 26


def test_an_unmeasured_rank_is_dropped_rather_than_scored_zero():
    # Same inputs, but the lookup failed. Ranking and coverage are unknown, so
    # they are dropped and the remaining weights re-normalize — exactly how an
    # unavailable Lighthouse signal is already handled.
    out = compute_seo_score([_kw("best work van", rank=None, measured=False)],
                            domain_rating=60, page_speed=30, seo_audit=85)
    assert out["sub_scores"]["ranking_score"] is None
    assert out["sub_scores"]["coverage"] is None
    assert out["score"] > 26, "an outage must not be scored as a zero"


def test_a_brand_that_ranks_for_nothing_is_not_flattered():
    # ⛔ THE GUARDRAIL ON THE FIX ITSELF. If "no rank" were simply dropped, a
    # brand with no search presence at all would score 65 while a brand ranking
    # first for everything scores 86 — its 60% would vanish and the rest would
    # re-normalize. The measured zero must stay a zero.
    nowhere = compute_seo_score([_kw("k", rank=None, measured=True)],
                                domain_rating=60, page_speed=30, seo_audit=85)
    everywhere = compute_seo_score([_kw("k", rank=1, measured=True)],
                                   domain_rating=60, page_speed=30, seo_audit=85)
    assert nowhere["score"] == 26
    assert everywhere["score"] == 86
    assert everywhere["score"] - nowhere["score"] > 50


# ── the default direction, which is the dangerous part ────────────────────────

def test_a_missing_flag_defaults_to_measured():
    # ★ THE TWO ERRORS ARE NOT SYMMETRIC. Defaulting to measured can only
    # under-state a score. Defaulting to unmeasured would let any future bug
    # that drops the field silently INFLATE every score in the product. This
    # pins the safe direction.
    legacy = compute_seo_score([{"keyword": "k"}],
                               domain_rating=60, page_speed=30, seo_audit=85)
    assert legacy["sub_scores"]["ranking_score"] == 0
    assert legacy["score"] == 26


# ── partial measurement ───────────────────────────────────────────────────────

def test_an_unmeasured_keyword_neither_helps_nor_hurts_coverage():
    # One keyword ranks, one could not be looked up. Coverage is 1/1 of what we
    # actually measured, not 1/2 of what we tracked: a failed lookup must not
    # count against coverage any more than it counts for it.
    out = compute_seo_score(
        [_kw("a", rank=5, measured=True), _kw("b", rank=None, measured=False)],
        domain_rating=60, page_speed=30, seo_audit=85)
    assert out["sub_scores"]["coverage"] == 100


def test_a_measured_miss_does_count_against_coverage():
    out = compute_seo_score(
        [_kw("a", rank=5, measured=True), _kw("b", rank=None, measured=True)],
        domain_rating=60, page_speed=30, seo_audit=85)
    assert out["sub_scores"]["coverage"] == 50


# ── the data layer: where the signal was being thrown away ────────────────────

def test_a_failed_serp_lookup_reports_unmeasured(monkeypatch):
    # dfs_post returns None on ANY failure.
    monkeypatch.setattr(dfs, "dfs_post", lambda *a, **k: None)
    assert dfs._serp_rank_for_keyword("kw", "ford.com", object()) == (None, False)


def test_a_serp_that_answers_without_the_domain_reports_measured(monkeypatch):
    # The call succeeded and the domain simply is not in the results.
    monkeypatch.setattr(dfs, "dfs_post", lambda *a, **k: [
        {"items": [{"type": "organic", "url": "https://gmc.com/x", "rank_absolute": 1}]}
    ])
    assert dfs._serp_rank_for_keyword("kw", "ford.com", object()) == (None, True)


def test_a_serp_that_finds_the_domain_reports_the_rank(monkeypatch):
    monkeypatch.setattr(dfs, "dfs_post", lambda *a, **k: [
        {"items": [{"type": "organic", "url": "https://www.ford.com/f150", "rank_absolute": 3}]}
    ])
    assert dfs._serp_rank_for_keyword("kw", "ford.com", object()) == (3, True)


def test_an_empty_but_successful_serp_is_measured(monkeypatch):
    # [] means the API answered with no organic results. Still an answer.
    monkeypatch.setattr(dfs, "dfs_post", lambda *a, **k: [])
    assert dfs._serp_rank_for_keyword("kw", "ford.com", object()) == (None, True)


# ── the contract run_scan consumes ────────────────────────────────────────────

def test_real_keyword_data_surfaces_measured_ness(monkeypatch):
    monkeypatch.setattr(dfs, "_fetch_volume", lambda k, c: {})
    monkeypatch.setattr(dfs, "_fetch_difficulty", lambda k, c: {})
    monkeypatch.setattr(dfs, "_fetch_ranks", lambda k, c: {
        "ranked": (4, True), "absent": (None, True), "failed": (None, False),
    })
    out = dfs._real_keyword_data(["ranked", "absent", "failed"], object())
    assert out["ranked"]["rank_position"] == 4
    assert out["ranked"]["rank_measured"] is True
    assert out["absent"]["rank_position"] is None
    assert out["absent"]["rank_measured"] is True
    assert out["failed"]["rank_measured"] is False


def test_a_keyword_missing_from_the_rank_result_defaults_to_measured(monkeypatch):
    # Same asymmetry as the scorer default: an absent entry must degrade to the
    # harsher, pre-existing behaviour rather than silently inflating.
    monkeypatch.setattr(dfs, "_fetch_volume", lambda k, c: {})
    monkeypatch.setattr(dfs, "_fetch_difficulty", lambda k, c: {})
    monkeypatch.setattr(dfs, "_fetch_ranks", lambda k, c: {})
    out = dfs._real_keyword_data(["orphan"], object())
    assert out["orphan"]["rank_measured"] is True


def test_the_stub_reports_measured():
    # Stub scans must not accidentally exercise the dropped-component path.
    out = dfs._stub_keyword_data(["a", "b"])
    assert all(v["rank_measured"] is True for v in out.values())


# ⚠️ WHAT THIS FILE DOES NOT COVER, STATED RATHER THAN IMPLIED.
# The single line in run_scan.build_payload that copies rank_measured onto each
# keyword entry is not exercised here — build_payload runs the whole pipeline
# and would need DataForSEO, the AI engines, PageSpeed, the scorer and the task
# generator all mocked to reach it. The exposure is bounded by the default:
# dropping that line makes every keyword read as measured, which is exactly the
# behaviour that shipped before this change. It under-states rather than
# inflates, and the `rank UNMEASURED for N/M` log line would still appear on
# every affected scan. If build_payload ever gets a test harness, assert the
# field there.
