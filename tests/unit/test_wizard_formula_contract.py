"""Literal contract locks for stage-4 workload formula constants.

These tests deliberately hard-code the published constants (as independent
literals, never re-derived from the module under test) so that a careless
change to the month length or the concentration peak-factor table makes the
suite fail.  The existing unit suite mostly checks relationships; this file
adds the missing absolute anchors.
"""

from __future__ import annotations

import pytest

from app.schemas.company_profile import RequestConcentration
from app.services.workload_profiling import (
    CALENDAR_DAYS_PER_MONTH,
    DEFAULT_PEAK_FACTOR_TABLE,
    DEFAULT_TOKEN_ESTIMATION_PARAMS,
    profile_workload,
)


def _range(lower: float, upper: float, unit: str) -> dict:
    return {"value_status": "known", "lower": lower, "upper": upper, "unit": unit}


def _profile() -> dict:
    workload = {
        "daily_active_users": _range(100, 200, "people"),
        "questions_per_user_per_day": _range(2, 5, "questions_per_person_per_day"),
        "main_usage_periods": "fixed_work_hours",
        "fixed_periods": [{"start": "09:00", "end": "18:00"}],
        "request_concentration": "moderate",
        "working_days": "workdays",
        "acceptable_wait_time": _range(2, 5, "seconds"),
        "latency_metric": "first_token",
        "answer_length": "standard",
        "has_access_logs": False,
    }
    documents = {
        "scale_basis": "page_count",
        "file_formats": ["pdf"],
        "languages": ["chinese"],
        "scan_ratio": _range(0, 0, "percent"),
        "table_ratio": _range(0, 0, "percent"),
        "update_frequency": "daily",
        "update_scale": _range(10, 20, "percent"),
        "retention_period": "long_term",
        "page_count_range": _range(1000, 2000, "pages"),
    }
    return profile_workload(workload, documents).model_dump(mode="json")


def test_calendar_month_length_is_locked() -> None:
    # 365.25 / 12 = 30.4375; do not derive this from the module constant.
    assert CALENDAR_DAYS_PER_MONTH == pytest.approx(30.4375, rel=0, abs=1e-12)


def test_monthly_requests_use_workdays_per_month() -> None:
    result = _profile()
    monthly = result["request_volume"]["monthly_requests"]
    assert monthly["value_status"] == "known"
    value_range = monthly["value_range"]
    # daily requests: 100*2..200*5 = 200..1000; planning average 21.75
    # working days per month (independent literal, not the module constant).
    assert value_range["lower"] == pytest.approx(200 * 21.75, rel=1e-9, abs=1e-9)
    assert value_range["upper"] == pytest.approx(1000 * 21.75, rel=1e-9, abs=1e-9)


def test_monthly_requests_for_every_day_use_calendar_days() -> None:
    workload = {
        "daily_active_users": _range(100, 200, "people"),
        "questions_per_user_per_day": _range(2, 5, "questions_per_person_per_day"),
        "main_usage_periods": "fixed_work_hours",
        "fixed_periods": [{"start": "09:00", "end": "18:00"}],
        "request_concentration": "moderate",
        "working_days": "every_day",
        "acceptable_wait_time": _range(2, 5, "seconds"),
        "latency_metric": "first_token",
        "answer_length": "standard",
        "has_access_logs": False,
    }
    documents = {
        "scale_basis": "page_count",
        "file_formats": ["pdf"],
        "languages": ["chinese"],
        "scan_ratio": _range(0, 0, "percent"),
        "table_ratio": _range(0, 0, "percent"),
        "update_frequency": "daily",
        "update_scale": _range(10, 20, "percent"),
        "retention_period": "long_term",
        "page_count_range": _range(1000, 2000, "pages"),
    }
    result = profile_workload(workload, documents).model_dump(mode="json")
    value_range = result["request_volume"]["monthly_requests"]["value_range"]
    assert value_range["lower"] == pytest.approx(200 * 30.4375, rel=1e-9, abs=1e-9)
    assert value_range["upper"] == pytest.approx(1000 * 30.4375, rel=1e-9, abs=1e-9)


def test_peak_factor_table_literals_are_locked() -> None:
    entries = DEFAULT_PEAK_FACTOR_TABLE.entries
    expected = {
        RequestConcentration.UNIFORM: (1.0, 1.2),
        RequestConcentration.MODERATE: (1.2, 2.0),
        RequestConcentration.HIGH: (2.0, 4.0),
    }
    assert set(entries) == set(expected)
    for concentration, bounds in expected.items():
        entry = entries[concentration]
        assert (entry.lower, entry.upper) == bounds, concentration
    assert DEFAULT_PEAK_FACTOR_TABLE.version == "1.0.0"


def test_peak_qps_is_average_qps_times_published_peak_factor() -> None:
    result = _profile()
    average_qps = result["request_volume"]["average_qps"]["value_range"]
    peak_qps = result["request_volume"]["peak_qps"]["value_range"]
    peak_factor = result["request_volume"]["peak_factor"]["value_range"]
    assert (peak_factor["lower"], peak_factor["upper"]) == (1.2, 2.0)
    # moderate concentration: peak = average over the active window * (1.2, 2.0)
    assert peak_qps["lower"] == pytest.approx(
        average_qps["lower"] * 1.2, rel=1e-9, abs=1e-9
    )
    assert peak_qps["upper"] == pytest.approx(
        average_qps["upper"] * 2.0, rel=1e-9, abs=1e-9
    )


def test_token_estimation_defaults_are_locked() -> None:
    # Standard answer length is (300, 500) Chinese characters, converted with
    # 0.6..1.0 tokens/char and a 1.0..1.3 retry overhead.
    assert DEFAULT_TOKEN_ESTIMATION_PARAMS is not None
    result = _profile()
    output_tokens = result["tokens"]["output_tokens_per_request"]["value_range"]
    assert output_tokens["lower"] == pytest.approx(180.0, rel=1e-9, abs=1e-9)
    assert output_tokens["upper"] == pytest.approx(650.0, rel=1e-9, abs=1e-9)
    duration = result["latency"]["generation_duration"]["value_range"]
    assert duration["lower"] == pytest.approx(3.6, rel=1e-9, abs=1e-9)
    assert duration["upper"] == pytest.approx(40.0, rel=1e-9, abs=1e-9)
