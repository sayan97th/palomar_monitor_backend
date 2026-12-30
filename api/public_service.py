"""The read-only dashboard served to visitors who are not signed in to ServiceNow.

Everything returned here is public. Fields are listed one by one, so a column added to a
model later stays private until someone adds it here. Left out on purpose: who a task is
assigned to, competitor notes, suggested keywords, custom scan questions, scan job errors
and the data of brands tracked before the current one.
"""
from config import normalize_domain

from api import models
from api.config_service import getProperty
from api.table_service import applyOrder, serializeRecord

# Shown instead of the stored warning, which can describe provider accounts and errors.
PARTIAL_SCAN_NOTICE = 'Some data sources could not be measured.'

PUBLIC_PROPERTIES = ('license_tier', 'brand_name', 'brand_type', 'setup_complete', 'scan_mode', 'baseline_reset')

# name: (model, extra filters, order, limit, fields). Same order and limits as DVIService.ts.
PUBLIC_TABLES = {
    'scores': (models.Score, {}, '-scan_date,-created_at', 90, (
        'id', 'scan_date', 'created_at', 'overall_score', 'seo_score', 'aio_score', 'page_speed_score',
        'page_speed_note', 'seo_audit_score', 'domain_rating', 'trend')),
    'keywords': (models.Keyword, {'status': 'active'}, 'priority,rank_position', 250, (
        'id', 'keyword', 'status', 'priority', 'rank_position', 'keyword_difficulty', 'monthly_volume',
        'aio_presence', 'aio_sentiment')),
    'tasks': (models.Task, {}, 'state,impact_estimate', 250, (
        'id', 'created_at', 'task_type', 'state', 'impact_estimate', 'recommendation')),
    'citations': (models.Citation, {}, '-captured_date', 500, (
        'id', 'created_at', 'ai_engine', 'citation_type', 'cited_url', 'captured_date', 'query', 'competitor',
        'market_segment', 'response_excerpt', 'related_queries', 'source_keyword')),
    'competitors': (models.Competitor, {}, 'name', 200, ('id', 'name', 'domain')),
    'keyword_history': (models.KeywordHistory, {}, 'scan_date,created_at', 1000, (
        'id', 'keyword', 'scan_date', 'created_at', 'brand_citation_count', 'aio_present', 'search_rank')),
}


def readPublicDashboard() -> dict:
    target_domain = getProperty('target_domain')
    brand_domain = normalize_domain(target_domain)
    dashboard = {
        'properties': {
            **{name: getProperty(name) for name in PUBLIC_PROPERTIES},
            'target_domain': target_domain,
            'scan_warnings': PARTIAL_SCAN_NOTICE if getProperty('scan_warnings') else '',
        },
    }
    for name, (model, filters, order, limit, fields) in PUBLIC_TABLES.items():
        # Without a brand there is no way to tell whose rows these are, so none are shown.
        rows = model.objects.filter(brand_domain=brand_domain, **filters) if brand_domain else model.objects.none()
        if 'competitor' in fields:
            rows = rows.select_related('competitor')
        dashboard[name] = [serializeRecord(row, fields) for row in applyOrder(rows, order)[:limit]]
    return dashboard
