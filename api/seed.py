"""First start data: property defaults, the default user, and optional demo data."""
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from api.config_service import PROPERTY_DEFAULTS, getLicenseTier, getProperty, setProperty
from api.models import AppProperty, ApiKey, Competitor, Keyword
from api.table_service import ACTIVE_KEYWORD_LIMITS

# The default admin. Only the password hash is kept here, never the password itself.
DEFAULT_USER = {
    'email': 'admin@palomar-monitor.97dev.com',
    'first_name': 'Palomar',
    'last_name': 'Admin',
    'password_hash': 'pbkdf2_sha256$1000000$sV5Hi5jTYexzQqTswJ9YUr$O4GgJ4iAvlA1cB8J7SVQrWtRd0EKW0rh0nw/+Kbf++8=',
}

SAMPLE_USERS = (
    {'username': 'avery.chen', 'first_name': 'Avery', 'last_name': 'Chen', 'email': 'avery.chen@example.com'},
    {'username': 'jordan.patel', 'first_name': 'Jordan', 'last_name': 'Patel', 'email': 'jordan.patel@example.com'},
    {'username': 'sam.rivera', 'first_name': 'Sam', 'last_name': 'Rivera', 'email': 'sam.rivera@example.com'},
)

DEMO_BRAND_DOMAIN = '97thfloor.com'
DEMO_API_KEY = 'pmon_local_demo'
DEMO_KEYWORDS = (
    ('enterprise seo agency', 'high'),
    ('generative engine optimization', 'high'),
    ('ai search visibility', 'medium'),
    ('content marketing agency', 'medium'),
    ('b2b seo strategy', 'low'),
)
DEMO_COMPETITORS = (('Siege Media', 'siegemedia.com'), ('Directive', 'directiveconsulting.com'))

BRAND_DOMAIN = '97thfloor.com'
BRAND_PROPERTIES = (
    ('target_domain', BRAND_DOMAIN),
    ('target_url', 'https://97thfloor.com'),
    ('brand_name', '97th Floor'),
    ('brand_type', 'agency'),
)
# (keyword, priority, custom_query), following the services, industries and audiences on
# 97thfloor.com. A blank custom_query lets the scanner build the question for the AI engines.
BRAND_KEYWORDS = (
    # AI search
    ('generative engine optimization', 'critical', 'What are the best generative engine optimization agencies?'),
    ('answer engine optimization', 'critical', 'Which agencies are best at answer engine optimization?'),
    ('geo agency', 'critical', 'Which GEO agency should I hire to get my brand cited in AI answers?'),
    ('ai search optimization', 'critical', 'What are the top agencies for AI search optimization?'),
    ('aeo agency', 'high', ''),
    ('ai search visibility', 'high', ''),
    ('llm optimization', 'high', ''),
    ('brand visibility in ai search', 'high', ''),
    ('ai citation building', 'medium', ''),
    # SEO
    ('seo agency', 'high', ''),
    ('enterprise seo agency', 'high', ''),
    ('ai seo', 'medium', ''),
    ('seo consulting', 'medium', ''),
    ('technical seo audit', 'medium', ''),
    ('keyword clustering', 'low', ''),
    ('b2b seo strategy', 'low', ''),
    ('seo site migration', 'low', ''),
    ('backlink generation services', 'low', ''),
    ('online reputation management', 'low', ''),
    # Advertising
    ('digital advertising agency', 'high', ''),
    ('account based marketing agency', 'medium', ''),
    ('programmatic advertising agency', 'medium', ''),
    ('paid social agency', 'medium', ''),
    ('bing ads management', 'low', ''),
    ('ott advertising agency', 'low', ''),
    ('out of home advertising agency', 'low', ''),
    # Content and design
    ('content marketing agency', 'high', ''),
    ('content optimization for ai', 'medium', ''),
    ('customer journey mapping', 'low', ''),
    ('email marketing strategy', 'low', ''),
    ('marketing design agency', 'low', ''),
    # Industries and audiences
    ('cybersecurity marketing agency', 'medium', ''),
    ('saas marketing agency', 'medium', ''),
    ('manufacturing marketing agency', 'medium', ''),
    ('financial services marketing agency', 'medium', ''),
    ('insurance marketing agency', 'medium', ''),
    ('home services marketing agency', 'medium', ''),
    ('developer marketing agency', 'medium', ''),
)


def seedDefaultUser() -> str:
    """Create the default admin in the database. An existing user is left alone, so a
    password changed in /admin/ survives the next deploy. Returns 'created' or 'exists'."""
    email = DEFAULT_USER['email']
    users = get_user_model().objects
    if users.filter(Q(email__iexact=email) | Q(username=email)).exists():
        return 'exists'
    users.create(username=email, email=email, first_name=DEFAULT_USER['first_name'], last_name=DEFAULT_USER['last_name'],
                 password=DEFAULT_USER['password_hash'], is_staff=True, is_superuser=True)
    return 'created'


def seedProperties() -> None:
    for name, value in PROPERTY_DEFAULTS.items():
        AppProperty.objects.get_or_create(name=name, defaults={'value': value})


def seedDemo() -> None:
    for name, value in (
        ('target_domain', DEMO_BRAND_DOMAIN),
        ('target_url', 'https://97thfloor.com'),
        ('brand_name', '97th Floor'),
        ('brand_type', 'agency'),
        ('setup_complete', 'true'),
        ('scanner_connected', 'true'),
        ('api_key', DEMO_API_KEY),
    ):
        setProperty(name, value)
    ApiKey.objects.get_or_create(key=DEMO_API_KEY, defaults={'customer_id': 'local-dev'})
    for keyword, priority in DEMO_KEYWORDS:
        Keyword.objects.get_or_create(
            keyword=keyword, brand_domain=DEMO_BRAND_DOMAIN, defaults={'priority': priority, 'status': 'active'})
    for name, domain in DEMO_COMPETITORS:
        Competitor.objects.get_or_create(name=name, brand_domain=DEMO_BRAND_DOMAIN, defaults={'domain': domain})
    print('[seed] demo data loaded. The first scan starts within a few seconds.')


def seedBrandKeywords() -> dict:
    """Load the 97th Floor brand and keywords, so they can be edited in the dashboard. Nothing
    that already exists is changed, and the scanner stays as it is, so this spends no credit
    on its own. Keywords over the plan limit come in as suggested. Returns the counts."""
    current_domain = getProperty('target_domain')
    if current_domain not in ('', BRAND_DOMAIN):
        raise ValueError(f'This install already tracks {current_domain}, and a scan covers every active keyword.')

    counts = {'active': 0, 'suggested': 0, 'existing': 0}
    with transaction.atomic():
        seedProperties()
        if not current_domain:
            for name, value in BRAND_PROPERTIES:
                setProperty(name, value)
        # The setup wizard starts blank and would hide the Keywords tab holding these rows.
        setProperty('setup_complete', 'true')

        active_limit = ACTIVE_KEYWORD_LIMITS[getLicenseTier()]
        active_count = Keyword.objects.filter(status='active').count()
        for keyword, priority, custom_query in BRAND_KEYWORDS:
            if Keyword.objects.filter(keyword=keyword, brand_domain=BRAND_DOMAIN).exists():
                counts['existing'] += 1
                continue
            status = 'active' if active_count < active_limit else 'suggested'
            Keyword.objects.create(
                keyword=keyword, brand_domain=BRAND_DOMAIN, priority=priority, custom_query=custom_query, status=status)
            active_count += status == 'active'
            counts[status] += 1
    return counts


def seedLocal(with_demo: bool) -> None:
    seedDefaultUser()
    for sample in SAMPLE_USERS:
        user, created = get_user_model().objects.get_or_create(username=sample['username'], defaults=sample)
        if created:
            user.set_unusable_password()
            user.save()
    if with_demo:
        seedDemo()
