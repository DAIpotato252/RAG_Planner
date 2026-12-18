"""Deterministic, traceable cost calculation (phase 6).

The engine consumes the immutable catalog snapshot (``CatalogSnapshot``) and a
caller-supplied ``CostRequest`` and produces a ``CostResult`` containing:

* a ``CostEstimate`` (one-time / monthly / annual / unit task / unit request),
* an immutable ``CostSnapshot`` pinning the exact pricing/hardware items,
  exchange rates and formula references that were used,
* per-line results, missing items, currency conversion steps and budget
  verdicts.

Hard rules (never relaxed):

* Unknown prices, quantities, exchange rates, power draw, useful life or hours
  are never defaulted to 0.  A required unknown line makes its period unknown;
  an optional unknown line is excluded from sums and listed as a missing item.
* Only catalog items with a real source URL are priced; test-only fixture
  quotes can only produce a ``test_only`` cost snapshot.
* One-time purchase and existing-resource opportunity cost are never mixed up:
  an existing-resource line requires a ``price_kind=opportunity_cost`` item.
* Amounts are reported in the request currency; every conversion records the
  pinned exchange-rate reference (base, quote, rate, effective date, source).
  When no pinned rate exists the amount stays unknown.
* Hardware count, utilization hours, redundancy, power draw, electricity price,
  operations hours and useful life are caller assumptions.  The engine never
  invents them; missing ones stay unknown and are listed.

Stage-4 workload estimates plug in through ``CostQuantity`` helpers:
``cost_quantity_from_derived`` (requests / tokens) and
``cost_storage_quantity_from_derived`` (bytes -> GB, 1 GB = 1024**3 bytes).
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from app.schemas.catalogs import (
    CatalogSnapshot,
    CatalogTaxInclusion,
    HardwareCatalogItem,
    PriceKind,
    PricingCatalogItem,
    PricingCostType,
)
from app.schemas.common import (
    ArtifactId,
    Confidence,
    CurrencyCode,
    CurrencySpec,
    FiniteNumber,
    FormulaReference,
    MoneyRange,
    StrictBool,
    StrictModel,
    TraceId,
    UtcDatetime,
    ValueStatus,
    ensure_unique,
    non_blank_text,
)
from app.schemas.costing import (
    ANNUAL_COST_FORMULA_ID,
    ANNUAL_COST_FORMULA_VERSION,
    BudgetAssessment,
    BudgetStatus,
    CostQuantity,
    CURRENCY_CONVERSION_FORMULA_ID,
    CURRENCY_CONVERSION_FORMULA_VERSION,
    ENERGY_COST_FORMULA_ID,
    ENERGY_COST_FORMULA_VERSION,
    HARDWARE_DEPRECIATION_FORMULA_ID,
    HARDWARE_DEPRECIATION_FORMULA_VERSION,
    UNIT_TASK_COST_FORMULA_ID,
    UNIT_TASK_COST_FORMULA_VERSION,
    CostSnapshot,
    CostSnapshotContent,
    SnapshotOrigin,
    build_cost_snapshot,
    cost_snapshot_content_digest,
)
from app.schemas.recommendation import (
    CostCategory,
    CostEstimate,
    CostItem,
    CostPeriodEstimate,
    CostStatus,
    CostUnitTaskBasis,
    ExchangeRateReference,
    TaxInclusion,
)

__all__ = [
    "BYTES_PER_GB",
    "MONEY_DECIMALS",
    "BudgetAssessment",
    "BudgetStatus",
    "CostBudget",
    "CostCompleteness",
    "CostEngineError",
    "CostLineKind",
    "CostLineOrigin",
    "CostLineRequest",
    "CostLineResult",
    "CostQuantity",
    "CostRequest",
    "CostResult",
    "CostSegment",
    "CurrencyConversionStep",
    "MissingCostItem",
    "cost_quantity_from_derived",
    "cost_storage_quantity_from_derived",
    "calculate_cost",
]

BYTES_PER_GB = 1024**3
MONEY_DECIMALS = 6

_ONE_TIME_COST_TYPES = frozenset(
    {
        PricingCostType.ONE_TIME_HARDWARE,
        PricingCostType.ONE_TIME_CONSTRUCTION,
    }
)


class CostEngineError(ValueError):
    """Raised for structurally invalid cost requests or snapshots."""


class CostLineOrigin(str, Enum):
    """Where a cost line sits on the local-new / local-existing / cloud axis."""

    LOCAL_NEW_PURCHASE = "local_new_purchase"
    LOCAL_EXISTING_RESOURCE = "local_existing_resource"
    CLOUD_OR_API = "cloud_or_api"


class CostLineKind(str, Enum):
    CATALOG_PRICE = "catalog_price"
    HARDWARE_DEPRECIATION = "hardware_depreciation"
    HARDWARE_ENERGY = "hardware_energy"


class CostCompleteness(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class CostLineRequest(StrictModel):
    """One cost line to price from the catalog snapshot."""

    line_id: ArtifactId
    label: non_blank_text(200)
    category: CostCategory
    origin: CostLineOrigin
    kind: CostLineKind = CostLineKind.CATALOG_PRICE
    pricing_item_id: ArtifactId
    hardware_item_id: ArtifactId | None = None
    quantity: CostQuantity
    # hardware_energy: caller assumption, unknown when omitted/null.
    hours_per_year: Annotated[FiniteNumber, Field(gt=0)] | None = None
    # hardware_depreciation: caller assumption, unknown when omitted/null.
    useful_life_years: Annotated[FiniteNumber, Field(gt=0)] | None = None
    required: StrictBool = True
    confidence: Confidence | None = None
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _check_origin_kind(self) -> "CostLineRequest":
        if self.origin is CostLineOrigin.CLOUD_OR_API and (
            self.kind is not CostLineKind.CATALOG_PRICE
        ):
            raise ValueError(
                "cloud_or_api lines only support kind=catalog_price; hardware "
                "depreciation/energy are local lines"
            )
        if self.kind is CostLineKind.HARDWARE_DEPRECIATION:
            if self.origin is not CostLineOrigin.LOCAL_NEW_PURCHASE:
                raise ValueError(
                    "hardware_depreciation requires origin=local_new_purchase "
                    "(purchase price / useful life)"
                )
            if self.useful_life_years is None:
                # Unknown useful life is represented by None; the engine keeps
                # the amount unknown and lists it as a missing item.
                pass
        if self.kind is CostLineKind.HARDWARE_ENERGY:
            if self.origin is CostLineOrigin.CLOUD_OR_API:
                raise ValueError("hardware_energy is a local cost line")
            if self.hardware_item_id is None:
                raise ValueError("hardware_energy requires hardware_item_id")
        if self.kind is CostLineKind.CATALOG_PRICE and self.hours_per_year is not None:
            raise ValueError("hours_per_year only applies to kind=hardware_energy")
        if (
            self.kind is CostLineKind.CATALOG_PRICE
            and self.useful_life_years is not None
        ):
            raise ValueError(
                "useful_life_years only applies to kind=hardware_depreciation"
            )
        if self.kind is not CostLineKind.HARDWARE_ENERGY and self.hardware_item_id:
            if self.kind is not CostLineKind.HARDWARE_DEPRECIATION:
                raise ValueError(
                    "hardware_item_id only applies to hardware_energy or "
                    "hardware_depreciation lines"
                )
        return self


class CostBudget(StrictModel):
    """A budget target in the request currency for one cost period."""

    name: non_blank_text(100)
    amount: MoneyRange
    period: Literal["one_time", "monthly", "annual"]
    is_hard_cap: StrictBool = True


class CostRequest(StrictModel):
    currency: CurrencySpec
    region: non_blank_text(100)
    lines: list[CostLineRequest] = Field(min_length=1, max_length=100)
    exchange_rates: list[ExchangeRateReference] = Field(
        default_factory=list, max_length=50
    )
    created_at: UtcDatetime
    snapshot_id: ArtifactId | None = None
    trace_id: TraceId | None = None
    origin: SnapshotOrigin = SnapshotOrigin.PRODUCTION
    confidence: Confidence = Confidence.LOW
    tax_basis: non_blank_text(200) | None = None
    includes_operations: StrictBool = False
    includes_monitoring: StrictBool = False
    includes_manual_review: StrictBool = False
    unit_task_basis: CostUnitTaskBasis | None = None
    monthly_requests: CostQuantity | None = None
    budgets: list[CostBudget] = Field(default_factory=list, max_length=20)
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _check_request(self) -> "CostRequest":
        ensure_unique([line.line_id for line in self.lines])
        ensure_unique([rate.exchange_rate_id for rate in self.exchange_rates])
        ensure_unique([budget.name for budget in self.budgets])
        for budget in self.budgets:
            if budget.amount.currency != self.currency:
                raise ValueError(
                    f"budget '{budget.name}' currency must equal the request currency"
                )
        if self.monthly_requests is not None:
            quantity = self.monthly_requests
            if quantity.unit not in {"requests_per_month", "requests"}:
                raise ValueError(
                    "monthly_requests.unit must be 'requests_per_month' or 'requests'"
                )
            if quantity.value_status is ValueStatus.KNOWN and (
                quantity.lower is None or quantity.lower <= 0
            ):
                raise ValueError(
                    "monthly_requests must have a positive lower bound when known"
                )
        return self


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------
class CurrencyConversionStep(StrictModel):
    """One applied currency conversion with its pinned exchange-rate reference."""

    exchange_rate_id: ArtifactId
    base_currency: CurrencySpec
    quote_currency: CurrencySpec
    rate: FiniteNumber
    direction: Literal["direct", "inverse"]
    effective_date: non_blank_text(32) | None = None
    source: non_blank_text(500) | None = None


class MissingCostItem(StrictModel):
    """A named missing input that keeps a cost unknown or partial."""

    item_id: ArtifactId
    label: non_blank_text(200)
    reason: non_blank_text(500)
    required: StrictBool = True
    period: Literal["one_time", "monthly"] | None = None
    line_id: ArtifactId | None = None


class CostLineResult(StrictModel):
    line_id: ArtifactId
    label: non_blank_text(200)
    origin: CostLineOrigin
    kind: CostLineKind
    category: CostCategory
    period: Literal["one_time", "monthly"] | None
    amount: MoneyRange
    is_unknown: StrictBool
    basis: non_blank_text(500)
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    sources: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    confidence: Confidence
    catalog_item_id: ArtifactId | None = None
    hardware_item_id: ArtifactId | None = None
    formula_ref: FormulaReference | None = None
    conversion: CurrencyConversionStep | None = None
    tax_inclusion: TaxInclusion | None = None
    reason: non_blank_text(500) | None = None


class CostSegment(StrictModel):
    """Subtotal for one origin: local new purchase, local existing resource or
    cloud/API.  Mixed solutions report local and external costs separately."""

    origin: CostLineOrigin
    completeness: CostCompleteness
    one_time: MoneyRange
    monthly: MoneyRange
    annual: MoneyRange
    line_ids: list[ArtifactId] = Field(default_factory=list, max_length=100)


class CostResult(StrictModel):
    estimate: CostEstimate
    snapshot: CostSnapshot
    completeness: CostCompleteness
    missing_items: list[MissingCostItem] = Field(default_factory=list, max_length=200)
    lines: list[CostLineResult] = Field(default_factory=list, max_length=100)
    segments: list[CostSegment] = Field(default_factory=list, max_length=3)
    annual: MoneyRange
    unit_request: MoneyRange | None = None
    unit_request_basis: CostQuantity | None = None
    budgets: list[BudgetAssessment] = Field(default_factory=list, max_length=20)
    conversions: list[CurrencyConversionStep] = Field(default_factory=list, max_length=100)
    notes: list[non_blank_text(500)] = Field(default_factory=list, max_length=100)
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------
def _known(lower: float, upper: float) -> tuple[float, float]:
    if lower > upper:
        lower, upper = upper, lower
    return (lower, upper)


def _mul(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] * b[0], a[1] * b[1])


def _div(a: tuple[float, float], scalar: float) -> tuple[float, float]:
    return (a[0] / scalar, a[1] / scalar)


def _add(
    a: tuple[float, float] | None, b: tuple[float, float] | None
) -> tuple[float, float] | None:
    if a is None or b is None:
        return None
    return (a[0] + b[0], a[1] + b[1])


def _round_money(value: float) -> float:
    rounded = round(value, MONEY_DECIMALS)
    return 0.0 if rounded == 0 else rounded


def _fmt(value: float) -> str:
    text = f"{_round_money(value):.{MONEY_DECIMALS}f}".rstrip("0").rstrip(".")
    return text or "0"


def _truncate(text: str, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _money_known(
    bounds: tuple[float, float], currency: CurrencySpec
) -> MoneyRange:
    lower, upper = _known(bounds[0], bounds[1])
    return MoneyRange(
        value_status=ValueStatus.KNOWN,
        lower=_round_money(lower),
        upper=_round_money(upper),
        unit="major",
        currency=currency,
    )


def _money_unknown(currency: CurrencySpec) -> MoneyRange:
    return MoneyRange(value_status=ValueStatus.UNKNOWN, unit="major", currency=currency)


def _currency_of_item(item: PricingCatalogItem) -> CurrencySpec | None:
    if item.currency == "unknown":
        return None
    return CurrencySpec(code=CurrencyCode(item.currency), other_text=item.currency_other_text)


def _item_source(item: Any) -> list[str]:
    source_url = getattr(item, "source_url", None)
    if isinstance(source_url, str) and source_url and source_url != "unknown":
        return [source_url]
    return []


# ---------------------------------------------------------------------------
# Price-unit conversion (catalog price unit -> usage unit multiplier)
# ---------------------------------------------------------------------------
_TOKEN_ALIASES = ("tokens", "token", "input_tokens", "output_tokens", "cached_input_tokens")
_REQUEST_ALIASES = ("requests", "request", "successful_tasks")
_PRICE_UNIT_FACTORS: dict[str, dict[str, float]] = {
    "per_unit": {"unit": 1.0, "units": 1.0, "item": 1.0, "items": 1.0, "piece": 1.0, "pieces": 1.0},
    "per_project": {"project": 1.0, "projects": 1.0},
    "per_license": {"license": 1.0, "licenses": 1.0},
    "per_hour": {"hour": 1.0, "hours": 1.0},
    "per_month": {"month": 1.0, "months": 1.0},
    "per_year": {"year": 1.0, "years": 1.0},
    "per_gb": {"gb": 1.0},
    "per_gb_month": {"gb": 1.0, "gb_month": 1.0, "gb_months": 1.0},
    "per_tb_month": {
        "tb": 1.0,
        "tb_month": 1.0,
        "gb": 1.0 / 1024,
        "gb_month": 1.0 / 1024,
    },
    "per_1m_tokens": {**{alias: 1.0 / 1_000_000 for alias in _TOKEN_ALIASES}, "million_tokens": 1.0},
    "per_1k_tokens": {**{alias: 1.0 / 1_000 for alias in _TOKEN_ALIASES}, "thousand_tokens": 1.0},
    "per_token": {**{alias: 1.0 for alias in _TOKEN_ALIASES}},
    "per_1k_requests": {**{alias: 1.0 / 1_000 for alias in _REQUEST_ALIASES}, "thousand_requests": 1.0},
    "per_request": {**{alias: 1.0 for alias in _REQUEST_ALIASES}},
    "per_1m_requests": {**{alias: 1.0 / 1_000_000 for alias in _REQUEST_ALIASES}, "million_requests": 1.0},
    "per_kwh": {"kwh": 1.0},
    "per_mwh": {"kwh": 1.0 / 1000, "mwh": 1.0},
    "per_person_month": {"person_month": 1.0, "person_months": 1.0},
    "per_document": {"document": 1.0, "documents": 1.0},
    "per_page": {"page": 1.0, "pages": 1.0},
    "per_1k_pages": {"page": 1.0 / 1000, "pages": 1.0 / 1000},
    "per_task": {"task": 1.0, "tasks": 1.0, "successful_tasks": 1.0},
}


def _price_unit_factor(price_unit: str, quantity_unit: str) -> float | None:
    table = _PRICE_UNIT_FACTORS.get(price_unit)
    if table is None:
        return None
    return table.get(quantity_unit)


# ---------------------------------------------------------------------------
# Currency conversion
# ---------------------------------------------------------------------------
def _find_rate(
    rates: list[ExchangeRateReference],
    from_currency: CurrencySpec,
    to_currency: CurrencySpec,
) -> tuple[ExchangeRateReference, Literal["direct", "inverse"]] | None:
    for rate in rates:
        if rate.base_currency == from_currency and rate.quote_currency == to_currency:
            return rate, "direct"
        if rate.base_currency == to_currency and rate.quote_currency == from_currency:
            return rate, "inverse"
    return None


def _convert_amount(
    amount: tuple[float, float],
    from_currency: CurrencySpec,
    to_currency: CurrencySpec,
    rates: list[ExchangeRateReference],
) -> tuple[
    tuple[float, float] | None,
    CurrencyConversionStep | None,
    ExchangeRateReference | None,
    str | None,
]:
    """Convert an amount range; returns (bounds|None, step, used_rate, reason)."""
    if from_currency == to_currency:
        return amount, None, None, None
    found = _find_rate(rates, from_currency, to_currency)
    if found is None:
        return (
            None,
            None,
            None,
            f"no pinned exchange rate converts {from_currency.code.value} to "
            f"{to_currency.code.value}; amount stays unknown",
        )
    reference, direction = found
    if reference.rate.value_status is ValueStatus.UNKNOWN or reference.rate.rate is None:
        return (
            None,
            None,
            reference,
            f"pinned exchange rate {reference.exchange_rate_id} is unknown; "
            "amount stays unknown",
        )
    rate = reference.rate.rate
    factor = rate if direction == "direct" else 1.0 / rate
    converted = _known(amount[0] * factor, amount[1] * factor)
    step = CurrencyConversionStep(
        exchange_rate_id=reference.exchange_rate_id,
        base_currency=reference.base_currency,
        quote_currency=reference.quote_currency,
        rate=rate,
        direction=direction,
        effective_date=reference.effective_date,
        source=reference.source,
    )
    return converted, step, reference, None


# ---------------------------------------------------------------------------
# Stage-4 workload adapters
# ---------------------------------------------------------------------------
def cost_quantity_from_derived(
    estimate: Any,
    *,
    basis: str | None = None,
    unit: str | None = None,
) -> CostQuantity:
    """Adapt a stage-4 ``DerivedEstimate`` to a ``CostQuantity``.

    ``estimate`` is duck-typed (``value_status``, ``value_range``, ``unit``) so
    the cost engine does not import the workload schema at module load.
    A one-sided range (one missing bound) is treated as unknown, never zero.
    """
    unit_name = unit or str(getattr(estimate, "unit", "") or "unit")
    status = getattr(estimate, "value_status", ValueStatus.UNKNOWN)
    value_range = getattr(estimate, "value_range", None)
    if status is not ValueStatus.KNOWN or value_range is None:
        return CostQuantity.unknown(unit=unit_name, basis=basis)
    lower = getattr(value_range, "lower", None)
    upper = getattr(value_range, "upper", None)
    if lower is None or upper is None:
        note = "one-sided stage-4 range treated as unknown (missing bound is not 0)"
        combined = note if not basis else _truncate(f"{basis}; {note}")
        return CostQuantity.unknown(unit=unit_name, basis=combined)
    return CostQuantity.known(
        float(lower), float(upper), unit=unit_name, basis=basis
    )


def cost_storage_quantity_from_derived(
    estimate: Any,
    *,
    basis: str | None = None,
) -> CostQuantity:
    """Adapt a stage-4 storage estimate in bytes to a GB ``CostQuantity``.

    1 GB = 1024**3 bytes (the repository convention).  Unknown or one-sided
    estimates stay unknown; they are never collapsed to 0 GB.
    """
    quantity = cost_quantity_from_derived(estimate, basis=basis, unit="gb")
    if quantity.value_status is ValueStatus.UNKNOWN:
        return quantity
    assert quantity.lower is not None and quantity.upper is not None
    return CostQuantity.known(
        quantity.lower / BYTES_PER_GB,
        quantity.upper / BYTES_PER_GB,
        unit="gb",
        basis=quantity.basis,
    )


# ---------------------------------------------------------------------------
# Line calculation
# ---------------------------------------------------------------------------
class _Context:
    def __init__(self, request: CostRequest, catalog_snapshot: CatalogSnapshot) -> None:
        self.request = request
        self.catalog = catalog_snapshot
        self.currency = request.currency
        self.pricing = {item.id: item for item in catalog_snapshot.catalogs.pricing.items}
        self.hardware = {item.id: item for item in catalog_snapshot.catalogs.hardware.items}
        self.used_pricing: dict[str, PricingCatalogItem] = {}
        self.used_hardware: dict[str, HardwareCatalogItem] = {}
        self.used_rates: dict[str, ExchangeRateReference] = {}
        self.used_formulas: list[FormulaReference] = []
        self.conversions: list[CurrencyConversionStep] = []
        self.notes: list[str] = []
        self.assumptions: list[str] = []
        self.missing: list[MissingCostItem] = []
        self.tax_values: set[CatalogTaxInclusion] = set()
        self.token_boundary_noted = False

    def use_pricing(self, item: PricingCatalogItem) -> None:
        self.used_pricing.setdefault(item.id, item)

    def use_hardware(self, item: HardwareCatalogItem) -> None:
        self.used_hardware.setdefault(item.id, item)

    def use_rate(self, rate: ExchangeRateReference | None) -> None:
        if rate is not None:
            self.used_rates.setdefault(rate.exchange_rate_id, rate)

    def use_formula(self, formula_id: str, formula_version: str) -> FormulaReference:
        reference = FormulaReference(
            formula_id=formula_id, formula_version=formula_version
        )
        if all(
            not (
                existing.formula_id == reference.formula_id
                and existing.formula_version == reference.formula_version
            )
            for existing in self.used_formulas
        ):
            self.used_formulas.append(reference)
        return reference

    def add_note(self, text: str) -> None:
        text = _truncate(text)
        if text and text not in self.notes and len(self.notes) < 50:
            self.notes.append(text)

    def add_assumption(self, text: str) -> None:
        text = _truncate(text)
        if text and text not in self.assumptions and len(self.assumptions) < 50:
            self.assumptions.append(text)

    def record_conversion(self, step: CurrencyConversionStep | None) -> None:
        if step is None:
            return
        key = (step.exchange_rate_id, step.direction)
        if all(
            (existing.exchange_rate_id, existing.direction) != key
            for existing in self.conversions
        ):
            self.conversions.append(step)


def _line_basis(text: str) -> str:
    return _truncate(text, 500)


def _tax_of(item: PricingCatalogItem | None) -> TaxInclusion | None:
    if item is None:
        return None
    if item.tax_inclusion is CatalogTaxInclusion.INCLUDED:
        return TaxInclusion.INCLUDED
    if item.tax_inclusion is CatalogTaxInclusion.EXCLUDED:
        return TaxInclusion.EXCLUDED
    return TaxInclusion.UNKNOWN


def _unknown_line(
    ctx: _Context,
    line: CostLineRequest,
    *,
    period: Literal["one_time", "monthly"] | None,
    reason: str,
    pricing_item: PricingCatalogItem | None = None,
    hardware_item: HardwareCatalogItem | None = None,
    formula_ref: FormulaReference | None = None,
) -> CostLineResult:
    reason = _truncate(reason)
    amount = _money_unknown(ctx.currency)
    basis = _line_basis(f"line '{line.label}' not priced: {reason}")
    assumptions = list(line.assumptions)[:50]
    sources: list[str] = []
    for item in (pricing_item, hardware_item):
        if item is not None:
            sources.extend(_item_source(item))
    confidence = line.confidence or (
        pricing_item.confidence
        if pricing_item is not None
        else hardware_item.confidence
        if hardware_item is not None
        else Confidence.LOW
    )
    result = CostLineResult(
        line_id=line.line_id,
        label=line.label,
        origin=line.origin,
        kind=line.kind,
        category=line.category,
        period=period,
        amount=amount,
        is_unknown=True,
        basis=basis,
        assumptions=assumptions,
        sources=sources,
        confidence=confidence,
        catalog_item_id=pricing_item.id if pricing_item is not None else None,
        hardware_item_id=hardware_item.id if hardware_item is not None else None,
        formula_ref=formula_ref,
        conversion=None,
        tax_inclusion=_tax_of(pricing_item),
        reason=reason,
    )
    ctx.missing.append(
        MissingCostItem(
            item_id=line.line_id,
            label=_truncate(f"missing input for cost line '{line.label}'", 200),
            reason=reason,
            required=line.required,
            period=period,
            line_id=line.line_id,
        )
    )
    return result


def _known_line(
    ctx: _Context,
    line: CostLineRequest,
    *,
    period: Literal["one_time", "monthly"],
    amount: tuple[float, float],
    basis: str,
    pricing_item: PricingCatalogItem,
    hardware_item: HardwareCatalogItem | None,
    formula_ref: FormulaReference | None,
    conversion: CurrencyConversionStep | None,
    extra_sources: list[str] | None = None,
) -> CostLineResult:
    sources = _item_source(pricing_item)
    if hardware_item is not None:
        sources.extend(_item_source(hardware_item))
    if extra_sources:
        sources.extend(extra_sources)
    # de-duplicate while keeping order
    unique_sources: list[str] = []
    for source in sources:
        if source not in unique_sources and len(unique_sources) < 50:
            unique_sources.append(source)
    return CostLineResult(
        line_id=line.line_id,
        label=line.label,
        origin=line.origin,
        kind=line.kind,
        category=line.category,
        period=period,
        amount=_money_known(amount, ctx.currency),
        is_unknown=False,
        basis=_line_basis(basis),
        assumptions=list(line.assumptions)[:50],
        sources=unique_sources,
        confidence=line.confidence or pricing_item.confidence,
        catalog_item_id=pricing_item.id,
        hardware_item_id=hardware_item.id if hardware_item is not None else None,
        formula_ref=formula_ref,
        conversion=conversion,
        tax_inclusion=_tax_of(pricing_item),
        reason=None,
    )


def _cost_type_of(item: PricingCatalogItem) -> PricingCostType:
    if item.cost_type is not None:
        return item.cost_type
    # Unclassified rows default to OTHER; one-time periods are only inferred
    # from an explicit one-time cost_type, never guessed from a price unit.
    return PricingCostType.OTHER


def _period_for(item: PricingCatalogItem) -> Literal["one_time", "monthly"]:
    return "one_time" if _cost_type_of(item) in _ONE_TIME_COST_TYPES else "monthly"


def _price_ref(
    ctx: _Context,
    item: PricingCatalogItem,
    line: CostLineRequest,
    *,
    require_known_price: bool = True,
) -> tuple[
    tuple[float, float] | None,
    CurrencySpec | None,
    CurrencyConversionStep | None,
    FormulaReference | None,
    str | None,
]:
    """Apply origin policy, price status and currency conversion to a price."""
    currency = _currency_of_item(item)
    cost_type = _cost_type_of(item)
    period = _period_for(item)
    if item.source_url == "unknown" or not item.source_url:
        return (
            None,
            currency,
            None,
            None,
            f"pricing item '{item.id}' has no source_url; an unsourced price is not used",
        )
    if line.origin is CostLineOrigin.LOCAL_EXISTING_RESOURCE:
        if item.price_kind is not PriceKind.OPPORTUNITY_COST:
            return (
                None,
                currency,
                None,
                None,
                f"existing resource cost requires price_kind=opportunity_cost; "
                f"pricing item '{item.id}' is {item.price_kind.value if item.price_kind else 'unset'} "
                "(purchase prices are not reused as opportunity cost)",
            )
    elif item.price_kind is PriceKind.OPPORTUNITY_COST:
        return (
            None,
            currency,
            None,
            None,
            f"pricing item '{item.id}' is an opportunity cost; it cannot be used as "
            f"a {line.origin.value} price",
        )
    elif line.origin is CostLineOrigin.CLOUD_OR_API and item.price_kind in {
        PriceKind.PURCHASE,
        PriceKind.OTHER,
    }:
        return (
            None,
            currency,
            None,
            None,
            f"cloud/API line requires price_kind=cloud_recurring or api_usage; "
            f"pricing item '{item.id}' is {item.price_kind.value}",
        )
    elif line.origin is CostLineOrigin.LOCAL_NEW_PURCHASE and item.price_kind in {
        PriceKind.CLOUD_RECURRING,
        PriceKind.API_USAGE,
    }:
        return (
            None,
            currency,
            None,
            None,
            f"local_new_purchase does not take a {item.price_kind.value} price; "
            f"pricing item '{item.id}' is an external service price "
            "(use origin=cloud_or_api)",
        )
    if line.origin is CostLineOrigin.CLOUD_OR_API and period == "one_time":
        return (
            None,
            currency,
            None,
            None,
            f"pricing item '{item.id}' has cost_type={cost_type.value} (one-time); a "
            "cloud/API line requires a recurring service price",
        )
    if require_known_price:
        if item.price.status is ValueStatus.UNKNOWN:
            return (
                None,
                currency,
                None,
                None,
                f"catalog price for '{item.id}' is unknown (never treated as 0)",
            )
        if item.price.lower is None or item.price.upper is None:
            return (
                None,
                currency,
                None,
                None,
                f"catalog price for '{item.id}' has no known bounds",
            )
        if currency is None:
            return (
                None,
                currency,
                None,
                None,
                f"pricing item '{item.id}' has no concrete currency",
            )
        price = _known(item.price.lower, item.price.upper)
        converted, step, used_rate, reason = _convert_amount(
            price, currency, ctx.currency, ctx.request.exchange_rates
        )
        ctx.use_rate(used_rate)
        ctx.record_conversion(step)
        if converted is None:
            return None, currency, step, None, reason
        formula_ref = None
        if step is not None:
            formula_ref = ctx.use_formula(
                CURRENCY_CONVERSION_FORMULA_ID, CURRENCY_CONVERSION_FORMULA_VERSION
            )
        return converted, currency, step, formula_ref, None
    return None, currency, None, None, None


def _note_token_boundary(ctx: _Context, item: PricingCatalogItem) -> None:
    cost_type = _cost_type_of(item)
    if cost_type in {
        PricingCostType.MODEL_API_INPUT_TOKENS,
        PricingCostType.MODEL_API_OUTPUT_TOKENS,
        PricingCostType.MODEL_API_CACHED_INPUT_TOKENS,
        PricingCostType.RETRIEVAL,
    } and not ctx.token_boundary_noted:
        ctx.token_boundary_noted = True
        ctx.add_note(
            "Model API billing boundary: input tokens, output tokens, cached input "
            "tokens and retrieval are separate priced lines; no cache hit share, "
            "retrieval usage or token count is assumed unless its own line is supplied."
        )


def _calculate_catalog_price(
    ctx: _Context, line: CostLineRequest
) -> CostLineResult:
    item = ctx.pricing.get(line.pricing_item_id)
    if item is None:
        return _unknown_line(
            ctx,
            line,
            period=None,
            reason=f"pricing item '{line.pricing_item_id}' not found in catalog snapshot",
        )
    ctx.use_pricing(item)
    period = _period_for(item)
    price, _currency, step, formula_ref, reason = _price_ref(ctx, item, line)
    if price is None:
        return _unknown_line(
            ctx,
            line,
            period=period,
            reason=reason or "price is unknown",
            pricing_item=item,
            formula_ref=formula_ref,
        )
    quantity = line.quantity
    if quantity.value_status is ValueStatus.UNKNOWN:
        return _unknown_line(
            ctx,
            line,
            period=period,
            reason=(
                "quantity is unknown"
                + (f" ({quantity.basis})" if quantity.basis else "")
                + "; never treated as 0"
            ),
            pricing_item=item,
            formula_ref=formula_ref,
        )
    assert quantity.lower is not None and quantity.upper is not None
    factor = _price_unit_factor(item.price_unit, quantity.unit)
    if factor is None:
        return _unknown_line(
            ctx,
            line,
            period=period,
            reason=(
                f"price_unit '{item.price_unit}' is not convertible from quantity "
                f"unit '{quantity.unit}'"
            ),
            pricing_item=item,
            formula_ref=formula_ref,
        )
    amount = _mul(price, (quantity.lower * factor, quantity.upper * factor))
    monthly_divisor = 12.0 if item.price_unit == "per_year" and period == "monthly" else 1.0
    if monthly_divisor != 1.0:
        amount = _div(amount, monthly_divisor)
        ctx.add_note(
            f"Line '{line.line_id}': price_unit=per_year is spread over 12 months "
            "for the monthly cost."
        )
    if item.price_unit == "per_gb_month" and quantity.unit == "gb":
        ctx.add_assumption(
            f"Line '{line.line_id}': quantity unit 'gb' is billed as GB-month "
            "(one month of provisioned storage per supplied GB)."
        )
    _note_token_boundary(ctx, item)
    basis = (
        f"{_fmt(item.price.lower if item.price.lower is not None else 0)}-"
        f"{_fmt(item.price.upper if item.price.upper is not None else 0)} "
        f"{_currency.code.value if _currency else '?'}/{item.price_unit} "
        f"(item {item.id}@{item.version}) x {_fmt(quantity.lower)}-{_fmt(quantity.upper)} "
        f"{quantity.unit}"
    )
    if step is not None:
        basis += f"; converted via {step.exchange_rate_id} ({step.direction})"
    basis += f"; period={period}"
    ctx.add_assumption(
        f"Line '{line.line_id}' uses {period} price {item.id}@{item.version} "
        f"(region={item.region}, effective={item.effective_date})."
    )
    if quantity.basis:
        ctx.add_assumption(_truncate(f"Line '{line.line_id}' quantity basis: {quantity.basis}"))
    return _known_line(
        ctx,
        line,
        period=period,
        amount=amount,
        basis=basis,
        pricing_item=item,
        hardware_item=None,
        formula_ref=formula_ref,
        conversion=step,
    )


def _calculate_hardware_depreciation(
    ctx: _Context, line: CostLineRequest
) -> CostLineResult:
    hardware_item: HardwareCatalogItem | None = None
    if line.hardware_item_id is not None:
        hardware_item = ctx.hardware.get(line.hardware_item_id)
        if hardware_item is None:
            return _unknown_line(
                ctx,
                line,
                period="monthly",
                reason=f"hardware item '{line.hardware_item_id}' not found in catalog snapshot",
            )
        ctx.use_hardware(hardware_item)
    item = ctx.pricing.get(line.pricing_item_id)
    if item is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=f"pricing item '{line.pricing_item_id}' not found in catalog snapshot",
            hardware_item=hardware_item,
            formula_ref=ctx.use_formula(
                HARDWARE_DEPRECIATION_FORMULA_ID, HARDWARE_DEPRECIATION_FORMULA_VERSION
            ),
        )
    ctx.use_pricing(item)
    formula_ref = ctx.use_formula(
        HARDWARE_DEPRECIATION_FORMULA_ID, HARDWARE_DEPRECIATION_FORMULA_VERSION
    )
    cost_type = _cost_type_of(item)
    if cost_type not in _ONE_TIME_COST_TYPES:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"hardware_depreciation requires a one-time hardware/construction "
                f"purchase price item; '{item.id}' has cost_type={cost_type.value}"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if item.price_kind in {
        PriceKind.OPPORTUNITY_COST,
        PriceKind.CLOUD_RECURRING,
        PriceKind.API_USAGE,
    }:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"hardware_depreciation requires a purchase price "
                f"(price_kind=purchase or unset); '{item.id}' has "
                f"price_kind={item.price_kind.value}"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    _currency = _currency_of_item(item)
    if item.source_url == "unknown" or not item.source_url:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"pricing item '{item.id}' has no source_url; an unsourced price "
                "is not used"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if item.price.status is ValueStatus.UNKNOWN:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"catalog purchase price for '{item.id}' is unknown "
                "(never treated as 0)"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if item.price.lower is None or item.price.upper is None or _currency is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=f"catalog purchase price for '{item.id}' has no known bounds",
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    converted_price, conv_step, used_rate, conv_reason = _convert_amount(
        _known(item.price.lower, item.price.upper),
        _currency,
        ctx.currency,
        ctx.request.exchange_rates,
    )
    ctx.use_rate(used_rate)
    ctx.record_conversion(conv_step)
    if converted_price is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=conv_reason or "currency conversion failed",
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if conv_step is not None:
        ctx.use_formula(
            CURRENCY_CONVERSION_FORMULA_ID, CURRENCY_CONVERSION_FORMULA_VERSION
        )
    if line.useful_life_years is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                "useful_life_years is unknown (not supplied); depreciation is not "
                "fabricated"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    quantity = line.quantity
    if quantity.value_status is ValueStatus.UNKNOWN:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                "hardware quantity is unknown"
                + (f" ({quantity.basis})" if quantity.basis else "")
                + "; never treated as 0"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    assert quantity.lower is not None and quantity.upper is not None
    factor = _price_unit_factor(item.price_unit, quantity.unit)
    if factor is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"price_unit '{item.price_unit}' is not convertible from quantity "
                f"unit '{quantity.unit}'"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    annual = _mul(
        converted_price, (quantity.lower * factor, quantity.upper * factor)
    )
    annual = _div(annual, line.useful_life_years)
    monthly = _div(annual, 12.0)
    ctx.add_note(
        f"Line '{line.line_id}': annual_depreciation = purchase_price x quantity / "
        f"useful_life_years={_fmt(line.useful_life_years)}; monthly = annual / 12. "
        "Depreciation is an annualized accounting view; do not add it on top of the "
        "same one-time purchase line."
    )
    if quantity.basis:
        ctx.add_assumption(_truncate(f"Line '{line.line_id}' quantity basis: {quantity.basis}"))
    basis = (
        f"purchase {_fmt(item.price.lower or 0)}-{_fmt(item.price.upper or 0)} "
        f"{_currency.code.value}/{item.price_unit} (item {item.id}@{item.version}) x "
        f"{_fmt(quantity.lower)}-{_fmt(quantity.upper)} {quantity.unit} / "
        f"useful_life_years {_fmt(line.useful_life_years)} / 12 months"
    )
    if conv_step is not None:
        basis += f"; converted via {conv_step.exchange_rate_id} ({conv_step.direction})"
    return _known_line(
        ctx,
        line,
        period="monthly",
        amount=monthly,
        basis=basis,
        pricing_item=item,
        hardware_item=hardware_item,
        formula_ref=formula_ref,
        conversion=conv_step,
    )


def _calculate_hardware_energy(ctx: _Context, line: CostLineRequest) -> CostLineResult:
    formula_ref = ctx.use_formula(ENERGY_COST_FORMULA_ID, ENERGY_COST_FORMULA_VERSION)
    hardware_item: HardwareCatalogItem | None = None
    if line.hardware_item_id is not None:
        hardware_item = ctx.hardware.get(line.hardware_item_id)
        if hardware_item is None:
            return _unknown_line(
                ctx,
                line,
                period="monthly",
                reason=f"hardware item '{line.hardware_item_id}' not found in catalog snapshot",
                formula_ref=formula_ref,
            )
        ctx.use_hardware(hardware_item)
    item = ctx.pricing.get(line.pricing_item_id)
    if item is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=f"pricing item '{line.pricing_item_id}' not found in catalog snapshot",
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    ctx.use_pricing(item)
    if item.source_url == "unknown" or item.price.status is ValueStatus.UNKNOWN:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"electricity price '{item.id}' is unknown"
                if item.price.status is ValueStatus.UNKNOWN and item.source_url != "unknown"
                else f"pricing item '{item.id}' has no source_url; an unsourced price is not used"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if item.price_kind is PriceKind.OPPORTUNITY_COST:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"pricing item '{item.id}' is an opportunity cost; energy requires "
                "an electricity price row"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if item.price.lower is None or item.price.upper is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=f"electricity price '{item.id}' has no known bounds",
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    currency = _currency_of_item(item)
    if currency is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=f"pricing item '{item.id}' has no concrete currency",
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    energy_factor = {"per_kwh": 1.0, "per_mwh": 1.0 / 1000}.get(item.price_unit)
    if energy_factor is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                f"price_unit '{item.price_unit}' is not an electricity unit "
                "(expected per_kwh)"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    converted_price, conv_step, used_rate, conv_reason = _convert_amount(
        _known(item.price.lower, item.price.upper),
        currency,
        ctx.currency,
        ctx.request.exchange_rates,
    )
    ctx.use_rate(used_rate)
    ctx.record_conversion(conv_step)
    if converted_price is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=conv_reason or "currency conversion failed",
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if conv_step is not None:
        ctx.use_formula(
            CURRENCY_CONVERSION_FORMULA_ID, CURRENCY_CONVERSION_FORMULA_VERSION
        )
    power = hardware_item.specs.power_watts if hardware_item is not None else None
    if power is None or power.status is ValueStatus.UNKNOWN or power.value is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                "hardware power_watts is unknown in the hardware catalog; energy "
                "cost is not fabricated"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    if line.hours_per_year is None:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                "hours_per_year is unknown (not supplied); energy cost is not "
                "fabricated"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    quantity = line.quantity
    if quantity.value_status is ValueStatus.UNKNOWN:
        return _unknown_line(
            ctx,
            line,
            period="monthly",
            reason=(
                "hardware quantity is unknown"
                + (f" ({quantity.basis})" if quantity.basis else "")
                + "; never treated as 0"
            ),
            pricing_item=item,
            hardware_item=hardware_item,
            formula_ref=formula_ref,
        )
    assert quantity.lower is not None and quantity.upper is not None
    kwh_factor = power.value / 1000.0 * line.hours_per_year
    kwh = (quantity.lower * kwh_factor, quantity.upper * kwh_factor)
    annual = _mul(converted_price, kwh)
    annual = _known(annual[0] * energy_factor, annual[1] * energy_factor)
    monthly = _div(annual, 12.0)
    ctx.add_assumption(
        _truncate(
            f"Line '{line.line_id}': energy uses caller hours_per_year="
            f"{_fmt(line.hours_per_year)} and catalog power_watts={_fmt(power.value)} "
            f"W (hardware {hardware_item.id if hardware_item else '?'}); monthly = "
            "annual_energy_cost / 12."
        )
    )
    if quantity.basis:
        ctx.add_assumption(_truncate(f"Line '{line.line_id}' quantity basis: {quantity.basis}"))
    basis = (
        f"power {_fmt(power.value)} W / 1000 x {_fmt(line.hours_per_year)} h/year x "
        f"{_fmt(quantity.lower)}-{_fmt(quantity.upper)} {quantity.unit} x "
        f"{_fmt(item.price.lower)}-{_fmt(item.price.upper)} {currency.code.value}/"
        f"{item.price_unit} (item {item.id}@{item.version}); annual energy / 12 months"
    )
    if conv_step is not None:
        basis += f"; converted via {conv_step.exchange_rate_id} ({conv_step.direction})"
    return _known_line(
        ctx,
        line,
        period="monthly",
        amount=monthly,
        basis=basis,
        pricing_item=item,
        hardware_item=hardware_item,
        formula_ref=formula_ref,
        conversion=conv_step,
    )


def _calculate_line(ctx: _Context, line: CostLineRequest) -> CostLineResult:
    if line.kind is CostLineKind.HARDWARE_DEPRECIATION:
        result = _calculate_hardware_depreciation(ctx, line)
    elif line.kind is CostLineKind.HARDWARE_ENERGY:
        result = _calculate_hardware_energy(ctx, line)
    else:
        result = _calculate_catalog_price(ctx, line)
    if not result.is_unknown:
        # Tax basis is only collected for lines that were actually priced.
        item = ctx.pricing.get(line.pricing_item_id)
        if item is not None:
            ctx.tax_values.add(
                item.tax_inclusion or CatalogTaxInclusion.UNKNOWN
            )
    return result


# ---------------------------------------------------------------------------
# Budget assessment
# ---------------------------------------------------------------------------
def _assess_budget(
    budget: CostBudget,
    cost: MoneyRange,
    currency: CurrencySpec,
) -> BudgetAssessment:
    budget_known = (
        budget.amount.value_status is ValueStatus.KNOWN
        and budget.amount.lower is not None
        and budget.amount.upper is not None
    )
    cost_known = (
        cost.value_status is ValueStatus.KNOWN
        and cost.lower is not None
        and cost.upper is not None
    )
    if not budget_known:
        status = BudgetStatus.BUDGET_UNKNOWN
    elif not cost_known:
        status = BudgetStatus.COST_UNKNOWN
    else:
        assert cost.lower is not None and cost.upper is not None
        assert budget.amount.lower is not None and budget.amount.upper is not None
        if cost.upper <= budget.amount.lower:
            status = BudgetStatus.WITHIN
        elif cost.lower > budget.amount.upper:
            status = BudgetStatus.EXCEEDS
        else:
            status = BudgetStatus.CROSSES
    satisfied = status is BudgetStatus.WITHIN
    overspend_risk = not satisfied
    label = "hard cap" if budget.is_hard_cap else "soft target"
    if status is BudgetStatus.WITHIN:
        message = (
            f"{label} satisfied: cost upper bound {_fmt(cost.upper or 0)} <= budget "
            f"lower bound {_fmt(budget.amount.lower or 0)} "
            f"(period={budget.period}, currency={currency.code.value})."
        )
    elif status is BudgetStatus.COST_UNKNOWN:
        message = (
            f"{label} not proven satisfied: cost range is unknown; unknown is never "
            "treated as 0 or as within budget."
        )
    elif status is BudgetStatus.BUDGET_UNKNOWN:
        message = (
            f"{label} not proven satisfied: budget amount is unknown; unknown is "
            "never treated as 0 or as within budget."
        )
    elif status is BudgetStatus.EXCEEDS:
        message = (
            f"{label} not satisfied: cost lower bound {_fmt(cost.lower or 0)} exceeds "
            f"budget upper bound {_fmt(budget.amount.upper or 0)} "
            f"(period={budget.period}, currency={currency.code.value})."
        )
    else:
        message = (
            f"{label} not satisfied: cost range {_fmt(cost.lower or 0)}-"
            f"{_fmt(cost.upper or 0)} crosses budget {_fmt(budget.amount.lower or 0)}-"
            f"{_fmt(budget.amount.upper or 0)}; the cost upper bound is not proven "
            "<= the budget lower bound."
        )
    if not budget.is_hard_cap:
        message = (
            f"{message} Soft budget target retained as an advisory overspend risk."
        )
    return BudgetAssessment(
        name=budget.name,
        period=budget.period,
        is_hard_cap=budget.is_hard_cap,
        budget=budget.amount,
        cost=cost,
        status=status,
        satisfied=satisfied,
        overspend_risk=overspend_risk,
        message=_truncate(message, 500),
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def calculate_cost(
    request: CostRequest,
    catalog_snapshot: CatalogSnapshot,
) -> CostResult:
    """Calculate a deterministic, traceable cost estimate.

    The same ``(request, catalog_snapshot)`` pair always yields the same
    estimate, per-line results, budget assessments and cost snapshot (content
    digest + deterministic snapshot id when none is supplied).
    """
    ctx = _Context(request, catalog_snapshot)
    currency = request.currency

    line_results: list[CostLineResult] = []
    for line in request.lines:
        line_results.append(_calculate_line(ctx, line))

    # ------------------------------------------------------------------
    # Period aggregation: unknown required lines make the period unknown;
    # unknown optional lines are excluded from sums (never counted as 0).
    # ------------------------------------------------------------------
    period_lines: dict[str, list[CostLineResult]] = {
        "one_time": [r for r in line_results if r.period == "one_time"],
        "monthly": [r for r in line_results if r.period == "monthly"],
    }
    # A required line whose catalog item is missing has period=None: we cannot
    # tell whether it is one-time or monthly, so neither period can be claimed
    # known (the missing cost must not silently disappear from the sums).
    unattributed_required = [
        r
        for r in line_results
        if r.is_unknown and r.period is None and r.line_id in _required_ids(request)
    ]
    periods: dict[str, tuple[float, float] | None] = {}
    for period_name in ("one_time", "monthly"):
        results = period_lines[period_name]
        if unattributed_required:
            periods[period_name] = None
            continue
        if not results:
            periods[period_name] = (0.0, 0.0)
            ctx.add_note(
                f"No {period_name} cost lines were supplied; the {period_name} "
                "period is a structural 0 range (not a substitute for an unknown price)."
            )
            continue
        required_unknown = [
            r for r in results if r.is_unknown and r.line_id in _required_ids(request)
        ]
        if required_unknown:
            periods[period_name] = None
            continue
        total: tuple[float, float] = (0.0, 0.0)
        for result in results:
            if result.is_unknown:
                ctx.add_note(
                    f"Optional unknown line '{result.line_id}' excluded from the "
                    f"{period_name} sum; listed in missing_items."
                )
                continue
            assert result.amount.lower is not None and result.amount.upper is not None
            total = (
                total[0] + result.amount.lower,
                total[1] + result.amount.upper,
            )
        periods[period_name] = total

    one_time_bounds = periods["one_time"]
    monthly_bounds = periods["monthly"]
    one_time = (
        _money_known(one_time_bounds, currency)
        if one_time_bounds is not None
        else _money_unknown(currency)
    )
    monthly = (
        _money_known(monthly_bounds, currency)
        if monthly_bounds is not None
        else _money_unknown(currency)
    )
    status = (
        CostStatus.UNKNOWN
        if one_time_bounds is None and monthly_bounds is None
        else CostStatus.ESTIMATED
    )

    # Annual = one_time + monthly * 12; unknown parts keep the annual unknown.
    if one_time_bounds is not None and monthly_bounds is not None:
        annual_bounds = (
            one_time_bounds[0] + monthly_bounds[0] * 12.0,
            one_time_bounds[1] + monthly_bounds[1] * 12.0,
        )
        annual = _money_known(annual_bounds, currency)
    else:
        annual_bounds = None
        annual = _money_unknown(currency)
    annual_ref = ctx.use_formula(ANNUAL_COST_FORMULA_ID, ANNUAL_COST_FORMULA_VERSION)

    # ------------------------------------------------------------------
    # Mixed solutions: local (new purchase / existing resource) and
    # external (cloud/API) costs are subtotalled separately per origin.
    # ------------------------------------------------------------------
    required_ids = _required_ids(request)
    segments: list[CostSegment] = []
    for origin in CostLineOrigin:
        origin_results = [r for r in line_results if r.origin is origin]
        if not origin_results:
            continue
        segment_periods: dict[str, tuple[float, float] | None] = {}
        segment_unattributed = [
            r
            for r in origin_results
            if r.is_unknown and r.period is None and r.line_id in required_ids
        ]
        for period_name in ("one_time", "monthly"):
            p_results = [r for r in origin_results if r.period == period_name]
            if segment_unattributed:
                segment_periods[period_name] = None
            elif not p_results:
                segment_periods[period_name] = (0.0, 0.0)
            elif any(
                r.is_unknown and r.line_id in required_ids for r in p_results
            ):
                segment_periods[period_name] = None
            else:
                seg_total: tuple[float, float] = (0.0, 0.0)
                for r in p_results:
                    if r.is_unknown:
                        continue
                    assert r.amount.lower is not None and r.amount.upper is not None
                    seg_total = (
                        seg_total[0] + r.amount.lower,
                        seg_total[1] + r.amount.upper,
                    )
                segment_periods[period_name] = seg_total
        seg_one = segment_periods["one_time"]
        seg_month = segment_periods["monthly"]
        if seg_one is not None and seg_month is not None:
            seg_annual = _money_known(
                (seg_one[0] + seg_month[0] * 12.0, seg_one[1] + seg_month[1] * 12.0),
                currency,
            )
        else:
            seg_annual = _money_unknown(currency)
        if seg_one is None and seg_month is None:
            seg_completeness = CostCompleteness.UNKNOWN
        elif (
            any(r.is_unknown for r in origin_results)
            or seg_one is None
            or seg_month is None
        ):
            seg_completeness = CostCompleteness.PARTIAL
        else:
            seg_completeness = CostCompleteness.COMPLETE
        segments.append(
            CostSegment(
                origin=origin,
                completeness=seg_completeness,
                one_time=(
                    _money_known(seg_one, currency)
                    if seg_one is not None
                    else _money_unknown(currency)
                ),
                monthly=(
                    _money_known(seg_month, currency)
                    if seg_month is not None
                    else _money_unknown(currency)
                ),
                annual=seg_annual,
                line_ids=[r.line_id for r in origin_results],
            )
        )
    if len(segments) > 1:
        ctx.add_note(
            "Mixed solution: local_new_purchase, local_existing_resource and "
            "cloud_or_api costs are subtotalled separately in segments; no external "
            "price is reused as a local cost."
        )

    # ------------------------------------------------------------------
    # Unit task cost = annual / (successful_tasks_per_month * 12)
    # Unit request cost = annual / (monthly_requests * 12)
    # ------------------------------------------------------------------
    unit_task: MoneyRange | None = None
    unit_request: MoneyRange | None = None
    if request.unit_task_basis is not None:
        basis = request.unit_task_basis
        tasks = basis.successful_tasks_per_month
        ctx.use_formula(UNIT_TASK_COST_FORMULA_ID, UNIT_TASK_COST_FORMULA_VERSION)
        if status is CostStatus.UNKNOWN or annual_bounds is None:
            unit_task = _money_unknown(currency)
        elif tasks.value_status is ValueStatus.UNKNOWN or tasks.value is None:
            unit_task = _money_unknown(currency)
            ctx.missing.append(
                MissingCostItem(
                    item_id="unit-task-basis",
                    label="successful_tasks_per_month for unit task cost",
                    reason=(
                        "successful_tasks_per_month is unknown; unit_task_cost stays "
                        "unknown (never divided by an assumed denominator)"
                    ),
                    required=True,
                    period=None,
                    line_id=None,
                )
            )
        else:
            denominator = tasks.value * 12.0
            unit_task = _money_known(_div(annual_bounds, denominator), currency)
    if request.monthly_requests is not None:
        requests = request.monthly_requests
        if status is CostStatus.UNKNOWN or annual_bounds is None:
            unit_request = _money_unknown(currency)
        elif requests.value_status is ValueStatus.UNKNOWN:
            unit_request = _money_unknown(currency)
            ctx.missing.append(
                MissingCostItem(
                    item_id="unit-request-basis",
                    label="monthly_requests for unit request cost",
                    reason=(
                        "monthly_requests is unknown; unit_request_cost stays unknown "
                        "(never divided by an assumed denominator)"
                    ),
                    required=True,
                    period=None,
                    line_id=None,
                )
            )
        else:
            assert requests.lower is not None and requests.upper is not None
            # Division by a positive range: lower annual / upper requests,
            # upper annual / lower requests.
            unit_request = _money_known(
                (
                    annual_bounds[0] / (requests.upper * 12.0),
                    annual_bounds[1] / (requests.lower * 12.0),
                ),
                currency,
            )

    # ------------------------------------------------------------------
    # Cost items, categories, tax and completeness
    # ------------------------------------------------------------------
    cost_items: list[CostItem] = []
    for result in line_results:
        amount = result.amount
        if status is CostStatus.UNKNOWN and amount.value_status is ValueStatus.KNOWN:
            # CostEstimate contract: status=unknown requires every cost_item to
            # be unknown.  The per-line known value stays in result.lines.
            amount = _money_unknown(currency)
        cost_items.append(
            CostItem(
                item_id=result.line_id,
                category=result.category,
                label=_truncate(result.label, 200),
                amount=amount,
                basis=_truncate(result.basis, 500),
                assumptions=list(result.assumptions),
                sources=list(result.sources),
                confidence=result.confidence,
                catalog_item_id=result.catalog_item_id,
                formula_ref=result.formula_ref,
            )
        )

    included_categories: list[CostCategory] = []
    if status is not CostStatus.UNKNOWN:
        for result in line_results:
            if not result.is_unknown and result.category not in included_categories:
                included_categories.append(result.category)
    excluded_categories = [
        category for category in CostCategory if category not in included_categories
    ]

    if status is CostStatus.UNKNOWN:
        completeness = CostCompleteness.UNKNOWN
    elif ctx.missing:
        completeness = CostCompleteness.PARTIAL
    else:
        completeness = CostCompleteness.COMPLETE

    tax_inclusion: TaxInclusion
    if ctx.tax_values == {CatalogTaxInclusion.INCLUDED}:
        tax_inclusion = TaxInclusion.INCLUDED
    elif ctx.tax_values == {CatalogTaxInclusion.EXCLUDED}:
        tax_inclusion = TaxInclusion.EXCLUDED
    else:
        tax_inclusion = TaxInclusion.UNKNOWN
    if request.tax_basis is not None:
        tax_basis = request.tax_basis
    elif tax_inclusion is TaxInclusion.INCLUDED:
        tax_basis = "all used pricing items declare tax_inclusion=included (tax included)"
    elif tax_inclusion is TaxInclusion.EXCLUDED:
        tax_basis = "all used pricing items declare tax_inclusion=excluded (tax excluded)"
    else:
        tax_basis = "tax basis is unknown or mixed across used pricing items"

    # ------------------------------------------------------------------
    # Assumptions and notes
    # ------------------------------------------------------------------
    ctx.add_note(
        "annual = one_time + monthly * 12 (annual_cost_aggregation@"
        f"{ANNUAL_COST_FORMULA_VERSION}); one_time and monthly stay independently "
        "reported."
    )
    ctx.add_note(
        "Unknown prices, quantities, rates or missing inputs are never treated as 0; "
        "required unknown lines make the period unknown, optional unknown lines are "
        "excluded from sums."
    )
    ctx.add_assumption(
        f"Costs are computed only from catalog snapshot '{catalog_snapshot.snapshot_id}' "
        f"(content_digest {catalog_snapshot.content_digest}); items without a source "
        "URL are never priced."
    )
    ctx.add_assumption(
        "Hardware count, utilization hours, redundancy, power draw, electricity price, "
        "operations hours and useful life are caller assumptions (or catalog specs); "
        "the engine does not invent them."
    )
    for assumption in request.assumptions:
        ctx.add_assumption(assumption)
    if status is CostStatus.UNKNOWN:
        ctx.add_note(
            "Both one_time and monthly periods are unknown; cost_items therefore carry "
            "value_status=unknown per the CostEstimate contract (per-line known values "
            "remain in result.lines)."
        )
    double_count_ids = {
        line.pricing_item_id
        for line in request.lines
        if line.kind is CostLineKind.CATALOG_PRICE
        and line.origin is CostLineOrigin.LOCAL_NEW_PURCHASE
    } & {
        line.pricing_item_id
        for line in request.lines
        if line.kind is CostLineKind.HARDWARE_DEPRECIATION
    }
    for item_id in sorted(double_count_ids):
        ctx.add_note(
            f"Pricing item '{item_id}' is used by both a one-time purchase line and a "
            "hardware_depreciation line; check for double counting (depreciation is an "
            "annualized alternative view)."
        )
    if ctx.conversions:
        ctx.add_note(
            "Currency conversions are pinned: "
            + "; ".join(
                f"{step.exchange_rate_id} {step.base_currency.code.value}->"
                f"{step.quote_currency.code.value} rate={_fmt(step.rate)} "
                f"({step.direction}, effective={step.effective_date or 'unknown'}, "
                f"source={step.source or 'unknown'})"
                for step in ctx.conversions
            )
        )
    if ctx.missing:
        ctx.add_note(
            f"{len(ctx.missing)} missing/incomplete input(s) listed in missing_items."
        )

    estimate = CostEstimate(
        status=status,
        currency=currency,
        one_time=CostPeriodEstimate(period="one_time", amount=one_time),
        monthly=CostPeriodEstimate(period="monthly", amount=monthly),
        price_snapshot_id=catalog_snapshot.snapshot_id,
        formula_id=ANNUAL_COST_FORMULA_ID,
        formula_version=ANNUAL_COST_FORMULA_VERSION,
        region=request.region,
        tax_basis=tax_basis,
        includes_operations=request.includes_operations,
        includes_monitoring=request.includes_monitoring,
        includes_manual_review=request.includes_manual_review,
        included_categories=included_categories,
        excluded_categories=excluded_categories,
        confidence=request.confidence,
        assumptions=ctx.assumptions,
        notes=ctx.notes,
        tax_inclusion=tax_inclusion,
        cost_snapshot_id="pending-cost-snapshot",  # replaced after the snapshot is built
        exchange_rate=(
            next(iter(ctx.used_rates.values())) if len(ctx.used_rates) == 1 else None
        ),
        cost_items=cost_items,
        annual=annual,
        unit_task=unit_task,
        unit_task_basis=request.unit_task_basis,
        unit_request=unit_request,
        unit_request_basis=request.monthly_requests,
    )

    # ------------------------------------------------------------------
    # Immutable cost snapshot of the exact inputs used
    # ------------------------------------------------------------------
    formulas = list(ctx.used_formulas)
    if not any(
        ref.formula_id == annual_ref.formula_id
        and ref.formula_version == annual_ref.formula_version
        for ref in formulas
    ):
        formulas.append(annual_ref)
    content = CostSnapshotContent(
        catalog_snapshot_id=catalog_snapshot.snapshot_id,
        catalog_content_digest=catalog_snapshot.content_digest,
        pricing_catalog_version=catalog_snapshot.catalogs.pricing.catalog_version,
        hardware_catalog_version=catalog_snapshot.catalogs.hardware.catalog_version,
        pricing_items=tuple(ctx.used_pricing.values()),
        hardware_items=tuple(ctx.used_hardware.values()),
        exchange_rates=tuple(ctx.used_rates.values()),
        formulas=tuple(formulas),
    )
    snapshot_digest = cost_snapshot_content_digest(content)
    snapshot_id = request.snapshot_id or f"cost-snapshot-{snapshot_digest[7:19]}"
    source_versions = dict(catalog_snapshot.source_versions.root)
    source_versions.setdefault("cost_snapshot_schema", "1.0.0")
    snapshot_assumptions = tuple(
        _truncate(text)
        for text in (
            "Immutable cost snapshot: pricing/hardware items, exchange rates and "
            "formula references used by the calculation are pinned with versions and "
            "digests.",
            "Unknown prices, rates and specs stay unknown inside the snapshot; "
            "recomputing with the same input and snapshot yields the same result.",
            *request.assumptions,
        )
    )
    try:
        snapshot = build_cost_snapshot(
            content,
            snapshot_id=snapshot_id,
            created_at=request.created_at.isoformat().replace("+00:00", "Z"),
            source_versions=source_versions,
            confidence=request.confidence.value,
            trace_id=request.trace_id,
            origin=request.origin,
            assumptions=snapshot_assumptions,
        )
    except Exception as exc:  # pragma: no cover - defensive conversion
        raise CostEngineError(f"cannot build cost snapshot: {exc}") from exc

    # ------------------------------------------------------------------
    # Budgets
    # ------------------------------------------------------------------
    period_cost = {
        "one_time": one_time,
        "monthly": monthly,
        "annual": annual,
    }
    budgets = [
        _assess_budget(budget, period_cost[budget.period], currency)
        for budget in request.budgets
    ]
    # Backfill the snapshot id and budget verdicts after the snapshot is built so
    # the estimate and CostResult.budgets stay identical and deterministic.
    estimate = CostEstimate.model_validate(
        {
            **estimate.model_dump(mode="python"),
            "cost_snapshot_id": snapshot.snapshot_id,
            "budget_assessments": budgets,
        }
    )

    return CostResult(
        estimate=estimate,
        snapshot=snapshot,
        completeness=completeness,
        missing_items=ctx.missing,
        lines=line_results,
        segments=segments,
        annual=annual,
        unit_request=unit_request,
        unit_request_basis=request.monthly_requests,
        budgets=budgets,
        conversions=ctx.conversions,
        notes=ctx.notes,
        assumptions=ctx.assumptions[:50],
    )


def _required_ids(request: CostRequest) -> set[str]:
    return {line.line_id for line in request.lines if line.required}
