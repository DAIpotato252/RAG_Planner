"""Unit tests for the phase-6 deterministic cost engine.

All prices come from the TEST-ONLY fixture catalogs under
``tests/fixtures/stage6/test_only_catalogs`` and are hand-calculated below.
No production price is fabricated or written into the official catalogs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.catalogs import CatalogTaxInclusion, PricingCostType
from app.schemas.common import CurrencySpec, MoneyRange, Quantity, ValueStatus
from app.schemas.costing import FormulaRegistry, SnapshotOrigin, default_formula_registry
from app.schemas.recommendation import (
    CostCategory,
    CostEstimate,
    CostStatus,
    CostUnitTaskBasis,
    ExchangeRateReference,
    ExchangeRateValue,
    TaxInclusion,
)
from app.services.catalog_loader import build_catalog_snapshot
from app.services.cost_engine import (
    BudgetAssessment,
    BudgetStatus,
    BYTES_PER_GB,
    CostBudget,
    CostCompleteness,
    CostEngineError,
    CostLineKind,
    CostLineOrigin,
    CostLineRequest,
    CostQuantity,
    CostRequest,
    calculate_cost,
    cost_quantity_from_derived,
    cost_storage_quantity_from_derived,
)

FIXTURE_ROOT = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "stage6"
    / "test_only_catalogs"
)
CREATED_AT = "2026-12-16T00:00:00Z"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def catalog_snapshot():
    return build_catalog_snapshot(
        FIXTURE_ROOT,
        snapshot_id="catalog-snapshot-test-only",
        created_at=CREATED_AT,
        trace_id="trace-test-only",
    )


def _q(lower: float, upper: float, unit: str) -> CostQuantity:
    return CostQuantity.known(lower, upper, unit=unit)


def _line(
    line_id: str,
    pricing_item_id: str,
    *,
    quantity: CostQuantity,
    origin: CostLineOrigin = CostLineOrigin.CLOUD_OR_API,
    category: CostCategory = CostCategory.GENERATION_INFERENCE,
    kind: CostLineKind = CostLineKind.CATALOG_PRICE,
    hardware_item_id: str | None = None,
    hours_per_year: float | None = None,
    useful_life_years: float | None = None,
    required: bool = True,
) -> CostLineRequest:
    return CostLineRequest(
        line_id=line_id,
        label=f"test line {line_id}",
        category=category,
        origin=origin,
        kind=kind,
        pricing_item_id=pricing_item_id,
        hardware_item_id=hardware_item_id,
        quantity=quantity,
        hours_per_year=hours_per_year,
        useful_life_years=useful_life_years,
        required=required,
    )


def _request(*lines: CostLineRequest, **overrides) -> CostRequest:
    payload = dict(
        currency=CurrencySpec(code="CNY"),
        region="test-only",
        lines=list(lines),
        created_at=CREATED_AT,
        trace_id="trace-cost-test",
        origin=SnapshotOrigin.TEST_ONLY,
    )
    payload.update(overrides)
    return CostRequest(**payload)


def _rate(
    rate_id: str,
    base: str,
    quote: str,
    rate: float | None,
    *,
    known: bool = True,
    effective_date: str | None = "2026-12-16",
    source: str | None = "https://example.invalid/test-only/fx/rate",
) -> ExchangeRateReference:
    return ExchangeRateReference(
        exchange_rate_id=rate_id,
        base_currency=CurrencySpec(code=base),
        quote_currency=CurrencySpec(code=quote),
        rate=(
            ExchangeRateValue(value_status=ValueStatus.KNOWN, rate=rate)
            if known
            else ExchangeRateValue(value_status=ValueStatus.UNKNOWN, rate=None)
        ),
        effective_date=effective_date,
        source=source,
    )


def _known_bounds(money: MoneyRange) -> tuple[float, float]:
    assert money.value_status is ValueStatus.KNOWN
    assert money.lower is not None and money.upper is not None
    return money.lower, money.upper


def _assert_unknown(money: MoneyRange) -> None:
    assert money.value_status is ValueStatus.UNKNOWN
    assert money.lower is None and money.upper is None


def _unit_task_basis(tasks_per_month: float | None) -> CostUnitTaskBasis:
    if tasks_per_month is None:
        quantity = Quantity(
            value_status=ValueStatus.UNKNOWN, value=None, unit="successful_tasks_per_month"
        )
    else:
        quantity = Quantity(
            value_status=ValueStatus.KNOWN,
            value=tasks_per_month,
            unit="successful_tasks_per_month",
        )
    return CostUnitTaskBasis(
        definition="one successful processed task",
        successful_tasks_per_month=quantity,
    )


# ---------------------------------------------------------------------------
# 1. Catalog metadata and snapshot pinning
# ---------------------------------------------------------------------------
def test_catalog_reads_phase6_price_metadata(catalog_snapshot):
    items = {item.id: item for item in catalog_snapshot.catalogs.pricing.items}
    gpu = items["stage6-test-gpu-purchase"]
    assert gpu.cost_type is PricingCostType.ONE_TIME_HARDWARE
    assert gpu.price_kind.value == "purchase"
    assert gpu.tax_inclusion is CatalogTaxInclusion.EXCLUDED
    assert str(gpu.published_date) == "2026-12-01"
    assert str(gpu.retrieved_date) == "2026-12-15"
    assert gpu.version == "1.0.0"
    assert gpu.region == "test-only"
    assert gpu.currency == "CNY"
    assert gpu.price_unit == "per_unit"
    assert gpu.source_url.startswith("https://example.invalid/test-only/")
    assert gpu.effective_date is not None

    network = items["stage6-test-cloud-network-gb"]
    assert network.currency == "USD"
    assert network.price_unit == "per_gb"
    assert network.tax_inclusion is CatalogTaxInclusion.EXCLUDED
    # Pre-existing rows without phase-6 metadata stay optional (None).
    legacy = items["stage6-test-llm-tokens"]
    assert legacy.cost_type is None
    assert legacy.tax_inclusion is None


def test_unknown_price_item_keeps_unknown_bounds_in_snapshot(catalog_snapshot):
    items = {item.id: item for item in catalog_snapshot.catalogs.pricing.items}
    unknown = items["stage6-test-unknown-price"]
    assert unknown.price.status is ValueStatus.UNKNOWN
    assert unknown.price.lower is None and unknown.price.upper is None


# ---------------------------------------------------------------------------
# 2. One-time, monthly, annual hand calculations
# ---------------------------------------------------------------------------
def test_one_time_hardware_purchase(catalog_snapshot):
    line = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 2, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(line), catalog_snapshot)

    assert _known_bounds(result.estimate.one_time.amount) == (8000.0, 24000.0)
    # Monthly has no lines: structural zero (documented by a note).
    assert _known_bounds(result.estimate.monthly.amount) == (0.0, 0.0)
    assert _known_bounds(result.annual) == (8000.0, 24000.0)
    assert _known_bounds(result.estimate.annual) == (8000.0, 24000.0)
    assert result.estimate.status is CostStatus.ESTIMATED
    assert result.completeness is CostCompleteness.COMPLETE
    assert result.missing_items == []
    assert result.estimate.currency.code.value == "CNY"

    line_result = result.lines[0]
    assert line_result.period == "one_time"
    assert line_result.is_unknown is False
    assert _known_bounds(line_result.amount) == (8000.0, 24000.0)
    assert line_result.tax_inclusion is TaxInclusion.EXCLUDED
    assert line_result.sources == [
        "https://example.invalid/test-only/pricing/gpu-purchase"
    ]
    assert "8000" in line_result.basis and "12000" in line_result.basis

    # Only the used item is pinned; formula and catalog versions are recorded.
    content = result.snapshot.content
    assert [item.id for item in content.pricing_items] == [
        "stage6-test-gpu-purchase"
    ]
    assert content.pricing_items[0].version == "1.0.0"
    assert content.pricing_items[0].cost_type is PricingCostType.ONE_TIME_HARDWARE
    assert content.hardware_items == ()
    assert content.pricing_catalog_version == "9.9.9-test"
    assert content.hardware_catalog_version == "9.9.9-test"
    assert content.catalog_snapshot_id == "catalog-snapshot-test-only"
    assert content.catalog_content_digest is not None
    assert "annual_cost_aggregation" in {
        ref.formula_id for ref in content.formulas
    }
    assert result.snapshot.source_versions["cost_snapshot_schema"] == "1.0.0"
    assert result.snapshot.origin is SnapshotOrigin.TEST_ONLY


def test_one_time_construction_service(catalog_snapshot):
    line = _line(
        "construction",
        "stage6-test-construction-service",
        quantity=_q(1, 1, "project"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.OTHER,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert _known_bounds(result.estimate.one_time.amount) == (5000.0, 8000.0)
    assert _known_bounds(result.annual) == (5000.0, 8000.0)
    assert result.estimate.tax_inclusion is TaxInclusion.INCLUDED


def test_monthly_cloud_storage_annual_is_one_time_plus_12_months(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(line), catalog_snapshot)

    assert _known_bounds(result.estimate.one_time.amount) == (0.0, 0.0)
    assert _known_bounds(result.estimate.monthly.amount) == (20.0, 80.0)
    # annual = one_time + monthly * 12 = 0 + 20..80 * 12 = 240..960
    assert _known_bounds(result.annual) == (240.0, 960.0)
    assert _known_bounds(result.estimate.annual) == (240.0, 960.0)
    assert result.lines[0].period == "monthly"
    assert any("annual = one_time + monthly * 12" in note for note in result.notes)


def test_unknown_quantity_required_makes_period_unknown(catalog_snapshot):
    line = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=CostQuantity.unknown(unit="units", basis="hardware count not decided"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    _assert_unknown(result.estimate.one_time.amount)
    assert _known_bounds(result.estimate.monthly.amount) == (0.0, 0.0)
    _assert_unknown(result.annual)
    assert result.completeness is CostCompleteness.PARTIAL
    assert result.lines[0].is_unknown is True
    assert "quantity is unknown" in result.lines[0].reason
    assert any(
        item.line_id == "gpu-purchase" and item.required is True
        for item in result.missing_items
    )


# ---------------------------------------------------------------------------
# 3. Currency conversion: direct, inverse, missing/unknown rate
# ---------------------------------------------------------------------------
def test_direct_currency_conversion_records_process(catalog_snapshot):
    line = _line(
        "egress",
        "stage6-test-cloud-network-gb",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.NETWORK,
    )
    rate = _rate("fx-usd-cny-test", "USD", "CNY", 7.0)
    result = calculate_cost(
        _request(line, exchange_rates=[rate]), catalog_snapshot
    )
    # 0.05..0.10 USD/GB * 100..200 GB = 5..20 USD; * 7.0 = 35..140 CNY
    assert _known_bounds(result.estimate.monthly.amount) == (35.0, 140.0)
    assert _known_bounds(result.annual) == (420.0, 1680.0)

    assert len(result.conversions) == 1
    step = result.conversions[0]
    assert step.exchange_rate_id == "fx-usd-cny-test"
    assert step.direction == "direct"
    assert step.rate == 7.0
    assert step.base_currency.code.value == "USD"
    assert step.quote_currency.code.value == "CNY"
    assert step.effective_date == "2026-12-16"
    assert step.source == "https://example.invalid/test-only/fx/rate"
    assert step.rate == 7.0

    line_result = result.lines[0]
    assert line_result.conversion is not None
    assert line_result.conversion.direction == "direct"
    assert _known_bounds(line_result.amount) == (35.0, 140.0)

    assert result.estimate.exchange_rate is not None
    assert result.estimate.exchange_rate.exchange_rate_id == "fx-usd-cny-test"
    assert result.estimate.exchange_rate.rate.rate == 7.0

    content = result.snapshot.content
    assert [r.exchange_rate_id for r in content.exchange_rates] == [
        "fx-usd-cny-test"
    ]
    assert content.exchange_rates[0].rate.rate == 7.0
    assert content.exchange_rates[0].effective_date == "2026-12-16"
    assert content.exchange_rates[0].source == "https://example.invalid/test-only/fx/rate"
    assert "currency_conversion" in {ref.formula_id for ref in content.formulas}
    assert any(
        "Currency conversions are pinned" in note and "USD->CNY" in note
        for note in result.notes
    )


def test_inverse_currency_conversion_uses_reciprocal(catalog_snapshot):
    line = _line(
        "gpu-hours",
        "stage6-test-gpu-hour",
        quantity=_q(10, 20, "hours"),
        category=CostCategory.RETRIEVAL_RERANK_COMPUTE,
    )
    # Quote is CNY per USD: 0.125 CNY per USD => 1 USD = 8 CNY (inverse).
    rate = _rate("fx-cny-usd-test", "CNY", "USD", 0.125)
    result = calculate_cost(
        _request(line, exchange_rates=[rate]), catalog_snapshot
    )
    # 0.5..1.0 USD/h * 10..20 h = 5..20 USD; inverse * 8 = 40..160 CNY
    assert _known_bounds(result.estimate.monthly.amount) == (40.0, 160.0)
    assert result.conversions[0].direction == "inverse"
    assert result.conversions[0].rate == 0.125
    assert result.lines[0].conversion is not None
    assert result.lines[0].conversion.direction == "inverse"


def test_missing_exchange_rate_keeps_amount_unknown(catalog_snapshot):
    line = _line(
        "egress",
        "stage6-test-cloud-network-gb",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.NETWORK,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert result.completeness is CostCompleteness.PARTIAL
    assert result.conversions == []
    assert result.estimate.exchange_rate is None
    assert result.lines[0].is_unknown is True
    assert "no pinned exchange rate converts USD to CNY" in result.lines[0].reason
    assert result.snapshot.content.exchange_rates == ()
    assert any(
        item.line_id == "egress" and item.required is True
        for item in result.missing_items
    )


def test_unknown_exchange_rate_reference_keeps_amount_unknown(catalog_snapshot):
    line = _line(
        "egress",
        "stage6-test-cloud-network-gb",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.NETWORK,
    )
    rate = _rate("fx-usd-cny-unknown", "USD", "CNY", None, known=False)
    result = calculate_cost(
        _request(line, exchange_rates=[rate]), catalog_snapshot
    )
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert "is unknown; amount stays unknown" in result.lines[0].reason
    # The unknown rate reference is still pinned for traceability.
    content = result.snapshot.content
    assert [r.exchange_rate_id for r in content.exchange_rates] == [
        "fx-usd-cny-unknown"
    ]
    assert content.exchange_rates[0].rate.value_status is ValueStatus.UNKNOWN
    assert result.estimate.exchange_rate is not None
    assert result.estimate.exchange_rate.exchange_rate_id == "fx-usd-cny-unknown"


# ---------------------------------------------------------------------------
# 4. Unknown price / missing item / optional lines never become zero
# ---------------------------------------------------------------------------
def test_unknown_price_is_never_zero(catalog_snapshot):
    line = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
        category=CostCategory.GENERATION_INFERENCE,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert result.completeness is CostCompleteness.PARTIAL
    assert result.estimate.status is CostStatus.ESTIMATED
    line_result = result.lines[0]
    assert line_result.is_unknown is True
    _assert_unknown(line_result.amount)
    assert "unknown (never treated as 0)" in line_result.reason
    cost_item = result.estimate.cost_items[0]
    _assert_unknown(cost_item.amount)
    assert any(
        "unknown (never treated as 0)" in item.reason
        for item in result.missing_items
    )


def test_unknown_price_item_is_pinned_in_snapshot(catalog_snapshot):
    line = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1, 1, "tokens"),
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    content = result.snapshot.content
    assert [item.id for item in content.pricing_items] == [
        "stage6-test-unknown-price"
    ]
    item = content.pricing_items[0]
    assert item.price.status is ValueStatus.UNKNOWN
    assert item.price.lower is None and item.price.upper is None


def test_optional_unknown_line_is_excluded_and_listed(catalog_snapshot):
    required_line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    optional_line = _line(
        "optional-generation",
        "stage6-test-unknown-price",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
        required=False,
    )
    result = calculate_cost(
        _request(required_line, optional_line), catalog_snapshot
    )
    # Only the known required line contributes: 100..200 GB * 0.2..0.4 = 20..80
    assert _known_bounds(result.estimate.monthly.amount) == (20.0, 80.0)
    assert _known_bounds(result.annual) == (240.0, 960.0)
    assert result.completeness is CostCompleteness.PARTIAL
    assert result.estimate.status is CostStatus.ESTIMATED
    optional_missing = [
        item for item in result.missing_items if item.line_id == "optional-generation"
    ]
    assert len(optional_missing) == 1
    assert optional_missing[0].required is False
    assert any(
        "Optional unknown line 'optional-generation' excluded" in note
        for note in result.notes
    )
    optional_cost_item = next(
        item
        for item in result.estimate.cost_items
        if item.item_id == "optional-generation"
    )
    _assert_unknown(optional_cost_item.amount)


def test_required_unknown_monthly_keeps_one_time_known(catalog_snapshot):
    purchase = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    unknown_monthly = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1, 1, "tokens"),
    )
    result = calculate_cost(
        _request(purchase, unknown_monthly), catalog_snapshot
    )
    assert _known_bounds(result.estimate.one_time.amount) == (8000.0, 12000.0)
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert result.estimate.status is CostStatus.ESTIMATED
    assert result.completeness is CostCompleteness.PARTIAL
    # The known purchase line keeps its known amount in cost_items.
    purchase_item = next(
        item for item in result.estimate.cost_items if item.item_id == "gpu-purchase"
    )
    assert _known_bounds(purchase_item.amount) == (8000.0, 12000.0)


def test_all_periods_unknown_makes_estimate_unknown(catalog_snapshot):
    purchase = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=CostQuantity.unknown(unit="units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=CostQuantity.unknown(unit="gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(purchase, storage), catalog_snapshot)
    _assert_unknown(result.estimate.one_time.amount)
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert result.estimate.status is CostStatus.UNKNOWN
    assert result.completeness is CostCompleteness.UNKNOWN
    assert result.lines[0].is_unknown and result.lines[1].is_unknown
    # CostEstimate contract: status=unknown => every cost_item is unknown.
    assert len(result.estimate.cost_items) == 2
    for item in result.estimate.cost_items:
        _assert_unknown(item.amount)
    assert any(
        "both one_time and monthly periods" in note
        for note in result.estimate.notes
    ) or any("Both one_time and monthly periods" in note for note in result.notes)


def test_missing_catalog_item_keeps_both_periods_unknown(catalog_snapshot):
    line = _line(
        "missing-item",
        "does-not-exist",
        quantity=_q(1, 1, "tokens"),
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert result.lines[0].is_unknown is True
    assert "not found in catalog snapshot" in result.lines[0].reason
    _assert_unknown(result.estimate.one_time.amount)
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert result.estimate.status is CostStatus.UNKNOWN
    assert result.completeness is CostCompleteness.UNKNOWN
    assert result.estimate.cost_items[0].amount.value_status is ValueStatus.UNKNOWN
    assert any(
        item.line_id == "missing-item" and item.required is True
        for item in result.missing_items
    )


def test_missing_catalog_item_optional_does_not_force_unknown(catalog_snapshot):
    known = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    missing = _line(
        "missing-optional",
        "does-not-exist",
        quantity=_q(1, 1, "tokens"),
        required=False,
    )
    result = calculate_cost(_request(known, missing), catalog_snapshot)
    assert _known_bounds(result.estimate.monthly.amount) == (20.0, 40.0)
    assert result.completeness is CostCompleteness.PARTIAL


# ---------------------------------------------------------------------------
# 5. Local new purchase vs existing resource opportunity cost
# ---------------------------------------------------------------------------
def test_existing_resource_uses_opportunity_cost(catalog_snapshot):
    line = _line(
        "existing-gpu",
        "stage6-test-gpu-hour-opportunity",
        quantity=_q(10, 20, "hours"),
        origin=CostLineOrigin.LOCAL_EXISTING_RESOURCE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    # 0.8..1.2 CNY/h * 10..20 h = 8..24 CNY per month
    assert _known_bounds(result.estimate.one_time.amount) == (0.0, 0.0)
    assert _known_bounds(result.estimate.monthly.amount) == (8.0, 24.0)
    assert _known_bounds(result.annual) == (96.0, 288.0)
    assert result.lines[0].origin is CostLineOrigin.LOCAL_EXISTING_RESOURCE
    assert result.completeness is CostCompleteness.COMPLETE
    content_ids = [item.id for item in result.snapshot.content.pricing_items]
    assert content_ids == ["stage6-test-gpu-hour-opportunity"]


def test_existing_resource_rejects_purchase_price(catalog_snapshot):
    line = _line(
        "existing-gpu",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_EXISTING_RESOURCE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert result.lines[0].is_unknown is True
    assert "requires price_kind=opportunity_cost" in result.lines[0].reason
    _assert_unknown(result.estimate.one_time.amount)
    assert _known_bounds(result.estimate.monthly.amount) == (0.0, 0.0)


def test_new_purchase_rejects_opportunity_and_external_prices(catalog_snapshot):
    opportunity = _line(
        "gpu",
        "stage6-test-gpu-hour-opportunity",
        quantity=_q(10, 10, "hours"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(opportunity), catalog_snapshot)
    assert "is an opportunity cost" in result.lines[0].reason

    external = _line(
        "storage-as-local",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(external), catalog_snapshot)
    assert "is an external service price" in result.lines[0].reason
    _assert_unknown(result.estimate.monthly.amount)


def test_cloud_rejects_one_time_and_unclassified_purchase_prices(catalog_snapshot):
    purchase = _line(
        "gpu-as-cloud",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(purchase), catalog_snapshot)
    assert "cloud/API line requires price_kind=cloud_recurring or api_usage" in (
        result.lines[0].reason
    )

    construction = _line(
        "construction-as-cloud",
        "stage6-test-construction-service",
        quantity=_q(1, 1, "project"),
        category=CostCategory.OTHER,
    )
    result = calculate_cost(_request(construction), catalog_snapshot)
    assert "is purchase" in result.lines[0].reason


def test_opportunity_cost_rejected_as_cloud_price(catalog_snapshot):
    line = _line(
        "gpu-hour",
        "stage6-test-gpu-hour-opportunity",
        quantity=_q(10, 10, "hours"),
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert "is an opportunity cost" in result.lines[0].reason


# ---------------------------------------------------------------------------
# 6. Hardware depreciation and energy
# ---------------------------------------------------------------------------
def test_hardware_depreciation_monthly_and_annual(catalog_snapshot):
    line = _line(
        "depreciation",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
        kind=CostLineKind.HARDWARE_DEPRECIATION,
        hardware_item_id="stage6-test-gpu",
        useful_life_years=3,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    # 8000..12000 / 3 years = 2666.666667..4000 annual; / 12 = 222.222222..333.333333
    lower, upper = _known_bounds(result.estimate.monthly.amount)
    assert lower == pytest.approx(8000 / 3 / 12, abs=1e-6)
    assert upper == pytest.approx(12000 / 3 / 12, abs=1e-6)
    assert _known_bounds(result.estimate.one_time.amount) == (0.0, 0.0)
    assert _known_bounds(result.annual) == (
        pytest.approx(2666.666664, abs=1e-9),
        pytest.approx(3999.999996, abs=1e-9),
    )
    assert result.lines[0].period == "monthly"
    assert result.lines[0].formula_ref is not None
    assert result.lines[0].formula_ref.formula_id == "hardware_depreciation"
    content = result.snapshot.content
    assert "hardware_depreciation" in {ref.formula_id for ref in content.formulas}
    assert [item.id for item in content.hardware_items] == ["stage6-test-gpu"]
    assert any("Depreciation is an annualized accounting view" in note for note in result.notes)


def test_hardware_depreciation_unknown_life_is_not_fabricated(catalog_snapshot):
    line = _line(
        "depreciation",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
        kind=CostLineKind.HARDWARE_DEPRECIATION,
        hardware_item_id="stage6-test-gpu",
        useful_life_years=None,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert result.lines[0].is_unknown is True
    assert "useful_life_years is unknown" in result.lines[0].reason
    _assert_unknown(result.estimate.monthly.amount)
    _assert_unknown(result.annual)
    assert any(
        item.line_id == "depreciation" and item.period == "monthly"
        for item in result.missing_items
    )


def test_hardware_depreciation_requires_one_time_purchase_price(catalog_snapshot):
    line = _line(
        "depreciation",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
        kind=CostLineKind.HARDWARE_DEPRECIATION,
        useful_life_years=3,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert "requires a one-time hardware/construction purchase price" in (
        result.lines[0].reason
    )


def test_hardware_energy_uses_catalog_power_and_caller_hours(catalog_snapshot):
    line = _line(
        "energy",
        "stage6-test-electricity-kwh",
        quantity=_q(1, 2, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.POWER_AND_HOSTING,
        kind=CostLineKind.HARDWARE_ENERGY,
        hardware_item_id="stage6-test-gpu",
        hours_per_year=1000,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    # 300 W / 1000 * 1000 h/yr = 300 kWh per unit; * 1..2 units = 300..600 kWh
    # * 0.5..0.8 CNY/kWh = 150..480 CNY/yr; / 12 = 12.5..40 CNY/month
    assert _known_bounds(result.estimate.monthly.amount) == (12.5, 40.0)
    assert _known_bounds(result.annual) == (150.0, 480.0)
    assert result.lines[0].formula_ref is not None
    assert result.lines[0].formula_ref.formula_id == "energy_cost"
    content = result.snapshot.content
    assert "energy_cost" in {ref.formula_id for ref in content.formulas}
    assert [item.id for item in content.hardware_items] == ["stage6-test-gpu"]
    assert any(
        "hours_per_year=1000" in assumption and "power_watts=300" in assumption
        for assumption in result.assumptions
    )


def test_hardware_energy_unknown_power_or_hours_stays_unknown(catalog_snapshot):
    unknown_power = _line(
        "energy-server",
        "stage6-test-electricity-kwh",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.POWER_AND_HOSTING,
        kind=CostLineKind.HARDWARE_ENERGY,
        hardware_item_id="stage6-test-server-unknown",
        hours_per_year=1000,
    )
    result = calculate_cost(_request(unknown_power), catalog_snapshot)
    assert result.lines[0].is_unknown is True
    assert "power_watts is unknown in the hardware catalog" in result.lines[0].reason
    _assert_unknown(result.estimate.monthly.amount)

    unknown_hours = _line(
        "energy-gpu",
        "stage6-test-electricity-kwh",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.POWER_AND_HOSTING,
        kind=CostLineKind.HARDWARE_ENERGY,
        hardware_item_id="stage6-test-gpu",
        hours_per_year=None,
    )
    result = calculate_cost(_request(unknown_hours), catalog_snapshot)
    assert "hours_per_year is unknown" in result.lines[0].reason
    _assert_unknown(result.estimate.monthly.amount)


# ---------------------------------------------------------------------------
# 7. Token / cache / retrieval billing boundaries
# ---------------------------------------------------------------------------
def test_token_and_retrieval_lines_are_priced_separately(catalog_snapshot):
    lines = [
        _line(
            "input-tokens",
            "stage6-test-llm-input-tokens",
            quantity=_q(500_000, 500_000, "tokens"),
            category=CostCategory.GENERATION_INFERENCE,
        ),
        _line(
            "output-tokens",
            "stage6-test-llm-output-tokens",
            quantity=_q(200_000, 200_000, "tokens"),
            category=CostCategory.GENERATION_INFERENCE,
        ),
        _line(
            "cached-input-tokens",
            "stage6-test-llm-cached-input-tokens",
            quantity=_q(100_000, 100_000, "tokens"),
            category=CostCategory.GENERATION_INFERENCE,
        ),
        _line(
            "retrieval",
            "stage6-test-retrieval-requests",
            quantity=_q(2_000, 2_000, "requests"),
            category=CostCategory.RETRIEVAL_RERANK_COMPUTE,
        ),
    ]
    result = calculate_cost(_request(*lines), catalog_snapshot)
    # input: 0.5M * 2..4 = 1..2
    # output: 0.2M * 8..16 = 1.6..3.2
    # cached: 0.1M * 0.5..1 = 0.05..0.1
    # retrieval: 2 * (0.10..0.20) per 1k = 0.2..0.4
    # total monthly = 2.85..5.7
    assert _known_bounds(result.estimate.monthly.amount) == pytest.approx(
        (2.85, 5.7)
    )
    amounts = {
        line.line_id: _known_bounds(line.amount) for line in result.lines
    }
    assert amounts["input-tokens"] == (1.0, 2.0)
    assert amounts["output-tokens"] == (1.6, 3.2)
    assert amounts["cached-input-tokens"] == (0.05, 0.1)
    assert amounts["retrieval"] == (0.2, 0.4)
    assert any(
        "Model API billing boundary" in note
        and "input tokens, output tokens, cached input tokens and retrieval"
        in note
        for note in result.notes
    )
    assert len(result.snapshot.content.pricing_items) == 4


def test_no_implicit_cache_or_token_assumption(catalog_snapshot):
    line = _line(
        "input-tokens",
        "stage6-test-llm-input-tokens",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    # Only the supplied input line is priced: 1M * 2..4 = 2..4 CNY.
    assert _known_bounds(result.estimate.monthly.amount) == (2.0, 4.0)
    assert [item.id for item in result.snapshot.content.pricing_items] == [
        "stage6-test-llm-input-tokens"
    ]


# ---------------------------------------------------------------------------
# 8. Mixed local + external segments
# ---------------------------------------------------------------------------
def test_mixed_solution_reports_local_and_external_segments(catalog_snapshot):
    purchase = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 2, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    existing = _line(
        "existing-gpu",
        "stage6-test-gpu-hour-opportunity",
        quantity=_q(10, 20, "hours"),
        origin=CostLineOrigin.LOCAL_EXISTING_RESOURCE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(purchase, existing, storage), catalog_snapshot)

    # Overall: one_time 8000..24000; monthly 8..24 + 20..80 = 28..104
    assert _known_bounds(result.estimate.one_time.amount) == (8000.0, 24000.0)
    assert _known_bounds(result.estimate.monthly.amount) == (28.0, 104.0)
    # annual = 8000 + 28*12 = 8336 .. 24000 + 104*12 = 25248
    assert _known_bounds(result.annual) == (8336.0, 25248.0)
    assert result.completeness is CostCompleteness.COMPLETE

    segments = {segment.origin: segment for segment in result.segments}
    assert set(segments) == {
        CostLineOrigin.LOCAL_NEW_PURCHASE,
        CostLineOrigin.LOCAL_EXISTING_RESOURCE,
        CostLineOrigin.CLOUD_OR_API,
    }
    assert _known_bounds(segments[CostLineOrigin.LOCAL_NEW_PURCHASE].one_time) == (
        8000.0,
        24000.0,
    )
    assert _known_bounds(segments[CostLineOrigin.LOCAL_NEW_PURCHASE].monthly) == (
        0.0,
        0.0,
    )
    assert _known_bounds(segments[CostLineOrigin.LOCAL_NEW_PURCHASE].annual) == (
        8000.0,
        24000.0,
    )
    assert _known_bounds(segments[CostLineOrigin.LOCAL_EXISTING_RESOURCE].monthly) == (
        8.0,
        24.0,
    )
    assert _known_bounds(segments[CostLineOrigin.LOCAL_EXISTING_RESOURCE].annual) == (
        96.0,
        288.0,
    )
    assert _known_bounds(segments[CostLineOrigin.CLOUD_OR_API].monthly) == (
        20.0,
        80.0,
    )
    assert _known_bounds(segments[CostLineOrigin.CLOUD_OR_API].annual) == (
        240.0,
        960.0,
    )
    assert segments[CostLineOrigin.CLOUD_OR_API].line_ids == ["storage"]
    assert all(
        segment.completeness is CostCompleteness.COMPLETE
        for segment in result.segments
    )
    assert any("Mixed solution" in note for note in result.notes)

    ids = {item.id for item in result.snapshot.content.pricing_items}
    assert ids == {
        "stage6-test-gpu-purchase",
        "stage6-test-gpu-hour-opportunity",
        "stage6-test-cloud-storage-gb-month",
    }


def test_mixed_solution_keeps_external_unknown_separate_from_local_known(
    catalog_snapshot,
):
    purchase = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    unknown_external = _line(
        "egress",
        "stage6-test-cloud-network-gb",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.NETWORK,
    )
    result = calculate_cost(
        _request(purchase, unknown_external), catalog_snapshot
    )
    segments = {segment.origin: segment for segment in result.segments}
    assert _known_bounds(segments[CostLineOrigin.LOCAL_NEW_PURCHASE].one_time) == (
        8000.0,
        12000.0,
    )
    _assert_unknown(segments[CostLineOrigin.CLOUD_OR_API].monthly)
    # Required unknown external monthly makes the overall monthly unknown.
    _assert_unknown(result.estimate.monthly.amount)
    assert result.completeness is CostCompleteness.PARTIAL


# ---------------------------------------------------------------------------
# 9. Unit task and unit request costs
# ---------------------------------------------------------------------------
def test_unit_task_cost_and_unknown_denominator(catalog_snapshot):
    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(
        _request(storage, unit_task_basis=_unit_task_basis(100)),
        catalog_snapshot,
    )
    # annual 240..960 / (100 tasks/month * 12) = 0.2..0.8 per task
    assert result.estimate.unit_task is not None
    assert _known_bounds(result.estimate.unit_task) == pytest.approx((0.2, 0.8))
    assert result.estimate.unit_task_basis is not None
    assert (
        result.estimate.unit_task_basis.successful_tasks_per_month.unit
        == "successful_tasks_per_month"
    )
    assert "unit_task_cost" in {
        ref.formula_id for ref in result.snapshot.content.formulas
    }

    unknown_result = calculate_cost(
        _request(storage, unit_task_basis=_unit_task_basis(None)),
        catalog_snapshot,
    )
    assert unknown_result.estimate.unit_task is not None
    _assert_unknown(unknown_result.estimate.unit_task)
    assert any(
        item.item_id == "unit-task-basis" and item.required is True
        for item in unknown_result.missing_items
    )
    assert unknown_result.completeness is CostCompleteness.PARTIAL


def test_unit_task_cost_unknown_when_annual_unknown(catalog_snapshot):
    line = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
    )
    result = calculate_cost(
        _request(line, unit_task_basis=_unit_task_basis(100)), catalog_snapshot
    )
    assert result.estimate.unit_task is not None
    _assert_unknown(result.estimate.unit_task)


def test_unit_request_cost_range_and_unknown_denominator(catalog_snapshot):
    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(
        _request(storage, monthly_requests=_q(1000, 2000, "requests_per_month")),
        catalog_snapshot,
    )
    # annual 240..960; / (1000..2000 requests/month * 12)
    # lower = 240 / (2000*12) = 0.01; upper = 960 / (1000*12) = 0.08
    assert result.unit_request is not None
    assert _known_bounds(result.unit_request) == pytest.approx((0.01, 0.08))
    assert result.unit_request_basis is not None
    assert result.unit_request_basis.unit == "requests_per_month"
    assert result.estimate.unit_request == result.unit_request
    assert result.estimate.unit_request_basis == result.unit_request_basis
    assert result.estimate.unit_task is None
    assert result.estimate.unit_task_basis is None

    unknown_result = calculate_cost(
        _request(
            storage,
            monthly_requests=CostQuantity.unknown(unit="requests_per_month"),
        ),
        catalog_snapshot,
    )
    assert unknown_result.unit_request is not None
    _assert_unknown(unknown_result.unit_request)
    assert any(
        item.item_id == "unit-request-basis"
        for item in unknown_result.missing_items
    )
    assert unknown_result.estimate.unit_request == unknown_result.unit_request
    assert unknown_result.estimate.unit_request_basis == (
        unknown_result.unit_request_basis
    )
    _assert_unknown(unknown_result.estimate.unit_request)
    assert unknown_result.estimate.unit_task is None
    assert unknown_result.estimate.unit_task_basis is None

    # status=unknown: the aggregate cost is unknown, so unit_request must also
    # stay unknown even though a known monthly_requests basis was supplied.
    purchase = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=CostQuantity.unknown(unit="units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    storage_unknown = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=CostQuantity.unknown(unit="gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    unknown_status_result = calculate_cost(
        _request(
            purchase,
            storage_unknown,
            monthly_requests=_q(1000, 2000, "requests_per_month"),
        ),
        catalog_snapshot,
    )
    assert unknown_status_result.estimate.status is CostStatus.UNKNOWN
    _assert_unknown(unknown_status_result.estimate.unit_request)
    assert unknown_status_result.estimate.unit_request == (
        unknown_status_result.unit_request
    )
    assert unknown_status_result.estimate.unit_request_basis == (
        unknown_status_result.unit_request_basis
    )
    assert unknown_status_result.estimate.unit_request_basis is not None
    assert unknown_status_result.estimate.unit_request_basis.lower == 1000
    assert unknown_status_result.estimate.unit_request_basis.upper == 2000
    assert unknown_status_result.estimate.unit_task is None
    assert unknown_status_result.estimate.unit_task_basis is None

    # CostEstimate validators mirror the engine semantics (never stricter or
    # looser in a way that would break round-tripping a CostResult).
    payload = result.estimate.model_dump(mode="json")

    # A known unit_request requires a known unit_request_basis.
    missing_basis = json.loads(json.dumps(payload))
    missing_basis["unit_request_basis"] = None
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(missing_basis)

    # A known unit_request cannot rest on an unknown basis.
    unknown_basis = json.loads(json.dumps(payload))
    unknown_basis["unit_request_basis"].update(
        {"value_status": "unknown", "lower": None, "upper": None}
    )
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(unknown_basis)

    # A known unit_request basis must have positive lower/upper bounds.
    zigzag_basis = json.loads(json.dumps(payload))
    zigzag_basis["unit_request_basis"].update({"lower": 0, "upper": 2000})
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(zigzag_basis)

    # unit_request currency must equal the estimate currency.
    wrong_currency = json.loads(json.dumps(payload))
    wrong_currency["unit_request"]["currency"]["code"] = "USD"
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(wrong_currency)

    # status=unknown requires unit_request to stay unknown too.
    unknown_payload = unknown_status_result.estimate.model_dump(mode="json")
    status_unknown_known_unit = json.loads(json.dumps(unknown_payload))
    status_unknown_known_unit["unit_request"].update(
        {
            "value_status": "known",
            "lower": 0.01,
            "upper": 0.08,
        }
    )
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(status_unknown_known_unit)


# ---------------------------------------------------------------------------
# 10. Composite: currency + tokens + depreciation + energy + budgets
# ---------------------------------------------------------------------------
def test_composite_hand_calculation(catalog_snapshot):
    lines = [
        _line(
            "gpu-purchase",
            "stage6-test-gpu-purchase",
            quantity=_q(1, 1, "units"),
            origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
            category=CostCategory.SERVER_DEPRECIATION,
        ),
        _line(
            "construction",
            "stage6-test-construction-service",
            quantity=_q(1, 1, "project"),
            origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
            category=CostCategory.OTHER,
        ),
        _line(
            "depreciation",
            "stage6-test-gpu-purchase",
            quantity=_q(1, 1, "units"),
            origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
            category=CostCategory.SERVER_DEPRECIATION,
            kind=CostLineKind.HARDWARE_DEPRECIATION,
            useful_life_years=4,
        ),
        _line(
            "energy",
            "stage6-test-electricity-kwh",
            quantity=_q(1, 1, "units"),
            origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
            category=CostCategory.POWER_AND_HOSTING,
            kind=CostLineKind.HARDWARE_ENERGY,
            hardware_item_id="stage6-test-gpu",
            hours_per_year=876,
        ),
        _line(
            "egress",
            "stage6-test-cloud-network-gb",
            quantity=_q(100, 100, "gb"),
            category=CostCategory.NETWORK,
        ),
        _line(
            "output-tokens",
            "stage6-test-llm-output-tokens",
            quantity=_q(1_000_000, 1_000_000, "tokens"),
        ),
    ]
    rate = _rate("fx-usd-cny-test", "USD", "CNY", 7.0)
    result = calculate_cost(
        _request(*lines, exchange_rates=[rate]), catalog_snapshot
    )
    # one_time: 8000..12000 + 5000..8000 = 13000..20000
    # monthly: depreciation 8000/4/12=166.666667 .. 12000/4/12=250
    #        + energy: 300W*876h=262.8 kWh * 0.5..0.8 = 131.4..210.24 /12 = 10.95..17.52
    #        + egress: 0.05..0.10 * 100 = 5..10 USD * 7 = 35..70
    #        + output tokens: 1M * 8..16 = 8..16
    #        = 166.666667+10.95+35+8 = 220.616667 .. 250+17.52+70+16 = 353.52
    one_time_lower, one_time_upper = _known_bounds(
        result.estimate.one_time.amount
    )
    assert one_time_lower == 13000.0
    assert one_time_upper == 20000.0
    monthly_lower, monthly_upper = _known_bounds(result.estimate.monthly.amount)
    assert monthly_lower == pytest.approx(
        8000 / 4 / 12 + 0.5 * 300 * 876 / 1000 / 12 + 35 + 8, abs=1e-5
    )
    assert monthly_upper == pytest.approx(
        12000 / 4 / 12 + 0.8 * 300 * 876 / 1000 / 12 + 70 + 16, abs=1e-5
    )
    annual_lower, annual_upper = _known_bounds(result.annual)
    assert annual_lower == pytest.approx(13000 + monthly_lower * 12, abs=1e-4)
    assert annual_upper == pytest.approx(20000 + monthly_upper * 12, abs=1e-4)
    assert any(
        "depreciation is an annualized accounting view" in note
        for note in result.notes
    ) or any(
        "Depreciation is an annualized accounting view" in note
        for note in result.notes
    )
    content = result.snapshot.content
    assert {item.id for item in content.pricing_items} == {
        "stage6-test-gpu-purchase",
        "stage6-test-construction-service",
        "stage6-test-electricity-kwh",
        "stage6-test-cloud-network-gb",
        "stage6-test-llm-output-tokens",
    }
    assert [item.id for item in content.hardware_items] == ["stage6-test-gpu"]
    assert [r.exchange_rate_id for r in content.exchange_rates] == [
        "fx-usd-cny-test"
    ]
    formula_ids = {ref.formula_id for ref in content.formulas}
    assert {
        "annual_cost_aggregation",
        "hardware_depreciation",
        "energy_cost",
        "currency_conversion",
    } <= formula_ids
    # Mixed tax: purchase/energy excluded, construction included -> unknown.
    assert result.estimate.tax_inclusion is TaxInclusion.UNKNOWN
    assert "unknown or mixed" in result.estimate.tax_basis


# ---------------------------------------------------------------------------
# 11. Budgets: hard caps and soft targets
# ---------------------------------------------------------------------------
def _gpu_budget_request(*extra_budgets, **overrides) -> CostRequest:
    line = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 2, "units"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    return _request(line, budgets=list(extra_budgets), **overrides)


def _budget(
    name: str,
    lower: float | None,
    upper: float | None,
    *,
    period: str = "annual",
    is_hard_cap: bool = True,
    currency: str = "CNY",
    known: bool = True,
) -> CostBudget:
    amount = MoneyRange(
        value_status=ValueStatus.KNOWN if known else ValueStatus.UNKNOWN,
        lower=lower if known else None,
        upper=upper if known else None,
        unit="major",
        currency=CurrencySpec(code=currency),
    )
    return CostBudget(
        name=name, amount=amount, period=period, is_hard_cap=is_hard_cap
    )


def test_hard_cap_within_budget_needs_cost_upper_le_budget_lower(catalog_snapshot):
    # Cost annual 8000..24000; budget lower bound 25000 >= 24000 -> satisfied.
    result = calculate_cost(
        _gpu_budget_request(_budget("hard-annual", 25000, 30000)),
        catalog_snapshot,
    )
    assessment = result.budgets[0]
    assert assessment.name == "hard-annual"
    assert assessment.period == "annual"
    assert assessment.is_hard_cap is True
    assert assessment.status is BudgetStatus.WITHIN
    assert assessment.satisfied is True
    assert assessment.overspend_risk is False
    assert _known_bounds(assessment.cost) == (8000.0, 24000.0)
    assert "hard cap satisfied" in assessment.message


def test_hard_cap_exact_boundary_is_within(catalog_snapshot):
    # cost.upper == budget.lower == 24000 is explicitly within.
    result = calculate_cost(
        _gpu_budget_request(_budget("exact", 24000, 24000)), catalog_snapshot
    )
    assessment = result.budgets[0]
    assert assessment.status is BudgetStatus.WITHIN
    assert assessment.satisfied is True


def test_hard_cap_crossing_range_is_not_satisfied(catalog_snapshot):
    # Cost 8000..24000 crosses budget 10000..12000; upper 24000 > 10000.
    result = calculate_cost(
        _gpu_budget_request(_budget("crossing", 10000, 12000)), catalog_snapshot
    )
    assessment = result.budgets[0]
    assert assessment.status is BudgetStatus.CROSSES
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert "crosses budget" in assessment.message
    assert "cost upper bound is not proven <= the budget lower bound" in (
        assessment.message
    )


def test_hard_cap_exceeded_is_not_satisfied(catalog_snapshot):
    # Cost lower 8000 > budget upper 5000 -> exceeds.
    result = calculate_cost(
        _gpu_budget_request(_budget("too-small", 4000, 5000)), catalog_snapshot
    )
    assessment = result.budgets[0]
    assert assessment.status is BudgetStatus.EXCEEDS
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert "cost lower bound 8000" in assessment.message


def test_soft_budget_is_retained_with_overspend_risk(catalog_snapshot):
    result = calculate_cost(
        _gpu_budget_request(
            _budget("soft-annual", 1000, 2000, period="annual", is_hard_cap=False)
        ),
        catalog_snapshot,
    )
    assessment = result.budgets[0]
    assert assessment.is_hard_cap is False
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert assessment.status is BudgetStatus.EXCEEDS
    # The soft target is kept in the result and flagged, not silently dropped.
    assert "Soft budget target retained as an advisory overspend risk" in (
        assessment.message
    )


def test_hard_cap_with_unknown_cost_is_not_satisfied(catalog_snapshot):
    line = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
    )
    result = calculate_cost(
        _request(line, budgets=[_budget("cap", 100, 200, period="monthly")]),
        catalog_snapshot,
    )
    assessment = result.budgets[0]
    assert assessment.status is BudgetStatus.COST_UNKNOWN
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert "unknown is never treated as 0 or as within budget" in assessment.message


def test_hard_cap_with_unknown_budget_amount_is_not_satisfied(catalog_snapshot):
    result = calculate_cost(
        _gpu_budget_request(
            _budget("unknown-budget", None, None, known=False, period="annual")
        ),
        catalog_snapshot,
    )
    assessment = result.budgets[0]
    assert assessment.status is BudgetStatus.BUDGET_UNKNOWN
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert "budget amount is unknown" in assessment.message


def test_budget_uses_the_requested_period_not_annual_always(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(
        _request(
            line,
            budgets=[
                _budget("monthly-cap", 100, 100, period="monthly"),
                _budget("annual-cap", 100, 100, period="annual"),
            ],
        ),
        catalog_snapshot,
    )
    monthly_assessment, annual_assessment = result.budgets
    # monthly 20..80 <= 100 -> within; annual lower 240 > 100 -> exceeds.
    assert monthly_assessment.status is BudgetStatus.WITHIN
    assert annual_assessment.status is BudgetStatus.EXCEEDS
    assert _known_bounds(monthly_assessment.cost) == (20.0, 80.0)
    assert _known_bounds(annual_assessment.cost) == (240.0, 960.0)


def test_budget_assessments_are_backfilled_into_estimate(catalog_snapshot):
    from app.schemas.costing import (
        BudgetAssessment as SchemaBudgetAssessment,
        BudgetStatus as SchemaBudgetStatus,
    )

    # The service re-exports the schema-owned budget contracts unchanged.
    assert BudgetAssessment is SchemaBudgetAssessment
    assert BudgetStatus is SchemaBudgetStatus

    within = calculate_cost(
        _gpu_budget_request(_budget("hard-annual", 25000, 30000)),
        catalog_snapshot,
    )
    assert within.estimate.budget_assessments == within.budgets
    assert len(within.estimate.budget_assessments) == 1
    assessment = within.estimate.budget_assessments[0]
    assert assessment.status is BudgetStatus.WITHIN
    assert assessment.satisfied is True
    assert assessment.overspend_risk is False

    exceeded = calculate_cost(
        _gpu_budget_request(_budget("too-small", 4000, 5000)),
        catalog_snapshot,
    )
    assert exceeded.estimate.budget_assessments == exceeded.budgets
    assessment = exceeded.estimate.budget_assessments[0]
    assert assessment.status is BudgetStatus.EXCEEDS
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True

    crossing = calculate_cost(
        _gpu_budget_request(_budget("crossing", 10000, 12000)),
        catalog_snapshot,
    )
    assert crossing.estimate.budget_assessments == crossing.budgets
    assessment = crossing.estimate.budget_assessments[0]
    assert assessment.status is BudgetStatus.CROSSES
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True

    budget_unknown = calculate_cost(
        _gpu_budget_request(
            _budget("unknown-budget", None, None, known=False, period="annual")
        ),
        catalog_snapshot,
    )
    assert budget_unknown.estimate.budget_assessments == budget_unknown.budgets
    assessment = budget_unknown.estimate.budget_assessments[0]
    assert assessment.status is BudgetStatus.BUDGET_UNKNOWN
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True

    unknown_cost_line = _line(
        "tokens",
        "stage6-test-unknown-price",
        quantity=_q(1_000_000, 1_000_000, "tokens"),
    )
    cost_unknown = calculate_cost(
        _request(
            unknown_cost_line,
            budgets=[_budget("cap", 100, 200, period="monthly")],
        ),
        catalog_snapshot,
    )
    assert cost_unknown.estimate.budget_assessments == cost_unknown.budgets
    assessment = cost_unknown.estimate.budget_assessments[0]
    assert assessment.status is BudgetStatus.COST_UNKNOWN
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True

    soft = calculate_cost(
        _gpu_budget_request(
            _budget("soft-annual", 1000, 2000, period="annual", is_hard_cap=False)
        ),
        catalog_snapshot,
    )
    assert soft.estimate.budget_assessments == soft.budgets
    assessment = soft.estimate.budget_assessments[0]
    assert assessment.is_hard_cap is False
    assert assessment.status is BudgetStatus.EXCEEDS
    assert assessment.satisfied is False
    assert assessment.overspend_risk is True
    assert "Soft budget target retained as an advisory overspend risk" in (
        assessment.message
    )

    # Determinism: same input + same snapshot yields identical estimates.
    again = calculate_cost(
        _gpu_budget_request(
            _budget("soft-annual", 1000, 2000, period="annual", is_hard_cap=False)
        ),
        catalog_snapshot,
    )
    assert again.estimate == soft.estimate
    assert again.estimate.budget_assessments == soft.estimate.budget_assessments


def test_cost_estimate_rejects_inconsistent_budget_assessments(catalog_snapshot):
    result = calculate_cost(
        _gpu_budget_request(_budget("hard-annual", 25000, 30000)),
        catalog_snapshot,
    )
    payload = result.estimate.model_dump(mode="json")
    assert payload["budget_assessments"][0]["status"] == "within"

    # status != within with satisfied=True is rejected.
    bad_satisfied = json.loads(json.dumps(payload))
    bad_satisfied["budget_assessments"][0].update(
        {"status": "exceeds", "satisfied": True, "overspend_risk": False}
    )
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(bad_satisfied)

    # status=within with satisfied=False is rejected.
    bad_within = json.loads(json.dumps(payload))
    bad_within["budget_assessments"][0].update(
        {"status": "within", "satisfied": False, "overspend_risk": True}
    )
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(bad_within)

    # overspend_risk must be the negation of satisfied.
    bad_risk = json.loads(json.dumps(payload))
    bad_risk["budget_assessments"][0].update(
        {"status": "exceeds", "satisfied": False, "overspend_risk": False}
    )
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(bad_risk)

    # budget currency must equal the estimate currency.
    bad_budget_currency = json.loads(json.dumps(payload))
    bad_budget_currency["budget_assessments"][0]["budget"]["currency"]["code"] = "USD"
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(bad_budget_currency)

    # cost currency must equal the estimate currency.
    bad_cost_currency = json.loads(json.dumps(payload))
    bad_cost_currency["budget_assessments"][0]["cost"]["currency"]["code"] = "USD"
    with pytest.raises(ValidationError):
        CostEstimate.model_validate(bad_cost_currency)


# ---------------------------------------------------------------------------
# 12. Immutable cost snapshot and determinism
# ---------------------------------------------------------------------------
def test_same_input_and_snapshot_yield_identical_result(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    request = _request(
        line,
        exchange_rates=[_rate("fx-unused-test", "USD", "CNY", 7.0)],
    )
    first = calculate_cost(request, catalog_snapshot)
    second = calculate_cost(request, catalog_snapshot)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert first.snapshot.snapshot_id == second.snapshot.snapshot_id
    assert first.snapshot.snapshot_id.startswith("cost-snapshot-")
    assert first.snapshot.content_digest == second.snapshot.content_digest
    assert first.estimate.cost_snapshot_id == first.snapshot.snapshot_id
    # Unused exchange rate is not pinned into the snapshot.
    assert first.snapshot.content.exchange_rates == ()
    assert first.estimate.exchange_rate is None


def test_snapshot_id_can_be_supplied_and_is_pinned(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    request = _request(
        line,
        snapshot_id="cost-snapshot-fixed-test",
        trace_id="trace-fixed-test",
        confidence="medium",
    )
    result = calculate_cost(request, catalog_snapshot)
    assert result.snapshot.snapshot_id == "cost-snapshot-fixed-test"
    assert result.estimate.cost_snapshot_id == "cost-snapshot-fixed-test"
    assert result.snapshot.trace_id == "trace-fixed-test"
    assert result.snapshot.created_at.isoformat().startswith("2026-12-16T00:00:00")
    assert result.snapshot.confidence.value == "medium"
    assert result.snapshot.origin is SnapshotOrigin.TEST_ONLY
    assert result.snapshot.content_digest.startswith("sha256:")
    assert result.snapshot.digest_algorithm == "sha256_canonical_json"


def test_snapshot_is_immutable_and_digest_detects_changes(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    snapshot = result.snapshot
    with pytest.raises(ValidationError):
        snapshot.content_digest = "sha256:" + "0" * 64  # type: ignore[misc]
    with pytest.raises(ValidationError):
        snapshot.content.pricing_items = ()  # type: ignore[misc]
    with pytest.raises(ValidationError):
        snapshot.content.pricing_items[0].version = "9.9.9"  # type: ignore[misc]

    tampered = snapshot.content.model_dump(mode="json")
    tampered["pricing_items"] = []
    with pytest.raises(ValidationError):
        type(snapshot).model_validate(
            {
                **snapshot.model_dump(mode="json"),
                "content": tampered,
            }
        )


def test_snapshot_depends_on_catalog_snapshot_content(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result_a = calculate_cost(
        _request(line, snapshot_id="cost-a"), catalog_snapshot
    )
    other_catalog = build_catalog_snapshot(
        FIXTURE_ROOT,
        snapshot_id="catalog-snapshot-other",
        created_at=CREATED_AT,
        trace_id="trace-test-only",
    )
    result_b = calculate_cost(
        _request(line, snapshot_id="cost-a"), other_catalog
    )
    assert result_a.snapshot.content.catalog_snapshot_id == (
        "catalog-snapshot-test-only"
    )
    assert result_b.snapshot.content.catalog_snapshot_id == (
        "catalog-snapshot-other"
    )
    assert result_a.snapshot.content_digest != result_b.snapshot.content_digest
    assert result_a.estimate.price_snapshot_id == "catalog-snapshot-test-only"
    assert result_b.estimate.price_snapshot_id == "catalog-snapshot-other"
    # Prices themselves are unchanged.
    assert _known_bounds(result_a.estimate.monthly.amount) == (
        20.0,
        40.0,
    )


def test_production_origin_rejects_test_only_prices(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    with pytest.raises(CostEngineError) as excinfo:
        calculate_cost(
            _request(line, origin=SnapshotOrigin.PRODUCTION), catalog_snapshot
        )
    message = str(excinfo.value)
    assert "cannot build cost snapshot" in message
    assert "test-only" in message


def test_formula_registry_pins_builtin_versions():
    registry = default_formula_registry()
    assert isinstance(registry, FormulaRegistry)
    for formula in registry.formulas:
        assert formula.formula_id
        assert formula.formula_version
        assert formula.deterministic is True
        assert formula.unknown_policy
    ids = {item.formula_id for item in registry.formulas}
    assert {
        "hardware_depreciation",
        "energy_cost",
        "currency_conversion",
        "annual_cost_aggregation",
        "unit_task_cost",
    } <= ids


# ---------------------------------------------------------------------------
# 13. Stage-4 workload adapters
# ---------------------------------------------------------------------------
def _derived(lower, upper, unit, *, status=ValueStatus.KNOWN):
    value_range = None
    if lower is not None or upper is not None:
        value_range = SimpleNamespace(lower=lower, upper=upper)
    return SimpleNamespace(
        value_status=status, value_range=value_range, unit=unit
    )


def test_derived_quantity_adapter_keeps_unknown_and_one_sided_ranges_unknown():
    known = cost_quantity_from_derived(
        _derived(1_000_000, 2_000_000, "tokens"), basis="stage-4 token estimate"
    )
    assert known.value_status is ValueStatus.KNOWN
    assert (known.lower, known.upper) == (1_000_000, 2_000_000)
    assert known.unit == "tokens"
    assert known.basis == "stage-4 token estimate"

    unknown = cost_quantity_from_derived(_derived(None, None, "tokens"))
    assert unknown.value_status is ValueStatus.UNKNOWN
    assert unknown.lower is None and unknown.upper is None
    assert unknown.unit == "tokens"

    one_sided = cost_quantity_from_derived(_derived(1000, None, "tokens"))
    assert one_sided.value_status is ValueStatus.UNKNOWN
    assert one_sided.lower is None and one_sided.upper is None
    assert "one-sided" in (one_sided.basis or "")

    not_known = cost_quantity_from_derived(
        _derived(1000, 2000, "tokens", status=ValueStatus.UNKNOWN)
    )
    assert not_known.value_status is ValueStatus.UNKNOWN


def test_storage_adapter_converts_bytes_to_gb():
    # 2 GiB..4 GiB in bytes -> 2..4 GB (1 GB = 1024**3 bytes)
    quantity = cost_storage_quantity_from_derived(
        _derived(2 * BYTES_PER_GB, 4 * BYTES_PER_GB, "bytes")
    )
    assert quantity.value_status is ValueStatus.KNOWN
    assert quantity.unit == "gb"
    assert (quantity.lower, quantity.upper) == (2.0, 4.0)

    unknown = cost_storage_quantity_from_derived(_derived(None, None, "bytes"))
    assert unknown.value_status is ValueStatus.UNKNOWN
    assert unknown.unit == "gb"

    one_sided = cost_storage_quantity_from_derived(
        _derived(None, 4 * BYTES_PER_GB, "bytes")
    )
    assert one_sided.value_status is ValueStatus.UNKNOWN


def test_stage4_derived_quantities_flow_into_cost_calculation(catalog_snapshot):
    storage_qty = cost_storage_quantity_from_derived(
        _derived(2 * BYTES_PER_GB, 4 * BYTES_PER_GB, "bytes"),
        basis="stage-4 storage_interval",
    )
    token_qty = cost_quantity_from_derived(
        _derived(500_000, 500_000, "tokens"), basis="stage-4 token estimate"
    )
    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=storage_qty,
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    tokens = _line(
        "input-tokens",
        "stage6-test-llm-input-tokens",
        quantity=token_qty,
    )
    result = calculate_cost(_request(storage, tokens), catalog_snapshot)
    # storage: 2..4 GB * 0.2..0.4 = 0.4..1.6
    # input tokens: 0.5M * 2..4 = 1..2
    # total monthly = 1.4..3.6
    assert _known_bounds(result.estimate.monthly.amount) == pytest.approx(
        (1.4, 3.6)
    )
    assert any(
        "stage-4 storage_interval" in assumption
        for assumption in result.assumptions
    )

    # Unknown derived quantity keeps the cost line unknown (never 0).
    unknown_storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=cost_storage_quantity_from_derived(
            _derived(None, None, "bytes")
        ),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    unknown_result = calculate_cost(
        _request(unknown_storage), catalog_snapshot
    )
    _assert_unknown(unknown_result.estimate.monthly.amount)
    assert "quantity is unknown" in unknown_result.lines[0].reason


# ---------------------------------------------------------------------------
# 14. Tax and category reporting
# ---------------------------------------------------------------------------
def test_tax_inclusion_states(catalog_snapshot):
    excluded = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(excluded), catalog_snapshot)
    assert result.estimate.tax_inclusion is TaxInclusion.EXCLUDED
    assert "excluded" in result.estimate.tax_basis

    included = _line(
        "construction",
        "stage6-test-construction-service",
        quantity=_q(1, 1, "project"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.OTHER,
    )
    result = calculate_cost(_request(included), catalog_snapshot)
    assert result.estimate.tax_inclusion is TaxInclusion.INCLUDED
    assert "included" in result.estimate.tax_basis

    mixed = calculate_cost(
        _request(excluded, included), catalog_snapshot
    )
    assert mixed.estimate.tax_inclusion is TaxInclusion.UNKNOWN
    assert "unknown or mixed" in mixed.estimate.tax_basis

    custom_basis = calculate_cost(
        _request(included, tax_basis="caller-declared tax basis"), catalog_snapshot
    )
    assert custom_basis.estimate.tax_basis == "caller-declared tax basis"
    assert custom_basis.estimate.tax_inclusion is TaxInclusion.INCLUDED


def test_categories_are_included_or_excluded_explicitly(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    assert result.estimate.included_categories == [
        CostCategory.VECTOR_INDEX_STORAGE
    ]
    assert CostCategory.VECTOR_INDEX_STORAGE not in (
        result.estimate.excluded_categories
    )
    assert CostCategory.GENERATION_INFERENCE in (
        result.estimate.excluded_categories
    )
    assert len(result.estimate.included_categories) + len(
        result.estimate.excluded_categories
    ) == len(CostCategory)
    assert result.estimate.includes_operations is False
    assert result.estimate.includes_monitoring is False
    assert result.estimate.includes_manual_review is False


def test_request_flags_and_assumptions_are_carried(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 100, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(
        _request(
            line,
            includes_operations=True,
            includes_monitoring=True,
            includes_manual_review=True,
            assumptions=["headcount assumption: 1 operator shared across 4 projects"],
            currency=CurrencySpec(code="CNY"),
        ),
        catalog_snapshot,
    )
    assert result.estimate.includes_operations is True
    assert result.estimate.includes_monitoring is True
    assert result.estimate.includes_manual_review is True
    assert any(
        "1 operator shared across 4 projects" in assumption
        for assumption in result.estimate.assumptions
    )
    # The catalog snapshot and its digest are referenced in the assumptions.
    assert any(
        "catalog-snapshot-test-only" in assumption
        for assumption in result.estimate.assumptions
    )


# ---------------------------------------------------------------------------
# 15. Structural validation
# ---------------------------------------------------------------------------
def test_structural_validation_rejects_inconsistent_requests():
    with pytest.raises(ValidationError):
        CostQuantity.known(5, 1, unit="units")
    with pytest.raises(ValidationError):
        CostQuantity(
            value_status=ValueStatus.UNKNOWN, lower=1, upper=2, unit="units"
        )
    with pytest.raises(ValidationError):
        CostQuantity(value_status=ValueStatus.KNOWN, lower=1, unit="units")

    with pytest.raises(ValidationError):
        _line(
            "bad-energy",
            "stage6-test-electricity-kwh",
            quantity=_q(1, 1, "units"),
            kind=CostLineKind.HARDWARE_ENERGY,
        )
    with pytest.raises(ValidationError):
        _line(
            "bad-depreciation",
            "stage6-test-gpu-purchase",
            quantity=_q(1, 1, "units"),
            kind=CostLineKind.HARDWARE_DEPRECIATION,
            useful_life_years=3,
        )
    with pytest.raises(ValidationError):
        _line(
            "bad-health",
            "stage6-test-cloud-storage-gb-month",
            quantity=_q(1, 1, "gb"),
            origin=CostLineOrigin.CLOUD_OR_API,
            kind=CostLineKind.HARDWARE_ENERGY,
            hardware_item_id="stage6-test-gpu",
            hours_per_year=10,
        )
    with pytest.raises(ValidationError):
        _line(
            "bad-hours",
            "stage6-test-cloud-storage-gb-month",
            quantity=_q(1, 1, "gb"),
            hours_per_year=10,
        )

    storage = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(1, 1, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    # Duplicate line ids.
    with pytest.raises(ValidationError):
        _request(storage, storage)
    # Budget currency must equal the request currency.
    with pytest.raises(ValidationError):
        _request(
            storage,
            budgets=[_budget("usd-budget", 1, 2, currency="USD")],
        )
    # monthly_requests unit must be request-based and positive when known.
    with pytest.raises(ValidationError):
        _request(storage, monthly_requests=_q(1, 2, "tokens"))
    with pytest.raises(ValidationError):
        _request(
            storage,
            monthly_requests=CostQuantity(
                value_status=ValueStatus.KNOWN, lower=0, upper=10, unit="requests"
            ),
        )
def test_unit_mismatch_is_unknown_not_guessed(catalog_snapshot):
    bad_unit = _line(
        "gpu-purchase",
        "stage6-test-gpu-purchase",
        quantity=_q(1, 1, "hours"),
        origin=CostLineOrigin.LOCAL_NEW_PURCHASE,
        category=CostCategory.SERVER_DEPRECIATION,
    )
    result = calculate_cost(_request(bad_unit), catalog_snapshot)
    assert result.lines[0].is_unknown is True
    assert "is not convertible from quantity unit 'hours'" in (
        result.lines[0].reason
    )
    _assert_unknown(result.estimate.one_time.amount)


def test_json_round_trip_of_result(catalog_snapshot):
    line = _line(
        "storage",
        "stage6-test-cloud-storage-gb-month",
        quantity=_q(100, 200, "gb"),
        category=CostCategory.VECTOR_INDEX_STORAGE,
    )
    result = calculate_cost(_request(line), catalog_snapshot)
    payload = result.model_dump(mode="json")
    text = json.dumps(payload, sort_keys=True)
    round_tripped = type(result).model_validate(json.loads(text))
    assert round_tripped.model_dump(mode="json") == payload
    assert round_tripped.snapshot.content_digest == result.snapshot.content_digest
