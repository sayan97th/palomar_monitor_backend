"""
Unit tests for the #palomar-monitor report gate (_scan_needs_report): healthy,
clean scans stay silent; failures / degraded scans / non-benign anomalies report.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from run_scan import _scan_needs_report


def test_healthy_clean_scan_is_silent():
    assert _scan_needs_report(success=True, is_healthy=True, anomalies=[]) is False


def test_benign_real_data_anomaly_stays_silent():
    # "Real data …" is a benign explanation (low presence on one engine), not a problem.
    anomalies = ["Real data — google_ai_mode returned no citations but other engines did."]
    assert _scan_needs_report(True, True, anomalies) is False


def test_failed_scan_reports():
    assert _scan_needs_report(success=False, is_healthy=False, anomalies=[]) is True


def test_degraded_scan_reports():
    # e.g. zero citations / no overall score → is_healthy False even if it didn't error.
    assert _scan_needs_report(success=True, is_healthy=False, anomalies=[]) is True


def test_problem_anomaly_on_healthy_scan_reports():
    anomalies = ["Configuration issue — placeholder competitor domains detected."]
    assert _scan_needs_report(True, True, anomalies) is True


def test_reports_if_any_anomaly_is_a_problem():
    anomalies = [
        "Real data — low presence on one engine.",
        "Possible issue — all tasks are the same type.",
    ]
    assert _scan_needs_report(True, True, anomalies) is True
