"""
Scoring engine — computes AIO Score, SEO Score, Overall Score, and Trend
from the raw citation and keyword data collected during a scan.

All scores are 0–100. Formulas follow HANDOFF.md Appendix A.
Weights: AIO 60% / SEO 40% (AIO-forward per product positioning).
"""

from __future__ import annotations

from config import CustomerConfig
# Canonical list of the engines the scanner actually queries — imported, not
# re-declared, so the scoring denominators below (Citation Rate and Engine
# Coverage) stay in lockstep with what's live. Counting a disabled engine here
# (gemini, currently off) would inflate `possible_pairs` and cap both sub-scores
# below 100% even when every active engine cites the brand. Re-enabling an engine
# in ai_engines.ENGINES automatically flows through to scoring.
from ai_engines import ENGINES

_DEFAULT_AIO_WEIGHT = 0.60
_DEFAULT_SEO_WEIGHT = 0.40

QUALITY_WEIGHTS = {"direct": 1.0, "paraphrase": 0.6, "mention": 0.3}


def compute_aio_score(citations: list[dict], keywords: list[dict],
                      engines: list[str] = ENGINES,
                      answered_pairs: int | None = None) -> dict:
    """
    AIO Score — five sub-metrics, returns score (0-100) + sub-scores dict.

    citations: list of citation dicts (ai_engine, citation_type, etc.)
    keywords:  list of keyword dicts (keyword, aio_presence, aio_sentiment, etc.)
    engines:   the engines actually queried this scan (defaults to all ENGINES).
               Free tier queries a subset (FREE_ENGINES), so the Citation Rate
               and Engine Coverage denominators use this list — otherwise a free
               user's score would be mathematically capped at (subset/4) even
               with perfect presence on the engine(s) they do get.
    """
    total = len(citations)
    engine_count = max(len(engines), 1)

    # 1. Citation Rate (35%) — % of (keyword × engine) pairs that yielded a citation
    #
    # `answered_pairs` counts only the pairs where an AI answer actually
    # existed. It matters because a Google SERP can come back healthy with no
    # AI Overview in it at all — Google shows them selectively — and the old
    # denominator, len(keywords) * engine_count, charged the brand for every one
    # of those as though it had been considered and passed over. Measured
    # 2026-08-31: 4 keywords x 3 engines = 12 pairs against 2 citations
    # gave 16.7%, when only 4 of those pairs may have carried an answer at all.
    #
    # Falling back to the old maths when the caller does not supply it keeps
    # every existing caller and test honest about what they are asserting.
    if answered_pairs is None:
        possible_pairs = len(keywords) * engine_count if keywords else 1
    else:
        possible_pairs = answered_pairs
    citation_rate = min(100, (total / max(possible_pairs, 1)) * 100)

    # 2. Citation Type Quality (25%) — weighted average of citation types
    quality_sum = sum(QUALITY_WEIGHTS.get(c.get("citation_type", ""), 0) for c in citations)
    citation_quality = (quality_sum / max(total, 1)) * 100 if total > 0 else 0

    # 3. Engine Coverage (20%) — how many of the entitled engines cited the brand
    engines_present = {c.get("ai_engine") for c in citations if c.get("ai_engine") in engines}
    engine_coverage = (len(engines_present) / engine_count) * 100

    # 4. Sentiment Skew (10%) — positive=1, neutral=0.5, negative=0
    SENTIMENT_SCORE = {"positive": 1.0, "neutral": 0.5, "negative": 0.0}
    kw_with_sentiment = [k for k in keywords if k.get("aio_sentiment")]
    if kw_with_sentiment:
        sentiment_avg = sum(SENTIMENT_SCORE.get(k["aio_sentiment"], 0.5) for k in kw_with_sentiment) / len(kw_with_sentiment)
        sentiment_score = sentiment_avg * 100
    else:
        sentiment_score = 50.0  # neutral default when no data

    # 5. Position Score (10%) — placeholder; requires per-response position data
    # For now derive from citation type: direct≈primary source, mention≈footnote
    if total > 0:
        position_scores = []
        for c in citations:
            ct = c.get("citation_type", "")
            if ct == "direct":
                position_scores.append(100)
            elif ct == "paraphrase":
                position_scores.append(50)
            else:
                position_scores.append(25)
        position_score = sum(position_scores) / len(position_scores)
    else:
        position_score = 0.0

    aio_score = round(
        0.35 * citation_rate +
        0.25 * citation_quality +
        0.20 * engine_coverage +
        0.10 * sentiment_score +
        0.10 * position_score
    )

    return {
        "score": max(0, min(100, aio_score)),
        "sub_scores": {
            "citation_rate":    round(citation_rate),
            "citation_quality": round(citation_quality),
            "engine_coverage":  round(engine_coverage),
            "sentiment_score":  round(sentiment_score),
            "position_score":   round(position_score),
        },
    }


def compute_seo_score(
    keywords: list[dict],
    domain_rating: int = 50,
    page_speed: int = None,
    seo_audit: int = None,
) -> dict:
    """
    SEO Score — five sub-metrics, returns score (0-100) + sub-scores dict.

    keywords:      list of keyword dicts with rank_position and priority fields.
    domain_rating: Ahrefs Domain Rating 0-100
    page_speed:    Lighthouse performance score 0-100 (load speed / CWV)
    seo_audit:     Lighthouse SEO audit score 0-100 (on-page technical SEO)
    """
    total = len(keywords)
    if total == 0:
        return {"score": 0, "sub_scores": {}}

    # ⛔ "NO RANK" MEANS TWO DIFFERENT THINGS AND ONLY ONE OF THEM IS A ZERO.
    #
    #   measured, no rank  -> the SERP was checked and the domain is not in it.
    #                         A REAL ZERO, and precisely what this product is
    #                         for. It must keep scoring as zero.
    #   not measured       -> the rank lookup failed. We know nothing. Scoring
    #                         it as a zero charges the customer up to 60% of
    #                         their SEO score for a DataForSEO outage.
    #
    # Dropping ranking whenever there is no rank would be far worse than the
    # bug it fixes: a brand that ranks for NOTHING would score 65 instead of
    # 26, against 86 for a brand ranking first for everything, because its 60%
    # would simply vanish and the rest would re-normalize. So the split is on
    # whether we MEASURED, never on whether we found something.
    #
    # ★ THE DEFAULT IS True, DELIBERATELY, AND DO NOT FLIP IT. A keyword with
    # no rank_measured field is treated as measured, which preserves the old
    # behaviour of scoring it zero. The two errors are not symmetric: defaulting
    # to True can only under-state a score, while defaulting to False would let
    # any future bug that drops the field silently INFLATE every score. Fail
    # towards the harsher number.
    measured = [k for k in keywords if k.get("rank_measured", True)]
    measured_count = len(measured)

    ranks = [k["rank_position"] for k in measured
             if k.get("rank_position") and k["rank_position"] > 0]

    # 1. Ranking score (40%) — rank position normalized 0-100 (rank 1=99, rank 100=0)
    if ranks:
        rank_scores = [max(0, 100 - r) for r in ranks]
        ranking_score = sum(rank_scores) / len(rank_scores)
    else:
        ranking_score = 0.0

    # 2. Coverage (20%) — % of MEASURED keywords with any rank in top 100.
    # The denominator is the measured set, not every tracked keyword: a keyword
    # we failed to look up must not count against coverage any more than it
    # counts for it.
    in_top100 = sum(1 for k in measured
                    if k.get("rank_position") and 0 < k["rank_position"] <= 100)
    coverage = (in_top100 / measured_count) * 100 if measured_count else 0.0

    # 3. SEO audit (20%) — Lighthouse on-page SEO checks (meta, canonical, robots, etc.)
    # 4. Page speed (10%) — Lighthouse performance / Core Web Vitals
    # 5. Domain rating (10%) — Ahrefs backlink authority

    # Weighted blend. seo_audit (20%) and page_speed (10%) come from Lighthouse
    # and may be unavailable; when missing we DROP the term and re-normalize the
    # remaining weights so the score reflects only signals we actually measured —
    # never a placeholder.
    components = [(0.10, domain_rating)]
    # Only include the rank-derived terms when at least one keyword was actually
    # looked up. With none measured they are not zeros, they are unknowns, and
    # they are dropped and re-normalized the same way an unavailable Lighthouse
    # signal is. This is the ONLY case in which they are dropped.
    if measured_count:
        components.append((0.40, ranking_score))
        components.append((0.20, coverage))
    if seo_audit is not None:
        components.append((0.20, seo_audit))
    if page_speed is not None:
        components.append((0.10, page_speed))

    total_weight = sum(w for w, _ in components)
    seo_score = round(sum(w * v for w, v in components) / total_weight)

    return {
        "score": max(0, min(100, seo_score)),
        "sub_scores": {
            "ranking_score":    round(ranking_score) if measured_count else None,
            "coverage":         round(coverage) if measured_count else None,
            "seo_audit":        round(seo_audit) if seo_audit is not None else None,
            "page_speed":       round(page_speed) if page_speed is not None else None,
            "domain_authority": round(domain_rating),
        },
    }


def compute_overall_score(aio_score: int, seo_score: int, aio_weight: float = _DEFAULT_AIO_WEIGHT, seo_weight: float = _DEFAULT_SEO_WEIGHT) -> int:
    """Overall = aio_weight * AIO + seo_weight * SEO (default 60/40 AIO-forward)."""
    return max(0, min(100, round(aio_weight * aio_score + seo_weight * seo_score)))


# A move smaller than this is not reported as a direction.
#
# ⚠️ THIS IS A JUDGEMENT, NOT A MEASUREMENT, and it should be replaced by one.
# AI engines are non-deterministic: the same keyword asked twice can return a
# different citation set, so the overall score moves a little between scans on
# a site that has not changed. Nobody has measured how much. To settle it, run
# consecutive scans against an unchanged site and look at the spread of the
# overall score; set this just above it. Until then 3 is deliberately cautious,
# because the failure it exists to prevent — telling a customer their
# visibility is declining when nothing happened — is worse than saying
# "stable" about a small real move.
_TREND_MIN_DELTA = 3


def compute_trend(overall_score: int, history: list[int], comparable: bool = True) -> str:
    """
    Compare current overall score against the previous scan.
    history: list of prior overall scores, most recent first.
    Returns 'improving' | 'stable' | 'declining'.

    ⛔ WHY THIS IS NOT A BARE COMPARISON ANY MORE. It used to be `delta > 0 ->
    improving, delta < 0 -> declining`, with no threshold and no notion of
    whether the two scores were even measured the same way. That produced the
    single most misleading thing this product could tell a customer: a
    confident "declining" caused entirely by our own data pipeline.

    Two separate causes, and both are handled here:

      1. NOISE. A one-point move is not a trend. See _TREND_MIN_DELTA.

      2. NOT COMPARABLE LIKE FOR LIKE. compute_seo_score DROPS a component it
         could not measure and re-normalizes the rest, which is the right thing
         for the score and the wrong thing for a comparison: the current score
         is then computed over a different component set than the previous one,
         and the difference between them is partly an artifact of which
         signals answered. Observed: 26 -> 9 between two scans of an unchanged
         site, because Lighthouse replied once and not the next time. The
         caller passes comparable=False when this scan is missing a component,
         and we decline to name a direction rather than invent one.

    ⚠️ KNOWN GAP, AND IT NEEDS A PACKAGE CHANGE TO CLOSE. We can only see THIS
    scan's component set. `history` carries prior overall scores and nothing
    else, so the mirror case — last scan degraded, this scan complete, score
    jumps, "improving" — is still not caught. Closing it means persisting the
    component set per scan, which is a column on the scores table and therefore
    a new app version and a re-certification. Deliberately not done here.

    ⚠️ AND THE COST OF THE CHOICE ABOVE: a customer whose PageSpeed times out
    every single scan gets "stable" forever rather than a wrong direction.
    That is the intended trade, but it does mean the trend goes quiet instead
    of going wrong, and nothing currently tells them why. `page_speed_note` on
    the scores table carries the reason for the PageSpeed case specifically.
    """
    if not history:
        return "stable"

    # Not measured the same way as the previous scan, so any delta is partly an
    # artifact. Say nothing rather than something wrong.
    if not comparable:
        return "stable"

    prev = history[0]
    delta = overall_score - prev

    if delta >= _TREND_MIN_DELTA:
        return "improving"
    if delta <= -_TREND_MIN_DELTA:
        return "declining"
    return "stable"


def score_scan(
    citations: list[dict],
    keywords: list[dict],
    score_history: list[int],
    cfg: CustomerConfig = None,
    domain_rating: int = 50,
    page_speed: int = None,
    seo_audit: int = None,
    engines: list[str] = ENGINES,
    answered_pairs: int | None = None,
) -> dict:
    """
    Top-level function — runs the full scoring pipeline and returns a scores dict
    ready to include in the scan payload. page_speed_score and
    seo_audit_score may be None when PageSpeed couldn't measure them.
    `engines` is the entitled-engine list for this scan (free tier = subset);
    it flows into the AIO denominators so the score reflects only what was queried.
    `answered_pairs` is the number of (keyword x engine) pairs where an AI answer
    actually existed; see compute_aio_score for why a successful request is not
    the same thing.
    """
    aio_weight = cfg.aio_weight if cfg else _DEFAULT_AIO_WEIGHT
    seo_weight = cfg.seo_weight if cfg else _DEFAULT_SEO_WEIGHT

    aio_result  = compute_aio_score(citations, keywords, engines, answered_pairs)
    seo_result  = compute_seo_score(keywords, domain_rating=domain_rating, page_speed=page_speed, seo_audit=seo_audit)
    overall     = compute_overall_score(aio_result["score"], seo_result["score"], aio_weight, seo_weight)

    # The SEO score silently changes shape when a signal is unavailable: the
    # component is dropped and the remaining weights are re-normalized. A score
    # produced that way cannot be differenced against one that had the full set,
    # so the trend is suppressed rather than computed from a moving denominator.
    seo_complete = (seo_result["sub_scores"]["page_speed"] is not None
                    and seo_result["sub_scores"]["seo_audit"] is not None)
    trend       = compute_trend(overall, score_history, comparable=seo_complete)

    print(f"[scorer] AIO={aio_result['score']}  SEO={seo_result['score']}  Overall={overall}  Trend={trend}")
    print(f"[scorer] SEO sub-scores: {seo_result['sub_scores']}")

    return {
        "overall":          overall,
        "aio":              aio_result["score"],
        "seo":              seo_result["score"],
        "trend":            trend,
        "page_speed_score": seo_result["sub_scores"]["page_speed"],
        "seo_audit_score":  seo_result["sub_scores"]["seo_audit"],
        "domain_rating":    seo_result["sub_scores"]["domain_authority"],
    }
