"""Phase 6 immutable cost snapshot and formula registry contracts.

A :class:`CostSnapshot` is a self-describing, immutable record of the exact
inputs a cost calculation used:

* the catalog snapshot it came from (id + canonical content digest);
* the concrete pricing and hardware catalog items (with unknown values kept
  as unknown, never zero);
* the exchange-rate references and the formula id/version references used;
* source versions, assumptions, confidence, trace and origin.

``content_digest`` is the SHA-256 of the canonical JSON of ``content``.  The
snapshot is immutable at the model level (``frozen=True``) and any re-built
content is detected by the digest check.

The formula registry pins formula definitions (id + version) so a recompute can
prove which formulas produced an estimate.  ``unknown_policy`` is mandatory for
every formula: unknown inputs yield unknown outputs, never a fabricated number.

Test-only prices never enter a production snapshot: when
``origin="production"`` every pricing/hardware item whose ``source_url`` carries
the test-only marker (``test-only`` path segment under ``example.invalid``) is
rejected.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, model_validator

from app.schemas.catalogs import HardwareCatalogItem, PricingCatalogItem
from app.schemas.common import (
    ArtifactId,
    Confidence,
    Digest,
    FiniteNumber,
    FormulaReference,
    MoneyRange,
    StrictBool,
    StrictModel,
    TraceId,
    UtcDatetime,
    ValueStatus,
    VersionString,
    canonical_json_digest,
    ensure_unique,
    non_blank_text,
)
from app.schemas.scoring import (
    SCORING_FORMULA_ID,
    SCORING_FORMULA_VERSION,
)


# ---------------------------------------------------------------------------
# Budget verdict contracts (shared by CostEstimate and the cost engine)
# ---------------------------------------------------------------------------
class BudgetStatus(str, Enum):
    WITHIN = "within"
    EXCEEDS = "exceeds"
    CROSSES = "crosses"
    COST_UNKNOWN = "cost_unknown"
    BUDGET_UNKNOWN = "budget_unknown"


class BudgetAssessment(StrictModel):
    """Budget verdict: a hard cap is satisfied only when the cost upper bound is
    explicitly <= the budget lower bound.  A soft cap is retained and flagged
    with overspend risk instead of being enforced."""

    name: non_blank_text(100)
    period: Literal["one_time", "monthly", "annual"]
    is_hard_cap: StrictBool
    budget: MoneyRange
    cost: MoneyRange
    status: BudgetStatus
    satisfied: StrictBool
    overspend_risk: StrictBool
    message: non_blank_text(500)


class CostQuantity(StrictModel):
    """Caller-supplied usage/device quantity range with an explicit unit.

    A known quantity requires both bounds (0 <= lower <= upper).  An unknown
    quantity carries no bounds; it is never read as 0.
    """

    value_status: ValueStatus
    lower: Annotated[FiniteNumber, Field(ge=0)] | None = None
    upper: Annotated[FiniteNumber, Field(ge=0)] | None = None
    unit: non_blank_text(50)
    basis: non_blank_text(500) | None = None

    @model_validator(mode="after")
    def _check_quantity(self) -> "CostQuantity":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.lower is not None or self.upper is not None:
                raise ValueError("unknown quantity requires lower=null and upper=null")
        else:
            if self.lower is None or self.upper is None:
                raise ValueError("known quantity requires both lower and upper")
            if self.lower > self.upper:
                raise ValueError("quantity range is inverted: lower must not exceed upper")
        return self

    @classmethod
    def known(
        cls,
        lower: float,
        upper: float,
        *,
        unit: str,
        basis: str | None = None,
    ) -> "CostQuantity":
        return cls(
            value_status=ValueStatus.KNOWN,
            lower=lower,
            upper=upper,
            unit=unit,
            basis=basis,
        )

    @classmethod
    def unknown(cls, *, unit: str, basis: str | None = None) -> "CostQuantity":
        return cls(value_status=ValueStatus.UNKNOWN, unit=unit, basis=basis)


# Imported after the budget contracts are defined: recommendation.py imports
# BudgetStatus/BudgetAssessment for CostEstimate, so defining them before this
# import breaks the costing <-> recommendation import cycle.
from app.schemas.recommendation import ExchangeRateReference  # noqa: E402


__all__ = [
    "ANNUAL_COST_FORMULA_ID",
    "ANNUAL_COST_FORMULA_VERSION",
    "BudgetAssessment",
    "BudgetStatus",
    "CostQuantity",
    "COST_SNAPSHOT_SCHEMA_ID",
    "COST_SNAPSHOT_SCHEMA_VERSION",
    "CURRENCY_CONVERSION_FORMULA_ID",
    "CURRENCY_CONVERSION_FORMULA_VERSION",
    "ENERGY_COST_FORMULA_ID",
    "ENERGY_COST_FORMULA_VERSION",
    "FORMULA_REGISTRY_SCHEMA_ID",
    "FORMULA_REGISTRY_SCHEMA_VERSION",
    "FormulaDefinition",
    "FormulaInput",
    "FormulaOutput",
    "FormulaRegistry",
    "HARDWARE_DEPRECIATION_FORMULA_ID",
    "HARDWARE_DEPRECIATION_FORMULA_VERSION",
    "TEST_ONLY_SOURCE_MARKER",
    "UNIT_TASK_COST_FORMULA_ID",
    "UNIT_TASK_COST_FORMULA_VERSION",
    "CostSnapshot",
    "CostSnapshotContent",
    "SnapshotOrigin",
    "build_cost_snapshot",
    "cost_snapshot_content_digest",
    "default_formula_registry",
    "export_cost_snapshot_schema",
    "export_formula_registry_schema",
    "is_test_only_catalog_item",
]

COST_SNAPSHOT_SCHEMA_ID = (
    "https://rag-planner.local/contracts/cost_snapshot.schema.json"
)
COST_SNAPSHOT_SCHEMA_VERSION = "1.0.0"
FORMULA_REGISTRY_SCHEMA_ID = (
    "https://rag-planner.local/contracts/formula_registry.schema.json"
)
FORMULA_REGISTRY_SCHEMA_VERSION = "1.0.0"
TEST_ONLY_SOURCE_MARKER = "test-only"
FORMULA_REGISTRY_ID = "stage6_formulas"
FORMULA_REGISTRY_VERSION = "1.0.0"

HARDWARE_DEPRECIATION_FORMULA_ID = "hardware_depreciation"
HARDWARE_DEPRECIATION_FORMULA_VERSION = "1.0.0"
ENERGY_COST_FORMULA_ID = "energy_cost"
ENERGY_COST_FORMULA_VERSION = "1.0.0"
CURRENCY_CONVERSION_FORMULA_ID = "currency_conversion"
CURRENCY_CONVERSION_FORMULA_VERSION = "1.0.0"
ANNUAL_COST_FORMULA_ID = "annual_cost_aggregation"
ANNUAL_COST_FORMULA_VERSION = "1.0.0"
UNIT_TASK_COST_FORMULA_ID = "unit_task_cost"
UNIT_TASK_COST_FORMULA_VERSION = "1.0.0"


class SnapshotOrigin(str, Enum):
    """Where a cost snapshot came from; production snapshots reject test-only quotes."""

    PRODUCTION = "production"
    TEST_ONLY = "test_only"


def is_test_only_catalog_item(item: Any) -> bool:
    """True when a catalog item is explicitly marked as a test-only fixture quote."""
    source_url = getattr(item, "source_url", "")
    return (
        isinstance(source_url, str)
        and "example.invalid" in source_url
        and TEST_ONLY_SOURCE_MARKER in source_url
    )


class CostSnapshotContent(StrictModel):
    """Everything a cost calculation consumed; digest covers exactly this object."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    catalog_snapshot_id: ArtifactId
    catalog_content_digest: Digest | None = None
    pricing_catalog_version: VersionString | None = None
    hardware_catalog_version: VersionString | None = None
    pricing_items: tuple[PricingCatalogItem, ...] = ()
    hardware_items: tuple[HardwareCatalogItem, ...] = ()
    exchange_rates: tuple[ExchangeRateReference, ...] = ()
    formulas: tuple[FormulaReference, ...] = ()

    @model_validator(mode="after")
    def _check_unique(self) -> "CostSnapshotContent":
        ensure_unique([item.id for item in self.pricing_items])
        ensure_unique([item.id for item in self.hardware_items])
        ensure_unique([item.exchange_rate_id for item in self.exchange_rates])
        ensure_unique(
            [f"{item.formula_id}@{item.formula_version}" for item in self.formulas]
        )
        return self


def cost_snapshot_content_digest(content: CostSnapshotContent) -> str:
    """Canonical SHA-256 digest of the snapshot content."""
    return canonical_json_digest(content.model_dump(mode="json"))


class CostSnapshot(StrictModel):
    """Immutable, traceable record of cost-calculation inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: ArtifactId
    schema_version: Literal["1.0.0"] = COST_SNAPSHOT_SCHEMA_VERSION
    created_at: UtcDatetime
    source_versions: dict[str, VersionString]
    trace_id: TraceId | None = None
    origin: SnapshotOrigin = SnapshotOrigin.PRODUCTION
    assumptions: tuple[non_blank_text(500), ...] = ()
    confidence: Confidence
    digest_algorithm: Literal["sha256_canonical_json"] = "sha256_canonical_json"
    content_digest: Digest
    content: CostSnapshotContent

    @model_validator(mode="after")
    def _check_snapshot(self) -> "CostSnapshot":
        if not self.source_versions:
            raise ValueError("source_versions must not be empty")
        expected = cost_snapshot_content_digest(self.content)
        if self.content_digest != expected:
            raise ValueError(
                "content_digest must equal the canonical JSON SHA-256 of content"
            )
        if self.origin is SnapshotOrigin.PRODUCTION:
            test_only_ids = [
                item.id
                for item in (
                    *self.content.pricing_items,
                    *self.content.hardware_items,
                )
                if is_test_only_catalog_item(item)
            ]
            if test_only_ids:
                raise ValueError(
                    "a production cost snapshot must not contain test-only catalog "
                    f"items: {sorted(test_only_ids)}"
                )
        return self


def build_cost_snapshot(
    content: CostSnapshotContent,
    *,
    snapshot_id: str,
    created_at: str,
    source_versions: dict[str, str],
    confidence: str,
    trace_id: str | None = None,
    origin: SnapshotOrigin | str = SnapshotOrigin.PRODUCTION,
    assumptions: tuple[str, ...] = (),
) -> CostSnapshot:
    """Build a snapshot with ``content_digest`` computed from ``content``."""
    return CostSnapshot(
        snapshot_id=snapshot_id,
        created_at=created_at,
        source_versions=source_versions,
        trace_id=trace_id,
        origin=origin,
        assumptions=assumptions,
        confidence=confidence,
        content_digest=cost_snapshot_content_digest(content),
        content=content,
    )


# ---------------------------------------------------------------------------
# Formula registry
# ---------------------------------------------------------------------------
class FormulaInput(StrictModel):
    name: non_blank_text(100)
    description: non_blank_text(500)
    unit: non_blank_text(50) | None = None
    required: StrictBool = True


class FormulaOutput(StrictModel):
    name: non_blank_text(100)
    description: non_blank_text(500)
    unit: non_blank_text(50) | None = None


class FormulaDefinition(StrictModel):
    """A versioned, deterministic formula definition with an explicit unknown policy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    formula_id: ArtifactId
    formula_version: VersionString
    title: non_blank_text(200)
    description: non_blank_text(1000)
    expression: non_blank_text(1000)
    inputs: tuple[FormulaInput, ...] = Field(min_length=1, max_length=50)
    outputs: tuple[FormulaOutput, ...] = Field(min_length=1, max_length=20)
    assumptions: tuple[non_blank_text(500), ...] = ()
    unknown_policy: non_blank_text(1000)
    deterministic: Literal[True] = True
    source: non_blank_text(500) | None = None


class FormulaRegistry(StrictModel):
    """Versioned collection of formula definitions keyed by id + version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    registry_id: ArtifactId
    schema_version: Literal["1.0.0"] = FORMULA_REGISTRY_SCHEMA_VERSION
    registry_version: VersionString
    formulas: tuple[FormulaDefinition, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _check_unique(self) -> "FormulaRegistry":
        ensure_unique(
            [f"{item.formula_id}@{item.formula_version}" for item in self.formulas]
        )
        return self

    def get(self, formula_id: str, formula_version: str) -> FormulaDefinition:
        for item in self.formulas:
            if (
                item.formula_id == formula_id
                and item.formula_version == formula_version
            ):
                return item
        raise KeyError(f"formula {formula_id}@{formula_version} is not registered")


_UNKNOWN_POLICY = (
    "Any required input that is unknown makes the output unknown with null bounds "
    "(never 0). Unknown inputs are never defaulted, and only known inputs may "
    "produce numeric results; unknown stays unknown end to end."
)


def _formula(
    formula_id: str,
    formula_version: str,
    title: str,
    description: str,
    expression: str,
    inputs: tuple[tuple[str, str, str | None], ...],
    outputs: tuple[tuple[str, str, str | None], ...],
    assumptions: tuple[str, ...] = (),
) -> FormulaDefinition:
    return FormulaDefinition(
        formula_id=formula_id,
        formula_version=formula_version,
        title=title,
        description=description,
        expression=expression,
        inputs=tuple(
            FormulaInput(name=name, description=description_text, unit=unit)
            for name, description_text, unit in inputs
        ),
        outputs=tuple(
            FormulaOutput(name=name, description=description_text, unit=unit)
            for name, description_text, unit in outputs
        ),
        assumptions=assumptions,
        unknown_policy=_UNKNOWN_POLICY,
    )


def default_formula_registry() -> FormulaRegistry:
    """The stage-6 formula registry with the pinned built-in formula versions."""
    formulas = (
        _formula(
            SCORING_FORMULA_ID,
            SCORING_FORMULA_VERSION,
            "Preference weighted soft score",
            "Weighted sum of the four soft dimensions under the versioned "
            "preference rank weight scheme.",
            "weighted_score = sum(score_i * weight_i) over quality/cost/latency/"
            "ops_simplicity; weight scheme preference_rank_weight_scheme@1.0.0",
            (
                ("dimension_scores", "Four 0..1 scores keyed by dimension", "score_0_1"),
                ("dimension_weights", "Four weights under the weight scheme", "weight_0_1"),
            ),
            (("weighted_score", "Aggregate soft score in 0..1", "score_0_1"),),
        ),
        _formula(
            HARDWARE_DEPRECIATION_FORMULA_ID,
            HARDWARE_DEPRECIATION_FORMULA_VERSION,
            "Hardware depreciation",
            "Straight-line depreciation of purchased hardware over its useful life.",
            "annual_depreciation = purchase_price / useful_life_years",
            (
                ("purchase_price", "Purchase price in the cost currency", "currency"),
                ("useful_life_years", "Useful life in years", "years"),
            ),
            (("annual_depreciation", "Annual depreciation amount", "currency/year"),),
        ),
        _formula(
            ENERGY_COST_FORMULA_ID,
            ENERGY_COST_FORMULA_VERSION,
            "Energy cost",
            "Annual electricity cost of a device from its power draw and hours.",
            "annual_energy_cost = power_watts / 1000 * hours_per_year * "
            "electricity_price_per_kwh",
            (
                ("power_watts", "Device power draw", "watts"),
                ("hours_per_year", "Operating hours per year", "hours/year"),
                ("electricity_price_per_kwh", "Electricity price", "currency/kwh"),
            ),
            (("annual_energy_cost", "Annual energy cost", "currency/year"),),
        ),
        _formula(
            CURRENCY_CONVERSION_FORMULA_ID,
            CURRENCY_CONVERSION_FORMULA_VERSION,
            "Currency conversion",
            "Convert an amount with a pinned exchange-rate reference.",
            "converted_amount = amount * rate (quote_per_base)",
            (
                ("amount", "Amount in the base currency", "currency"),
                ("rate", "Exchange rate quote per base", "quote_per_base"),
            ),
            (("converted_amount", "Amount in the quote currency", "currency"),),
            ("Unknown rate keeps the converted amount unknown; no implicit rate.",),
        ),
        _formula(
            ANNUAL_COST_FORMULA_ID,
            ANNUAL_COST_FORMULA_VERSION,
            "Annual cost aggregation",
            "Yearly cost from one-time and monthly cost components.",
            "annual = one_time + monthly * 12",
            (
                ("one_time", "One-time cost range", "currency"),
                ("monthly", "Monthly cost range", "currency/month"),
            ),
            (("annual", "Annual cost range", "currency/year"),),
            ("Range bounds are combined monotonically; an unknown part stays unknown.",),
        ),
        _formula(
            UNIT_TASK_COST_FORMULA_ID,
            UNIT_TASK_COST_FORMULA_VERSION,
            "Unit task cost",
            "Cost per successful task from the annual cost and a monthly "
            "successful-task denominator.",
            "unit_task_cost = annual / (successful_tasks_per_month * 12)",
            (
                ("annual", "Annual cost range", "currency/year"),
                (
                    "successful_tasks_per_month",
                    "Successful tasks per month (positive)",
                    "successful_tasks_per_month",
                ),
            ),
            (("unit_task_cost", "Cost per successful task", "currency/task"),),
            (
                "The denominator must be a known positive quantity; an unknown "
                "denominator keeps the unit cost unknown.",
            ),
        ),
    )
    return FormulaRegistry(
        registry_id=FORMULA_REGISTRY_ID,
        registry_version=FORMULA_REGISTRY_VERSION,
        formulas=formulas,
    )


def export_cost_snapshot_schema() -> dict[str, Any]:
    """Build the immutable cost snapshot JSON Schema (Draft 2020-12)."""
    schema = CostSnapshot.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = COST_SNAPSHOT_SCHEMA_ID
    schema["title"] = "CostSnapshot"
    schema["description"] = (
        "Phase 6 immutable cost snapshot: catalog/pricing/hardware inputs, "
        "exchange rates, formula references, digest and origin."
    )
    schema["x-schema-version"] = COST_SNAPSHOT_SCHEMA_VERSION
    schema["x-test-only-source-marker"] = TEST_ONLY_SOURCE_MARKER
    schema["x-semantics"] = {
        "immutability": (
            "Models are frozen and content_digest is the SHA-256 of canonical JSON "
            "of content; rebuilding content changes the digest."
        ),
        "origin": (
            "origin=production rejects pricing/hardware items whose source_url "
            "carries the test-only marker (example.invalid + test-only); test-only "
            "quotes are isolated to origin=test_only fixtures."
        ),
        "unknown": (
            "Unknown prices/hardware specs stay unknown (null) inside the snapshot; "
            "they are never replaced by zero."
        ),
    }
    return schema


def export_formula_registry_schema() -> dict[str, Any]:
    """Build the formula registry JSON Schema (Draft 2020-12)."""
    schema = FormulaRegistry.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = FORMULA_REGISTRY_SCHEMA_ID
    schema["title"] = "FormulaRegistry"
    schema["description"] = (
        "Phase 6 versioned formula registry. Every formula pins id + version, "
        "expression, inputs/outputs and an explicit unknown policy."
    )
    schema["x-schema-version"] = FORMULA_REGISTRY_SCHEMA_VERSION
    schema["x-builtin-registry"] = {
        "registry_id": FORMULA_REGISTRY_ID,
        "registry_version": FORMULA_REGISTRY_VERSION,
        "formulas": [
            {
                "formula_id": item.formula_id,
                "formula_version": item.formula_version,
            }
            for item in default_formula_registry().formulas
        ],
    }
    schema["x-semantics"] = {
        "unknown_policy": (
            "Every formula declares an unknown policy; unknown inputs produce "
            "unknown outputs and are never treated as zero."
        ),
        "deterministic": "All formulas are deterministic and version pinned.",
    }
    return schema
