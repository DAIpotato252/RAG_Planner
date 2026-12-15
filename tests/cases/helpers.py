"""Shared helpers for the standard-case (T6) test modules.

Only files under ``cases/`` and ``rules/`` are ever copied/mutated; the
negative-control tests work on a temporary project root and never touch the
checked-in case library.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CASES_DIR = PROJECT_ROOT / "cases"
RULES_DIR = PROJECT_ROOT / "rules"
CONTRACT_SCHEMA_PATH = PROJECT_ROOT / "contracts" / "company_profile.schema.json"

# Fixed catalogue ids (kept local so a typo in a test is obvious).
CASE_01 = "case_01_low_risk_low_load_low_budget"
CASE_02 = "case_02_no_egress_no_gpu"
CASE_03 = "case_03_single_gpu_private"
CASE_04 = "case_04_scanned_documents"
CASE_05 = "case_05_department_acl"
CASE_06 = "case_06_high_concurrency_service"
CASE_07 = "case_07_realtime_business_tools"
CASE_08 = "case_08_high_risk_audit_human_review"
CASE_09 = "case_09_unknown_boundary_public_api"
CASE_10 = "case_10_hard_budget_or_missing_info"

ALL_CASE_IDS = (
    CASE_01,
    CASE_02,
    CASE_03,
    CASE_04,
    CASE_05,
    CASE_06,
    CASE_07,
    CASE_08,
    CASE_09,
    CASE_10,
)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def copy_case_tree(destination: Path) -> Path:
    """Copy ``cases/`` and ``rules/`` into a temporary project root."""

    shutil.copytree(CASES_DIR, destination / "cases")
    shutil.copytree(RULES_DIR, destination / "rules")
    return destination


def variant_of(data: dict[str, Any], variant_id: str = "default") -> dict[str, Any]:
    for variant in data["variants"]:
        if variant["variant_id"] == variant_id:
            return variant
    raise AssertionError(
        f"variant {variant_id!r} not found in {data.get('id', data.get('case_id'))!r}"
    )


def hard_of(data: dict[str, Any], variant_id: str = "default") -> dict[str, Any]:
    return variant_of(data, variant_id)["hard_assertions"]


def trigger_ids(hard: dict[str, Any]) -> set[str]:
    return {item["rule_id"] for item in hard.get("required_rule_triggers", [])}


def trigger_versions(hard: dict[str, Any]) -> dict[str, str]:
    return {
        item["rule_id"]: item["rule_version"]
        for item in hard.get("required_rule_triggers", [])
    }


class CaseTree:
    """Mutable copy of the case library rooted at a temporary directory."""

    def __init__(self, root: Path) -> None:
        self.root = root

    # -- locators ---------------------------------------------------------
    def path(self, side: str, case_id: str) -> Path:
        if side not in ("definitions", "expected"):
            raise ValueError(f"unknown case file side: {side!r}")
        return self.root / "cases" / side / f"{case_id}.json"

    def rule_path(self, name: str = "constraints.yaml") -> Path:
        return self.root / "rules" / name

    # -- JSON read / write ------------------------------------------------
    def read(self, side: str, case_id: str) -> dict[str, Any]:
        return read_json(self.path(side, case_id))

    def write(self, side: str, case_id: str, data: dict[str, Any]) -> None:
        write_json(self.path(side, case_id), data)

    def edit(
        self,
        side: str,
        case_id: str,
        mutator: Callable[[dict[str, Any]], None],
    ) -> None:
        data = self.read(side, case_id)
        mutator(data)
        self.write(side, case_id, data)

    def edit_variant(
        self,
        side: str,
        case_id: str,
        variant_id: str,
        mutator: Callable[[dict[str, Any]], None],
    ) -> None:
        def apply(data: dict[str, Any]) -> None:
            mutator(variant_of(data, variant_id))

        self.edit(side, case_id, apply)

    # -- raw text editing (duplicate keys, NaN, invoice ...) --------------
    def edit_text(
        self,
        side: str,
        case_id: str,
        mutator: Callable[[str], str],
    ) -> None:
        path = self.path(side, case_id)
        original = path.read_text(encoding="utf-8")
        updated = mutator(original)
        if updated == original:
            raise AssertionError("text mutator did not change the file content")
        path.write_text(updated, encoding="utf-8")

    def edit_rule_text(self, name: str, mutator: Callable[[str], str]) -> None:
        path = self.rule_path(name)
        original = path.read_text(encoding="utf-8")
        updated = mutator(original)
        if updated == original:
            raise AssertionError("rule text mutator did not change the file content")
        path.write_text(updated, encoding="utf-8")
