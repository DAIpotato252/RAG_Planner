"""Unit tests for the stage-4 workload / document-size profiling service.

The service is a pure, deterministic conversion layer: every range in this
file is either computed by hand from the documented formula constants or
checked through an explicit relationship.  Deliberately changing a formula
constant or a peak factor breaks these assertions (negative control).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.schemas.company_profile import RequestConcentration, WorkingDays
from app.schemas.workload_profile import (
    AccessLogStats,
    Confidence,
    DerivedEstimate,
    DocumentSamplingStats,
    EstimateSource,
    PeakQpsSource,
    ValueStatus,
    WorkloadProfileResult,
)
from app.services.workload_profiling import (
    CALENDAR_DAYS_PER_MONTH,
    DEFAULT_DOCUMENT_CONVERSION_PARAMS,
    DEFAULT_LATENCY_ASSUMPTION_PARAMS,
    DEFAULT_PEAK_FACTOR_TABLE,
    DEFAULT_TOKEN_ESTIMATION_PARAMS,
    FORMULA_FULL_RESPONSE_FROM_TTFT,
    FORMULA_FIRST_TOKEN_TARGET,
    FORMULA_RESIDENCY_FULL,
    FORMULA_RESIDENCY_FULL_PLUS_QUEUE,
    FORMULA_VERSION,
    WORKDAYS_PER_MONTH,
    DocumentConversionParams,
    LatencyAssumptionParams,
    PeakFactorEntry,
    PeakFactorTable,
    TokenEstimationParams,
    WorkloadProfilingError,
    profile_workload,
)


# ---------------------------------------------------------------------------
# Payload helpers
# ---------------------------------------------------------------------------
def rng(lower: float, upper: float, unit: str) -> dict[str, Any]:
    return {"value_status": "known", "lower": lower, "upper": upper, "unit": unit}


def unknown(unit: str) -> dict[str, Any]:
    return {"value_status": "unknown", "unit": unit}


def workload_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "daily_active_users": rng(100, 200, "people"),
        "questions_per_user_per_day": rng(2, 5, "questions_per_person_per_day"),
        "main_usage_periods": "fixed_work_hours",
        "fixed_periods": [{"start": "09:00", "end": "18:00"}],
        "request_concentration": "moderate",
        "working_days": "workdays",
        "acceptable_wait_time": rng(2, 5, "seconds"),
        "latency_metric": "first_token",
        "answer_length": "standard",
        "has_access_logs": False,
    }
    payload.update(overrides)
    return payload


def documents_payload(
    *,
    basis: str = "page_count",
    page_range: dict[str, Any] | None = None,
    file_range: dict[str, Any] | None = None,
    size_range: dict[str, Any] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scale_basis": basis,
        "file_formats": ["pdf"],
        "languages": ["chinese"],
        "scan_ratio": rng(0, 0, "percent"),
        "table_ratio": rng(0, 0, "percent"),
        "update_frequency": "daily",
        "update_scale": rng(10, 20, "percent"),
        "retention_period": "long_term",
    }
    if basis == "page_count":
        payload["page_count_range"] = page_range or rng(1000, 2000, "pages")
    elif basis == "file_count":
        payload["file_count_range"] = file_range or rng(100, 200, "files")
    elif basis == "total_size":
        payload["document_total_size"] = size_range or rng(1, 2, "GB")
    payload.update(overrides)
    return payload


def logs_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source_name": "sanitized_gateway_access_log",
        "window_start": "2026-01-05T00:00:00Z",
        "window_end": "2026-01-12T00:00:00Z",
        "observed_peak_requests": 120,
        "observed_peak_window_seconds": 60,
        "coverage": 0.9,
        "total_requests": 10000,
    }
    payload.update(overrides)
    return payload


def sampling_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "sampled_files": 10,
        "sampled_pages": 100,
        "sampled_text_chars": 10000,
        "sampled_chunks": 200,
        "sampled_tokens": 15000,
        "coverage": 0.5,
        "sample_selection": "stratified by department",
    }
    payload.update(overrides)
    return payload


def bounds(estimate: DerivedEstimate) -> tuple[float, float]:
    assert estimate.value_status is ValueStatus.KNOWN, estimate
    assert estimate.value_range is not None
    assert estimate.value_range.lower is not None and estimate.value_range.upper is not None
    return estimate.value_range.lower, estimate.value_range.upper


def assert_known(estimate: DerivedEstimate, lower: float, upper: float) -> None:
    got = bounds(estimate)
    assert got[0] == pytest.approx(lower, rel=1e-9, abs=1e-9)
    assert got[1] == pytest.approx(upper, rel=1e-9, abs=1e-9)


def assert_unknown(estimate: DerivedEstimate) -> None:
    assert estimate.value_status is ValueStatus.UNKNOWN
    assert estimate.value_range is None


def walk_estimates(model: BaseModel) -> list[DerivedEstimate]:
    found: list[DerivedEstimate] = []

    def walk(value: Any) -> None:
        if isinstance(value, DerivedEstimate):
            found.append(value)
        elif isinstance(value, BaseModel):
            for field_name in type(value).model_fields:
                walk(getattr(value, field_name))
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    walk(model)
    return found


def profile(**kwargs: Any) -> WorkloadProfileResult:
    return profile_workload(
        kwargs.pop("workload", workload_payload()),
        kwargs.pop("documents", documents_payload()),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Request volume: daily / monthly, calendars, unknown handling
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("working_days", "days"),
    [
        ("workdays", WORKDAYS_PER_MONTH),
        ("every_day", CALENDAR_DAYS_PER_MONTH),
    ],
)
def test_daily_and_monthly_requests_depend_on_calendar(working_days: str, days: float) -> None:
    result = profile(workload=workload_payload(working_days=working_days))
    # 100–200 people x 2–5 questions = 200–1000 requests/day.
    assert_known(result.request_volume.daily_requests, 200, 1000)
    assert_known(result.request_volume.monthly_requests, 200 * days, 1000 * days)
    assert result.request_volume.daily_requests.unit == "requests"
    assert result.request_volume.daily_requests.formula_id == "daily_requests_product_v1"
    assert result.request_volume.daily_requests.formula_version == FORMULA_VERSION
    assert result.request_volume.monthly_requests.formula_id == "monthly_requests_calendar_v1"
    paths = {ref.field_path for ref in result.request_volume.monthly_requests.input_fields}
    assert "workload.working_days" in paths
    assert "request_volume.daily_requests" in paths


def test_custom_calendar_uses_provided_days_and_is_unknown_without_them() -> None:
    result = profile(
        workload=workload_payload(working_days="custom_calendar", working_days_custom="20 workdays/month"),
        custom_working_days_per_month=(20, 22),
    )
    assert_known(result.request_volume.monthly_requests, 200 * 20, 1000 * 22)

    missing = profile(
        workload=workload_payload(working_days="custom_calendar", working_days_custom="20 workdays/month")
    )
    assert_unknown(missing.request_volume.monthly_requests)
    assert missing.request_volume.monthly_requests.assumptions
    # Daily requests do not depend on the calendar and stay known.
    assert_known(missing.request_volume.daily_requests, 200, 1000)


@pytest.mark.parametrize("bad_days", [(5, 2), (-1, 10), (0, 10), (float("nan"), 10), (float("inf"), 10)])
def test_custom_calendar_days_reject_invalid_or_zero_denominator(bad_days: tuple[float, float]) -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(
            workload=workload_payload(
                working_days="custom_calendar", working_days_custom="20 workdays/month"
            ),
            custom_working_days_per_month=bad_days,
        )


def test_unknown_inputs_stay_unknown_and_are_not_treated_as_zero() -> None:
    dau_unknown = profile(workload=workload_payload(daily_active_users=unknown("people")))
    assert_unknown(dau_unknown.request_volume.daily_requests)
    assert_unknown(dau_unknown.request_volume.monthly_requests)
    assert_unknown(dau_unknown.request_volume.average_qps)
    assert_unknown(dau_unknown.request_volume.peak_qps)
    assert_unknown(dau_unknown.request_volume.manual_peak_qps)
    assert_unknown(dau_unknown.concurrency.peak_concurrency)
    assert_unknown(dau_unknown.tokens.daily_input_tokens)
    assert dau_unknown.request_volume.daily_requests.value_range is None
    assert dau_unknown.request_volume.daily_requests.assumptions

    qpd_unknown = profile(
        workload=workload_payload(questions_per_user_per_day=unknown("questions_per_person_per_day"))
    )
    assert_unknown(qpd_unknown.request_volume.daily_requests)
    assert_unknown(qpd_unknown.request_volume.monthly_requests)

    no_calendar = profile(workload=workload_payload(working_days=None))
    assert_known(no_calendar.request_volume.daily_requests, 200, 1000)
    assert_unknown(no_calendar.request_volume.monthly_requests)


def test_zero_request_values_are_known_zero_not_unknown() -> None:
    result = profile(
        workload=workload_payload(
            daily_active_users=rng(0, 0, "people"),
            questions_per_user_per_day=rng(0, 0, "questions_per_person_per_day"),
        )
    )
    assert_known(result.request_volume.daily_requests, 0, 0)
    assert_known(result.request_volume.monthly_requests, 0, 0)
    assert_known(result.request_volume.average_qps, 0, 0)
    assert_known(result.request_volume.peak_qps, 0, 0)
    assert_known(result.concurrency.peak_concurrency, 0, 0)
    assert_known(result.tokens.daily_input_tokens, 0, 0)
    assert_known(result.tokens.daily_output_tokens, 0, 0)


# ---------------------------------------------------------------------------
# Active window and peak QPS
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("periods", "expected_seconds"),
    [
        ([{"start": "09:00", "end": "18:00"}], 9 * 3600),
        ([{"start": "09:00", "end": "12:00"}, {"start": "11:00", "end": "14:00"}], 5 * 3600),
        ([{"start": "22:00", "end": "02:00"}], 4 * 3600),
        ([{"start": "22:00", "end": "02:00"}, {"start": "01:00", "end": "03:00"}], 5 * 3600),
        ([{"start": "00:00", "end": "06:00"}, {"start": "06:00", "end": "00:00"}], 24 * 3600),
    ],
)
def test_fixed_periods_union_and_cross_midnight(periods: list[dict[str, str]], expected_seconds: float) -> None:
    result = profile(workload=workload_payload(main_usage_periods="fixed_work_hours", fixed_periods=periods))
    assert_known(result.request_volume.active_seconds_per_day, expected_seconds, expected_seconds)
    assert_known(
        result.request_volume.average_qps,
        200 / expected_seconds,
        1000 / expected_seconds,
    )


def test_clear_peak_and_uniform_all_day_active_windows() -> None:
    clear_peak = profile(
        workload=workload_payload(
            main_usage_periods="clear_peak",
            fixed_periods=None,
            peak_hours={"start": "09:00", "end": "12:00"},
        )
    )
    assert_known(clear_peak.request_volume.active_seconds_per_day, 3 * 3600, 3 * 3600)
    assert_known(
        clear_peak.request_volume.average_qps,
        200 / (3 * 3600),
        1000 / (3 * 3600),
    )

    all_day = profile(
        workload=workload_payload(main_usage_periods="uniform_all_day", fixed_periods=None)
    )
    assert_known(all_day.request_volume.active_seconds_per_day, 86400, 86400)
    assert_known(all_day.request_volume.average_qps, 200 / 86400, 1000 / 86400)


def test_irregular_usage_periods_leave_qps_unknown_but_daily_known() -> None:
    result = profile(
        workload=workload_payload(main_usage_periods="irregular_unknown", fixed_periods=None)
    )
    assert_known(result.request_volume.daily_requests, 200, 1000)
    assert_unknown(result.request_volume.active_seconds_per_day)
    assert_unknown(result.request_volume.average_qps)
    assert_unknown(result.request_volume.peak_qps)
    assert_unknown(result.concurrency.peak_concurrency)
    assert result.request_volume.active_seconds_per_day.assumptions


@pytest.mark.parametrize(
    ("concentration", "factor_low", "factor_high"),
    [("uniform", 1.0, 1.2), ("moderate", 1.2, 2.0), ("high", 2.0, 4.0)],
)
def test_peak_qps_applies_versioned_peak_factor_to_active_average(
    concentration: str, factor_low: float, factor_high: float
) -> None:
    result = profile(workload=workload_payload(request_concentration=concentration))
    active = 9 * 3600
    avg_low, avg_high = 200 / active, 1000 / active
    assert_known(result.request_volume.peak_factor, factor_low, factor_high)
    assert result.request_volume.peak_factor.formula_version == DEFAULT_PEAK_FACTOR_TABLE.version
    assert_known(
        result.request_volume.peak_qps,
        avg_low * factor_low,
        avg_high * factor_high,
    )
    assert result.request_volume.peak_qps_source is PeakQpsSource.MANUAL_ESTIMATE
    assert result.request_volume.access_log is not None
    assert result.request_volume.access_log.used is False


def test_default_peak_factor_table_guard_values() -> None:
    # Negative control: silently editing a default peak factor fails here.
    entries = DEFAULT_PEAK_FACTOR_TABLE.entries
    assert (entries[RequestConcentration.UNIFORM].lower, entries[RequestConcentration.UNIFORM].upper) == (1.0, 1.2)
    assert (entries[RequestConcentration.MODERATE].lower, entries[RequestConcentration.MODERATE].upper) == (1.2, 2.0)
    assert (entries[RequestConcentration.HIGH].lower, entries[RequestConcentration.HIGH].upper) == (2.0, 4.0)
    assert DEFAULT_PEAK_FACTOR_TABLE.version == "1.0.0"
    assert DEFAULT_DOCUMENT_CONVERSION_PARAMS.chinese.chars_per_page == (350.0, 700.0)
    assert DEFAULT_DOCUMENT_CONVERSION_PARAMS.chars_per_chunk == (600.0, 1200.0)
    assert DEFAULT_LATENCY_ASSUMPTION_PARAMS.seconds_per_output_token == (0.02, 0.08)
    assert DEFAULT_TOKEN_ESTIMATION_PARAMS.retry_overhead_factor == (1.0, 1.3)


def test_unknown_concentration_leaves_peak_unknown_without_defaulting_to_uniform() -> None:
    result = profile(workload=workload_payload(request_concentration="unknown"))
    assert_known(result.request_volume.average_qps, 200 / (9 * 3600), 1000 / (9 * 3600))
    assert_unknown(result.request_volume.peak_factor)
    assert_unknown(result.request_volume.peak_qps)
    assert_unknown(result.request_volume.manual_peak_qps)
    assert_unknown(result.concurrency.peak_concurrency)


def test_peak_qps_is_not_daily_average_qps_and_concurrency_uses_peak() -> None:
    result = profile(
        workload=workload_payload(request_concentration="high"),
        queue_wait_p95_seconds=(1, 2),
    )
    avg_low, avg_high = bounds(result.request_volume.average_qps)
    peak_low, peak_high = bounds(result.request_volume.peak_qps)
    assert peak_low > avg_low
    assert peak_high > avg_high
    residency_low, residency_high = bounds(result.latency.request_residency_p95)
    assert_known(
        result.concurrency.peak_concurrency,
        peak_low * residency_low,
        peak_high * residency_high,
    )
    assert result.concurrency.uses_daily_average_qps is False
    assert result.concurrency.duration_basis == "request_residency_p95"


def test_custom_peak_factor_table_changes_peak_and_records_version() -> None:
    table = PeakFactorTable(
        version="9.9.9-test",
        entries={
            RequestConcentration.UNIFORM: PeakFactorEntry(1.5, 2.5, "test uniform"),
            RequestConcentration.MODERATE: PeakFactorEntry(5.0, 6.0, "test moderate"),
            RequestConcentration.HIGH: PeakFactorEntry(7.0, 8.0, "test high"),
        },
    )
    result = profile(workload=workload_payload(request_concentration="moderate"), peak_factor_table=table)
    avg_low, avg_high = 200 / (9 * 3600), 1000 / (9 * 3600)
    assert_known(result.request_volume.peak_factor, 5.0, 6.0)
    assert_known(result.request_volume.peak_qps, avg_low * 5.0, avg_high * 6.0)
    assert result.request_volume.peak_factor.formula_version == "9.9.9-test"
    assert "peak_factor_table@9.9.9-test" in " ".join(result.request_volume.peak_factor.assumptions)


@pytest.mark.parametrize(
    "entries",
    [
        {
            RequestConcentration.UNIFORM: PeakFactorEntry(1.0, 1.2, "ok"),
            RequestConcentration.MODERATE: PeakFactorEntry(2.0, 1.5, "inverted"),
            RequestConcentration.HIGH: PeakFactorEntry(2.0, 4.0, "ok"),
        },
        {
            RequestConcentration.UNIFORM: PeakFactorEntry(0.0, 1.2, "zero"),
            RequestConcentration.MODERATE: PeakFactorEntry(1.2, 2.0, "ok"),
            RequestConcentration.HIGH: PeakFactorEntry(2.0, 4.0, "ok"),
        },
        {
            RequestConcentration.UNIFORM: PeakFactorEntry(float("nan"), 1.2, "nan"),
            RequestConcentration.MODERATE: PeakFactorEntry(1.2, 2.0, "ok"),
            RequestConcentration.HIGH: PeakFactorEntry(2.0, 4.0, "ok"),
        },
    ],
)
def test_invalid_peak_factor_tables_are_rejected(entries: dict[Any, Any]) -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(
            workload=workload_payload(),
            peak_factor_table=PeakFactorTable(version="bad", entries=entries),
        )


def test_access_log_peak_overrides_manual_peak_and_records_window_coverage() -> None:
    result = profile(
        workload=workload_payload(
            request_concentration="high",
            has_access_logs=True,
        ),
        access_log_stats=logs_payload(),
    )
    # 120 peak requests / 60 s = 2.0 QPS, not the empirical average x factor.
    assert_known(result.request_volume.peak_qps, 2.0, 2.0)
    peak = result.request_volume.peak_qps
    assert peak.source is EstimateSource.ACCESS_LOG
    assert peak.formula_id == "peak_qps_from_access_log_v1"
    assert peak.confidence is Confidence.MEDIUM  # coverage 0.9
    assert result.request_volume.peak_qps_source is PeakQpsSource.ACCESS_LOG
    summary = result.request_volume.access_log
    assert summary is not None and summary.used is True
    assert summary.source_name == "sanitized_gateway_access_log"
    assert summary.coverage == pytest.approx(0.9)
    assert summary.observed_peak_requests == 120
    assert summary.observed_peak_window_seconds == 60
    assert summary.window_start.isoformat() == "2026-01-05T00:00:00+00:00"
    assert summary.window_end.isoformat() == "2026-01-12T00:00:00+00:00"
    # The empirical manual peak is still returned separately for audit.
    manual_peak = result.request_volume.manual_peak_qps
    assert manual_peak.value_status is ValueStatus.KNOWN
    assert bounds(manual_peak)[0] == pytest.approx((200 / (9 * 3600)) * 2.0)
    # Residency/concurrency use log peak and full-response residency.
    residency_low, residency_high = bounds(result.latency.request_residency_p95)
    assert_known(
        result.concurrency.peak_concurrency,
        2.0 * residency_low,
        2.0 * residency_high,
    )
    joined_assumptions = " ".join(peak.assumptions)
    assert "coverage" not in joined_assumptions or "覆盖率 90.00%" in joined_assumptions
    input_paths = {ref.field_path for ref in peak.input_fields}
    assert "access_log_stats.source_name" in input_paths
    assert "access_log_stats.observed_peak_requests" in input_paths
    assert "access_log_stats.observed_peak_window_seconds" in input_paths
    assert "access_log_stats.coverage" in input_paths


@pytest.mark.parametrize(
    ("coverage", "expected"),
    [(0.99, Confidence.HIGH), (0.6, Confidence.MEDIUM), (0.59, Confidence.LOW)],
)
def test_access_log_coverage_confidence_tiers(coverage: float, expected: Confidence) -> None:
    result = profile(
        workload=workload_payload(has_access_logs=True),
        access_log_stats=logs_payload(coverage=coverage),
    )
    assert result.request_volume.peak_qps.confidence is expected


def test_access_logs_flag_consistency() -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(workload=workload_payload(has_access_logs=False), access_log_stats=logs_payload())

    claimed_without_stats = profile(workload=workload_payload(has_access_logs=True))
    assert claimed_without_stats.request_volume.peak_qps_source is PeakQpsSource.MANUAL_ESTIMATE
    assert claimed_without_stats.request_volume.peak_qps.value_status is ValueStatus.KNOWN
    assert any("access_log_stats" in warning for warning in claimed_without_stats.warnings)
    summary = claimed_without_stats.request_volume.access_log
    assert summary is not None and summary.used is False

    unknown_flag = profile(workload=workload_payload(has_access_logs="unknown"))
    # unknown is neither "has logs" nor "no logs"; the estimate is still produced
    # from the empirical factor and the flag is preserved in inputs.
    assert unknown_flag.request_volume.peak_qps_source is PeakQpsSource.MANUAL_ESTIMATE
    assert unknown_flag.request_volume.access_log is not None
    assert "unknown" in (unknown_flag.request_volume.access_log.note or "")
    flag_refs = [
        ref
        for ref in unknown_flag.request_volume.manual_peak_qps.input_fields
        if ref.field_path == "workload.has_access_logs"
    ]
    assert flag_refs and flag_refs[0].value == "unknown"

    unknown_with_stats = profile(
        workload=workload_payload(has_access_logs="unknown"),
        access_log_stats=logs_payload(coverage=0.99),
    )
    assert unknown_with_stats.request_volume.peak_qps_source is PeakQpsSource.ACCESS_LOG
    assert any("unknown" in warning for warning in unknown_with_stats.warnings)


# ---------------------------------------------------------------------------
# Latency conventions: first token vs full response vs residency
# ---------------------------------------------------------------------------
def test_first_token_metric_separates_first_token_full_response_and_residency() -> None:
    result = profile()
    latency = result.latency
    assert latency.latency_metric == "first_token"
    assert_known(latency.acceptable_wait_target, 2, 5)
    # Generation duration: 300–500 chars x 0.6–1.0 tok/char x 0.02–0.08 s/token.
    assert_known(latency.generation_duration, 300 * 0.6 * 0.02, 500 * 1.0 * 0.08)
    # First-token P95 uses the wait target directly.
    assert_known(latency.first_token_p95, 2, 5)
    assert latency.first_token_p95.formula_id == FORMULA_FIRST_TOKEN_TARGET
    # Full-response P95 = first-token wait + generation, never just the wait target.
    assert_known(latency.full_response_p95, 2 + 3.6, 5 + 40)
    assert latency.full_response_p95.formula_id == FORMULA_FULL_RESPONSE_FROM_TTFT
    assert latency.full_response_p95.formula_id != latency.first_token_p95.formula_id
    # Residency without queue = full-response P95 (not the 2–5 s first-token target).
    assert_known(latency.request_residency_p95, 5.6, 45)
    assert latency.request_residency_p95.formula_id == FORMULA_RESIDENCY_FULL
    assert_unknown(latency.queue_wait_p95)
    assert result.concurrency.queue_wait_included is False
    assert latency.full_response_p95.unit == latency.first_token_p95.unit == "seconds"
    assert result.concurrency.uses_first_token_target_directly is False


def test_full_response_metric_uses_wait_target_for_full_and_assumed_ttft() -> None:
    result = profile(
        workload=workload_payload(
            acceptable_wait_time=rng(10, 20, "seconds"),
            latency_metric="full_response",
        )
    )
    latency = result.latency
    assert_known(latency.acceptable_wait_target, 10, 20)
    assert_known(latency.full_response_p95, 10, 20)
    assert_known(latency.first_token_p95, 0.5, 2.0)
    assert latency.first_token_p95.formula_id != latency.full_response_p95.formula_id
    assert latency.first_token_p95.source is EstimateSource.ASSUMPTION
    assert_known(latency.generation_duration, 3.6, 40)


def test_ttft_assumption_is_capped_by_full_response_target() -> None:
    result = profile(
        workload=workload_payload(
            acceptable_wait_time=rng(0.8, 1.2, "seconds"),
            latency_metric="full_response",
        )
    )
    latency = result.latency
    assert_known(latency.full_response_p95, 0.8, 1.2)
    # TTFT 0.5–2.0 capped at full-response upper bound 1.2 -> 0.5–1.2.
    assert_known(latency.first_token_p95, 0.5, 1.2)


def test_queue_wait_is_added_to_residency_and_concurrency() -> None:
    result = profile(queue_wait_p95_seconds=(1, 2))
    latency = result.latency
    assert_known(latency.queue_wait_p95, 1, 2)
    assert_known(latency.request_residency_p95, 6.6, 47)
    assert latency.request_residency_p95.formula_id == FORMULA_RESIDENCY_FULL_PLUS_QUEUE
    assert result.concurrency.queue_wait_included is True
    peak_low, peak_high = bounds(result.request_volume.peak_qps)
    assert_known(result.concurrency.peak_concurrency, peak_low * 6.6, peak_high * 47)
    assert any("完整回答 P95 + 排队等待 P95" in a for a in latency.request_residency_p95.assumptions)


def test_unknown_latency_metric_keeps_both_p95_unknown() -> None:
    result = profile(workload=workload_payload(latency_metric="unknown"))
    latency = result.latency
    # Wait target is still recorded as given, but neither metric is guessed.
    assert_known(latency.acceptable_wait_target, 2, 5)
    assert_unknown(latency.first_token_p95)
    assert_unknown(latency.full_response_p95)
    assert_known(latency.generation_duration, 3.6, 40)
    assert_unknown(latency.request_residency_p95)
    assert_unknown(result.concurrency.peak_concurrency)


def test_unknown_answer_length_keeps_first_token_but_breaks_full_and_concurrency() -> None:
    result = profile(workload=workload_payload(answer_length="unknown"))
    assert_known(result.latency.first_token_p95, 2, 5)
    assert_unknown(result.latency.generation_duration)
    assert_unknown(result.latency.full_response_p95)
    assert_unknown(result.latency.request_residency_p95)
    assert_unknown(result.concurrency.peak_concurrency)
    assert_unknown(result.tokens.output_tokens_per_request)
    assert_unknown(result.tokens.total_tokens_per_request)
    # Input tokens do not depend on the answer length.
    assert_known(result.tokens.input_tokens_per_request, 1020, 4836)


def test_custom_answer_length_range_is_used() -> None:
    result = profile(
        workload=workload_payload(
            answer_length="custom",
            custom_answer_length_chars=rng(100, 200, "characters"),
        )
    )
    assert_known(result.latency.generation_duration, 100 * 0.6 * 0.02, 200 * 1.0 * 0.08)
    assert_known(result.latency.full_response_p95, 2 + 1.2, 5 + 16)
    assert_known(result.tokens.output_tokens_per_request, 100 * 0.6, 200 * 1.0 * 1.3)


def test_wait_target_is_not_substituted_for_full_response_duration() -> None:
    result = profile(
        workload=workload_payload(
            acceptable_wait_time=rng(1, 1, "seconds"),
            latency_metric="first_token",
        )
    )
    first_low, first_high = bounds(result.latency.first_token_p95)
    full_low, full_high = bounds(result.latency.full_response_p95)
    assert (first_low, first_high) == (1, 1)
    assert full_low == pytest.approx(1 + 3.6)
    assert full_high == pytest.approx(1 + 40)
    residency_low, residency_high = bounds(result.latency.request_residency_p95)
    assert residency_low == pytest.approx(full_low)
    assert residency_high == pytest.approx(full_high)
    peak_low, peak_high = bounds(result.request_volume.peak_qps)
    assert_known(result.concurrency.peak_concurrency, peak_low * residency_low, peak_high * residency_high)


def test_custom_latency_params_change_generation_duration() -> None:
    params = LatencyAssumptionParams(
        version="lat-test",
        ttft_p95_seconds=(1.0, 1.5),
        tokens_per_char=(1.0, 1.0),
        seconds_per_output_token=(0.1, 0.1),
    )
    result = profile(
        workload=workload_payload(latency_metric="full_response", acceptable_wait_time=rng(10, 20, "seconds")),
        latency_params=params,
    )
    assert_known(result.latency.generation_duration, 300 * 0.1, 500 * 0.1)
    assert_known(result.latency.first_token_p95, 1.0, 1.5)
    assert any("lat-test" in a for a in result.latency.generation_duration.assumptions)


# ---------------------------------------------------------------------------
# Concurrency boundaries
# ---------------------------------------------------------------------------
def test_peak_concurrency_is_peak_qps_times_residency_not_daily_average_times_first_token() -> None:
    result = profile(workload=workload_payload(request_concentration="high"))
    peak_low, peak_high = bounds(result.request_volume.peak_qps)
    avg_low, avg_high = bounds(result.request_volume.average_qps)
    residency_low, residency_high = bounds(result.latency.request_residency_p95)
    first_low, first_high = bounds(result.latency.first_token_p95)
    concurrency_low, concurrency_high = bounds(result.concurrency.peak_concurrency)
    assert concurrency_low == pytest.approx(peak_low * residency_low)
    assert concurrency_high == pytest.approx(peak_high * residency_high)
    # Negative control: using daily/average QPS or the first-token target would
    # produce a materially lower concurrency than the contract requires.
    assert concurrency_low > avg_low * residency_low
    assert concurrency_high > peak_high * first_high * 5  # residency 5.6–45 vs first 2–5


def test_peak_concurrency_unknown_when_any_operand_unknown() -> None:
    unknown_peak = profile(workload=workload_payload(request_concentration="unknown"))
    assert_unknown(unknown_peak.concurrency.peak_concurrency)
    assert unknown_peak.concurrency.uses_daily_average_qps is False
    assert unknown_peak.concurrency.uses_first_token_target_directly is False

    unknown_residency = profile(workload=workload_payload(latency_metric="unknown"))
    assert_known(unknown_residency.request_volume.peak_qps, (200 / (9 * 3600)) * 1.2, (1000 / (9 * 3600)) * 2.0)
    assert_unknown(unknown_residency.concurrency.peak_concurrency)


def test_concurrency_with_log_peak_and_explicit_residency() -> None:
    result = profile(
        workload=workload_payload(has_access_logs=True),
        access_log_stats=logs_payload(observed_peak_requests=300, observed_peak_window_seconds=60),
        queue_wait_p95_seconds=(0, 0),
    )
    assert_known(result.request_volume.peak_qps, 5.0, 5.0)
    assert result.concurrency.queue_wait_included is True
    assert_known(result.concurrency.peak_concurrency, 5.0 * 5.6, 5.0 * 45)


# ---------------------------------------------------------------------------
# Token consumption
# ---------------------------------------------------------------------------
def test_tokens_hand_calculation_with_defaults() -> None:
    result = profile()
    tokens = result.tokens
    # Input = (200–600 system + 800–3000 retrieval + 20–120 question) x 1.0–1.3 retry.
    assert_known(tokens.input_tokens_per_request, 1020, 3720 * 1.3)
    # Output = 300–500 chars x 0.6–1.0 tok/char x 1.0–1.3 retry.
    assert_known(tokens.output_tokens_per_request, 180, 650)
    assert_known(tokens.total_tokens_per_request, 1200, 4836 + 650)
    # Daily requests 200–1000; monthly workdays 4350–21750.
    assert_known(tokens.daily_input_tokens, 200 * 1020, 1000 * 4836)
    assert_known(tokens.daily_output_tokens, 200 * 180, 1000 * 650)
    assert_known(tokens.monthly_input_tokens, 4350 * 1020, 21750 * 4836)
    assert_known(tokens.monthly_output_tokens, 4350 * 180, 21750 * 650)
    for estimate in (
        tokens.input_tokens_per_request,
        tokens.output_tokens_per_request,
        tokens.total_tokens_per_request,
        tokens.daily_input_tokens,
        tokens.daily_output_tokens,
        tokens.monthly_input_tokens,
        tokens.monthly_output_tokens,
    ):
        assert estimate.unit == "tokens"
    # Output token path must include the answer-length range, not first-token target.
    output_paths = {ref.field_path for ref in tokens.output_tokens_per_request.input_fields}
    assert "workload.answer_length" in output_paths


def test_custom_token_params_change_usage_and_keep_input_output_separate() -> None:
    params = TokenEstimationParams(
        version="tok-test",
        system_prompt_tokens=(100.0, 100.0),
        retrieval_context_tokens=(200.0, 200.0),
        user_question_tokens=(10.0, 10.0),
        answer_tokens_per_char=(0.5, 0.5),
        retry_overhead_factor=(2.0, 2.0),
    )
    result = profile(token_params=params)
    assert_known(result.tokens.input_tokens_per_request, 310 * 2.0, 310 * 2.0)
    assert_known(result.tokens.output_tokens_per_request, 300 * 0.5 * 2.0, 500 * 0.5 * 2.0)
    assert_known(result.tokens.total_tokens_per_request, 620 + 300, 620 + 500)
    assert any("tok-test" in a for a in result.tokens.input_tokens_per_request.assumptions)
    # Input and output are distinct estimates with distinct units paths.
    assert result.tokens.input_tokens_per_request.formula_id != result.tokens.output_tokens_per_request.formula_id


def test_invalid_token_and_latency_params_are_rejected() -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(token_params=TokenEstimationParams(retry_overhead_factor=(0.5, 1.0)))
    with pytest.raises(WorkloadProfilingError):
        profile(token_params=TokenEstimationParams(answer_tokens_per_char=(1.0, 0.5)))
    with pytest.raises(WorkloadProfilingError):
        profile(token_params=TokenEstimationParams(system_prompt_tokens=(-1.0, 10.0)))
    with pytest.raises(WorkloadProfilingError):
        profile(latency_params=LatencyAssumptionParams(seconds_per_output_token=(0.0, 0.1)))
    with pytest.raises(WorkloadProfilingError):
        profile(latency_params=LatencyAssumptionParams(ttft_p95_seconds=(2.0, 1.0)))


# ---------------------------------------------------------------------------
# Documents: manual size conversions
# ---------------------------------------------------------------------------
def test_documents_page_basis_full_hand_calculation() -> None:
    result = profile()
    documents = result.documents
    assert documents is not None

    assert_known(documents.page_count.manual, 1000, 2000)
    assert documents.page_count.manual.source is EstimateSource.MANUAL
    assert documents.page_count.manual.formula_id == "doc_scale_basis_input_v1"

    # Text: pages x chinese 350–700 chars/page (scan/table = 0).
    assert_known(documents.text_characters.manual, 350_000, 1_400_000)
    # Chunks: text / 600–1200 chars per chunk.
    assert_known(documents.chunk_count.manual, 350_000 / 1200, 1_400_000 / 600)
    # Tokens: text x 0.6–1.0 tokens/char.
    assert_known(documents.token_count.manual, 350_000 * 0.6, 1_400_000 * 1.0)
    # Original text storage: text x 2.5–3.0 bytes/char.
    assert_known(documents.text_storage_bytes.manual, 350_000 * 2.5, 1_400_000 * 3.0)
    # Vector raw: chunks x 768–1536 dims x 4 bytes.
    assert_known(
        documents.vector_raw_storage_bytes.manual,
        (350_000 / 1200) * 768 * 4,
        (1_400_000 / 600) * 1536 * 4,
    )
    # Metadata: chunks x 512–2048 bytes.
    assert_known(
        documents.metadata_storage_bytes.manual,
        (350_000 / 1200) * 512,
        (1_400_000 / 600) * 2048,
    )
    # Index overhead: vector x 0.2–0.6.
    assert_known(
        documents.index_storage_bytes.manual,
        (350_000 / 1200) * 768 * 4 * 0.2,
        (1_400_000 / 600) * 1536 * 4 * 0.6,
    )
    # Total = text storage + vector + metadata + index.
    assert_known(
        documents.total_storage_bytes.manual,
        875_000 + 896_000 + (350_000 / 1200) * 512 + 179_200,
        4_200_000 + 14_336_000 + (1_400_000 / 600) * 2048 + 8_601_600,
    )

    for metric in (
        documents.total_size_gb.manual,
        documents.file_count.manual,
    ):
        assert metric.value_status is ValueStatus.KNOWN
    assert documents.total_size_gb.manual.unit == "GB"
    assert documents.file_count.manual.unit == "files"
    assert documents.text_characters.manual.unit == "characters"
    assert documents.chunk_count.manual.unit == "chunks"
    assert documents.token_count.manual.unit == "tokens"
    assert all(
        estimate.unit == "bytes"
        for estimate in (
            documents.text_storage_bytes.manual,
            documents.vector_raw_storage_bytes.manual,
            documents.metadata_storage_bytes.manual,
            documents.index_storage_bytes.manual,
            documents.total_storage_bytes.manual,
        )
    )
    # Sample fields are absent when no sampling was supplied.
    assert documents.text_characters.sample_extrapolated is None
    assert documents.sampling is None


def test_documents_file_count_basis_converts_pages_and_size() -> None:
    result = profile(documents=documents_payload(basis="file_count"))
    documents = result.documents
    assert documents is not None
    # 100–200 files x 1–30 pages/file = 100–6000 pages.
    assert_known(documents.page_count.manual, 100, 6000)
    assert_known(documents.file_count.manual, 100, 200)
    # Size GB = pages x 30000–400000 bytes/page / 1024^3.
    assert_known(
        documents.total_size_gb.manual,
        100 * 30_000 / 1024**3,
        6000 * 400_000 / 1024**3,
    )
    assert documents.text_characters.manual.value_status is ValueStatus.KNOWN


def test_documents_total_size_basis_converts_pages_and_files() -> None:
    result = profile(documents=documents_payload(basis="total_size"))
    documents = result.documents
    assert documents is not None
    # 1–2 GB -> pages = GB x 1024^3 / (30000–400000 bytes/page).
    assert_known(
        documents.page_count.manual,
        1 * 1024**3 / 400_000,
        2 * 1024**3 / 30_000,
    )
    assert_known(documents.total_size_gb.manual, 1, 2)
    assert_known(
        documents.file_count.manual,
        (1 * 1024**3 / 400_000) / 30,
        (2 * 1024**3 / 30_000) / 1,
    )


def test_documents_scale_basis_unknown_leaves_all_sizing_unknown() -> None:
    result = profile(documents=documents_payload(basis="unknown"))
    documents = result.documents
    assert documents is not None
    for metric in (
        documents.total_size_gb.manual,
        documents.file_count.manual,
        documents.page_count.manual,
        documents.text_characters.manual,
        documents.chunk_count.manual,
        documents.token_count.manual,
        documents.total_storage_bytes.manual,
        documents.monthly_incremental_chunks.manual,
    ):
        assert_unknown(metric)
    assert documents.page_count.manual.value_range is None


def test_missing_documents_produces_explicit_unknown_not_zero() -> None:
    result = profile(documents=None)
    documents = result.documents
    assert documents is not None
    for metric in (
        documents.total_size_gb.manual,
        documents.file_count.manual,
        documents.page_count.manual,
        documents.text_characters.manual,
        documents.chunk_count.manual,
        documents.token_count.manual,
        documents.total_storage_bytes.manual,
    ):
        assert_unknown(metric)
    assert documents.sampling is None


@pytest.mark.parametrize(
    "override",
    [
        {"languages": ["unknown"]},
        {"scan_ratio": unknown("percent")},
        {"table_ratio": unknown("percent")},
    ],
)
def test_unknown_language_or_layout_ratio_blocks_text_and_derived_metrics(
    override: dict[str, Any],
) -> None:
    result = profile(documents=documents_payload(**override))
    documents = result.documents
    assert documents is not None
    assert_known(documents.page_count.manual, 1000, 2000)
    assert_unknown(documents.text_characters.manual)
    assert_unknown(documents.chunk_count.manual)
    assert_unknown(documents.token_count.manual)
    assert_unknown(documents.text_storage_bytes.manual)
    assert_unknown(documents.total_storage_bytes.manual)
    assert_unknown(documents.monthly_incremental_chunks.manual)
    # Page count does not depend on language/ratio.
    assert documents.page_count.manual.value_status is ValueStatus.KNOWN


def test_language_conversion_differences_are_explicit() -> None:
    chinese = profile(documents=documents_payload(languages=["chinese"]))
    english = profile(documents=documents_payload(languages=["english"]))
    mixed = profile(documents=documents_payload(languages=["chinese_english_mixed"]))
    # 100–200 pages so English has 1800–3200 chars/page vs Chinese 350–700.
    en_docs = profile(documents=documents_payload(languages=["english"], page_range=rng(100, 200, "pages")))
    cn_docs = profile(documents=documents_payload(languages=["chinese"], page_range=rng(100, 200, "pages")))
    assert_known(cn_docs.documents.text_characters.manual, 100 * 350, 200 * 700)
    assert_known(en_docs.documents.text_characters.manual, 100 * 1800, 200 * 3200)
    assert bounds(en_docs.documents.text_characters.manual)[0] > bounds(cn_docs.documents.text_characters.manual)[0]
    # Mixed / Chinese+English list resolve to the mixed conversion parameters.
    assert_known(chinese.documents.text_characters.manual, 350_000, 1_400_000)
    assert_known(
        mixed.documents.text_characters.manual,
        1000 * 800,
        2000 * 1800,
    )
    bilingual = profile(documents=documents_payload(languages=["chinese", "english"]))
    assert_known(bilingual.documents.text_characters.manual, 1000 * 800, 2000 * 1800)
    # Token/char and byte/char also differ per language.
    assert_known(chinese.documents.token_count.manual, 350_000 * 0.6, 1_400_000 * 1.0)
    assert_known(en_docs.documents.token_count.manual, 100 * 1800 * 0.2, 200 * 3200 * 0.35)


def test_scan_and_complex_layout_ratios_reduce_text_yield() -> None:
    result = profile(
        documents=documents_payload(
            page_range=rng(1000, 2000, "pages"),
            scan_ratio=rng(50, 100, "percent"),
            table_ratio=rng(0, 0, "percent"),
        )
    )
    documents = result.documents
    # Text factor: lower = (1-1.0)+1.0*0.5 = 0.5; upper = (1-0.5)+0.5*1.0 = 1.0.
    assert_known(documents.text_characters.manual, 1000 * 350 * 0.5, 2000 * 700 * 1.0)
    assert_known(documents.chunk_count.manual, (1000 * 350 * 0.5) / 1200, (2000 * 700) / 600)

    layout = profile(
        documents=documents_payload(
            page_range=rng(1000, 2000, "pages"),
            table_ratio=rng(50, 50, "percent"),
        )
    )
    # Table factor: lower = (1-0.5)+0.5*0.7 = 0.85; upper = (1-0.5)+0.5*1.0 = 1.0.
    assert_known(layout.documents.text_characters.manual, 1000 * 350 * 0.85, 2000 * 700 * 1.0)


def test_document_scale_zero_values_are_known_zero() -> None:
    zero_pages = profile(documents=documents_payload(page_range=rng(0, 0, "pages")))
    documents = zero_pages.documents
    assert documents is not None
    assert_known(documents.page_count.manual, 0, 0)
    assert_known(documents.text_characters.manual, 0, 0)
    assert_known(documents.chunk_count.manual, 0, 0)
    assert_known(documents.total_storage_bytes.manual, 0, 0)
    assert_known(documents.monthly_incremental_chunks.manual, 0, 0)


def test_document_conversion_params_override_is_applied_and_versioned() -> None:
    params = DocumentConversionParams(
        version="doc-test",
        chinese=DEFAULT_DOCUMENT_CONVERSION_PARAMS.chinese.__class__(
            chars_per_page=(1000.0, 1000.0),
            tokens_per_char=(1.0, 1.0),
            bytes_per_char=(1.0, 1.0),
        ),
        scan_text_factor=(1.0, 1.0),
        complex_layout_text_factor=(1.0, 1.0),
        chars_per_chunk=(1000.0, 1000.0),
        vector_dimension=(100.0, 100.0),
        vector_bytes_per_dimension=4.0,
        index_overhead_ratio=(0.0, 0.0),
        metadata_bytes_per_chunk=(10.0, 10.0),
        bytes_per_page=(30000.0, 400000.0),
        pages_per_file=(1.0, 30.0),
    )
    result = profile(document_conversion_params=params)
    documents = result.documents
    assert documents is not None
    assert_known(documents.text_characters.manual, 1_000_000, 2_000_000)
    assert_known(documents.chunk_count.manual, 1000, 2000)
    assert_known(documents.token_count.manual, 1_000_000, 2_000_000)
    assert_known(documents.vector_raw_storage_bytes.manual, 1000 * 100 * 4, 2000 * 100 * 4)
    assert_known(documents.index_storage_bytes.manual, 0, 0)
    assert_known(documents.metadata_storage_bytes.manual, 10_000, 20_000)
    assert any("doc-test" in a for a in documents.text_characters.manual.assumptions)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"chars_per_chunk": (0.0, 100.0)},
        {"chars_per_chunk": (1200.0, 600.0)},
        {"scan_text_factor": (-0.1, 1.0)},
        {"scan_text_factor": (0.5, 1.5)},
        {"vector_dimension": (0.0, 100.0)},
        {"index_overhead_ratio": (0.6, 0.2)},
        {"vector_bytes_per_dimension": -4.0},
        {"bytes_per_page": (0.0, 100.0)},
        {"chinese": DEFAULT_DOCUMENT_CONVERSION_PARAMS.chinese.__class__(
            chars_per_page=(700.0, 350.0),
            tokens_per_char=(0.6, 1.0),
            bytes_per_char=(2.5, 3.0),
        )},
    ],
)
def test_invalid_document_conversion_params_are_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(document_conversion_params=DocumentConversionParams(**kwargs))


# ---------------------------------------------------------------------------
# Documents: update / incremental index
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("frequency", "updates_per_month"),
    [
        ("static", 0.0),
        ("monthly", 1.0),
        ("weekly", CALENDAR_DAYS_PER_MONTH / 7),
        ("daily", CALENDAR_DAYS_PER_MONTH),
        ("hourly", CALENDAR_DAYS_PER_MONTH * 24),
    ],
)
def test_incremental_index_scale_by_update_frequency(frequency: str, updates_per_month: float) -> None:
    result = profile(documents=documents_payload(update_frequency=frequency))
    documents = result.documents
    chunks_low = 350_000 / 1200
    chunks_high = 1_400_000 / 600
    # update_scale = 10%–20%.
    assert_known(documents.incremental_chunks_per_update.manual, chunks_low * 0.1, chunks_high * 0.2)
    assert_known(
        documents.monthly_incremental_chunks.manual,
        chunks_low * 0.1 * updates_per_month,
        chunks_high * 0.2 * updates_per_month,
    )
    assert_known(
        documents.monthly_incremental_tokens.manual,
        350_000 * 0.6 * 0.1 * updates_per_month,
        1_400_000 * 1.0 * 0.2 * updates_per_month,
    )
    total_low = 2_099_533.3333333335
    total_high = 31_916_266.666666668
    assert_known(
        documents.monthly_incremental_storage_bytes.manual,
        total_low * 0.1 * updates_per_month,
        total_high * 0.2 * updates_per_month,
    )


@pytest.mark.parametrize("frequency", ["near_realtime", "mixed", "unknown"])
def test_unknown_or_mixed_update_frequency_returns_unknown_monthly_increment(frequency: str) -> None:
    result = profile(documents=documents_payload(update_frequency=frequency))
    documents = result.documents
    assert documents is not None
    assert_known(documents.incremental_chunks_per_update.manual, (350_000 / 1200) * 0.1, (1_400_000 / 600) * 0.2)
    assert_unknown(documents.monthly_incremental_chunks.manual)
    assert_unknown(documents.monthly_incremental_tokens.manual)
    assert_unknown(documents.monthly_incremental_storage_bytes.manual)
    assert documents.monthly_incremental_chunks.manual.assumptions


def test_update_scale_controls_increment_and_zero_scale_is_known_zero() -> None:
    zero = profile(documents=documents_payload(update_scale=rng(0, 0, "percent")))
    documents = zero.documents
    assert documents is not None
    assert_known(documents.incremental_chunks_per_update.manual, 0, 0)
    assert_known(documents.monthly_incremental_chunks.manual, 0, 0)
    assert_known(documents.monthly_incremental_tokens.manual, 0, 0)
    assert_known(documents.monthly_incremental_storage_bytes.manual, 0, 0)

    unknown_scale = profile(documents=documents_payload(update_scale=unknown("percent")))
    assert_unknown(unknown_scale.documents.incremental_chunks_per_update.manual)
    assert_unknown(unknown_scale.documents.monthly_incremental_chunks.manual)


# ---------------------------------------------------------------------------
# Document sampling: kept separate from manual estimates
# ---------------------------------------------------------------------------
def test_sampling_extrapolation_is_stored_separately_and_never_replaces_manual() -> None:
    result = profile(
        documents=documents_payload(page_range=rng(1000, 2000, "pages")),
        document_sampling=sampling_payload(),
        snapshot_id="snap-sampling",
        trace_id="trace-sampling",
    )
    documents = result.documents
    assert documents is not None

    # Manual values unchanged (still the full-manual Chinese-page calculation).
    assert_known(documents.text_characters.manual, 350_000, 1_400_000)
    assert_known(documents.chunk_count.manual, 350_000 / 1200, 1_400_000 / 600)

    # Sample extrapolation: full pages x sample per-page rates.
    sample = documents.text_characters.sample_extrapolated
    assert sample is not None
    assert_known(sample, 1000 * 100, 2000 * 100)
    assert sample.source is EstimateSource.DOCUMENT_SAMPLING
    sample_chunks = documents.chunk_count.sample_extrapolated
    assert sample_chunks is not None
    assert_known(sample_chunks, 1000 * 2, 2000 * 2)
    sample_tokens = documents.token_count.sample_extrapolated
    assert sample_tokens is not None
    assert_known(sample_tokens, 1000 * 150, 2000 * 150)
    sample_vector = documents.vector_raw_storage_bytes.sample_extrapolated
    assert sample_vector is not None
    assert_known(sample_vector, 2000 * 768 * 4, 4000 * 1536 * 4)
    sample_total = documents.total_storage_bytes.sample_extrapolated
    assert sample_total is not None
    assert_known(
        sample_total,
        100_000 * 2.5 + 2000 * 768 * 4 + 2000 * 512 + 2000 * 768 * 4 * 0.2,
        200_000 * 3.0 + 4000 * 1536 * 4 + 4000 * 2048 + 4000 * 1536 * 4 * 0.6,
    )
    # Confidence: coverage 0.5 >= 0.3 and sampled_pages 100 >= 30 -> medium.
    assert sample.confidence is Confidence.MEDIUM
    joined = " ".join(sample.assumptions)
    assert "50.00%" in joined
    assert "不替代全量手工估算" in joined
    assert "覆盖" in joined or "coverage" in joined
    # Coverage and assumptions are preserved in the summary.
    summary = documents.sampling
    assert summary is not None
    assert summary.coverage == pytest.approx(0.5)
    assert summary.sampled_files == 10
    assert summary.sampled_pages == 100
    assert summary.sampled_text_chars == 10000
    assert summary.sampled_chunks == 200
    assert summary.sampled_tokens == 15000
    assert summary.sample_selection == "stratified by department"
    # Sample estimates are not in the manual fields.
    assert documents.text_characters.manual.value_range is not None
    assert bounds(documents.text_characters.manual) != bounds(sample)
    # Snapshot/trace propagate to sample estimates too.
    assert sample.snapshot_id == "snap-sampling"
    assert sample.trace_id == "trace-sampling"


def test_sampling_failure_counts_never_default_to_zero() -> None:
    no_sampling = profile()
    no_sampling_docs = no_sampling.documents
    assert no_sampling_docs is not None
    assert no_sampling_docs.sampling is None

    sampling = sampling_payload(
        encrypted_files=2,
        corrupt_files=0,
        failed_files=None,
        unknown_format_files=None,
        coverage=0.2,
    )
    sampled = profile(document_sampling=sampling)
    documents = sampled.documents
    assert documents is not None and documents.sampling is not None
    failures = documents.sampling.failures
    assert_known(failures.encrypted_files, 2, 2)
    assert_known(failures.corrupt_files, 0, 0)
    assert_unknown(failures.failed_files)
    assert_unknown(failures.unknown_format_files)
    assert failures.failed_files.source is EstimateSource.DOCUMENT_SAMPLING
    assert any("encrypted_files=2" in w for w in sampled.warnings)
    assert any("0.20%" in w or "20.00%" in w for w in sampled.warnings)


def test_sampling_zero_pages_and_inconsistent_chunks_do_not_divide_by_zero() -> None:
    zero_pages = profile(
        document_sampling=sampling_payload(sampled_pages=0, sampled_text_chars=0, sampled_chunks=0, sampled_tokens=0)
    )
    docs = zero_pages.documents
    assert docs is not None and docs.sampling is not None
    assert_unknown(docs.text_characters.sample_extrapolated)
    assert_unknown(docs.chunk_count.sample_extrapolated)
    assert_unknown(docs.token_count.sample_extrapolated)
    assert_unknown(docs.vector_raw_storage_bytes.sample_extrapolated)
    assert_unknown(docs.total_storage_bytes.sample_extrapolated)

    inconsistent = profile(
        document_sampling=sampling_payload(sampled_chunks=0, sampled_text_chars=10000)
    )
    docs = inconsistent.documents
    assert docs is not None
    assert_unknown(docs.chunk_count.sample_extrapolated)


def test_sampling_missing_optional_counts_stays_unknown() -> None:
    sampling = sampling_payload(sampled_chunks=None, sampled_tokens=None, sampled_text_chars=10000)
    result = profile(document_sampling=sampling)
    docs = result.documents
    assert docs is not None
    assert docs.chunk_count.sample_extrapolated is not None
    assert_unknown(docs.chunk_count.sample_extrapolated)
    tokens_sample = docs.token_count.sample_extrapolated
    assert tokens_sample is not None
    # Token fallback: full pages x (sampled_text/sampled_pages) x chinese tokens/char.
    assert_known(tokens_sample, 1000 * 100 * 0.6, 2000 * 100 * 1.0)
    assert docs.sampling is not None
    assert docs.sampling.sampled_chunks is None
    assert docs.sampling.sampled_tokens is None


def test_sampling_without_document_page_count_cannot_extrapolate() -> None:
    result = profile(documents=documents_payload(basis="unknown"), document_sampling=sampling_payload())
    docs = result.documents
    assert docs is not None and docs.sampling is not None
    assert_unknown(docs.text_characters.sample_extrapolated)
    assert_unknown(docs.chunk_count.sample_extrapolated)
    assert_unknown(docs.token_count.sample_extrapolated)
    assert docs.sampling is not None


# ---------------------------------------------------------------------------
# Input validation: reject negative / NaN / inverted / invalid enum/time
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "mutation",
    [
        {"daily_active_users": rng(-1, 100, "people")},
        {"daily_active_users": rng(200, 100, "people")},
        {"daily_active_users": rng(float("nan"), 100, "people")},
        {"daily_active_users": rng(0, float("inf"), "people")},
        {"questions_per_user_per_day": rng(-1, 2, "questions_per_person_per_day")},
        {"questions_per_user_per_day": rng(5, 2, "questions_per_person_per_day")},
        {"acceptable_wait_time": rng(0, 5, "seconds")},
        {"acceptable_wait_time": rng(5, 2, "seconds")},
        {"fixed_periods": []},
        {"fixed_periods": [{"start": "25:00", "end": "26:00"}]},
        {"fixed_periods": [{"start": "09:60", "end": "18:00"}]},
        {"fixed_periods": [{"start": "09:00", "end": "09:00"}]},
        {"request_concentration": "not-a-concentration"},
        {"latency_metric": "p99"},
        {"answer_length": "unknown-enum"},
        {"has_access_logs": "maybe"},
        {"working_days": "weekends-only"},
    ],
)
def test_invalid_workload_payloads_are_rejected(mutation: dict[str, Any]) -> None:
    payload = workload_payload(**mutation)
    with pytest.raises(ValidationError):
        profile(workload=payload)


@pytest.mark.parametrize(
    "mutation",
    [
        {"page_count_range": rng(-100, 100, "pages")},
        {"page_count_range": rng(2000, 1000, "pages")},
        {"page_count_range": rng(float("nan"), 100, "pages")},
        {"scan_ratio": rng(-1, 10, "percent")},
        {"scan_ratio": rng(90, 10, "percent")},
        {"scan_ratio": rng(0, 101, "percent")},
        {"table_ratio": rng(101, 101, "percent")},
        {"update_scale": rng(-1, 10, "percent")},
        {"update_scale": rng(50, 10, "percent")},
        {"update_frequency": "every_decade"},
        {"languages": ["klingon"]},
        {"scale_basis": "documents_count"},
    ],
)
def test_invalid_document_payloads_are_rejected(mutation: dict[str, Any]) -> None:
    payload = documents_payload(**mutation)
    with pytest.raises(ValidationError):
        profile(documents=payload)


def test_document_basis_mismatch_and_missing_range_are_rejected() -> None:
    with pytest.raises(ValidationError):
        profile(documents=documents_payload(basis="unknown", file_count_range=rng(1, 2, "files")))
    no_page = documents_payload(basis="page_count")
    del no_page["page_count_range"]
    with pytest.raises(ValidationError):
        profile(documents=no_page)
    no_files = documents_payload(basis="file_count")
    del no_files["file_count_range"]
    with pytest.raises(ValidationError):
        profile(documents=no_files)
    no_size = documents_payload(basis="total_size")
    del no_size["document_total_size"]
    with pytest.raises(ValidationError):
        profile(documents=no_size)
    with pytest.raises(ValidationError):
        profile(documents=documents_payload(page_range=rng(1, 10000000000000000, "pages")))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"window_end": "2026-01-04T00:00:00Z"},
        {"observed_peak_requests": -1},
        {"observed_peak_window_seconds": 0},
        {"observed_peak_window_seconds": -60},
        {"coverage": 0},
        {"coverage": 1.01},
        {"total_requests": -1},
        {"total_requests": 50},
        {"observed_peak_requests": 10**12, "observed_peak_window_seconds": 1},
    ],
)
def test_invalid_access_log_stats_are_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        profile(workload=workload_payload(has_access_logs=True), access_log_stats=logs_payload(**kwargs))


def test_access_log_peak_window_larger_than_log_span_is_rejected() -> None:
    with pytest.raises(ValidationError):
        profile(
            workload=workload_payload(has_access_logs=True),
            access_log_stats=logs_payload(
                window_start="2026-01-05T00:00:00Z",
                window_end="2026-01-05T00:00:30Z",
                observed_peak_window_seconds=60,
            ),
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sampled_files": -1},
        {"sampled_pages": -1},
        {"sampled_text_chars": -1},
        {"coverage": 0},
        {"coverage": 1.01},
        {"sampled_chunks": -1},
        {"sampled_tokens": -1},
        {"encrypted_files": -1},
        {"corrupt_files": -1},
        {"failed_files": -1},
        {"unknown_format_files": -1},
    ],
)
def test_invalid_document_sampling_stats_are_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        profile(document_sampling=sampling_payload(**kwargs))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"queue_wait_p95_seconds": (2, 1)},
        {"queue_wait_p95_seconds": (-1, 2)},
        {"queue_wait_p95_seconds": (float("nan"), 2)},
        {"queue_wait_p95_seconds": (1, float("inf"))},
    ],
)
def test_invalid_queue_wait_pairs_are_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(WorkloadProfilingError):
        profile(**kwargs)


# ---------------------------------------------------------------------------
# Metadata, provenance, determinism and serialisability
# ---------------------------------------------------------------------------
def test_metadata_provenance_and_snapshot_trace_propagation() -> None:
    result = profile(
        snapshot_id="snap-001",
        trace_id="trace-abc",
        access_log_stats=logs_payload(),
        workload=workload_payload(has_access_logs=True),
        document_sampling=sampling_payload(),
    )
    assert result.snapshot_id == "snap-001"
    assert result.trace_id == "trace-abc"
    assert result.schema_version == "1.0.0"
    assert result.formula_registry_version == "1.0.0"
    estimates = walk_estimates(result)
    assert len(estimates) > 30
    for estimate in estimates:
        assert estimate.snapshot_id == "snap-001", estimate.metric
        assert estimate.trace_id == "trace-abc", estimate.metric
        assert estimate.formula_id
        assert estimate.formula_version
        assert estimate.unit
        assert estimate.confidence in tuple(Confidence)
        assert estimate.source in tuple(EstimateSource)
        assert estimate.input_fields, estimate.metric
        assert estimate.assumptions, estimate.metric
    # Every estimate has an explicit known range or an unknown status, never a
    # fabricated "extremely large upper bound" for unknown inputs.
    for estimate in estimates:
        if estimate.value_status is ValueStatus.UNKNOWN:
            assert estimate.value_range is None
        else:
            assert estimate.value_range is not None
            if estimate.value_range.upper is not None:
                assert estimate.value_range.upper < 1e18
    # Access-log source is distinguishable from manual/model inputs.
    sources = {estimate.source for estimate in estimates}
    assert EstimateSource.ACCESS_LOG in sources
    assert EstimateSource.DOCUMENT_SAMPLING in sources
    assert EstimateSource.MANUAL in sources
    assert EstimateSource.DERIVED in sources
    assert EstimateSource.ASSUMPTION in sources


def test_result_is_json_serialisable_and_deterministic() -> None:
    kwargs = {
        "snapshot_id": "snap-det",
        "trace_id": "trace-det",
        "access_log_stats": logs_payload(),
        "document_sampling": sampling_payload(),
    }
    workload = workload_payload(has_access_logs=True)
    documents = documents_payload()
    first = profile_workload(workload, documents, **kwargs)
    second = profile_workload(workload, documents, **kwargs)
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    payload = first.model_dump(mode="json")
    encoded = json.dumps(payload, allow_nan=False, sort_keys=True)
    assert "NaN" not in encoded
    assert "Infinity" not in encoded
    # JSON round-trip preserves the result structure.
    decoded = json.loads(encoded)
    assert decoded["snapshot_id"] == "snap-det"
    assert decoded["request_volume"]["daily_requests"]["value_status"] == "known"


def test_input_field_refs_record_values_status_and_source() -> None:
    result = profile(
        workload=workload_payload(
            daily_active_users=unknown("people"),
            request_concentration="moderate",
        )
    )
    daily = result.request_volume.daily_requests
    by_path = {ref.field_path: ref for ref in daily.input_fields}
    assert by_path["workload.daily_active_users"].value_status is ValueStatus.UNKNOWN
    assert by_path["workload.daily_active_users"].value is None
    assert by_path["workload.questions_per_user_per_day"].value_status is ValueStatus.KNOWN
    assert by_path["workload.questions_per_user_per_day"].source is EstimateSource.MANUAL
    # Peak factor records its table version and assumption source.
    factor_inputs = {ref.field_path: ref for ref in result.request_volume.peak_factor.input_fields}
    assert factor_inputs["workload.request_concentration"].value == "moderate"
    assert factor_inputs["params.peak_factor_table.version"].source is EstimateSource.ASSUMPTION
    assert factor_inputs["params.peak_factor_table.version"].value == DEFAULT_PEAK_FACTOR_TABLE.version


def test_input_mappings_are_validated_through_existing_schemas() -> None:
    with pytest.raises(ValidationError):
        profile_workload({"daily_active_users": "not-a-range"})
    with pytest.raises(ValidationError):
        profile_workload(workload_payload(), {"scale_basis": "page_count"})
