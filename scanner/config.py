"""
Palomar Monitor Scanner, customer configuration loader.

CustomerConfig loads per-customer settings from a JSON file, and the platform keys
from environment variables (.env.<PALOMAR_MONITOR_ENV>). Nothing sensitive is hardcoded here.

Usage:
    from config import CustomerConfig
    cfg = CustomerConfig.fromLocalFile("data/local/customer.json")
    print(cfg.target_domain)  # "97thfloor.com"
"""

import json
import os

import environment

# The customer record used by "make scan".
LOCAL_CUSTOMER_FILE = environment.resolveScannerPath(
    os.environ.get('LOCAL_CUSTOMER_FILE', 'local/customer.json'))

# Set by CustomerConfig.fromLocalFile. Later update_customer calls write to this file.
_active_customer_file = ''


def normalize_domain(domain: str) -> str:
    """
    Canonical form for tagging/matching brand domains: lowercase, no scheme,
    no leading 'www.', no path. Used so the scanner's stamp and the dashboard's
    filter agree regardless of how the domain was entered.
    e.g. 'https://www.KPMG.com/foo' -> 'kpmg.com'
    """
    if not domain:
        return ''
    d = domain.strip().lower()
    if '://' in d:
        d = d.split('://', 1)[1]
    d = d.split('/', 1)[0]
    if d.startswith('www.'):
        d = d[4:]
    return d


class CustomerConfig:
    """
    Holds all configuration for a single customer scan run.
    """

    def __init__(self, customer_id: str, item: dict, platform_secret: dict):
        # Identity
        self.customer_id    = customer_id
        # Normalize at load so every consumer (scorer substring checks, DataForSEO
        # targets, citation matching) sees the canonical form even if the stored
        # record has scheme/case/www noise (e.g. 'Nike.com' from the Setup Wizard).
        self.brand_domain   = normalize_domain(item['brand_domain'])
        # Friendly display name (e.g. "97th Floor") set at onboarding. Used to find
        # the brand in AI prose, which names brands but rarely prints the domain.
        # Falls back to "" → matching derives a name from the domain label.
        self.brand_name     = item.get('brand_name', '')
        self.site_url       = item.get('site_url', f"https://{item['brand_domain']}")
        self.license_tier   = item.get('license_tier', 'premium')

        # AI engine API keys (shared 97th Floor platform keys).
        # ChatGPT + Google AI Overviews/AI Mode come via DataForSEO (see dataforseo.py),
        # not per-engine keys here. gemini_api_key/ahrefs_api_key were dropped — gemini is
        # disabled and Ahrefs was replaced by DataForSEO; neither attribute was consumed.
        self.anthropic_api_key  = platform_secret.get('anthropic_api_key', '')   # Claude (direct)
        self.google_api_key     = platform_secret.get('google_api_key', '')      # PageSpeed Insights
        # DataForSEO — replaces Ahrefs for SEO signals (keyword volume/difficulty/rank,
        # domain authority) and AI-visibility citations (LLM Responses + SERP AI). Auth
        # is HTTP Basic (login = API login email, password = the separate API password
        # from the DataForSEO dashboard's API Access page).
        self.dataforseo_login    = platform_secret.get('dataforseo_login', '')
        self.dataforseo_password = platform_secret.get('dataforseo_password', '')
        self.slack_monitor_webhook = platform_secret.get('slack_monitor_webhook', '')

        # Brand type — used to select competitive query prompt templates.
        # Options: agency, saas, enterprise, ecommerce, media, general
        self.brand_type = item.get('brand_type', 'general')

        # Persona-driven prompts (see PERSONA_PROMPTS_SPEC.md). persona_answers
        # holds the three wizard answers; persona is the structured JSON built
        # from them; generated_prompts is the frozen (track) / latest (explore)
        # keyword→question baseline. The application properties override
        # these at scan time (customers edit them in Scan Settings) — persona.py
        # merges and persists back here.
        self.persona_answers   = item.get('persona_answers') or {}
        self.persona           = item.get('persona') or None
        self.generated_prompts = item.get('generated_prompts') or {}
        self.scan_mode         = item.get('scan_mode', 'track')
        # Which brand the stored persona was BUILT FOR. build_persona feeds
        # brand_domain and brand_type to the model, so the persona describes a
        # buyer of THAT brand's product — which means a brand change invalidates
        # it exactly as a changed wizard answer does. Without this marker there
        # was nothing to compare against, so an agency rotating one client for
        # another kept the previous client's persona and generated every new
        # question from it. Empty on records written before this field existed;
        # persona.py treats empty as "unknown" and adopts rather than resetting.
        self.persona_brand     = item.get('persona_brand', '') or ''

        # Scan settings
        self.aio_weight         = float(item.get('aio_weight', 0.60))
        self.seo_weight         = float(item.get('seo_weight', 0.40))
        # 120s because the DataForSEO ChatGPT LLM Scraper takes 60-90s per answer;
        # at the old 30s every ChatGPT call timed out and the engine contributed nothing.
        self.request_timeout    = int(item.get('request_timeout', 120))

        # Stub mode — disabled in production, can be overridden per-customer for testing
        self.use_stubs = item.get('use_stubs', False)

        # Manual-scan quota bookkeeping (premium only). last_manual_scan_at drives
        # the 24h cooldown; manual_scan_history is the rolling-window timestamp list
        # backing the "4 manual scans / 30 days" cap (see run_scan._manual_scan_gate).
        # These must be read from the item explicitly — earlier code read them off
        # cfg.__dict__, which never held them, so the cooldown silently no-op'd.
        self.last_manual_scan_at = item.get('last_manual_scan_at')
        self.manual_scan_history = item.get('manual_scan_history') or []

    @classmethod
    def fromLocalFile(cls, customer_file: str = '') -> 'CustomerConfig':
        """Load a CustomerConfig from a file.

        The platform keys come from environment variables (.env.<PALOMAR_MONITOR_ENV>).
        Keys left empty are fine when use_stubs is true. Later update_customer
        calls write back to this same file.
        """
        global _active_customer_file
        customer_file = customer_file or LOCAL_CUSTOMER_FILE
        _active_customer_file = customer_file
        with open(customer_file, encoding='utf-8') as fh:
            item = json.load(fh)

        platform_secret = {
            'anthropic_api_key':     os.environ.get('ANTHROPIC_API_KEY', ''),
            'google_api_key':        os.environ.get('GOOGLE_API_KEY', ''),
            'dataforseo_login':      os.environ.get('DATAFORSEO_LOGIN', ''),
            'dataforseo_password':   os.environ.get('DATAFORSEO_PASSWORD', ''),
            'slack_monitor_webhook': os.environ.get('SLACK_MONITOR_WEBHOOK', ''),
        }
        return cls(item['customer_id'], item, platform_secret)


def _updateCustomerFile(attributes: dict):
    """Persist customer attributes, so the frozen persona questions survive between scans."""
    with open(_active_customer_file, encoding='utf-8') as fh:
        item = json.load(fh)
    item.update(attributes)
    temporary_file = _active_customer_file + '.tmp'
    with open(temporary_file, 'w', encoding='utf-8') as fh:
        json.dump(item, fh, indent=2, default=str)
    os.replace(temporary_file, _active_customer_file)


def update_customer(customer_id: str, attributes: dict):
    """Update one or more attributes on the customer record."""
    if _active_customer_file:
        _updateCustomerFile(attributes)
        return
    print(f"[config] no customer file loaded, update skipped for {customer_id}: {sorted(attributes)}")


def send_alert(subject: str, message: str):
    """Report a failure in the scan log, which the scan job points the admin to."""
    print(f"[config] ALERT: {subject}\n{message}")
