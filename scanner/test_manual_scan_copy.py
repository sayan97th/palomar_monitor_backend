"""
The manual-scan copy must state the rule the scanner actually enforces.

WHY THIS FILE EXISTS. Scan Settings told Premium customers they get "one manual
scan per day" — implying about thirty a month — while _manual_scan_gate has
always enforced FOUR per rolling thirty days with a 24-hour cooldown. The button
then said the scan "runs within the hour" when the scheduled job ticks every
five minutes. Both were found by a human reading the screen, because nothing
connected the numbers in Python to the sentence in TypeScript.

This is deliberately a CROSS-LANGUAGE test. The failure mode is drift between
two files in two languages that no single-language suite can see: change the cap
in run_scan.py and this goes red, change the sentence in SettingsView.tsx and it
goes red too. That is the only arrangement that catches the bug that happened.
"""
import os
import re

import run_scan

_UI = os.path.join(os.path.dirname(__file__), '..', '..', 'palomar_monitor_frontend',
                   'src', 'client', 'components', 'SettingsView.tsx')


def _copy() -> str:
    with open(_UI, encoding='utf-8') as fh:
        return fh.read()


def _quota_sentence() -> str:
    """The single quoted string that describes the manual-scan allowance.

    ⛔ THE NUMBERS MUST BE ASSERTED AGAINST THIS, NOT THE WHOLE FILE. The first
    version of this test searched all of SettingsView.tsx for str(cap), and a
    bare "7" matched something unrelated in 640 lines of TSX — so changing the
    cap from 4 to 7 without touching the copy went GREEN. The test was passing
    for the wrong reason, which is the exact failure it exists to catch.
    """
    for m in re.finditer(r"'([^'\n]{20,})'", _copy()):
        text = m.group(1)
        if 'manual scan' in text.lower() and 'Premium' in text:
            return text
    raise AssertionError('no manual-scan quota sentence found in ' + _UI)


def test_the_settings_file_is_where_we_think_it_is():
    # Otherwise every assertion below passes vacuously on an empty string.
    assert os.path.exists(_UI), _UI
    assert 'Manual Scan' in _copy()


def test_the_quota_sentence_states_the_real_cap():
    text = _quota_sentence()
    assert str(run_scan.MANUAL_SCAN_MAX_PER_WINDOW) in text, (
        "the manual-scan copy must name the real cap "
        f"({run_scan.MANUAL_SCAN_MAX_PER_WINDOW} per window)")
    assert str(run_scan.MANUAL_SCAN_WINDOW_DAYS) in text, (
        "the manual-scan copy must name the real window "
        f"({run_scan.MANUAL_SCAN_WINDOW_DAYS} days)")
    assert str(run_scan.MANUAL_SCAN_COOLDOWN_HOURS) in text, (
        "the manual-scan copy must name the real cooldown "
        f"({run_scan.MANUAL_SCAN_COOLDOWN_HOURS} hours)")


def test_the_copy_does_not_promise_a_daily_allowance():
    # The specific wrong claim that shipped. A daily allowance would be ~30 a
    # month against a real cap of 4.
    text = _copy().lower()
    assert 'scan per day' not in text
    assert 'scans per day' not in text
    assert 'daily scan' not in text


def test_the_copy_does_not_promise_hourly_latency():
    # The job ticks every five minutes; "within the hour" was twelve times
    # too pessimistic and read as though nothing was happening.
    text = _copy().lower()
    assert 'within the hour' not in text
    assert 'within an hour' not in text


def test_the_extractor_finds_the_sentence_and_not_the_whole_file():
    # If this ever returned the file, every assertion above would pass on
    # coincidence. Same class of hole as the one described in _quota_sentence.
    sentence = _quota_sentence()
    assert len(sentence) < 200, "extractor returned too much to be one sentence"
    assert 'manual scan' in sentence.lower()
    assert 'className' not in sentence
