from django.contrib import admin

from api import models


@admin.register(models.Score)
class ScoreAdmin(admin.ModelAdmin):
    list_display = ('brand_domain', 'scan_date', 'overall_score', 'seo_score', 'aio_score', 'trend')
    list_filter = ('brand_domain', 'trend')
    date_hierarchy = 'scan_date'


@admin.register(models.Keyword)
class KeywordAdmin(admin.ModelAdmin):
    list_display = ('keyword', 'brand_domain', 'status', 'priority', 'rank_position', 'monthly_volume')
    list_filter = ('status', 'priority', 'brand_domain')
    search_fields = ('keyword',)


@admin.register(models.Competitor)
class CompetitorAdmin(admin.ModelAdmin):
    list_display = ('name', 'domain', 'brand_domain')
    list_filter = ('brand_domain',)
    search_fields = ('name', 'domain')


@admin.register(models.Citation)
class CitationAdmin(admin.ModelAdmin):
    list_display = ('ai_engine', 'query', 'citation_type', 'competitor', 'brand_domain', 'captured_date')
    list_filter = ('ai_engine', 'citation_type', 'brand_domain')
    search_fields = ('query', 'cited_url')
    raw_id_fields = ('competitor',)


@admin.register(models.Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ('recommendation', 'task_type', 'state', 'impact_estimate', 'assigned_to', 'brand_domain')
    list_filter = ('state', 'task_type', 'impact_estimate', 'brand_domain')
    search_fields = ('recommendation',)


@admin.register(models.KeywordHistory)
class KeywordHistoryAdmin(admin.ModelAdmin):
    list_display = ('keyword', 'brand_domain', 'scan_date', 'brand_citation_count', 'aio_present', 'search_rank')
    list_filter = ('brand_domain',)
    search_fields = ('keyword',)


@admin.register(models.IngestLog)
class IngestLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'scan_id', 'outcome', 'detail')
    list_filter = ('outcome',)


@admin.register(models.AppProperty)
class AppPropertyAdmin(admin.ModelAdmin):
    # The scanner key is a secret, so it never appears in the list.
    list_display = ('name',)
    search_fields = ('name',)


@admin.register(models.ScanJob)
class ScanJobAdmin(admin.ModelAdmin):
    list_display = ('job_id', 'state', 'trigger', 'customer_id', 'created_at', 'updated_at')
    list_filter = ('state', 'trigger')
    readonly_fields = ('submission', 'pages')
