"""
The Google API key must never reach scan.log.

WHY THIS FILE EXISTS. PageSpeed takes its key as a URL parameter, and a requests
connection error quotes the whole URL. get_site_health prints that error, and the
scanner's stdout is written to scan.log. This uses a real connection error against
a closed local port, so it breaks if requests changes what the message holds.
"""
from types import SimpleNamespace

import pagespeed

FAKE_KEY = "AIzaFakeKeyForTheLogTest"


def test_a_connection_error_does_not_print_the_key(monkeypatch, capsys):
    monkeypatch.setattr(pagespeed, "PAGESPEED_URL", "http://127.0.0.1:1/runPagespeed")
    monkeypatch.setattr(pagespeed.time, "sleep", lambda seconds: None)
    cfg = SimpleNamespace(use_stubs=False, site_url="https://example.com", google_api_key=FAKE_KEY)

    scores = pagespeed.get_site_health(cfg)

    output = capsys.readouterr().out
    assert scores[:2] == (None, None)
    assert "key=***" in output
    assert FAKE_KEY not in output


def test_a_blank_key_leaves_the_error_readable(monkeypatch, capsys):
    monkeypatch.setattr(pagespeed, "PAGESPEED_URL", "http://127.0.0.1:1/runPagespeed")
    monkeypatch.setattr(pagespeed.time, "sleep", lambda seconds: None)
    cfg = SimpleNamespace(use_stubs=False, site_url="https://example.com", google_api_key="")

    pagespeed.get_site_health(cfg)

    assert "Max retries exceeded" in capsys.readouterr().out
