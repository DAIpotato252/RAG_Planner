"""Versioned catalog items, catalog bundle and catalog snapshot contracts.

Source: ``RAG_Planner开发计划.md`` sections 5.6, 6, 10 (phase 2), 11.6 and
appendix A.  Catalogs are *data only*: this module never invents prices,
performance figures or capacities.  Every numeric/price field that has no
sourced value is represented by an explicit ``status: unknown`` with a ``null``
value/amount (never ``0``).  Negative prices and inverted ranges are rejected.

The catalog snapshot is fully deterministic: the content digest and the JSON
serialisation depend only on the catalog contents and caller-supplied envelope
values (snapshot id, timestamp, trace id), never on the wall clock, hash
randomisation or filesystem enumeration order.
"""

from __future__ import annotations

import json
from datetime import date
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.schemas.common import (
    ArtifactId,
    Confidence,
    CurrencyCode,
    Digest,
    FiniteNumber,
    SourceVersions,
    StrictInt,
    StrictModel,
    TraceId,
    TriState,
    UtcDatetime,
    ValueStatus,
    canonical_json_digest,
    ensure_unique,
    non_blank_text,
)

__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "BenchmarkResult",
    "CatalogBundle",
    "CatalogBase",
    "CatalogItemEnvelope",
    "CatalogSnapshot",
    "CatalogTaxInclusion",
    "HardwareCatalog",
    "HardwareCatalogItem",
    "HardwareSpecs",
    "HardwareType",
    "IsoDate",
    "ItemId",
    "LocalDeploymentSpec",
    "ModelCatalog",
    "ModelCatalogItem",
    "ModelType",
    "PriceKind",
    "PriceRange",
    "PricingCostType",
    "PricingCatalog",
    "PricingCatalogItem",
    "Semver",
    "SourceUrl",
    "UnknownableInt",
    "UnknownableNumber",
    "UnknownableText",
    "compute_content_digest",
    "snapshot_from_json",
    "snapshot_to_json",
]

CATALOG_SCHEMA_VERSION = "1.0.0"

Semver = Annotated[
    str,
    StringConstraints(
        pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$",
        min_length=5,
        max_length=64,
    ),
]
ItemId = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,127}$", min_length=1, max_length=128),
]
SourceUrl = Annotated[
    str,
    StringConstraints(pattern=r"^(?:unknown|https?://\S+)$", min_length=1, max_length=500),
]


def _validate_iso_date(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("must be an ISO date string (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("must be an ISO date string (YYYY-MM-DD)") from exc
    if parsed.isoformat() != value:
        raise ValueError("must be an ISO date string (YYYY-MM-DD)")
    return value


IsoDate = Annotated[
    str,
    BeforeValidator(_validate_iso_date),
    StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$"),
]

Label = non_blank_text(200)
ShortLabel = non_blank_text(120)


# ---------------------------------------------------------------------------
# Explicit known/unknown value wrappers
# ---------------------------------------------------------------------------
class UnknownableText(StrictModel):
    """Text value that is either known (non-blank) or explicitly unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ValueStatus
    value: Annotated[str, StringConstraints(min_length=1, max_length=500)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "UnknownableText":
        if self.status is ValueStatus.KNOWN:
            if self.value is None or not self.value.strip():
                raise ValueError("status=known requires a non-blank value")
        else:
            if self.value is not None:
                raise ValueError("status=unknown requires value=null")
        return self


class UnknownableInt(StrictModel):
    """Non-negative integer that is either known or explicitly unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ValueStatus
    value: Annotated[StrictInt, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "UnknownableInt":
        if self.status is ValueStatus.KNOWN:
            if self.value is None:
                raise ValueError("status=known requires a value")
        elif self.value is not None:
            raise ValueError("status=unknown requires value=null (never 0)")
        return self


class UnknownableNumber(StrictModel):
    """Non-negative number that is either known or explicitly unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ValueStatus
    value: Annotated[FiniteNumber, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "UnknownableNumber":
        if self.status is ValueStatus.KNOWN:
            if self.value is None:
                raise ValueError("status=known requires a value")
        elif self.value is not None:
            raise ValueError("status=unknown requires value=null (never 0)")
        return self


def _unknown_text() -> UnknownableText:
    return UnknownableText(status=ValueStatus.UNKNOWN, value=None)


def _unknown_int() -> UnknownableInt:
    return UnknownableInt(status=ValueStatus.UNKNOWN, value=None)


def _unknown_number() -> UnknownableNumber:
    return UnknownableNumber(status=ValueStatus.UNKNOWN, value=None)


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------
class PriceRange(StrictModel):
    """Price in a catalog's declared currency and price unit.

    ``status=unknown`` means both bounds are ``null``.  A known price must
    provide both bounds with ``0 <= lower <= upper``.  Zero is only valid as an
    explicit known price (e.g. a genuinely free tier), never as a stand-in for
    unknown.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ValueStatus
    lower: Annotated[FiniteNumber, Field(ge=0)] | None = None
    upper: Annotated[FiniteNumber, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "PriceRange":
        if self.status is ValueStatus.UNKNOWN:
            if self.lower is not None or self.upper is not None:
                raise ValueError(
                    "status=unknown requires lower=null and upper=null (never 0)"
                )
            return self
        if self.lower is None or self.upper is None:
            raise ValueError("status=known requires both lower and upper")
        if self.lower > self.upper:
            raise ValueError("price range is inverted: lower must not exceed upper")
        return self


# ---------------------------------------------------------------------------
# Envelope shared by every catalog item
# ---------------------------------------------------------------------------
class CatalogItemEnvelope(StrictModel):
    """Versioned item envelope shared by all catalog item kinds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ItemId
    version: Semver
    effective_date: IsoDate
    source_url: SourceUrl
    license: Label
    region: ShortLabel
    currency: CurrencyCode | Literal["unknown"] = "unknown"
    currency_other_text: Annotated[str, StringConstraints(min_length=1, max_length=20)] | None = None
    price_unit: ShortLabel = "unknown"
    confidence: Confidence
    notes: Annotated[list[non_blank_text(300)], Field(max_length=20)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _currency_other_text_consistent(self) -> "CatalogItemEnvelope":
        if self.currency is CurrencyCode.OTHER:
            if self.currency_other_text is None:
                raise ValueError(
                    "currency_other_text is required when currency code is OTHER"
                )
        elif self.currency_other_text is not None:
            raise ValueError(
                "currency_other_text must be null unless currency code is OTHER"
            )
        return self


class BenchmarkResult(StrictModel):
    """Sourced benchmark row; scores without a source stay explicitly unknown."""

    benchmark_id: ItemId
    dataset: Label
    metric: Label
    score: UnknownableNumber
    source_url: SourceUrl


class LocalDeploymentSpec(StrictModel):
    """Local deployment capabilities; unsourced minimums stay ``unknown``."""

    cpu_inference_supported: TriState
    gpu_inference_supported: TriState
    min_memory_gb: UnknownableNumber
    min_gpu_memory_gb: UnknownableNumber
    min_storage_gb: UnknownableNumber
    notes: Annotated[list[non_blank_text(300)], Field(max_length=20)] = Field(
        default_factory=list
    )


class ModelType(str, Enum):
    EMBEDDING = "embedding"
    RERANKER = "reranker"
    LLM = "llm"
    OTHER = "other"


class ModelCatalogItem(CatalogItemEnvelope):
    model_type: ModelType
    purposes: Annotated[list[non_blank_text(200)], Field(max_length=20)] = Field(
        default_factory=list
    )
    language_capability: Annotated[list[non_blank_text(64)], Field(max_length=20)] = Field(
        default_factory=list
    )
    max_input_tokens: UnknownableInt = Field(default_factory=_unknown_int)
    vector_dimension: UnknownableInt = Field(default_factory=_unknown_int)
    local_deployment: LocalDeploymentSpec
    quantization_supported: TriState
    commercial_restrictions: Annotated[
        list[non_blank_text(300)], Field(max_length=20)
    ] = Field(default_factory=list)
    benchmark_results: Annotated[list[BenchmarkResult], Field(max_length=20)] = Field(
        default_factory=list
    )

    @field_validator("benchmark_results")
    @classmethod
    def _unique_benchmarks(cls, value: list[BenchmarkResult]) -> list[BenchmarkResult]:
        ids = [item.benchmark_id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate benchmark ids in model catalog item")
        return value


class HardwareType(str, Enum):
    CPU = "cpu"
    GPU = "gpu"
    SERVER = "server"
    STORAGE = "storage"
    NETWORK = "network"
    OTHER = "other"


class HardwareSpecs(StrictModel):
    """Hardware specifications; every unsourced number is explicitly unknown."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cpu_cores: UnknownableInt = Field(default_factory=_unknown_int)
    memory_gb: UnknownableNumber = Field(default_factory=_unknown_number)
    gpu_memory_gb: UnknownableNumber = Field(default_factory=_unknown_number)
    power_watts: UnknownableNumber = Field(default_factory=_unknown_number)
    storage_tb: UnknownableNumber = Field(default_factory=_unknown_number)


class HardwareCatalogItem(CatalogItemEnvelope):
    hardware_type: HardwareType
    vendor: Label
    model_name: Label
    specs: HardwareSpecs


class PricingCostType(str, Enum):
    """Business meaning of a price row (phase-6 cost catalog extension)."""

    ONE_TIME_HARDWARE = "one_time_hardware"
    ONE_TIME_CONSTRUCTION = "one_time_construction"
    CLOUD_COMPUTE = "cloud_compute"
    CLOUD_STORAGE = "cloud_storage"
    CLOUD_NETWORK = "cloud_network"
    MODEL_API_INPUT_TOKENS = "model_api_input_tokens"
    MODEL_API_OUTPUT_TOKENS = "model_api_output_tokens"
    MODEL_API_CACHED_INPUT_TOKENS = "model_api_cached_input_tokens"
    RETRIEVAL = "retrieval"
    OPERATIONS = "operations"
    MONITORING = "monitoring"
    ENERGY = "energy"
    OTHER = "other"


class PriceKind(str, Enum):
    """Whether a price is a new purchase, an opportunity cost or a service fee."""

    PURCHASE = "purchase"
    OPPORTUNITY_COST = "opportunity_cost"
    CLOUD_RECURRING = "cloud_recurring"
    API_USAGE = "api_usage"
    OTHER = "other"


class CatalogTaxInclusion(str, Enum):
    """Tax basis declared by a pricing catalog row."""

    INCLUDED = "included"
    EXCLUDED = "excluded"
    UNKNOWN = "unknown"


class PricingCatalogItem(CatalogItemEnvelope):
    """A price row; the amount is ``PriceRange`` and currency/unit are explicit.

    A known price requires a concrete currency (``OTHER`` requires
    ``currency_code``) and a non-``unknown`` ``price_unit``.  Unknown prices
    keep the currency/unit metadata that the source does provide and must not
    turn the amount into numeric zero.

    Phase-6 optional metadata (all default to ``None`` so existing catalogs and
    snapshots stay byte-for-byte compatible): ``cost_type`` and ``price_kind``
    classify the price, ``tax_inclusion`` records the tax basis and
    ``published_date`` / ``retrieved_date`` record when the price was published
    and fetched.  ``effective_date``, ``source_url``, ``region``, ``version``
    and ``currency`` remain on the shared envelope.
    """

    price: PriceRange
    cost_type: PricingCostType | None = None
    price_kind: PriceKind | None = None
    tax_inclusion: CatalogTaxInclusion | None = None
    published_date: IsoDate | None = None
    retrieved_date: IsoDate | None = None

    @model_validator(mode="after")
    def _consistent_currency(self) -> "PricingCatalogItem":
        known = self.price.status is ValueStatus.KNOWN
        if known and self.price_unit == "unknown":
            raise ValueError("status=known price requires a concrete price_unit")
        if known and self.currency == "unknown":
            raise ValueError("status=known price requires a currency")
        return self


# ---------------------------------------------------------------------------
# Catalog containers
# ---------------------------------------------------------------------------
class CatalogBase(StrictModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0.0"]
    catalog_version: Semver
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)] = Field(
        default_factory=list
    )
    confidence: Confidence


class ModelCatalog(CatalogBase):
    items: Annotated[list[ModelCatalogItem], Field(max_length=500)] = Field(
        default_factory=list
    )

    @field_validator("items")
    @classmethod
    def _unique_ids(cls, value: list[ModelCatalogItem]) -> list[ModelCatalogItem]:
        ensure_unique([item.id for item in value])
        return value


class HardwareCatalog(CatalogBase):
    items: Annotated[list[HardwareCatalogItem], Field(max_length=500)] = Field(
        default_factory=list
    )

    @field_validator("items")
    @classmethod
    def _unique_ids(cls, value: list[HardwareCatalogItem]) -> list[HardwareCatalogItem]:
        ensure_unique([item.id for item in value])
        return value


class PricingCatalog(CatalogBase):
    items: Annotated[list[PricingCatalogItem], Field(max_length=500)] = Field(
        default_factory=list
    )

    @field_validator("items")
    @classmethod
    def _unique_ids(cls, value: list[PricingCatalogItem]) -> list[PricingCatalogItem]:
        ensure_unique([item.id for item in value])
        return value


class CatalogBundle(StrictModel):
    """The three catalogs together; content digest covers exactly this object."""

    models: ModelCatalog
    hardware: HardwareCatalog
    pricing: PricingCatalog


def compute_content_digest(catalogs: CatalogBundle) -> str:
    """SHA-256 of the canonical JSON of the catalog bundle (``sha256:<hex>``)."""

    return canonical_json_digest(catalogs.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Catalog snapshot
# ---------------------------------------------------------------------------
CATALOG_VERSION_SOURCE_KEYS = {
    "models": "models_catalog",
    "hardware": "hardware_catalog",
    "pricing": "pricing_catalog",
}


class CatalogSnapshot(StrictModel):
    """Versioned, content-addressed snapshot of the three catalogs.

    Envelope semantics:
      * ``snapshot_id`` is the caller-chosen stable identifier;
      * ``created_at`` is an explicit caller value (never "now");
      * ``source_versions`` must pin the three catalog versions;
      * ``content_digest`` is ``sha256:<hex>`` of the canonical JSON of
        ``catalogs`` and is re-verified on every load;
      * ``trace_id`` links the snapshot to a run.
    """

    snapshot_id: ArtifactId
    schema_version: Literal["1.0.0"]
    created_at: UtcDatetime
    source_versions: SourceVersions
    assumptions: Annotated[list[non_blank_text(500)], Field(max_length=20)] = Field(
        default_factory=list
    )
    confidence: Confidence
    trace_id: TraceId
    digest_algorithm: Literal["sha256_canonical_json"] = "sha256_canonical_json"
    content_digest: Digest
    catalogs: CatalogBundle

    @model_validator(mode="after")
    def _consistent(self) -> "CatalogSnapshot":
        expected = compute_content_digest(self.catalogs)
        if self.content_digest != expected:
            raise ValueError(
                "content_digest does not match the canonical catalog content"
            )
        versions = self.source_versions.root
        for field_name, source_key in CATALOG_VERSION_SOURCE_KEYS.items():
            catalog = getattr(self.catalogs, field_name)
            if source_key not in versions:
                raise ValueError(
                    f"source_versions must pin '{source_key}' (catalog_version "
                    f"{catalog.catalog_version})"
                )
            if versions[source_key] != catalog.catalog_version:
                raise ValueError(
                    f"source_versions['{source_key}'] must equal "
                    f"{field_name}.catalog_version ({catalog.catalog_version})"
                )
        return self

    @classmethod
    def build(
        cls,
        *,
        catalogs: CatalogBundle,
        snapshot_id: str,
        created_at: Any,
        trace_id: str,
        assumptions: list[str] | tuple[str, ...] = (),
        confidence: Confidence = Confidence.LOW,
        extra_source_versions: dict[str, str] | None = None,
    ) -> "CatalogSnapshot":
        """Build a snapshot deterministically from explicit envelope values.

        No wall-clock, randomness or filesystem ordering is consulted.
        """

        source_versions: dict[str, str] = {
            "catalog_snapshot_schema": CATALOG_SCHEMA_VERSION,
        }
        for field_name, source_key in CATALOG_VERSION_SOURCE_KEYS.items():
            source_versions[source_key] = getattr(
                catalogs, field_name
            ).catalog_version
        if extra_source_versions:
            for key, value in extra_source_versions.items():
                if key in source_versions and source_versions[key] != value:
                    raise ValueError(
                        f"extra_source_versions must not override pinned '{key}'"
                    )
                source_versions[key] = value
        return cls(
            snapshot_id=snapshot_id,
            schema_version=CATALOG_SCHEMA_VERSION,
            created_at=created_at,
            source_versions=source_versions,
            assumptions=list(assumptions),
            confidence=confidence,
            trace_id=trace_id,
            digest_algorithm="sha256_canonical_json",
            content_digest=compute_content_digest(catalogs),
            catalogs=catalogs,
        )


def snapshot_to_json(snapshot: CatalogSnapshot, *, indent: int = 2) -> str:
    """Deterministic pretty JSON serialisation of a snapshot with trailing LF."""

    payload = snapshot.model_dump(mode="json")
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=indent,
            allow_nan=False,
        )
        + "\n"
    )


def snapshot_from_json(text: str) -> CatalogSnapshot:
    """Parse and fully validate a snapshot JSON document (digest re-verified)."""

    return CatalogSnapshot.model_validate_json(text)
