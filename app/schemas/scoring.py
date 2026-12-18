"""Phase 6 soft-scoring contract and versioned weight scheme.

Soft preference scoring is a *presentation/ordering* layer with four
dimensions: quality, cost, latency and ops simplicity.  It never changes the
hard-constraint gate or the three-tier feasibility result.

Weight scheme ``preference_rank_weight_scheme`` version ``1.0.0``:

* full ranking (rank 1..4) -> weights 0.4 / 0.3 / 0.2 / 0.1 in rank order;
* unknown preference (no ranking) -> every dimension weighs 0.25.

Scores use the 0..1 range.  When any dimension is unknown the aggregate score
stays ``value_status=unknown`` with ``weighted_score=null`` -- an unknown score
is never treated as zero.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Sequence

from pydantic import Field, model_validator

from app.schemas.common import (
    ArtifactId,
    Confidence,
    FiniteNumber,
    StrictModel,
    ValueStatus,
    VersionString,
    ensure_unique,
    non_blank_text,
)
from app.schemas.company_profile import PreferenceDimension

__all__ = [
    "RANK_WEIGHTS",
    "RANK_WEIGHT_BY_RANK",
    "SCORING_FORMULA_ID",
    "SCORING_FORMULA_VERSION",
    "SCORING_SCHEMA_ID",
    "SCORING_SCHEMA_VERSION",
    "SoftScoreDimension",
    "SoftScoreProfile",
    "UNKNOWN_PREFERENCE_WEIGHTS",
    "WEIGHT_SCHEME_ID",
    "WEIGHT_SCHEME_VERSION",
    "export_scoring_schema",
    "preference_weight_scheme",
    "preference_weights",
]

SCORING_SCHEMA_ID = "https://rag-planner.local/contracts/scoring.schema.json"
SCORING_SCHEMA_VERSION = "1.0.0"
WEIGHT_SCHEME_ID = "preference_rank_weight_scheme"
WEIGHT_SCHEME_VERSION = "1.0.0"
SCORING_FORMULA_ID = "preference_weighted_score"
SCORING_FORMULA_VERSION = "1.0.0"

# Full ranking rank 1..4 -> weights in rank order.
RANK_WEIGHTS: tuple[float, ...] = (0.4, 0.3, 0.2, 0.1)
RANK_WEIGHT_BY_RANK: dict[int, float] = {
    rank: weight for rank, weight in enumerate(RANK_WEIGHTS, start=1)
}
# Unknown preference -> each of the four dimensions weighs a quarter.
UNKNOWN_PREFERENCE_WEIGHTS: dict[str, float] = {
    dimension.value: 0.25 for dimension in PreferenceDimension
}
SCORE_TOLERANCE = 1e-6
WEIGHT_TOLERANCE = 1e-9


def preference_weight_scheme() -> dict[str, Any]:
    """Return the serializable description of the versioned weight scheme."""
    return {
        "weight_scheme_id": WEIGHT_SCHEME_ID,
        "weight_scheme_version": WEIGHT_SCHEME_VERSION,
        "dimensions": [dimension.value for dimension in PreferenceDimension],
        "full_ranking_weights": [
            {
                "rank": rank,
                "weight": weight,
            }
            for rank, weight in RANK_WEIGHT_BY_RANK.items()
        ],
        "unknown_preference_weights": dict(UNKNOWN_PREFERENCE_WEIGHTS),
        "unknown_preference_rule": (
            "When the user preference ranking is unknown, each of the four "
            "dimensions receives weight 0.25."
        ),
        "unknown_score_rule": (
            "A dimension score whose value_status is unknown has score=null and "
            "makes the aggregate score unknown (weighted_score=null); unknown is "
            "never replaced by zero."
        ),
    }


def preference_weights(
    order: Sequence[PreferenceDimension] | None,
    value_status: ValueStatus,
) -> dict[PreferenceDimension, float]:
    """Resolve the four dimension weights under the versioned weight scheme.

    * ``value_status=unknown`` -> all four dimensions weigh 0.25 (``order`` must
      be empty/None).
    * ``value_status=known`` -> ``order`` must be a full ranking of exactly the
      four dimensions; rank 1..4 receives 0.4 / 0.3 / 0.2 / 0.1.
    """
    status = (
        value_status
        if isinstance(value_status, ValueStatus)
        else ValueStatus(value_status)
    )
    if status is ValueStatus.UNKNOWN:
        if order:
            raise ValueError(
                "unknown preference must not carry a ranking order"
            )
        return {
            dimension: UNKNOWN_PREFERENCE_WEIGHTS[dimension.value]
            for dimension in PreferenceDimension
        }
    if order is None:
        raise ValueError("known preference requires a full four-dimension ranking")
    if len(order) != len(PreferenceDimension) or len(set(order)) != len(order):
        raise ValueError(
            "known preference requires each of quality/cost/latency/ops_simplicity "
            "exactly once"
        )
    if set(order) != set(PreferenceDimension):
        raise ValueError(
            "known preference requires each of quality/cost/latency/ops_simplicity "
            "exactly once"
        )
    return {
        dimension: RANK_WEIGHT_BY_RANK[rank]
        for rank, dimension in enumerate(order, start=1)
    }


class SoftScoreDimension(StrictModel):
    """One soft dimension: score, weight, basis, assumptions, sources, confidence."""

    dimension: PreferenceDimension
    value_status: ValueStatus
    score: Annotated[FiniteNumber, Field(ge=0, le=1)] | None = None
    weight: Annotated[FiniteNumber, Field(ge=0, le=1)]
    basis: non_blank_text(1000)
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    sources: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    confidence: Confidence

    @model_validator(mode="after")
    def _check_score(self) -> "SoftScoreDimension":
        if self.value_status is ValueStatus.UNKNOWN:
            if self.score is not None:
                raise ValueError("value_status=unknown requires score=null")
        else:
            if self.score is None:
                raise ValueError("value_status=known requires a score in 0..1")
            if not self.sources:
                raise ValueError("a known soft score requires at least one source")
        return self


class SoftScoreProfile(StrictModel):
    """Soft scores for one subject under the versioned weight scheme."""

    subject_id: ArtifactId
    subject_type: Literal["candidate", "solution", "tier"]
    scoring_version: Literal["1.0.0"] = SCORING_SCHEMA_VERSION
    weight_scheme_id: Literal["preference_rank_weight_scheme"] = WEIGHT_SCHEME_ID
    weight_scheme_version: Literal["1.0.0"] = WEIGHT_SCHEME_VERSION
    preference_order: list[PreferenceDimension] | None = None
    dimensions: list[SoftScoreDimension] = Field(min_length=4, max_length=4)
    weighted_score: Annotated[FiniteNumber, Field(ge=0, le=1)] | None = None
    value_status: ValueStatus
    confidence: Confidence
    assumptions: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    notes: list[non_blank_text(500)] = Field(default_factory=list, max_length=50)
    tie_break_key: non_blank_text(200) | None = None

    @model_validator(mode="after")
    def _check_profile(self) -> "SoftScoreProfile":
        ensure_unique([item.dimension.value for item in self.dimensions])
        if {item.dimension for item in self.dimensions} != set(PreferenceDimension):
            raise ValueError(
                "dimensions must cover quality/cost/latency/ops_simplicity exactly once"
            )

        # Weight scheme consistency.
        if self.preference_order is not None:
            ensure_unique([item.value for item in self.preference_order])
        expected_weights = preference_weights(
            self.preference_order,
            (
                ValueStatus.KNOWN
                if self.preference_order is not None
                else ValueStatus.UNKNOWN
            ),
        )
        for item in self.dimensions:
            expected = expected_weights[item.dimension]
            if abs(item.weight - expected) > WEIGHT_TOLERANCE:
                raise ValueError(
                    f"weight for {item.dimension.value} must be {expected} under "
                    f"{WEIGHT_SCHEME_ID}@{WEIGHT_SCHEME_VERSION}"
                )

        # Aggregate score semantics.
        unknown_dimensions = [
            item.dimension.value
            for item in self.dimensions
            if item.value_status is ValueStatus.UNKNOWN
        ]
        if unknown_dimensions:
            if self.value_status is not ValueStatus.UNKNOWN:
                raise ValueError(
                    "a profile with an unknown dimension must have "
                    "value_status=unknown"
                )
            if self.weighted_score is not None:
                raise ValueError(
                    "value_status=unknown requires weighted_score=null (never 0)"
                )
        else:
            if self.value_status is not ValueStatus.KNOWN:
                raise ValueError("all dimensions known requires value_status=known")
            if self.weighted_score is None:
                raise ValueError("value_status=known requires weighted_score")
            computed = sum(item.score * item.weight for item in self.dimensions)  # type: ignore[operator]
            if abs(self.weighted_score - computed) > SCORE_TOLERANCE:
                raise ValueError(
                    "weighted_score must equal sum(score * weight) over the four "
                    "dimensions"
                )
        return self


def export_scoring_schema() -> dict[str, Any]:
    """Build the soft-scoring JSON Schema (Draft 2020-12) from runtime models."""
    schema = SoftScoreProfile.model_json_schema(mode="validation")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = SCORING_SCHEMA_ID
    schema["title"] = "SoftScoring"
    schema["description"] = (
        "Phase 6 soft preference scoring contract (quality/cost/latency/ops) "
        "with versioned weight scheme. Soft scores never override hard "
        "constraints and never replace unknown with zero."
    )
    schema["x-schema-version"] = SCORING_SCHEMA_VERSION
    schema["x-weight-scheme"] = preference_weight_scheme()
    schema["x-scoring-formula"] = {
        "formula_id": SCORING_FORMULA_ID,
        "formula_version": SCORING_FORMULA_VERSION,
    }
    schema["x-semantics"] = {
        "dimensions": (
            "Exactly quality, cost, latency and ops_simplicity exactly once each; "
            "score is 0..1 with an explicit weight, basis, assumptions, sources and "
            "confidence."
        ),
        "weights": (
            "Preference order rank 1..4 maps to 0.4/0.3/0.2/0.1; unknown preference "
            "maps every dimension to 0.25."
        ),
        "unknown": (
            "Any unknown dimension forces value_status=unknown and "
            "weighted_score=null; unknown is never scored as 0."
        ),
    }
    return schema
