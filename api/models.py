"""The Palomar Monitor tables.

Scores and rankings are floats because the scan payload validation accepts any
number in range, and a third party value such as 41.5 must not be rounded on save.
"""
from django.conf import settings
from django.db import models


class Trend(models.TextChoices):
    IMPROVING = 'improving', 'Improving'
    STABLE = 'stable', 'Stable'
    DECLINING = 'declining', 'Declining'


class Sentiment(models.TextChoices):
    POSITIVE = 'positive', 'Positive'
    NEUTRAL = 'neutral', 'Neutral'
    NEGATIVE = 'negative', 'Negative'


class Priority(models.TextChoices):
    CRITICAL = 'critical', 'Critical'
    HIGH = 'high', 'High'
    MEDIUM = 'medium', 'Medium'
    LOW = 'low', 'Low'


class KeywordStatus(models.TextChoices):
    ACTIVE = 'active', 'Active'
    SUGGESTED = 'suggested', 'Suggested'
    REJECTED = 'rejected', 'Rejected'


class AiEngine(models.TextChoices):
    CHATGPT = 'chatgpt', 'ChatGPT'
    GOOGLE_AI_MODE = 'google_ai_mode', 'Google AI Mode'
    CLAUDE = 'claude', 'Claude'
    GOOGLE_AIO = 'google_aio', 'Google AI Overviews'


class CitationType(models.TextChoices):
    DIRECT = 'direct', 'Direct'
    PARAPHRASE = 'paraphrase', 'Paraphrase'
    MENTION = 'mention', 'Mention'


class TaskType(models.TextChoices):
    SEO_OPTIMIZATION = 'seo_optimization', 'SEO Optimization'
    CONTENT_UPDATE = 'content_update', 'Content Update'
    KEYWORD_RESEARCH = 'keyword_research', 'Keyword Research'
    TECHNICAL_AUDIT = 'technical_audit', 'Technical Audit'
    AI_OPTIMIZATION = 'ai_optimization', 'AI Optimization'


class TaskState(models.TextChoices):
    OPEN = 'open', 'Open'
    IN_PROGRESS = 'in_progress', 'In Progress'
    RESOLVED = 'resolved', 'Resolved'


class Impact(models.TextChoices):
    HIGH = 'high', 'High'
    MEDIUM = 'medium', 'Medium'
    LOW = 'low', 'Low'


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Score(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    scan_id = models.CharField(max_length=64, blank=True, db_index=True)
    scan_date = models.DateTimeField(null=True, blank=True, db_index=True)
    overall_score = models.FloatField(null=True, blank=True)
    seo_score = models.FloatField(null=True, blank=True)
    aio_score = models.FloatField(null=True, blank=True)
    page_speed_score = models.FloatField(null=True, blank=True)
    page_speed_note = models.CharField(max_length=255, blank=True)
    seo_audit_score = models.FloatField(null=True, blank=True)
    domain_rating = models.FloatField(null=True, blank=True)
    trend = models.CharField(max_length=20, choices=Trend.choices, blank=True)

    def __str__(self):
        return f'{self.brand_domain} {self.scan_date}'


class Keyword(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    keyword = models.CharField(max_length=255, db_index=True)
    custom_query = models.CharField(max_length=500, blank=True)
    status = models.CharField(
        max_length=20, choices=KeywordStatus.choices, default=KeywordStatus.ACTIVE, db_index=True)
    priority = models.CharField(max_length=20, choices=Priority.choices, blank=True)
    rank_position = models.FloatField(null=True, blank=True)
    keyword_difficulty = models.FloatField(null=True, blank=True)
    monthly_volume = models.FloatField(null=True, blank=True)
    aio_presence = models.BooleanField(default=False)
    aio_sentiment = models.CharField(max_length=20, choices=Sentiment.choices, blank=True)

    def __str__(self):
        return self.keyword


class Competitor(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    name = models.CharField(max_length=255)
    domain = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)

    def __str__(self):
        return self.name


class Citation(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    ai_engine = models.CharField(max_length=20, choices=AiEngine.choices)
    citation_type = models.CharField(max_length=20, choices=CitationType.choices, blank=True)
    cited_url = models.URLField(max_length=1024, blank=True)
    captured_date = models.DateTimeField(null=True, blank=True, db_index=True)
    query = models.CharField(max_length=500, blank=True)
    # Empty means the citation is about the tracked brand, so removing a competitor
    # removes its citations rather than crediting them to the brand.
    competitor = models.ForeignKey(Competitor, null=True, blank=True, on_delete=models.CASCADE)
    market_segment = models.CharField(max_length=100, blank=True)
    response_excerpt = models.TextField(blank=True)
    related_queries = models.CharField(max_length=500, blank=True)
    source_keyword = models.TextField(blank=True)

    def __str__(self):
        return f'{self.ai_engine}: {self.query}'


class Task(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    task_type = models.CharField(max_length=20, choices=TaskType.choices)
    state = models.CharField(max_length=20, choices=TaskState.choices, default=TaskState.OPEN, db_index=True)
    impact_estimate = models.CharField(max_length=20, choices=Impact.choices, blank=True)
    recommendation = models.CharField(max_length=1000)
    description = models.TextField(blank=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    def __str__(self):
        return self.recommendation[:80]


class KeywordHistory(TimestampedModel):
    brand_domain = models.CharField(max_length=255, blank=True, db_index=True)
    keyword = models.CharField(max_length=255, db_index=True)
    scan_date = models.DateTimeField(null=True, blank=True, db_index=True)
    brand_citation_count = models.FloatField(null=True, blank=True)
    aio_present = models.BooleanField(default=False)
    search_rank = models.FloatField(null=True, blank=True)

    class Meta:
        verbose_name_plural = 'keyword history'

    def __str__(self):
        return f'{self.keyword} {self.scan_date}'


class IngestLog(TimestampedModel):
    scan_id = models.CharField(max_length=64, blank=True, db_index=True)
    outcome = models.CharField(max_length=20)
    detail = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f'{self.scan_id} {self.outcome}'


class AppProperty(models.Model):
    """Application settings, one row per name. See config_service.PROPERTY_DEFAULTS."""
    name = models.CharField(max_length=100, primary_key=True)
    value = models.TextField(blank=True)

    class Meta:
        verbose_name_plural = 'app properties'

    def __str__(self):
        return self.name


class ApiKey(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    customer_id = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.customer_id


class ScanJob(TimestampedModel):
    job_id = models.CharField(max_length=32, primary_key=True)
    customer_id = models.CharField(max_length=255)
    state = models.CharField(max_length=20, db_index=True)
    error = models.TextField(blank=True)
    trigger = models.CharField(max_length=20, blank=True)
    submission = models.JSONField(default=dict)
    pages = models.JSONField(default=list)

    def __str__(self):
        return f'{self.job_id} {self.state}'
