"""Independent checks for the phase-3 recommendation contract.

These helpers do not modify, relax, or re-interpret ``CaseExpected``.  They
evaluate the hard assertions exactly as documented at the top of
``app/schemas/cases.py`` and add independent traceability checks on top:

* every rule reference resolves to a catalog rule with the same version;
  constraint references are backed by a *fired* rule-trace evaluation, while
  strategy-policy references must resolve to a trace evaluation with the same
  version (a policy may be cited as the declared policy reference for a
  template prerequisite even when its own ``when`` does not fire, e.g. the
  local-GPU precondition applied to a template outside the policy's
  local/private deployment scope; such non-fired references are recorded as
  notes, never reported as fired);
* every exclusion reason (``excluded_options`` / ``no_solution.reasons``) is
  traceable to such a rule;
* every capability / component upgrade carries its trigger rule(s) and reason;
* costs, resources and capacity claims stay unknown and are never fabricated.

The recommendation engine is a pure function; nothing here uses the network,
an LLM, OCR, document analysis, or formal cost data.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Iterable, Mapping

from app.schemas.architectures import CapabilityId
from app.schemas.cases import HardAssertions
from app.schemas.recommendation import Recommendation
from app.schemas.recommendation_trace import RecommendationTrace
from app.services.architecture_candidates import CAPABILITY_PROVIDER
from app.services.catalog_loader import load_architectures, load_rule_catalogs

EVIDENCE_CHANNELS = ("excluded_options", "no_solution_reasons", "risk_rule_refs")
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}

# Any explicit money amount / free-of-charge claim in the serialized result.
MONEY_CLAIM_RE = re.compile(
    r"免费|零元|0\s*元|¥|￥|(?:CNY|RMB|人民币|美元)\s*\d|\d+(?:\.\d+)?\s*(?:元|美元|万元|CNY|RMB)"
)
# Any invented capacity / performance / GPU-memory figure in the result.
CAPACITY_CLAIM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:GB|TB|MB|QPS|qps|并发|张|卡|核|vCPU|ms|毫秒|秒|小时|万次|次/秒|路)"
    r"|显存\s*[:：]?\s*\d+(?:\.\d+)?"
    r"|(?:内存|存储|吞吐|带宽)\s*[:：]?\s*\d+(?:\.\d+)?"
    r"|\d+(?:\.\d+)?\s*[Gg]\s*显存"
)


class HardAssertionError(AssertionError):
    """Raised with every failed criterion for one standard-case variant."""


def _v(value: Any) -> Any:
    """Unwrap enums while leaving plain values untouched."""
    return value.value if isinstance(value, Enum) else value


def _norm(value: Any) -> Any:
    """Normalize nested pydantic data for value comparisons (enums -> values)."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {_norm(key): _norm(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return tuple(_norm(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_norm(item) for item in value)
    return value


def _capability_provider(capability: str) -> str | None:
    try:
        key = CapabilityId(capability)
    except ValueError as exc:  # pragma: no cover - schema/catalog drift guard
        raise ValueError(f"unknown capability id {capability!r}") from exc
    provider = CAPABILITY_PROVIDER.get(key)
    return None if provider is None else _v(provider)


class _Checker:
    """Collect every failure instead of stopping at the first one."""

    def __init__(self, scope: str) -> None:
        self.scope = scope
        self.failures: list[str] = []
        self.notes: list[str] = []

    def check(self, condition: bool, message: str) -> bool:
        if not condition:
            self.failures.append(message)
        return bool(condition)

    def fail(self, message: str) -> None:
        self.failures.append(message)

    def finish(self) -> tuple[str, ...]:
        if self.failures:
            details = "\n - ".join(self.failures)
            raise HardAssertionError(f"{self.scope} failed:\n - {details}")
        return tuple(self.notes)


def flatten_rule_catalog(catalogs=None) -> dict[str, dict[str, Any]]:
    """Map rule id -> {catalog, rule, version} across the three rule catalogs."""
    catalogs = load_rule_catalogs() if catalogs is None else catalogs
    index: dict[str, dict[str, Any]] = {}
    for name, catalog in (
        ("constraints", catalogs.constraints),
        ("recommendations", catalogs.recommendations),
        ("policies", catalogs.policies),
    ):
        for rule in catalog.rules:
            rule_id = _v(rule.id)
            if rule_id in index:
                raise ValueError(f"duplicate rule id across catalogs: {rule_id}")
            index[rule_id] = {"catalog": name, "rule": rule, "version": _v(rule.version)}
    return index


def template_index(templates=None) -> dict[str, Any]:
    templates = load_architectures() if templates is None else templates
    if hasattr(templates, "templates"):
        templates = templates.templates
    return {_v(template.id): template for template in templates}


def derive_tier_capabilities(template, component_ids: Iterable[str]) -> frozenset[str]:
    """Derive capabilities from the selected components and the template snapshot.

    Base capabilities whose provider is ``None`` come from the template itself;
    every other capability requires its provider component to be selected.
    """
    selected = {_v(component_id) for component_id in component_ids}
    capabilities: set[str] = set()
    for capability in template.capabilities.base:
        cap = _v(capability)
        provider = _capability_provider(cap)
        if provider is None or provider in selected:
            capabilities.add(cap)
    for capability in template.capabilities.compliance_layer_addons:
        cap = _v(capability)
        provider = _capability_provider(cap)
        if provider is not None and provider in selected:
            capabilities.add(cap)
    return frozenset(capabilities)


def _declared_required_capabilities(entry: Mapping[str, Any]) -> frozenset[str]:
    rule = entry["rule"]
    action = getattr(rule, "action", None)
    found: set[str] = set()
    for holder in (action, rule):
        if holder is None:
            continue
        for attribute in ("require_capabilities", "mandatory_capabilities"):
            for capability in getattr(holder, attribute, None) or ():
                found.add(_v(capability))
    return frozenset(found)


def _declared_required_components(entry: Mapping[str, Any]) -> frozenset[str]:
    rule = entry["rule"]
    action = getattr(rule, "action", None)
    found: set[str] = set()
    for holder in (action, rule):
        if holder is None:
            continue
        for component in getattr(holder, "require_components", None) or ():
            found.add(_v(component))
    return frozenset(found)


def _eval_map(checker: _Checker, trace: RecommendationTrace) -> dict[str, Any]:
    evaluations: dict[str, Any] = {}
    for evaluation in trace.rule_evaluations:
        rule_id = _v(evaluation.rule_id)
        if rule_id in evaluations:
            checker.fail(f"rule {rule_id!r} is evaluated more than once in the rule trace")
        evaluations[rule_id] = evaluation
    return evaluations


def _make_ref_checker(checker: _Checker, index, trace, evaluations):
    def check_ref(reference, where: str) -> None:
        rule_id = _v(getattr(reference, "rule_id", None))
        version = _v(getattr(reference, "rule_version", None))
        if not rule_id:
            checker.fail(f"{where}: rule reference has no rule_id")
            return
        entry = index.get(rule_id)
        if entry is None:
            checker.fail(f"{where}: rule {rule_id!r} is not declared in the rule catalogs")
            return
        if version != entry["version"]:
            checker.fail(
                f"{where}: rule {rule_id!r} version {version!r} != catalog version {entry['version']!r}"
            )
            return
        catalog = entry["catalog"]
        if catalog == "constraints":
            evaluation = evaluations.get(rule_id)
            if evaluation is None:
                checker.fail(f"{where}: rule {rule_id} has no rule trace evaluation")
                return
            if _v(evaluation.rule_version) != version:
                checker.fail(
                    f"{where}: rule {rule_id} trace version {_v(evaluation.rule_version)!r} != {version!r}"
                )
            if evaluation.triggered is not True:
                checker.fail(
                    f"{where}: rule {rule_id}@{version} is cited but not triggered "
                    f"(truth={_v(evaluation.truth)!r})"
                )
            return
        if catalog == "policies":
            evaluation = evaluations.get(rule_id)
            if evaluation is None:
                checker.fail(f"{where}: policy rule {rule_id} has no rule trace evaluation")
                return
            if _v(evaluation.rule_version) != version:
                checker.fail(
                    f"{where}: policy rule {rule_id} trace version "
                    f"{_v(evaluation.rule_version)!r} != {version!r}"
                )
            if evaluation.triggered is not True:
                checker.notes.append(
                    f"{where}: policy rule {rule_id}@{version} is cited as a declared policy reference "
                    f"with truth={_v(evaluation.truth)!r} (not fired)"
                )
            return
        rule = entry["rule"]
        kind = _v(rule.kind)
        if kind == "tier_definition":
            tier_trace = next((item for item in trace.tier_rules if _v(item.rule_id) == rule_id), None)
            if tier_trace is None or _v(tier_trace.rule_version) != version:
                checker.fail(f"{where}: tier rule {rule_id}@{version} is missing from the trace")
        elif kind == "quality_floor":
            floor = trace.quality_floor
            if floor is None or _v(floor.rule_id) != rule_id or _v(floor.rule_version) != version:
                checker.fail(f"{where}: quality floor {rule_id}@{version} is missing from the trace")
        else:
            checker.fail(f"{where}: rule {rule_id} has unsupported kind {kind!r}")

    return check_ref


def verify_rule_trace(trace: RecommendationTrace, catalogs=None, templates=None) -> tuple[str, ...]:
    """Verify snapshot versions and every rule/tier/quality-floor trace entry."""
    catalogs = load_rule_catalogs() if catalogs is None else catalogs
    templates = load_architectures() if templates is None else templates
    index = flatten_rule_catalog(catalogs)
    tindex = template_index(templates)
    checker = _Checker("rule trace")
    evaluations = _eval_map(checker, trace)

    checker.check(
        dict(_norm(trace.catalog_versions)) == dict(_norm(catalogs.catalog_versions)),
        f"trace.catalog_versions {dict(_norm(trace.catalog_versions))!r} != "
        f"catalog snapshot {dict(_norm(catalogs.catalog_versions))!r}",
    )
    checker.check(
        dict(_norm(trace.rule_versions)) == dict(_norm(catalogs.rule_versions)),
        "trace.rule_versions does not match the rule catalog versions",
    )
    checker.check(
        dict(_norm(trace.architecture_versions))
        == {tid: _v(template.version) for tid, template in tindex.items()},
        "trace.architecture_versions does not match the architecture template versions",
    )
    checker.check(bool(trace.rule_set_id), "trace.rule_set_id must not be empty")
    checker.check(bool(trace.rule_set_version), "trace.rule_set_version must not be empty")

    expected_evaluated = {
        rule_id
        for rule_id, entry in index.items()
        if entry["catalog"] in ("constraints", "policies")
    }
    checker.check(
        set(evaluations) == expected_evaluated,
        "rule_evaluations must contain every constraint and policy rule exactly once; "
        f"missing={sorted(expected_evaluated - set(evaluations))}, "
        f"unexpected={sorted(set(evaluations) - expected_evaluated)}",
    )
    for rule_id in sorted(set(evaluations) & expected_evaluated):
        evaluation = evaluations[rule_id]
        entry = index[rule_id]
        rule = entry["rule"]
        version = _v(evaluation.rule_version)
        checker.check(version == entry["version"], f"{rule_id}: trace version {version!r} != {entry['version']!r}")
        checker.check(
            _v(evaluation.rule_kind) == _v(rule.kind),
            f"{rule_id}: trace kind {_v(evaluation.rule_kind)!r} != catalog kind {_v(rule.kind)!r}",
        )
        checker.check(
            _v(evaluation.category) == _v(rule.category),
            f"{rule_id}: trace category {_v(evaluation.category)!r} != catalog category {_v(rule.category)!r}",
        )
        checker.check(
            evaluation.priority == rule.priority,
            f"{rule_id}: trace priority {evaluation.priority!r} != catalog priority {rule.priority!r}",
        )
        checker.check(
            evaluation.source == rule.source,
            f"{rule_id}: trace source does not match the catalog source",
        )
        checker.check(
            evaluation.reason == rule.reason,
            f"{rule_id}: trace reason does not match the catalog reason",
        )
        truth = _v(evaluation.truth)
        checker.check(truth in ("true", "false", "unknown"), f"{rule_id}: invalid truth value {truth!r}")
        checker.check(
            evaluation.triggered is (_v(truth) == "true"),
            f"{rule_id}: triggered={evaluation.triggered!r} is inconsistent with truth={truth!r}",
        )

    expected_tier_rules = {
        rule_id: entry
        for rule_id, entry in index.items()
        if entry["catalog"] == "recommendations" and _v(entry["rule"].kind) == "tier_definition"
    }
    tier_traces = {_v(item.rule_id): item for item in trace.tier_rules}
    checker.check(
        len(tier_traces) == len(trace.tier_rules),
        "trace.tier_rules contains duplicate rule ids",
    )
    checker.check(
        set(tier_traces) == set(expected_tier_rules),
        f"trace.tier_rules {sorted(tier_traces)} != catalog tier rules {sorted(expected_tier_rules)}",
    )
    for rule_id in sorted(set(tier_traces) & set(expected_tier_rules)):
        item = tier_traces[rule_id]
        rule = expected_tier_rules[rule_id]["rule"]
        action = rule.action
        checker.check(
            _v(item.rule_version) == _v(rule.version),
            f"{rule_id}: tier trace version {_v(item.rule_version)!r} != {_v(rule.version)!r}",
        )
        checker.check(
            _v(item.tier) == _v(action.tier),
            f"{rule_id}: tier trace tier {_v(item.tier)!r} != action tier {_v(action.tier)!r}",
        )
        checker.check(item.priority == rule.priority, f"{rule_id}: tier trace priority mismatch")
        checker.check(item.description == rule.description, f"{rule_id}: tier trace description mismatch")
        checker.check(item.reason == rule.reason, f"{rule_id}: tier trace reason mismatch")
        checker.check(
            _norm(item.optimize_order) == _norm(action.optimize_order),
            f"{rule_id}: tier trace optimize_order does not match the rule action",
        )
        checker.check(
            _norm(item.precedence) == _norm(action.precedence),
            f"{rule_id}: tier trace precedence mismatch "
            f"({_norm(item.precedence)!r} != {_norm(action.precedence)!r})",
        )
        checker.check(
            item.is_default is action.is_default,
            f"{rule_id}: tier trace is_default {item.is_default!r} != {action.is_default!r}",
        )
        status = _v(item.status)
        checker.check(status in ("generated", "not_generated"), f"{rule_id}: invalid tier status {status!r}")
        if status == "generated":
            checker.check(
                item.selected_template_id is not None,
                f"{rule_id}: generated tier trace has no selected_template_id",
            )
        else:
            checker.check(
                item.selection_reason is not None and str(item.selection_reason).strip() != "",
                f"{rule_id}: tier without a generated solution must explain why (selection_reason)",
            )

    expected_floor = {
        rule_id: entry
        for rule_id, entry in index.items()
        if entry["catalog"] == "recommendations" and _v(entry["rule"].kind) == "quality_floor"
    }
    floor = trace.quality_floor
    if floor is None:
        checker.fail("trace.quality_floor is missing")
    else:
        entry = expected_floor.get(_v(floor.rule_id))
        if entry is None:
            checker.fail(f"quality floor {floor.rule_id!r} is not declared in the rule catalogs")
        else:
            rule = entry["rule"]
            action = rule.action
            checker.check(
                _v(floor.rule_version) == _v(rule.version),
                f"quality floor version {_v(floor.rule_version)!r} != catalog {_v(rule.version)!r}",
            )
            checker.check(floor.priority == rule.priority, "quality floor priority mismatch")
            checker.check(floor.description == rule.description, "quality floor description mismatch")
            checker.check(floor.reason == rule.reason, "quality floor reason mismatch")
            checker.check(
                {_v(x) for x in floor.mandatory_capabilities}
                == {_v(x) for x in action.mandatory_capabilities},
                "quality floor mandatory_capabilities do not match the rule action",
            )
            checker.check(
                _v(floor.on_violation) == _v(action.on_violation),
                "quality floor on_violation does not match the rule action",
            )
            checker.check(
                _norm(floor.precedence) == _norm(action.precedence),
                "quality floor precedence does not match the rule action "
                f"({_norm(floor.precedence)!r} != {_norm(action.precedence)!r})",
            )

    checker.notes.append(
        f"rule trace verified: {len(evaluations)} constraint/policy evaluations, "
        f"{len(trace.tier_rules)} tier rules, quality floor {_v(floor.rule_id) if floor else None}"
    )
    return checker.finish()


def verify_exclusion_traceability(rec: Recommendation, trace: RecommendationTrace, catalogs=None) -> tuple[str, ...]:
    """Every exclusion reason, risk and confirmation must cite a traceable rule.

    Constraint references must be backed by a fired evaluation; policy
    references must resolve to a catalog rule and a matching trace evaluation
    (see the module docstring for why a policy can be cited without firing).
    """
    catalogs = load_rule_catalogs() if catalogs is None else catalogs
    index = flatten_rule_catalog(catalogs)
    checker = _Checker("exclusion traceability")
    evaluations = _eval_map(checker, trace)
    check_ref = _make_ref_checker(checker, index, trace, evaluations)

    checker.check(
        _norm(trace.excluded_options) == _norm(rec.excluded_options),
        "trace.excluded_options must mirror recommendation.excluded_options",
    )
    exclusions = list(rec.excluded_options or ())
    for index_, option in enumerate(exclusions):
        check_ref(option, f"excluded_options[{index_}] {_v(option.reason_code)}")
        checker.check(
            bool(str(getattr(option, "message", "") or "").strip()),
            f"excluded_options[{index_}] has no explanatory message",
        )
    if not exclusions:
        checker.notes.append("no excluded_options in this result")

    reason_count = 0
    if rec.no_solution is not None:
        for index_, reason in enumerate(rec.no_solution.reasons):
            reason_count += 1
            rule_ref = getattr(reason, "rule", None)
            if rule_ref is None:
                checker.fail(
                    f"no_solution.reasons[{index_}] {_v(reason.reason_code)} has no traceable rule reference"
                )
            else:
                check_ref(rule_ref, f"no_solution.reasons[{index_}] {_v(reason.reason_code)}")
    for index_, risk in enumerate(rec.risks):
        for ref_index, reference in enumerate(risk.rule_refs):
            check_ref(reference, f"risks[{index_}] {_v(risk.risk_code)} refs[{ref_index}]")
    for index_, confirmation in enumerate(trace.confirmations):
        for ref_index, reference in enumerate(confirmation.rule_refs):
            check_ref(
                reference,
                f"trace.confirmations[{index_}] {_v(confirmation.confirmation_code)} refs[{ref_index}]",
            )
    for candidate in trace.candidates:
        tid = _v(candidate.template_id)
        for index_, violation in enumerate(candidate.violations):
            rule_id = _v(getattr(violation, "rule_id", None))
            if not rule_id:
                checker.fail(
                    f"candidate {tid} violation[{index_}] {_v(violation.reason_code)} has no traceable rule id"
                )
            else:
                check_ref(violation, f"candidate {tid} violation[{index_}] {_v(violation.reason_code)}")
        for index_, prerequisite in enumerate(candidate.prerequisite_checks):
            if prerequisite.passed is False:
                checker.check(
                    bool(prerequisite.rule_refs),
                    f"candidate {tid} failed prerequisite {prerequisite.check_id!r} cites no rule",
                )
            for ref_index, reference in enumerate(prerequisite.rule_refs):
                check_ref(reference, f"candidate {tid} prerequisite {prerequisite.check_id!r} refs[{ref_index}]")

    checker.notes.append(
        f"traceability verified: {len(exclusions)} excluded_options, {reason_count} no_solution reasons"
    )
    return checker.finish()


def verify_capability_upgrades(
    rec: Recommendation, trace: RecommendationTrace, catalogs=None, templates=None
) -> tuple[str, ...]:
    """Every capability/component upgrade must name its trigger rules and reason."""
    catalogs = load_rule_catalogs() if catalogs is None else catalogs
    templates = load_architectures() if templates is None else templates
    index = flatten_rule_catalog(catalogs)
    tindex = template_index(templates)
    checker = _Checker("capability upgrades")
    evaluations = _eval_map(checker, trace)
    check_ref = _make_ref_checker(checker, index, trace, evaluations)

    floor = trace.quality_floor
    floor_id = _v(floor.rule_id) if floor is not None else None
    floor_caps = {_v(x) for x in floor.mandatory_capabilities} if floor is not None else set()

    fired_by_capability: dict[str, set[str]] = {}
    fired_by_component: dict[str, set[str]] = {}
    for rule_id, evaluation in evaluations.items():
        if evaluation.triggered is not True:
            continue
        entry = index.get(rule_id)
        if entry is None:
            continue
        for capability in _declared_required_capabilities(entry):
            fired_by_capability.setdefault(capability, set()).add(rule_id)
        for component in _declared_required_components(entry):
            fired_by_component.setdefault(component, set()).add(rule_id)

    upgrade_count = 0
    for candidate in trace.candidates:
        tid = _v(candidate.template_id)
        template = tindex.get(tid)
        if template is None:
            checker.fail(f"candidate {tid} has no architecture template snapshot")
            continue
        selected = {_v(x) for x in candidate.component_ids}
        candidate_caps = {_v(x) for x in candidate.capabilities}
        feasible = candidate.feasible is True
        template_components = {_v(x.id): _v(x.requirement) for x in template.components}

        for upgrade in candidate.upgrades:
            upgrade_count += 1
            component = _v(upgrade.component_id)
            capability = _v(upgrade.capability) if upgrade.capability is not None else None
            checker.check(
                component in template_components,
                f"candidate {tid}: upgraded component {component!r} is not in the template",
            )
            checker.check(
                _v(upgrade.previous_requirement) == "optional",
                f"candidate {tid}/{component}: upgrade previous_requirement must be 'optional', "
                f"got {_v(upgrade.previous_requirement)!r}",
            )
            checker.check(
                _v(upgrade.new_requirement) == "required",
                f"candidate {tid}/{component}: upgrade new_requirement must be 'required', "
                f"got {_v(upgrade.new_requirement)!r}",
            )
            checker.check(
                bool(str(getattr(upgrade, "reason", "") or "").strip()),
                f"candidate {tid}/{component}: upgrade has no reason",
            )
            checker.check(
                bool(upgrade.rule_refs),
                f"candidate {tid}/{component}: upgrade cites no trigger rule",
            )
            ref_ids: set[str] = set()
            for ref_index, reference in enumerate(upgrade.rule_refs):
                check_ref(reference, f"candidate {tid} upgrade {component} refs[{ref_index}]")
                ref_ids.add(_v(reference.rule_id))
            if capability is not None:
                provider = _capability_provider(capability)
                if provider is None:
                    checker.fail(
                        f"candidate {tid}/{component}: capability {capability!r} has no provider in CAPABILITY_PROVIDER"
                    )
                else:
                    checker.check(
                        component == provider,
                        f"candidate {tid}: capability {capability!r} must be provided by {provider!r}, "
                        f"not {component!r}",
                    )
                expected_triggers = set(fired_by_capability.get(capability, set()))
                if floor_id is not None and capability in floor_caps:
                    expected_triggers.add(floor_id)
                checker.check(
                    bool(ref_ids & expected_triggers),
                    f"candidate {tid}/{component}: capability {capability!r} upgrade cites {sorted(ref_ids)} "
                    f"but no rule requiring it is fired (expected one of {sorted(expected_triggers)})",
                )
                checker.check(
                    ref_ids <= expected_triggers,
                    f"candidate {tid}/{component}: capability {capability!r} upgrade cites "
                    f"{sorted(ref_ids - expected_triggers)} which do not require that capability",
                )
                if feasible:
                    checker.check(
                        component in selected,
                        f"candidate {tid} is feasible but required provider {component!r} is not selected",
                    )
                    checker.check(
                        capability in candidate_caps,
                        f"candidate {tid} is feasible but capability {capability!r} is not derived",
                    )
                    requirement = next(
                        (x for x in candidate.capability_requirements if _v(x.capability) == capability),
                        None,
                    )
                    checker.check(
                        requirement is not None and requirement.satisfied is True,
                        f"candidate {tid} is feasible but capability {capability!r} is not recorded as satisfied",
                    )
            else:
                expected_triggers = set(fired_by_component.get(component, set()))
                checker.check(
                    bool(ref_ids & expected_triggers),
                    f"candidate {tid}/{component}: component upgrade cites {sorted(ref_ids)} "
                    f"but no rule requiring it is fired (expected one of {sorted(expected_triggers)})",
                )
                checker.check(
                    ref_ids <= expected_triggers,
                    f"candidate {tid}/{component}: component upgrade cites "
                    f"{sorted(ref_ids - expected_triggers)} which do not require that component",
                )
                if feasible:
                    checker.check(
                        component in selected,
                        f"candidate {tid} is feasible but required component {component!r} is not selected",
                    )

        required_caps = {_v(x) for x in candidate.required_capabilities}
        requirement_caps = {_v(x.capability) for x in candidate.capability_requirements}
        checker.check(
            requirement_caps == required_caps,
            f"candidate {tid}: capability_requirements {sorted(requirement_caps)} != "
            f"required_capabilities {sorted(required_caps)}",
        )
        for requirement in candidate.capability_requirements:
            capability = _v(requirement.capability)
            expected_provider = _capability_provider(capability)
            actual_provider = _v(requirement.provider_component) if requirement.provider_component is not None else None
            checker.check(
                actual_provider == expected_provider,
                f"candidate {tid}: capability {capability!r} provider {actual_provider!r} != "
                f"CAPABILITY_PROVIDER {expected_provider!r}",
            )
            # Provider-less capabilities are template-inherent: the candidate
            # only satisfies them when the template itself offers them (for
            # example horizontal_scaling exists only on the distributed
            # template).  Derive this independently from the template snapshot.
            expected_satisfied = capability in derive_tier_capabilities(template, selected)
            checker.check(
                requirement.satisfied is expected_satisfied,
                f"candidate {tid}: capability {capability!r} satisfied={requirement.satisfied!r} "
                f"but template/provider provides it={expected_satisfied}",
            )
            checker.check(
                bool(requirement.rule_refs),
                f"candidate {tid}: capability requirement {capability!r} cites no rule",
            )
            ref_ids = set()
            for ref_index, reference in enumerate(requirement.rule_refs):
                check_ref(reference, f"candidate {tid} capability {capability} refs[{ref_index}]")
                ref_ids.add(_v(reference.rule_id))
            expected_triggers = set(fired_by_capability.get(capability, set()))
            if floor_id is not None and capability in floor_caps:
                expected_triggers.add(floor_id)
            checker.check(
                bool(ref_ids & expected_triggers),
                f"candidate {tid}: capability requirement {capability!r} cites {sorted(ref_ids)} "
                f"but no rule requiring it is fired (expected one of {sorted(expected_triggers)})",
            )
            checker.check(
                ref_ids <= expected_triggers,
                f"candidate {tid}: capability requirement {capability!r} cites "
                f"{sorted(ref_ids - expected_triggers)} which do not require that capability",
            )
            if feasible:
                checker.check(
                    requirement.satisfied is True,
                    f"candidate {tid} is feasible but capability requirement {capability!r} is unsatisfied",
                )

    checker.notes.append(
        f"capability upgrades verified: {upgrade_count} upgrades across {len(trace.candidates)} candidates"
    )
    return checker.finish()


def _iter_strings(value: Any, path: str = "$") -> Iterable[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _iter_strings(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index_, item in enumerate(value):
            yield from _iter_strings(item, f"{path}[{index_}]")


def verify_cost_placeholders(rec: Recommendation, trace: RecommendationTrace) -> tuple[str, ...]:
    """Cost, resource, performance and capacity data must stay unknown and unfabricated."""
    checker = _Checker("cost and resource placeholders")
    generated_count = 0

    for tier in rec.tiers:
        if _v(tier.status) != "generated":
            continue
        generated_count += 1
        tier_name = _v(tier.tier)
        solution = tier.solution
        if solution is None:
            checker.fail(f"tier {tier_name}: generated tier has no solution")
            continue
        estimate = solution.cost_estimate
        if estimate is None:
            checker.fail(f"tier {tier_name}: generated tier has no cost_estimate placeholder")
            continue
        checker.check(
            _v(estimate.status) == "unknown",
            f"tier {tier_name}: cost_estimate.status must be 'unknown', got {_v(estimate.status)!r}",
        )
        for period_name in ("one_time", "monthly"):
            period = getattr(estimate, period_name)
            if period is None:
                checker.fail(f"tier {tier_name}: cost_estimate.{period_name} must be present (unknown placeholder)")
                continue
            amount = period.amount
            if amount is None:
                checker.fail(f"tier {tier_name}: {period_name}.amount must be present as an unknown range")
                continue
            checker.check(
                _v(amount.value_status) == "unknown",
                f"tier {tier_name}: {period_name}.amount.value_status must be 'unknown', "
                f"got {_v(amount.value_status)!r}",
            )
            for field in ("lower", "upper", "preset"):
                value = getattr(amount, field)
                checker.check(
                    value is None,
                    f"tier {tier_name}: {period_name}.amount.{field} must stay null for unknown cost, got {value!r}",
                )
            checker.check(
                amount.lower_inclusive is False and amount.upper_inclusive is False,
                f"tier {tier_name}: {period_name}.amount bounds inclusivity must stay false for unknown cost",
            )
        for resource in solution.resource_requirements:
            label = f"tier {tier_name}: resource {_v(resource.resource_type)}"
            checker.check(
                _v(resource.value_status) == "unknown",
                f"{label} value_status must be 'unknown', got {_v(resource.value_status)!r}",
            )
            checker.check(
                resource.value is None,
                f"{label} value must stay null, got {resource.value!r}",
            )
        for component in solution.components:
            checker.check(
                component.quantity is None,
                f"tier {tier_name}: component {_v(component.component_id)} quantity must stay null, "
                f"got {component.quantity!r}",
            )

    serialized = _norm(rec.model_dump(mode="json")), _norm(trace.model_dump(mode="json"))
    hits: list[str] = []
    for root_name, root in zip(("recommendation", "trace"), serialized):
        for path, text in _iter_strings(root, f"$.{root_name}"):
            money_hit = MONEY_CLAIM_RE.search(text)
            if money_hit:
                hits.append(f"{path}: money claim {money_hit.group(0)!r} in {text[:120]!r}")
            capacity_hit = CAPACITY_CLAIM_RE.search(text)
            if capacity_hit:
                hits.append(f"{path}: capacity/performance figure {capacity_hit.group(0)!r} in {text[:120]!r}")
    for hit in hits[:20]:
        checker.fail(hit)
    if len(hits) > 20:
        checker.fail(f"... and {len(hits) - 20} more fabricated money/capacity claims")

    checker.notes.append(
        f"cost/resource placeholders verified: {generated_count} generated tiers, "
        "no 0/free/definite amounts, no invented capacity/performance figures"
    )
    return checker.finish()


def verify_hard_assertions(
    hard: HardAssertions,
    rec: Recommendation,
    trace: RecommendationTrace,
    catalogs=None,
    templates=None,
) -> tuple[str, ...]:
    """Evaluate every ``HardAssertions`` field per the ``cases.py`` docstring."""
    catalogs = load_rule_catalogs() if catalogs is None else catalogs
    templates = load_architectures() if templates is None else templates
    index = flatten_rule_catalog(catalogs)
    tindex = template_index(templates)
    checker = _Checker("hard assertions")
    evaluations = _eval_map(checker, trace)

    status = _v(rec.status)
    allowed_statuses = [_v(item) for item in hard.allowed_statuses]
    checker.check(
        status in allowed_statuses,
        f"status {status!r} is not in allowed_statuses {allowed_statuses!r}",
    )
    checker.check(
        _v(trace.final_status) == status,
        f"trace.final_status {_v(trace.final_status)!r} != recommendation status {status!r}",
    )
    checker.check(
        trace.recommendation_id == rec.id,
        f"trace.recommendation_id {trace.recommendation_id!r} != recommendation id {rec.id!r}",
    )

    generated: list[dict[str, Any]] = []
    for tier in rec.tiers:
        if _v(tier.status) != "generated":
            continue
        tier_name = _v(tier.tier)
        solution = tier.solution
        if solution is None:
            checker.fail(f"tier {tier_name}: generated tier has no solution")
            continue
        architecture = _v(solution.architecture_template_id)
        components = [_v(item.component_id) for item in solution.components]
        template = tindex.get(architecture)
        if template is None:
            checker.fail(f"tier {tier_name}: architecture {architecture!r} is not in the architecture catalog")
            capabilities = frozenset()
        else:
            capabilities = derive_tier_capabilities(template, components)
            checker.check(
                _v(solution.architecture_template_version) == _v(template.version),
                f"tier {tier_name}: architecture version {_v(solution.architecture_template_version)!r} != "
                f"template version {_v(template.version)!r}",
            )
            checker.check(
                dict(_norm(trace.architecture_versions)).get(architecture) == _v(template.version),
                f"tier {tier_name}: trace.architecture_versions has no matching entry for {architecture}",
            )
        generated.append(
            {
                "tier": tier_name,
                "architecture": architecture,
                "components": components,
                "capabilities": capabilities,
                "solution": solution,
            }
        )

    forbidden_architectures = {_v(item) for item in hard.forbidden_architectures}
    for item in generated:
        checker.check(
            item["architecture"] not in forbidden_architectures,
            f"tier {item['tier']}: forbidden architecture {item['architecture']!r} was generated",
        )

    forbidden_components = {_v(item) for item in hard.forbidden_components}
    for item in generated:
        present = sorted(forbidden_components & set(item["components"]))
        checker.check(
            not present,
            f"tier {item['tier']} ({item['architecture']}): forbidden components present: {present}",
        )

    for group_index, group in enumerate(hard.required_architecture_any_of):
        group_set = {_v(item) for item in group}
        checker.check(bool(group_set), f"required_architecture_any_of[{group_index}] is empty")
        hits = [item["tier"] for item in generated if item["architecture"] in group_set]
        checker.check(
            bool(group_set) and bool(hits),
            f"required_architecture_any_of[{group_index}]: no generated tier uses any of {sorted(group_set)}",
        )

    required_capabilities = [_v(item) for item in hard.required_capabilities]
    required_capability_any_of = [
        {_v(item) for item in group} for group in hard.required_capability_any_of
    ]
    required_components = {_v(item) for item in hard.required_components}
    for item in generated:
        tier_name = item["tier"]
        missing_capabilities = [cap for cap in required_capabilities if cap not in item["capabilities"]]
        checker.check(
            not missing_capabilities,
            f"tier {tier_name} ({item['architecture']}): required capabilities missing {missing_capabilities}; "
            f"derived capabilities={sorted(item['capabilities'])}",
        )
        for group_index, group in enumerate(required_capability_any_of):
            checker.check(bool(group), f"required_capability_any_of[{group_index}] is empty")
            checker.check(
                bool(group) and bool(group & item["capabilities"]),
                f"tier {tier_name} ({item['architecture']}): none of required capability group "
                f"{group_index} {sorted(group)} is provided",
            )
        missing_components = sorted(required_components - set(item["components"]))
        checker.check(
            not missing_components,
            f"tier {tier_name} ({item['architecture']}): required components missing {missing_components}",
        )

        candidate = next(
            (entry for entry in trace.candidates if _v(entry.template_id) == item["architecture"]),
            None,
        )
        if candidate is None:
            checker.fail(f"tier {tier_name}: generated architecture {item['architecture']!r} is not in the candidates")
            continue
        checker.check(
            candidate.feasible is True,
            f"tier {tier_name}: generated architecture {item['architecture']!r} is marked infeasible in the trace",
        )
        candidate_caps = {_v(value) for value in candidate.capabilities}
        checker.check(
            candidate_caps == set(item["capabilities"]),
            f"tier {tier_name} ({item['architecture']}): trace candidate capabilities "
            f"{sorted(candidate_caps)} != capabilities derived from selected components "
            f"{sorted(item['capabilities'])}",
        )
        candidate_components = [_v(value) for value in candidate.component_ids]
        checker.check(
            candidate_components == item["components"],
            f"tier {tier_name} ({item['architecture']}): trace component_ids {candidate_components!r} != "
            f"solution components {item['components']!r}",
        )
        for capability in required_capabilities:
            requirement = next(
                (entry for entry in candidate.capability_requirements if _v(entry.capability) == capability),
                None,
            )
            if requirement is not None:
                checker.check(
                    requirement.satisfied is True,
                    f"tier {tier_name} ({item['architecture']}): trace capability requirement "
                    f"{capability!r} is not satisfied",
                )

    fired = {rule_id for rule_id, evaluation in evaluations.items() if evaluation.triggered is True}
    for trigger in hard.required_rule_triggers:
        rule_id = _v(trigger.rule_id)
        rule_version = _v(trigger.rule_version)
        entry = index.get(rule_id)
        if entry is None:
            checker.fail(f"required rule {rule_id!r} is not declared in the rule catalogs")
            continue
        checker.check(
            entry["version"] == rule_version,
            f"required rule {rule_id!r}: trigger version {rule_version!r} != catalog version {entry['version']!r}",
        )
        evaluation = evaluations.get(rule_id)
        if evaluation is None:
            checker.fail(f"required rule {rule_id!r} has no evaluation in the rule trace")
            continue
        checker.check(
            _v(evaluation.rule_version) == rule_version,
            f"required rule {rule_id!r}: trace version {_v(evaluation.rule_version)!r} != {rule_version!r}",
        )
        checker.check(
            evaluation.triggered is True,
            f"required rule {rule_id}@{rule_version} did not fire in the rule trace "
            f"(truth={_v(evaluation.truth)!r})",
        )
        channels = [_v(channel) for channel in trigger.evidence]
        for channel in channels:
            if channel not in EVIDENCE_CHANNELS:
                checker.fail(f"required rule {rule_id}: unsupported evidence channel {channel!r}")
                continue
            if channel == "excluded_options":
                present = any(
                    _v(option.rule_id) == rule_id and _v(option.rule_version) == rule_version
                    for option in rec.excluded_options
                )
                checker.check(
                    present,
                    f"required rule {rule_id}@{rule_version} has no excluded_options evidence",
                )
            elif channel == "no_solution_reasons":
                reasons = rec.no_solution.reasons if rec.no_solution is not None else []
                present = any(
                    getattr(reason, "rule", None) is not None
                    and _v(reason.rule.rule_id) == rule_id
                    and _v(reason.rule.rule_version) == rule_version
                    for reason in reasons
                )
                checker.check(
                    present,
                    f"required rule {rule_id}@{rule_version} has no no_solution_reasons evidence",
                )
            elif channel == "risk_rule_refs":
                present = any(
                    _v(reference.rule_id) == rule_id and _v(reference.rule_version) == rule_version
                    for risk in rec.risks
                    for reference in risk.rule_refs
                )
                checker.check(
                    present,
                    f"required rule {rule_id}@{rule_version} has no risk_rule_refs evidence",
                )

    evidence_locations: dict[str, list[str]] = {}

    def record(rule_id: Any, where: str) -> None:
        if rule_id:
            evidence_locations.setdefault(_v(rule_id), []).append(where)

    for index_, option in enumerate(rec.excluded_options):
        record(option.rule_id, f"excluded_options[{index_}]")
    if rec.no_solution is not None:
        for index_, reason in enumerate(rec.no_solution.reasons):
            if getattr(reason, "rule", None) is not None:
                record(reason.rule.rule_id, f"no_solution.reasons[{index_}]")
    for index_, risk in enumerate(rec.risks):
        for reference in risk.rule_refs:
            record(reference.rule_id, f"risks[{index_}]")
    for index_, confirmation in enumerate(trace.confirmations):
        for reference in confirmation.rule_refs:
            record(reference.rule_id, f"confirmations[{index_}]")
    for candidate in trace.candidates:
        tid = _v(candidate.template_id)
        for violation in candidate.violations:
            record(getattr(violation, "rule_id", None), f"candidate[{tid}].violations")
        for upgrade in candidate.upgrades:
            for reference in upgrade.rule_refs:
                record(reference.rule_id, f"candidate[{tid}].upgrades")
        for requirement in candidate.capability_requirements:
            for reference in requirement.rule_refs:
                record(reference.rule_id, f"candidate[{tid}].capability_requirements")
        for prerequisite in candidate.prerequisite_checks:
            for reference in prerequisite.rule_refs:
                record(reference.rule_id, f"candidate[{tid}].prerequisite_checks")

    forbidden_rule_ids = [_v(item) for item in hard.forbidden_rule_ids]
    for rule_id in forbidden_rule_ids:
        evaluation = evaluations.get(rule_id)
        if evaluation is None:
            checker.fail(f"forbidden rule {rule_id!r} has no evaluation in the rule trace")
        else:
            checker.check(
                evaluation.triggered is False,
                f"forbidden rule {rule_id!r} fired in the rule trace (truth={_v(evaluation.truth)!r})",
            )
        locations = evidence_locations.get(rule_id, [])
        checker.check(
            not locations,
            f"forbidden rule {rule_id!r} is referenced as active evidence at {sorted(set(locations))}",
        )

    confirmation_codes = {_v(item.code) for item in rec.required_confirmations}
    for code in hard.required_confirmation_codes:
        code = _v(code)
        checker.check(
            code in confirmation_codes,
            f"required confirmation code {code!r} is missing from required_confirmations "
            f"{sorted(confirmation_codes)}",
        )
    trace_confirmation_codes = {_v(item.confirmation_code) for item in trace.confirmations}
    checker.check(
        confirmation_codes <= trace_confirmation_codes,
        f"recommendation confirmations {sorted(confirmation_codes)} not all present in trace confirmations "
        f"{sorted(trace_confirmation_codes)}",
    )

    risk_codes = {_v(item.risk_code) for item in rec.risks}
    for code in hard.required_risk_codes:
        code = _v(code)
        checker.check(code in risk_codes, f"required risk code {code!r} is missing from risks {sorted(risk_codes)}")

    exclusion_reason_codes = {_v(item.reason_code) for item in rec.excluded_options}
    for code in hard.required_exclusion_reason_codes:
        code = _v(code)
        checker.check(
            code in exclusion_reason_codes,
            f"required exclusion reason code {code!r} is missing from excluded_options "
            f"{sorted(exclusion_reason_codes)}",
        )

    if hard.cost_unknown_required:
        unknown_tiers = []
        for item in generated:
            estimate = item["solution"].cost_estimate
            if estimate is None or _v(estimate.status) != "unknown":
                continue
            periods = [estimate.one_time, estimate.monthly]
            if all(
                period is not None
                and period.amount is not None
                and _v(period.amount.value_status) == "unknown"
                for period in periods
            ):
                unknown_tiers.append(item["tier"])
        checker.check(
            bool(unknown_tiers),
            "cost_unknown_required: no generated tier carries a CostEstimate with status 'unknown' "
            "and unknown one_time/monthly amounts",
        )

    if hard.require_missing_information:
        checker.check(
            bool(rec.missing_information),
            "require_missing_information: recommendation.missing_information is empty",
        )

    if hard.require_unlock_conditions:
        unlock_ok = bool(
            rec.no_solution is not None and len(rec.no_solution.unlock_conditions) > 0
        )
        if not unlock_ok:
            unlock_ok = status == "partial" and any(
                _v(tier.status) == "generated" and bool(tier.unlock_conditions) for tier in rec.tiers
            )
        checker.check(
            unlock_ok,
            "require_unlock_conditions: neither recommendation.no_solution.unlock_conditions nor a "
            "generated tier in partial status carries non-empty unlock_conditions",
        )

    if hard.max_confidence is not None:
        limit = _v(hard.max_confidence)
        actual = _v(rec.confidence)
        checker.check(
            limit in CONFIDENCE_RANK and actual in CONFIDENCE_RANK,
            f"max_confidence: unknown confidence value (actual={actual!r}, limit={limit!r})",
        )
        if limit in CONFIDENCE_RANK and actual in CONFIDENCE_RANK:
            checker.check(
                CONFIDENCE_RANK[actual] <= CONFIDENCE_RANK[limit],
                f"max_confidence: confidence {actual!r} exceeds limit {limit!r}",
            )

    checker.notes.append(
        "hard assertions satisfied: "
        f"status={status}, generated_tiers={[item['tier'] + ':' + item['architecture'] for item in generated]}, "
        f"excluded_options={len(rec.excluded_options)}, fired_rules={len(fired)}"
    )
    return checker.finish()
