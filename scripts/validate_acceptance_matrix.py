#!/usr/bin/env python3
"""校验 docs/acceptance-matrix.yaml（阶段 8 验收矩阵）并输出 JSON 摘要。

离线运行，不访问网络、不读写数据库、不修改被校验的矩阵文件。
校验内容：
  1. YAML 可解析（并拒绝重复映射键）；
  2. 顶层字段、图例与类别齐全；
  3. 条目必填字段齐全、字段类型正确；
  4. acceptance id / not_applicable candidate id 唯一且符合格式；
  5. 需求来源文件存在，行号在文件行数范围内；
  6. 状态、验收类型、证据类别枚举合法；
  7. not_applicable 候选关联一致，且保持待用户确认（user_confirmed: false）；
  8. 类别覆盖：每个声明类别至少有一条验收条目；
  9. 初始基线模式（--require-initial）下：全部条目 actual_result=pending、status=pending、
     test_run_id/trace_id 为空，不冒充已执行或已确认。

用法：
  .venv/Scripts/python.exe scripts/validate_acceptance_matrix.py
  .venv/Scripts/python.exe scripts/validate_acceptance_matrix.py --require-initial --write-summary
退出码：0=通过，1=校验失败，2=文件读取/解析失败。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MATRIX = ROOT / "docs" / "acceptance-matrix.yaml"
DEFAULT_SUMMARY = ROOT / "docs" / "acceptance-matrix.summary.json"

STATUSES = ("pending", "passed", "failed", "blocked", "not_applicable")
ACCEPTANCE_TYPES = ("automated_test", "manual_check", "human_confirmation")
ID_PATTERN = re.compile(r"^ACC-[A-Z0-9]+-\d{3}$")
NA_ID_PATTERN = re.compile(r"^NA-\d{3}$")
LINES_PATTERN = re.compile(r"^(\d+)(?:-(\d+))?$")

TOP_LEVEL_KEYS = (
    "matrix_version",
    "project",
    "stage",
    "title",
    "generated_at",
    "generated_by",
    "scope_statement",
    "baseline",
    "status_legend",
    "acceptance_type_legend",
    "evidence_class_legend",
    "categories",
    "not_applicable_candidates",
    "items",
)

REQUIRED_ITEM_KEYS = (
    "id",
    "category",
    "title",
    "requirement_source",
    "acceptance_type",
    "precondition",
    "expected_result",
    "actual_result",
    "evidence",
    "status",
    "owner_role",
    "notes",
    "follow_up_issue_ids",
    "evidence_class",
)

REQUIRED_CANDIDATE_KEYS = (
    "id",
    "title",
    "requirement_source",
    "proposed_status",
    "rationale",
    "linked_matrix_ids",
    "status",
    "user_confirmed",
    "owner_role",
    "notes",
)

ISSUE_ID_PATTERN = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
ISSUE_KINDS = ("blocked", "observation", "follow_up")
REQUIRED_ISSUE_KEYS = (
    "id",
    "kind",
    "summary",
    "impact",
    "next_step",
    "owner_role",
    "linked_matrix_ids",
)


class DuplicateKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently overwriting."""


def _construct_mapping(loader: DuplicateKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    mapping: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"duplicate mapping key: {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


DuplicateKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.load(handle, Loader=DuplicateKeyLoader)  # noqa: S506 - SafeLoader subclass


class Validator:
    def __init__(self, data: Any, root: Path) -> None:
        self.data = data
        self.root = root
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._line_counts: dict[str, int | None] = {}

    # -- helpers ---------------------------------------------------------
    def err(self, message: str) -> None:
        self.errors.append(message)

    def non_empty_str(self, value: Any) -> bool:
        return isinstance(value, str) and bool(value.strip())

    def check_requirement_source(self, owner: str, sources: Any) -> None:
        if not isinstance(sources, list) or not sources:
            self.err(f"{owner}: requirement_source 必须是非空列表")
            return
        for index, source in enumerate(sources):
            where = f"{owner}.requirement_source[{index}]"
            if not isinstance(source, dict):
                self.err(f"{where}: 必须是映射（document/section/lines）")
                continue
            for key in ("document", "section", "lines"):
                if not self.non_empty_str(source.get(key)):
                    self.err(f"{where}: 缺少非空字段 {key}")
            document = source.get("document")
            lines = source.get("lines")
            if not (self.non_empty_str(document) and self.non_empty_str(lines)):
                continue
            match = LINES_PATTERN.match(lines.strip())
            if not match:
                self.err(f"{where}: lines={lines!r} 格式应为 'N' 或 'N-M'")
                continue
            total = self._document_line_count(document)
            if total is None:
                self.err(f"{where}: 需求文档不存在或不可读: {document}")
                continue
            start = int(match.group(1))
            end = int(match.group(2) or start)
            if start < 1 or end < start or end > total:
                self.err(
                    f"{where}: {document} 行号 {lines} 超出范围 1-{total} 或起止颠倒"
                )

    def _document_line_count(self, document: str) -> int | None:
        if document in self._line_counts:
            return self._line_counts[document]
        candidate = (self.root / document).resolve()
        try:
            candidate.relative_to(self.root.resolve())
        except ValueError:
            self._line_counts[document] = None
            return None
        if not candidate.is_file():
            self._line_counts[document] = None
            return None
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            self._line_counts[document] = None
            return None
        count = len(text.splitlines())
        self._line_counts[document] = count
        return count

    # -- top-level -------------------------------------------------------
    def validate(self, require_initial: bool) -> None:
        if not isinstance(self.data, dict):
            self.err("顶层必须是 YAML 映射")
            return
        for key in TOP_LEVEL_KEYS:
            if key not in self.data:
                self.err(f"缺少顶层字段: {key}")

        if self.data.get("project") != "RAG_Planner":
            self.err("project 必须为 RAG_Planner")
        if self.data.get("stage") != 8:
            self.err("stage 必须为 8")
        for key in ("matrix_version", "title", "generated_at", "generated_by", "scope_statement"):
            if not self.non_empty_str(self.data.get(key)):
                self.err(f"顶层字段 {key} 必须是非空字符串")

        self._check_legends()
        category_ids = self._check_categories()
        candidate_ids = self._check_candidates()
        issue_ids = self._check_issue_register()
        self._check_items(category_ids, candidate_ids, require_initial, issue_ids)

        if self.data.get("items") is None or not isinstance(self.data.get("items"), list):
            self.err("items 必须是列表")
        if self.data.get("not_applicable_candidates") is None or not isinstance(
            self.data.get("not_applicable_candidates"), list
        ):
            self.err("not_applicable_candidates 必须是列表")

    def _check_legends(self) -> None:
        status_legend = self.data.get("status_legend")
        if not isinstance(status_legend, dict):
            self.err("status_legend 必须是映射")
        else:
            for status in STATUSES:
                if not self.non_empty_str(status_legend.get(status)):
                    self.err(f"status_legend 缺少说明: {status}")
            extra = set(status_legend) - set(STATUSES)
            if extra:
                self.err(f"status_legend 含未定义状态: {sorted(extra)}")

        type_legend = self.data.get("acceptance_type_legend")
        if not isinstance(type_legend, dict):
            self.err("acceptance_type_legend 必须是映射")
        else:
            for kind in ACCEPTANCE_TYPES:
                if not self.non_empty_str(type_legend.get(kind)):
                    self.err(f"acceptance_type_legend 缺少说明: {kind}")
            extra = set(type_legend) - set(ACCEPTANCE_TYPES)
            if extra:
                self.err(f"acceptance_type_legend 含未定义类型: {sorted(extra)}")

        evidence_legend = self.data.get("evidence_class_legend")
        if not isinstance(evidence_legend, dict) or not evidence_legend:
            self.err("evidence_class_legend 必须是非空映射")
        elif not all(self.non_empty_str(v) for v in evidence_legend.values()):
            self.err("evidence_class_legend 的说明必须是非空字符串")

    def _check_categories(self) -> set[str]:
        categories = self.data.get("categories")
        if not isinstance(categories, list) or not categories:
            self.err("categories 必须是非空列表")
            return set()
        ids: list[str] = []
        for index, category in enumerate(categories):
            where = f"categories[{index}]"
            if not isinstance(category, dict):
                self.err(f"{where}: 必须是映射")
                continue
            cid = category.get("id")
            if not self.non_empty_str(cid):
                self.err(f"{where}: 缺少非空 id")
            else:
                ids.append(cid)
            if not self.non_empty_str(category.get("name")):
                self.err(f"{where}: 缺少非空 name")
        duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
        if duplicates:
            self.err(f"categories 存在重复 id: {duplicates}")
        return set(ids)

    def _check_candidates(self) -> set[str]:
        candidates = self.data.get("not_applicable_candidates")
        if candidates is None:
            return set()
        if not isinstance(candidates, list):
            self.err("not_applicable_candidates 必须是列表")
            return set()
        ids: list[str] = []
        for index, candidate in enumerate(candidates):
            where = f"not_applicable_candidates[{index}]"
            if not isinstance(candidate, dict):
                self.err(f"{where}: 必须是映射")
                continue
            cid = candidate.get("id")
            if not self.non_empty_str(cid) or not NA_ID_PATTERN.match(str(cid)):
                self.err(f"{where}: id={cid!r} 不符合 NA-NNN 格式")
            else:
                ids.append(cid)
                where = f"candidate {cid}"
            for key in REQUIRED_CANDIDATE_KEYS:
                if key not in candidate:
                    self.err(f"{where}: 缺少字段 {key}")
            for key in ("title", "rationale", "owner_role", "notes"):
                if not self.non_empty_str(candidate.get(key)):
                    self.err(f"{where}: {key} 必须是非空字符串")
            rationale = candidate.get("rationale")
            if isinstance(rationale, str) and len(rationale.strip()) < 20:
                self.err(f"{where}: rationale 过短，需写明候选理由")
            self.check_requirement_source(where, candidate.get("requirement_source"))
            if candidate.get("proposed_status") != "not_applicable":
                self.err(f"{where}: proposed_status 必须为 not_applicable")
            if candidate.get("status") != "pending_user_confirmation":
                self.err(f"{where}: status 必须为 pending_user_confirmation（保持待用户确认）")
            if candidate.get("user_confirmed") is not False:
                self.err(f"{where}: 候选阶段 user_confirmed 必须为 false，不得伪造用户确认")
            linked = candidate.get("linked_matrix_ids")
            if not isinstance(linked, list) or not linked:
                self.err(f"{where}: linked_matrix_ids 必须是非空列表")
            elif not all(self.non_empty_str(item) for item in linked):
                self.err(f"{where}: linked_matrix_ids 必须全部是非空字符串")
        duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
        if duplicates:
            self.err(f"not_applicable_candidates 存在重复 id: {duplicates}")
        return set(ids)

    def _check_issue_register(self) -> set[str]:
        issues = self.data.get("issue_register")
        if issues is None:
            return set()
        if not isinstance(issues, list):
            self.err("issue_register 必须是列表")
            return set()
        item_ids = {
            item.get("id")
            for item in (self.data.get("items") or [])
            if isinstance(item, dict) and self.non_empty_str(item.get("id"))
        }
        ids: list[str] = []
        for index, issue in enumerate(issues):
            where = f"issue_register[{index}]"
            if not isinstance(issue, dict):
                self.err(f"{where}: 必须是映射")
                continue
            for key in REQUIRED_ISSUE_KEYS:
                if key not in issue:
                    self.err(f"{where}: 缺少字段 {key}")
            for key in ("id", "kind", "summary", "impact", "next_step", "owner_role"):
                if not self.non_empty_str(issue.get(key)):
                    self.err(f"{where}: {key} 必须是非空字符串")
            issue_id = issue.get("id")
            if self.non_empty_str(issue_id):
                if not ISSUE_ID_PATTERN.match(str(issue_id)):
                    self.err(f"{where}: id={issue_id!r} 格式不符合问题登记约定（大写字母/数字/连字符）")
                ids.append(str(issue_id))
            if issue.get("kind") not in ISSUE_KINDS:
                self.err(f"{where}: kind={issue.get('kind')!r} 必须为 {ISSUE_KINDS} 之一")
            linked = issue.get("linked_matrix_ids")
            if not isinstance(linked, list) or not linked or not all(
                self.non_empty_str(value) for value in linked
            ):
                self.err(f"{where}: linked_matrix_ids 必须是非空字符串列表")
            else:
                unknown = sorted(set(linked) - item_ids)
                if unknown:
                    self.err(f"{where}: linked_matrix_ids 指向不存在的条目: {unknown}")
        duplicates = sorted({issue_id for issue_id in ids if ids.count(issue_id) > 1})
        if duplicates:
            self.err(f"issue_register 存在重复 id: {duplicates}")
        return set(ids)

    def _candidate_by_id(self, candidate_id: str) -> dict | None:
        for candidate in self.data.get("not_applicable_candidates") or []:
            if isinstance(candidate, dict) and candidate.get("id") == candidate_id:
                return candidate
        return None

    def _check_items(
        self,
        category_ids: set[str],
        candidate_ids: set[str],
        require_initial: bool,
        issue_ids: set[str],
    ) -> None:
        items = self.data.get("items")
        if not isinstance(items, list) or not items:
            self.err("items 必须是非空列表")
            return
        evidence_classes = set((self.data.get("evidence_class_legend") or {}).keys())
        ids: list[str] = []
        coverage: Counter[str] = Counter()
        used_candidates: dict[str, list[str]] = {}

        for index, item in enumerate(items):
            where = f"items[{index}]"
            if not isinstance(item, dict):
                self.err(f"{where}: 必须是映射")
                continue
            item_id = item.get("id")
            if not self.non_empty_str(item_id) or not ID_PATTERN.match(str(item_id)):
                self.err(f"{where}: id={item_id!r} 不符合 ACC-<CATEGORY>-NNN 格式")
            else:
                ids.append(item_id)
                where = f"item {item_id}"
            for key in REQUIRED_ITEM_KEYS:
                if key not in item:
                    self.err(f"{where}: 缺少字段 {key}")
            for key in ("title", "precondition", "expected_result", "actual_result", "owner_role", "notes"):
                if not self.non_empty_str(item.get(key)):
                    self.err(f"{where}: {key} 必须是非空字符串")

            category = item.get("category")
            if category not in category_ids:
                self.err(f"{where}: category={category!r} 未在 categories 中声明")
            else:
                coverage[category] += 1

            self.check_requirement_source(where, item.get("requirement_source"))

            acceptance_type = item.get("acceptance_type")
            if acceptance_type not in ACCEPTANCE_TYPES:
                self.err(f"{where}: acceptance_type={acceptance_type!r} 非法")

            command = item.get("command", "")
            steps = item.get("steps", [])
            if not self.non_empty_str(command) and not (
                isinstance(steps, list) and steps and all(self.non_empty_str(s) for s in steps)
            ):
                self.err(f"{where}: 必须提供非空 command 或非空 steps 列表")
            if steps is not None and not isinstance(steps, list):
                self.err(f"{where}: steps 必须是列表")
            if command is not None and not isinstance(command, str):
                self.err(f"{where}: command 必须是字符串")

            status = item.get("status")
            if status not in STATUSES:
                self.err(f"{where}: status={status!r} 非法")
            elif status == "not_applicable":
                if item.get("user_confirmed") is not True:
                    self.err(f"{where}: status=not_applicable 必须 user_confirmed: true（用户确认）")
                if not self.non_empty_str(item.get("not_applicable_rationale")):
                    self.err(f"{where}: status=not_applicable 必须写明 not_applicable_rationale")

            evidence = item.get("evidence")
            if not isinstance(evidence, dict):
                self.err(f"{where}: evidence 必须是映射")
            else:
                if not self.non_empty_str(evidence.get("location")):
                    self.err(f"{where}: evidence.location 必须是非空字符串")
                for key in ("test_run_id", "trace_id"):
                    if key not in evidence:
                        self.err(f"{where}: evidence 缺少字段 {key}（初始可为 null）")

            evidence_class = item.get("evidence_class")
            if evidence_class not in evidence_classes:
                self.err(f"{where}: evidence_class={evidence_class!r} 未在 evidence_class_legend 中声明")

            follow_ups = item.get("follow_up_issue_ids")
            if not isinstance(follow_ups, list):
                self.err(f"{where}: follow_up_issue_ids 必须是列表")
            elif not all(self.non_empty_str(value) for value in follow_ups):
                self.err(f"{where}: follow_up_issue_ids 元素必须是非空字符串")
            else:
                for follow_up_id in follow_ups:
                    if follow_up_id not in issue_ids:
                        self.err(
                            f"{where}: follow_up_issue_ids 引用未在 issue_register 登记的 {follow_up_id!r}"
                        )

            candidate = item.get("not_applicable_candidate")
            if candidate is not None:
                if candidate not in candidate_ids:
                    self.err(f"{where}: not_applicable_candidate={candidate!r} 不存在")
                else:
                    used_candidates.setdefault(candidate, []).append(str(item_id))

            if require_initial:
                if item.get("actual_result") != "pending":
                    self.err(f"{where}: 初始基线要求 actual_result=pending，实际为 {item.get('actual_result')!r}")
                if status != "pending":
                    self.err(f"{where}: 初始基线要求 status=pending，实际为 {status!r}")
                if isinstance(evidence, dict):
                    if evidence.get("test_run_id") is not None:
                        self.err(f"{where}: 初始基线不得预填 test_run_id")
                    if evidence.get("trace_id") is not None:
                        self.err(f"{where}: 初始基线不得预填 trace_id")
            else:
                actual = item.get("actual_result")
                actual_text = actual.strip() if isinstance(actual, str) else ""
                if status == "passed":
                    if not actual_text or actual_text.lower().startswith("pending"):
                        self.err(f"{where}: status=passed 但 actual_result 为空或仍为 pending")
                    if acceptance_type == "automated_test" and not (
                        isinstance(evidence, dict)
                        and self.non_empty_str(evidence.get("test_run_id"))
                    ):
                        self.err(
                            f"{where}: automated_test 且 status=passed 必须回填非空 evidence.test_run_id"
                        )
                    if acceptance_type == "human_confirmation" and item.get("user_confirmed") is not True:
                        self.err(
                            f"{where}: human_confirmation 项未记录 user_confirmed: true 不得标记 passed"
                        )
                elif status == "pending":
                    if actual_text.lower().startswith("passed"):
                        self.err(f"{where}: status=pending 与 actual_result 以 passed 开头不一致")
                elif status in ("failed", "blocked"):
                    if not actual_text or actual_text.lower().startswith("pending"):
                        self.err(
                            f"{where}: status={status} 必须在 actual_result 写明原因，不得保留 pending"
                        )
                elif status == "not_applicable":
                    candidate_id = item.get("not_applicable_candidate")
                    if candidate_id and candidate_id in candidate_ids:
                        candidate = self._candidate_by_id(candidate_id) or {}
                        if candidate.get("user_confirmed") is not True:
                            self.err(
                                f"{where}: 关联候选 {candidate_id} 未经用户确认（user_confirmed=false），"
                                "条目不得标 not_applicable"
                            )

        duplicates = sorted({item_id for item_id in ids if ids.count(item_id) > 1})
        if duplicates:
            self.err(f"items 存在重复 id: {duplicates}")
        for category in sorted(category_ids - set(coverage)):
            self.err(f"类别未被任何验收条目覆盖: {category}")

        # 候选关联的条目必须存在；候选允许广泛引用相关条目，但每个候选必须至少被一个条目
        # 通过 not_applicable_candidate 直接挂接（或由候选 linked_matrix_ids 中某项回链）。
        all_item_ids = set(ids)
        for candidate in sorted(candidate_ids):
            declared = self._candidate_linked(candidate)
            unknown_links = sorted(set(declared) - all_item_ids)
            if unknown_links:
                self.err(
                    f"candidate {candidate}: linked_matrix_ids 指向不存在的条目: {unknown_links}"
                )
            items_for_candidate = used_candidates.get(candidate, [])
            if not items_for_candidate:
                self.err(f"candidate {candidate}: 没有条目通过 not_applicable_candidate 关联到它")

    def _candidate_linked(self, candidate_id: str) -> list[str]:
        for candidate in self.data.get("not_applicable_candidates") or []:
            if isinstance(candidate, dict) and candidate.get("id") == candidate_id:
                linked = candidate.get("linked_matrix_ids")
                return list(linked) if isinstance(linked, list) else []
        return []


def build_summary(data: dict, errors: list[str], warnings: list[str]) -> dict:
    items = data.get("items") if isinstance(data.get("items"), list) else []
    candidates = (
        data.get("not_applicable_candidates")
        if isinstance(data.get("not_applicable_candidates"), list)
        else []
    )
    categories = {
        c.get("id"): c.get("name")
        for c in (data.get("categories") or [])
        if isinstance(c, dict)
    }
    item_rows = [item for item in items if isinstance(item, dict)]
    issues = [
        issue
        for issue in (data.get("issue_register") or [])
        if isinstance(issue, dict)
    ]
    return {
        "summary_version": "1.1.0",
        "matrix_version": data.get("matrix_version"),
        "project": data.get("project"),
        "stage": data.get("stage"),
        "generated_at": data.get("generated_at"),
        "generated_by": data.get("generated_by"),
        "source": "docs/acceptance-matrix.yaml",
        "validation": {
            "passed": not errors,
            "error_count": len(errors),
            "errors": list(errors),
            "warning_count": len(warnings),
            "warnings": list(warnings),
        },
        "totals": {
            "items": len(item_rows),
            "not_applicable_candidates": len(candidates),
            "categories": len(categories),
        },
        "by_status": dict(Counter(item.get("status") for item in item_rows).most_common()),
        "by_acceptance_type": dict(
            Counter(item.get("acceptance_type") for item in item_rows).most_common()
        ),
        "by_evidence_class": dict(
            Counter(item.get("evidence_class") for item in item_rows).most_common()
        ),
        "by_category": [
            {
                "id": cid,
                "name": name,
                "count": sum(1 for item in item_rows if item.get("category") == cid),
            }
            for cid, name in categories.items()
        ],
        "execution_state": {
            "items_pending": sum(1 for item in item_rows if item.get("status") == "pending"),
            "items_with_actual_result_pending": sum(
                1 for item in item_rows if item.get("actual_result") == "pending"
            ),
            "items_with_test_run_id": sum(
                1
                for item in item_rows
                if isinstance(item.get("evidence"), dict)
                and item["evidence"].get("test_run_id") is not None
            ),
            "items_with_trace_id": sum(
                1
                for item in item_rows
                if isinstance(item.get("evidence"), dict)
                and item["evidence"].get("trace_id") is not None
            ),
            "items_with_follow_up_issue": sum(
                1 for item in item_rows if item.get("follow_up_issue_ids")
            ),
            "human_confirmation_items": sum(
                1
                for item in item_rows
                if item.get("acceptance_type") == "human_confirmation"
            ),
        },
        "not_applicable_candidates": [
            {
                "id": c.get("id"),
                "title": c.get("title"),
                "proposed_status": c.get("proposed_status"),
                "status": c.get("status"),
                "user_confirmed": c.get("user_confirmed"),
                "linked_matrix_ids": c.get("linked_matrix_ids"),
            }
            for c in candidates
            if isinstance(c, dict)
        ],
        "human_confirmation_items": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "owner_role": item.get("owner_role"),
            }
            for item in item_rows
            if item.get("acceptance_type") == "human_confirmation"
        ],
        "manual_check_items": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "owner_role": item.get("owner_role"),
                "notes": item.get("notes"),
            }
            for item in item_rows
            if item.get("acceptance_type") == "manual_check"
        ],
        "pending_items": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "status": item.get("status"),
                "acceptance_type": item.get("acceptance_type"),
                "actual_result": item.get("actual_result"),
                "follow_up_issue_ids": item.get("follow_up_issue_ids"),
            }
            for item in item_rows
            if item.get("status") != "passed"
        ],
        "issue_register_totals": {
            "total": len(issues),
            "by_kind": dict(Counter(issue.get("kind") for issue in issues).most_common()),
        },
        "issue_register": [
            {
                "id": issue.get("id"),
                "kind": issue.get("kind"),
                "summary": issue.get("summary"),
                "owner_role": issue.get("owner_role"),
                "linked_matrix_ids": issue.get("linked_matrix_ids"),
            }
            for issue in issues
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验阶段 8 验收矩阵 YAML 并输出 JSON 摘要")
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX, help="验收矩阵 YAML 路径")
    parser.add_argument(
        "--summary",
        type=Path,
        default=DEFAULT_SUMMARY,
        help="JSON 摘要输出路径（与 --write-summary 配合）",
    )
    parser.add_argument(
        "--write-summary",
        action="store_true",
        help="校验通过时写入 JSON 摘要文件",
    )
    parser.add_argument(
        "--require-initial",
        action="store_true",
        help="要求初始基线形态：所有条目 pending、actual_result=pending、test_run_id/trace_id 为空",
    )
    parser.add_argument("--quiet", action="store_true", help="只输出错误和最终结果")
    args = parser.parse_args(argv)

    matrix_path = args.matrix if args.matrix.is_absolute() else (ROOT / args.matrix)
    summary_path = args.summary if args.summary.is_absolute() else (ROOT / args.summary)

    try:
        data = load_yaml(matrix_path)
    except FileNotFoundError:
        print(f"[FAIL] 矩阵文件不存在: {matrix_path}", file=sys.stderr)
        return 2
    except (OSError, yaml.YAMLError) as exc:
        print(f"[FAIL] 矩阵 YAML 读取/解析失败: {exc}", file=sys.stderr)
        return 2

    validator = Validator(data, ROOT)
    validator.validate(require_initial=args.require_initial)

    summary = build_summary(data, validator.errors, validator.warnings)
    if args.write_summary and not validator.errors:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if not args.quiet:
        print(f"matrix: {matrix_path}")
        print(f"items: {summary['totals']['items']}  candidates: {summary['totals']['not_applicable_candidates']}")
        print(f"by_status: {summary['by_status']}")
        print(f"by_acceptance_type: {summary['by_acceptance_type']}")
        print(f"by_category: { {row['id']: row['count'] for row in summary['by_category']} }")
        if args.write_summary and not validator.errors:
            print(f"summary written: {summary_path}")

    if validator.errors:
        print(f"[FAIL] 验收矩阵校验失败，共 {len(validator.errors)} 个错误:", file=sys.stderr)
        for error in validator.errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print("[OK] 验收矩阵校验通过（YAML 可解析、字段齐全、id 唯一、来源行号有效、类别全覆盖）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
