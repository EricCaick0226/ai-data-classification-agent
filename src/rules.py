import copy
from dataclasses import dataclass, field
import math
import os
import re

import pandas as pd

from hints.experience import load_experience_hints, matching_experience_hints
from hints.insertion import merge_hint_candidates


CLASSIFICATION_COLUMNS = [
    "一级分类",
    "二级分类",
    "三级分类",
    "四级分类",
    "五级分类",
    "推荐分级",
    "分类说明",
]
RULE_CONTEXT_CLASSIFICATION_SHEET_NAME = "classification_rules"
RULE_CONTEXT_SHEET_NAME = "rule_context"
RULE_CONTEXT_PATH_COLUMNS = (
    "classification_path",
    "分类路径",
)
RULE_CONTEXT_SPLIT_PATH_COLUMNS = (
    "资源属性",
    "类",
    "项",
    "目",
)
RULE_CONTEXT_HUMAN_SPLIT_PATH_COLUMNS = tuple(CLASSIFICATION_COLUMNS[:5])
RULE_CONTEXT_LEVEL_COLUMNS = (
    "推荐数据级别",
    "数据级别",
    "推荐分级",
    "security_level",
)
RULE_CONTEXT_DESCRIPTION_COLUMNS = (
    "分类说明",
    "description",
    "备注",
)
RULE_CONTEXT_TEXT_COLUMNS = (
    "数据范围及示例",
    "字段关键词",
    "业务场景关键词",
    "对象类型",
    "数据加工程度",
    "影响对象",
    "影响程度",
    "推荐数据级别",
    "数据级别",
    "补充说明",
    "备注",
)

LEVEL_COLUMNS = [
    "安全等级",
    "等级名称",
    "共享属性",
    "开放属性",
]

CLASSIFICATION_SHEET_NAME = "分类"
LEVEL_SHEET_NAME = "分级"
MIN_CANDIDATE_SCORE = 2
WIDE_MIN_CANDIDATE_SCORE = 1
DEFAULT_CANDIDATE_LIMIT = 20
WIDE_CANDIDATE_LIMIT = 40
SEARCH_HINTS_MODES = {"off", "always", "auto"}
LOW_RECALL_TOP_SCORE = 3
LOW_RECALL_CANDIDATE_COUNT = 3
SEARCH_HINT_LOW_RECALL_WEIGHT = 1.4
SAME_PARENT_MAX_SIBLINGS = 6
SAME_PARENT_SIBLING_SCORE_OFFSET = 0.02
SAME_LEAF_SIBLING_SCORE_OFFSET = 0.01
AMBIGUOUS_FIELD_TOKENS = {
    "amount",
    "result",
    "status",
    "type",
    "record",
    "plan",
    "value",
    "code",
    "content",
    "金额",
    "结果",
    "状态",
    "类型",
    "记录",
    "方案",
    "数值",
    "代码",
    "内容",
}
LOW_INFORMATION_FIELD_TOKENS = AMBIGUOUS_FIELD_TOKENS | {
    "date",
    "time",
    "number",
    "reason",
    "flag",
    "remark",
    "remarks",
    "name",
    "日期",
    "时间",
    "号码",
    "原因",
    "标志",
    "标识",
    "备注",
    "说明",
    "姓名",
}
GENERIC_TABLE_TOKENS = {
    "generic",
    "generic_table",
    "table",
    "data",
    "record",
    "info",
    "通用",
    "表",
    "数据",
    "记录",
    "信息",
}

GENERIC_MATCH_TERMS = {
    "信息",
    "数据",
    "记录",
    "时间",
    "管理",
    "服务",
    "系统",
    "业务",
    "内容",
    "结果",
    "编号",
    "名称",
    "类型",
    "相关",
    "包括",
    "以及",
    "等",
    "和",
    "与",
    "或",
}

SEMANTIC_METADATA_KEYS = (
    "column_description",
    "business_term",
    "业务术语",
    "字段注释",
    "remarks",
    "table_description",
    "table_comment",
    "表注释",
)

METADATA_FIELD_WEIGHTS = (
    ("business_term", 1.5),
    ("业务术语", 1.5),
    ("column_description", 1.4),
    ("字段注释", 1.4),
    ("table_description", 1.3),
    ("table_comment", 1.3),
    ("表注释", 1.3),
    ("remarks", 1.1),
    ("table_business_description", 0.45),
    ("business_domain", 0.35),
    ("subject_type", 0.25),
    ("table_name", 1.0),
    ("column_name", 1.0),
    ("column_type", 0.3),
)

IDENTIFIER_METADATA_KEYS = {
    "table_name",
    "column_name",
}

TYPE_METADATA_KEYS = {
    "column_type",
}


@dataclass
class RuleCatalog:
    classification_rules: list[dict]
    level_rules: dict[str, dict]
    search_hints_by_key: dict[str, list[str]] = field(default_factory=dict)
    table_profiles_by_name: dict[str, list[dict]] = field(default_factory=dict)
    experience_hints: list[dict] = field(default_factory=list)

    def prepare_table_profiles(self, column_infos, candidate_limit=20):
        self.table_profiles_by_name = {}
        grouped_columns = {}
        for column_info in column_infos:
            table_name = _normalize_cell(column_info.get("table_name"))
            if not table_name:
                continue

            grouped_columns.setdefault(table_name, []).append(column_info)

        status = {
            "enabled": bool(grouped_columns),
            "tables": len(grouped_columns),
            "profiled_tables": 0,
        }
        for table_name, table_columns in grouped_columns.items():
            profile = self._build_table_profile(
                table_columns=table_columns,
                candidate_limit=candidate_limit,
            )
            if not profile:
                continue

            self.table_profiles_by_name[table_name] = profile
            status["profiled_tables"] += 1

        return status

    def _build_table_profile(self, table_columns, candidate_limit):
        candidate_limit = _positive_int(candidate_limit, DEFAULT_CANDIDATE_LIMIT)
        path_scores = {}
        path_support = {}
        path_best_rule = {}
        for column_info in table_columns:
            candidates = self.get_candidate_rules(
                column_info,
                limit=candidate_limit,
                use_table_profile=False,
                use_experience_hints=False,
            )
            if not candidates:
                continue

            for candidate in candidates[:5]:
                rank = int(candidate.get("candidate_rank") or 0)
                if rank <= 0:
                    continue

                path = candidate.get("classification_path", "")
                if not path:
                    continue

                score = float(candidate.get("program_match_score") or 0)
                contribution = max(0.5, 6 - rank) + min(score, 10) * 0.15
                path_scores[path] = path_scores.get(path, 0) + contribution
                path_support[path] = path_support.get(path, 0) + 1
                path_best_rule.setdefault(path, candidate)

        table_size = len(table_columns)
        min_support = max(2, min(4, math.ceil(table_size * 0.08)))
        profile = []
        for path, score in path_scores.items():
            support = path_support.get(path, 0)
            if support < min_support:
                continue

            support_ratio = support / table_size if table_size else 0
            if support_ratio < 0.05:
                continue

            profile.append(
                {
                    "path": path,
                    "score": round(score, 3),
                    "support": support,
                    "support_ratio": round(support_ratio, 3),
                    "rule": path_best_rule[path],
                }
            )

        profile.sort(
            key=lambda item: (
                item["support"],
                item["score"],
                item["path"],
            ),
            reverse=True,
        )
        return profile[:10]

    def prepare_search_hints(self, column_infos, batch_size=3):
        mode = _search_hints_mode()
        status = {
            "enabled": mode != "off",
            "mode": mode,
            "candidate_columns": 0,
            "batch_size": _positive_int(batch_size, 3),
            "batch_calls": 0,
        }
        if mode == "off":
            return status

        pending = []
        for column_info in column_infos:
            key = _column_search_hints_key(column_info)
            if key in self.search_hints_by_key:
                continue

            source_text = _build_column_search_text(column_info)
            scored_rules = _score_rules(source_text, self.classification_rules)
            if not _should_prepare_search_hints(column_info, scored_rules):
                self.search_hints_by_key[key] = []
                continue

            pending.append((key, column_info))

        status["candidate_columns"] = len(pending)
        if not pending:
            return status

        batch_size = status["batch_size"]
        rule_keyword_bank = _build_search_hint_keyword_bank(self.classification_rules)
        for start_index in range(0, len(pending), batch_size):
            batch = pending[start_index : start_index + batch_size]
            batch_hints = _generate_search_hints_batch(
                [column_info for _, column_info in batch],
                rule_keywords=rule_keyword_bank,
            )
            status["batch_calls"] += 1

            for batch_index, (key, _) in enumerate(batch):
                self.search_hints_by_key[key] = batch_hints.get(str(batch_index), [])

        return status

    def get_rule_by_path(self, classification_path):
        for rule in self.classification_rules:
            if rule["classification_path"] == classification_path:
                return rule
        return None

    def get_level_rule(self, security_level):
        return self.level_rules.get(str(security_level).strip())

    def get_candidate_rules(
        self,
        column_info,
        limit=DEFAULT_CANDIDATE_LIMIT,
        use_table_profile=True,
        use_experience_hints=True,
    ):
        is_low_semantic_field = (
            _is_low_semantic_technical_field(column_info)
            or _is_attribute_only_semantic_field(column_info)
            or _is_low_information_generic_field(column_info)
        )
        if is_low_semantic_field:
            if not use_experience_hints:
                return []

            experience_candidates = self._experience_hint_candidates(
                column_info,
                limit,
            )
            if experience_candidates:
                return experience_candidates

        source_text = _build_column_search_text(column_info)
        scored_rules = _score_rules(source_text, self.classification_rules)
        should_generate_hints = _should_generate_search_hints(
            column_info=column_info,
            scored_candidates=scored_rules,
        )
        if should_generate_hints:
            key = _column_search_hints_key(column_info)
            if key in self.search_hints_by_key:
                search_hints = self.search_hints_by_key[key]
            else:
                search_hints = _generate_search_hints(
                    column_info,
                    rule_keywords=_build_search_hint_keyword_bank(
                        self.classification_rules
                    ),
                )
            if search_hints:
                source_text = _build_column_search_text(
                    column_info,
                    extra_values=search_hints,
                    extra_weight=_search_hint_weight(column_info, scored_rules),
                )
                scored_rules = _score_rules(source_text, self.classification_rules)

        wide_scored_candidates = [
            (score, rule) for score, rule in scored_rules
            if score >= WIDE_MIN_CANDIDATE_SCORE
        ][:max(limit, WIDE_CANDIDATE_LIMIT)]
        wide_candidates = [
            _copy_candidate_rule(rule)
            for _, rule in wide_scored_candidates
        ]

        if not wide_candidates:
            return []

        rescored_candidates = _score_rules(source_text, wide_candidates)
        rescored_candidates = _expand_same_leaf_scored_candidates(
            scored_candidates=rescored_candidates,
            all_rules=self.classification_rules,
        )
        rescored_candidates = _expand_same_parent_scored_candidates(
            scored_candidates=rescored_candidates,
            all_rules=self.classification_rules,
        )

        final_min_score = _final_candidate_min_score(
            column_info=column_info,
            rescored_candidates=rescored_candidates,
            limit=limit,
        )
        candidate_rules = [
            _with_candidate_score(rule, score, rank)
            for rank, (score, rule) in enumerate(rescored_candidates, start=1)
            if score >= final_min_score
        ][:limit]

        if use_table_profile:
            candidate_rules = self._merge_table_profile_candidates(
                column_info=column_info,
                candidate_rules=candidate_rules,
                limit=limit,
            )

        if use_experience_hints:
            candidate_rules = self._merge_experience_hint_candidates(
                column_info=column_info,
                candidate_rules=candidate_rules,
                limit=limit,
            )
        return candidate_rules

    def _experience_hint_candidates(self, column_info, limit):
        candidates = []
        for hint in matching_experience_hints(column_info, self.experience_hints):
            candidate = self._experience_hint_candidate(hint)
            if candidate:
                candidates.append(candidate)
            if len(candidates) >= limit:
                break

        return _rerank_candidate_rules(candidates)

    def _merge_experience_hint_candidates(self, column_info, candidate_rules, limit):
        hints = matching_experience_hints(column_info, self.experience_hints)
        if not hints:
            return candidate_rules

        hint_candidates = []
        candidates_by_path = {
            candidate.get("classification_path", ""): candidate
            for candidate in candidate_rules
        }
        for hint in hints:
            candidate = self._experience_hint_candidate(hint)
            if not candidate:
                continue

            existing_candidate = candidates_by_path.get(
                candidate.get("classification_path", "")
            )
            if existing_candidate is not None:
                _annotate_experience_hint_candidate(
                    existing_candidate,
                    hint,
                    existing_candidate=True,
                )
                continue

            insert_policy = hint.get("insert_policy", "append_replace")
            hint_candidates.append((candidate, insert_policy))

        merged_candidates = merge_hint_candidates(
            candidate_rules=candidate_rules,
            hint_candidates=hint_candidates,
            limit=limit,
        )
        return _rerank_candidate_rules(merged_candidates[:limit])

    def _experience_hint_candidate(self, hint):
        rule = self.get_rule_by_path(hint.get("classification_path", ""))
        if not rule:
            return None

        candidate = _copy_candidate_rule(rule)
        _annotate_experience_hint_candidate(candidate, hint)
        candidate["program_match_score"] = round(float(hint.get("score") or 1.5), 2)
        return candidate

    def _merge_table_profile_candidates(self, column_info, candidate_rules, limit):
        if not _should_use_table_profile_candidates(column_info, candidate_rules):
            return candidate_rules

        profile_slots = _table_profile_slot_count(column_info, candidate_rules, limit)
        base_limit = max(0, limit - profile_slots)
        merged_candidates = [
            _copy_candidate_rule(rule)
            for rule in candidate_rules[:base_limit]
        ]
        included_paths = {
            rule.get("classification_path", "")
            for rule in merged_candidates
        }
        for profile_item in self._table_profile(column_info):
            rule = profile_item.get("rule")
            if not rule:
                continue

            path = rule.get("classification_path", "")
            if not path or path in included_paths:
                continue

            candidate = _copy_candidate_rule(rule)
            candidate["table_profile_score"] = profile_item.get("score")
            candidate["table_profile_support"] = profile_item.get("support")
            candidate["table_profile_support_ratio"] = profile_item.get("support_ratio")
            candidate["program_match_score"] = round(
                max(1.0, min(1.95, float(profile_item.get("score") or 0) / 10)),
                2,
            )
            merged_candidates.append(candidate)
            included_paths.add(path)
            if len(merged_candidates) >= limit:
                break

        return _rerank_candidate_rules(merged_candidates[:limit])

    def _table_profile_candidates(self, column_info, limit):
        candidates = []
        for profile_item in self._table_profile(column_info):
            rule = profile_item.get("rule")
            if not rule:
                continue

            candidate = _copy_candidate_rule(rule)
            candidate["table_profile_score"] = profile_item.get("score")
            candidate["table_profile_support"] = profile_item.get("support")
            candidate["table_profile_support_ratio"] = profile_item.get("support_ratio")
            candidate["program_match_score"] = round(
                max(1.0, min(1.95, float(profile_item.get("score") or 0) / 10)),
                2,
            )
            candidates.append(candidate)
            if len(candidates) >= limit:
                break

        return _rerank_candidate_rules(candidates)

    def _table_profile(self, column_info):
        table_name = _normalize_cell(column_info.get("table_name"))
        if not table_name:
            return []

        return self.table_profiles_by_name.get(table_name, [])


def load_rule_catalog(
    excel_path,
    ai_rules_path=None,
    experience_hints_path=None,
    rule_context_path=None,
):
    rule_context_path = (
        rule_context_path
        or ai_rules_path
        or os.getenv("RULE_CONTEXT_PATH", "")
        or os.getenv("AI_RULES_PATH", "")
    )
    experience_hints_path = (
        experience_hints_path or os.getenv("EXPERIENCE_HINTS_PATH", "")
    )
    if rule_context_path:
        classification_df = _read_template_sheet(
            excel_path,
            preferred_sheet_name=CLASSIFICATION_SHEET_NAME,
            required_columns=CLASSIFICATION_COLUMNS,
        )
        level_df = _read_template_sheet(
            excel_path,
            preferred_sheet_name=LEVEL_SHEET_NAME,
            required_columns=LEVEL_COLUMNS,
        )
        classification_rules = _build_classification_rules(classification_df)
        context_df = _read_rule_context(rule_context_path)
        _apply_rule_context(classification_rules, context_df)
        level_rules = _build_level_rules(level_df)
    elif _is_rule_context_workbook(excel_path):
        classification_rules, level_rules = _load_rule_context_catalog(excel_path)
    else:
        classification_df = _read_template_sheet(
            excel_path,
            preferred_sheet_name=CLASSIFICATION_SHEET_NAME,
            required_columns=CLASSIFICATION_COLUMNS,
        )
        level_df = _read_template_sheet(
            excel_path,
            preferred_sheet_name=LEVEL_SHEET_NAME,
            required_columns=LEVEL_COLUMNS,
        )
        classification_rules = _build_classification_rules(classification_df)
        level_rules = _build_level_rules(level_df)

    if not classification_rules:
        raise ValueError("No classification rules found in the rule Excel file.")

    if not level_rules:
        raise ValueError("No level rules found in the rule Excel file.")

    return RuleCatalog(
        classification_rules=classification_rules,
        level_rules=level_rules,
        experience_hints=load_experience_hints(experience_hints_path),
    )


def _read_template_sheet(excel_path, preferred_sheet_name, required_columns):
    try:
        xls = pd.ExcelFile(excel_path)
    except ImportError as exc:
        raise RuntimeError(
            "Reading rule Excel files requires openpyxl. "
            "Use the project virtual environment: "
            "source .venv/bin/activate, or run with .venv/bin/python."
        ) from exc

    sheet_names = list(xls.sheet_names)

    candidate_sheets = []
    if preferred_sheet_name in sheet_names:
        candidate_sheets.append(preferred_sheet_name)
    candidate_sheets.extend(name for name in sheet_names if name not in candidate_sheets)

    for sheet_name in candidate_sheets:
        try:
            raw_df = pd.read_excel(excel_path, sheet_name=sheet_name, header=None)
        except ImportError as exc:
            raise RuntimeError(
                "Reading rule Excel files requires openpyxl. "
                "Use the project virtual environment: "
                "source .venv/bin/activate, or run with .venv/bin/python."
            ) from exc

        header_index = _find_header_index(raw_df, required_columns)
        if header_index is None:
            continue

        headers = [_normalize_cell(value) for value in raw_df.iloc[header_index].tolist()]
        df = raw_df.iloc[header_index + 1 :].copy()
        df.columns = headers
        df = df.loc[:, [column for column in df.columns if column]]
        missing_columns = [
            column for column in required_columns
            if column not in df.columns
        ]
        if missing_columns:
            continue

        return df.copy()

    raise ValueError(
        "Could not find a sheet with required columns: "
        + ", ".join(required_columns)
    )


def _find_header_index(raw_df, required_columns):
    required_set = set(required_columns)

    for index, row in raw_df.iterrows():
        values = {_normalize_cell(value) for value in row.tolist()}
        if required_set.issubset(values):
            return index

    return None


def _build_classification_rules(df):
    rules = []

    for _, row in df.iterrows():
        parts = [
            _normalize_cell(row.get(column))
            for column in CLASSIFICATION_COLUMNS[:5]
        ]
        classification_parts = [part for part in parts if part]
        if not classification_parts:
            continue

        recommended_level = _normalize_cell(row.get("推荐分级"))
        description = _normalize_cell(row.get("分类说明"))
        context = _build_rule_context(row)

        rules.append(
            {
                "classification_path": " / ".join(classification_parts),
                "classification_parts": classification_parts,
                "recommended_level": recommended_level,
                "classification_description": description,
                "classification_context": context,
                "match_terms": _build_rule_match_terms(
                    classification_parts=classification_parts,
                    description=description,
                    context=context,
                ),
            }
        )

    _prune_common_match_terms(rules)
    return rules


def _is_rule_context_workbook(excel_path):
    try:
        xls = pd.ExcelFile(excel_path)
    except (ImportError, ValueError, FileNotFoundError):
        return False

    return (
        RULE_CONTEXT_CLASSIFICATION_SHEET_NAME in xls.sheet_names
        or RULE_CONTEXT_SHEET_NAME in xls.sheet_names
    )


def _load_rule_context_catalog(rule_context_path):
    classification_df = _read_rule_context_classification_rules(rule_context_path)
    context_df = _read_rule_context(rule_context_path, required=False)
    classification_rules = _build_rule_context_classification_rules(classification_df)
    if not context_df.empty:
        _apply_rule_context(classification_rules, context_df)

    level_rules = _default_level_rules()
    for rule in classification_rules:
        level = _normalize_security_level(rule.get("recommended_level"))
        if level:
            level_rules.setdefault(level, _default_level_rule(level))

    return classification_rules, level_rules


def _read_rule_context_classification_rules(rule_context_path):
    xls = _open_rule_context_workbook(rule_context_path)
    raw_df = pd.read_excel(
        rule_context_path,
        sheet_name=_select_rule_context_sheet(
            xls,
            RULE_CONTEXT_CLASSIFICATION_SHEET_NAME,
        ),
        header=None,
    )
    header_index = _find_rule_context_header_index(raw_df)
    if header_index is None:
        raise ValueError(
            "Rule context sheet classification_rules must contain classification_path "
            "or 资源属性/类/项/目 columns."
        )

    return _dataframe_from_header(raw_df, header_index)


def _read_rule_context(rule_context_path, required=True):
    xls = _open_rule_context_workbook(rule_context_path)
    if RULE_CONTEXT_SHEET_NAME not in xls.sheet_names:
        if required:
            raise ValueError("Rule context workbook is missing sheet: rule_context")
        return pd.DataFrame()

    raw_df = pd.read_excel(
        rule_context_path,
        sheet_name=RULE_CONTEXT_SHEET_NAME,
        header=None,
    )
    header_index = _find_rule_context_header_index(raw_df)
    if header_index is None:
        if required:
            raise ValueError(
                "Rule context sheet rule_context must contain classification_path "
                "or 资源属性/类/项/目 columns."
            )
        return pd.DataFrame()

    return _dataframe_from_header(raw_df, header_index)


def _open_rule_context_workbook(rule_context_path):
    try:
        return pd.ExcelFile(rule_context_path)
    except ImportError as exc:
        raise RuntimeError(
            "Reading rule context Excel files requires openpyxl. "
            "Use the project virtual environment: "
            "source .venv/bin/activate, or run with .venv/bin/python."
        ) from exc


def _select_rule_context_sheet(xls, preferred_sheet_name):
    if preferred_sheet_name in xls.sheet_names:
        return preferred_sheet_name

    for sheet_name in xls.sheet_names:
        raw_df = pd.read_excel(xls, sheet_name=sheet_name, header=None)
        if _find_rule_context_header_index(raw_df) is not None:
            return sheet_name

    raise ValueError(f"Could not find rule context sheet: {preferred_sheet_name}")


def _find_rule_context_header_index(raw_df):
    path_columns = set(RULE_CONTEXT_PATH_COLUMNS)
    split_path_columns = set(RULE_CONTEXT_SPLIT_PATH_COLUMNS) | set(
        RULE_CONTEXT_HUMAN_SPLIT_PATH_COLUMNS
    )

    for index, row in raw_df.iterrows():
        values = {_normalize_cell(value) for value in row.tolist()}
        if values & path_columns:
            return index
        if values & split_path_columns:
            return index

    return None


def _dataframe_from_header(raw_df, header_index):
    headers = [_normalize_cell(value) for value in raw_df.iloc[header_index].tolist()]
    df = raw_df.iloc[header_index + 1 :].copy()
    df.columns = headers
    df = df.loc[:, [column for column in df.columns if column]]
    return df.fillna("")


def _build_rule_context_classification_rules(df):
    rules = []
    for _, row in df.iterrows():
        classification_parts = _rule_context_classification_parts(row)
        if not classification_parts:
            continue

        recommended_level = _normalize_security_level(
            _first_row_value(row, RULE_CONTEXT_LEVEL_COLUMNS)
        )
        description = _first_row_value(row, RULE_CONTEXT_DESCRIPTION_COLUMNS)
        context = _build_rule_context(row)
        rules.append(
            {
                "classification_path": " / ".join(classification_parts),
                "classification_parts": classification_parts,
                "recommended_level": recommended_level,
                "classification_description": description,
                "classification_context": context,
                "match_terms": _build_rule_match_terms(
                    classification_parts=classification_parts,
                    description=description,
                    context=context,
                ),
            }
        )

    _prune_common_match_terms(rules)
    return rules


def _apply_rule_context(classification_rules, context_df):
    contexts_by_path = {}
    levels_by_path = {}
    for _, row in context_df.iterrows():
        path = _rule_context_classification_path(row)
        if not path:
            continue

        context = _build_rule_context(row)
        if not context:
            context = ""

        contexts_by_path.setdefault(path, []).append(context)
        level = _normalize_security_level(
            _first_row_value(row, RULE_CONTEXT_LEVEL_COLUMNS)
        )
        if level:
            levels_by_path.setdefault(path, []).append(level)

    if not contexts_by_path and not levels_by_path:
        return

    rules_by_path = {
        rule["classification_path"]: rule
        for rule in classification_rules
    }
    for path, rule in rules_by_path.items():
        contexts = contexts_by_path.get(path, [])
        levels = levels_by_path.get(path, [])
        rule = rules_by_path.get(path)
        if not rule:
            continue

        if contexts:
            merged_context = _join_unique_texts(
                [rule.get("classification_context", "")] + contexts
            )
            rule["classification_context"] = merged_context
        else:
            merged_context = rule.get("classification_context", "")

        if levels and not rule.get("recommended_level"):
            rule["recommended_level"] = _max_security_level(levels)

        rule["match_terms"] = _build_rule_match_terms(
            classification_parts=rule.get("classification_parts", []),
            description=rule.get("classification_description", ""),
            context=merged_context,
        )

    _prune_common_match_terms(classification_rules)


def _rule_context_classification_path(row):
    for column in RULE_CONTEXT_PATH_COLUMNS:
        value = _normalize_cell(row.get(column))
        if value:
            return _normalize_classification_path(value)

    parts = _rule_context_classification_parts(row)
    if not parts:
        return ""

    return " / ".join(parts)


def _normalize_classification_path(value):
    parts = [
        part.strip()
        for part in re.split(r"\s*/\s*", _normalize_cell(value))
        if part.strip()
    ]
    return " / ".join(parts)


def _rule_context_classification_parts(row):
    path = _first_row_value(row, RULE_CONTEXT_PATH_COLUMNS)
    if path:
        return [
            part.strip()
            for part in re.split(r"\s*/\s*", path)
            if part.strip()
        ]

    parts = [
        _normalize_cell(row.get(column))
        for column in RULE_CONTEXT_SPLIT_PATH_COLUMNS
    ]
    parts = [part for part in parts if part]
    if parts:
        return parts

    parts = [
        _normalize_cell(row.get(column))
        for column in RULE_CONTEXT_HUMAN_SPLIT_PATH_COLUMNS
    ]
    return [part for part in parts if part]


def _first_row_value(row, columns):
    for column in columns:
        value = _normalize_cell(row.get(column))
        if value:
            return value

    return ""


def _build_rule_context(row):
    values = [_normalize_cell(row.get(column)) for column in RULE_CONTEXT_TEXT_COLUMNS]
    return _join_unique_texts(values)


def _join_unique_texts(values):
    seen = set()
    selected = []
    for value in values:
        value = _normalize_cell(value)
        if not value:
            continue

        normalized_value = _normalize_for_match(value)
        if normalized_value in seen:
            continue

        seen.add(normalized_value)
        selected.append(value)

    return "；".join(selected)


def _build_level_rules(df):
    level_rules = {}

    for _, row in df.iterrows():
        security_level = _normalize_cell(row.get("安全等级"))
        if not security_level:
            continue

        level_rules[security_level] = {
            "security_level": security_level,
            "level_name": _normalize_cell(row.get("等级名称")),
            "sharing_policy": _normalize_cell(row.get("共享属性")),
            "open_policy": _normalize_cell(row.get("开放属性")),
        }

    return level_rules


def _default_level_rules():
    return {
        f"{index}级": _default_level_rule(f"{index}级")
        for index in range(1, 9)
    }


def _default_level_rule(security_level):
    security_level = _normalize_security_level(security_level)
    return {
        "security_level": security_level,
        "level_name": f"一般数据{security_level}" if security_level else "",
        "sharing_policy": "",
        "open_policy": "",
    }


def _normalize_security_level(value):
    normalized_value = _normalize_cell(value)
    if not normalized_value:
        return ""

    match = re.search(r"([1-8])\s*级", normalized_value)
    if match:
        return f"{match.group(1)}级"

    return normalized_value


def _max_security_level(levels):
    normalized_levels = [_normalize_security_level(level) for level in levels]
    ranked_levels = []
    for level in normalized_levels:
        match = re.search(r"([1-8])级", level)
        if match:
            ranked_levels.append((int(match.group(1)), level))

    if ranked_levels:
        return max(ranked_levels)[1]

    return normalized_levels[0] if normalized_levels else ""


def _score_rule(source_text, rule):
    source_context = _source_context(source_text)
    score = 0
    directly_matched_terms = set()

    for term in rule.get("negative_terms", []):
        match_weight = _term_match_weight(term, source_context)
        if match_weight:
            score -= 4 * match_weight

    for term in rule.get("match_terms", []):
        value = term["value"]
        match_weight = _term_match_weight(value, source_context)
        if not match_weight:
            continue

        score += term["score"] * match_weight
        directly_matched_terms.add(value)

    score += _partial_chinese_overlap_score(
        source_text=source_context,
        rule=rule,
        directly_matched_terms=directly_matched_terms,
    )
    return score


def _score_rules(source_text, rules):
    scored_rules = [
        (_score_rule(source_text, rule), rule)
        for rule in rules
    ]
    scored_rules.sort(
        key=lambda item: (
            item[0],
            len(item[1].get("match_terms", [])),
            len(item[1]["classification_description"]),
            item[1]["classification_path"],
        ),
        reverse=True,
    )
    return scored_rules


def _partial_chinese_overlap_score(source_text, rule, directly_matched_terms):
    source_context = _source_context(source_text)
    source_chunks = []
    for entry in source_context["entries"]:
        for chunk in re.findall(r"[\u4e00-\u9fff]+", entry["text"]):
            source_chunks.append((chunk, entry["weight"]))

    if not source_chunks:
        return 0

    best_bonus = 0
    for term in rule.get("match_terms", []):
        value = term["value"]
        if value in directly_matched_terms:
            continue

        if term["score"] < 3:
            continue

        if re.fullmatch(r"[a-zA-Z0-9_]+", value):
            continue

        for term_chunk in re.findall(r"[\u4e00-\u9fff]+", value):
            if len(term_chunk) < 4:
                continue

            for source_chunk, source_weight in source_chunks:
                overlap = _longest_common_substring_length(term_chunk, source_chunk)
                if overlap >= 3:
                    best_bonus = max(best_bonus, 2 * min(source_weight, 1.5))
                elif overlap >= 2:
                    best_bonus = max(best_bonus, 1 * min(source_weight, 1.5))

                if best_bonus >= 3:
                    return best_bonus

    return best_bonus


def _with_candidate_score(rule, score, rank):
    rule["program_match_score"] = round(score, 2)
    rule["candidate_rank"] = rank
    return rule


def _rerank_candidate_rules(candidate_rules):
    reranked_rules = []
    for rank, rule in enumerate(candidate_rules, start=1):
        candidate = _copy_candidate_rule(rule)
        candidate["candidate_rank"] = rank
        reranked_rules.append(candidate)

    return reranked_rules


def _should_use_table_profile_candidates(column_info, candidate_rules):
    if not candidate_rules:
        return True

    if _has_strong_field_candidate_evidence(column_info, candidate_rules):
        return False

    top_score = float(candidate_rules[0].get("program_match_score") or 0)
    if top_score < LOW_RECALL_TOP_SCORE:
        return True

    if len(candidate_rules) < LOW_RECALL_CANDIDATE_COUNT:
        return True

    if _is_ambiguous_column(column_info):
        return True

    if _is_attribute_only_semantic_field(column_info):
        return True

    if _is_low_information_generic_field(column_info):
        return True

    return False


def _has_strong_field_candidate_evidence(column_info, candidate_rules):
    if not candidate_rules:
        return False

    source_text = _build_column_search_text(column_info)
    for candidate in candidate_rules[:3]:
        score = float(candidate.get("program_match_score") or 0)
        if score >= 8:
            return True

        if score >= 6 and _has_high_quality_term_match(source_text, candidate):
            return True

    return False


def _table_profile_slot_count(column_info, candidate_rules, limit):
    if not candidate_rules:
        return min(5, limit)

    if _is_low_information_generic_field(column_info):
        return min(5, limit)

    if _is_attribute_only_semantic_field(column_info):
        return min(4, limit)

    if _is_ambiguous_column(column_info):
        return min(3, limit)

    if len(candidate_rules) < LOW_RECALL_CANDIDATE_COUNT:
        return min(3, limit)

    return min(2, limit)


def _final_candidate_min_score(column_info, rescored_candidates, limit):
    if not _is_ambiguous_column(column_info):
        return MIN_CANDIDATE_SCORE

    strong_candidate_count = sum(
        1 for score, _ in rescored_candidates
        if score >= MIN_CANDIDATE_SCORE
    )
    if strong_candidate_count < limit:
        return WIDE_MIN_CANDIDATE_SCORE

    return MIN_CANDIDATE_SCORE


def _copy_candidate_rule(rule):
    return copy.deepcopy(rule)


def _annotate_experience_hint_candidate(candidate, hint, existing_candidate=False):
    candidate["experience_hint_name"] = hint.get("hint_name", "")
    candidate["experience_hint_type"] = hint.get("match_type", "")
    candidate["experience_hint_score"] = round(float(hint.get("score") or 0), 2)
    if existing_candidate:
        candidate["experience_hint_existing_candidate"] = True


def _expand_same_leaf_scored_candidates(scored_candidates, all_rules):
    leaf_to_rules = {}
    for rule in all_rules:
        leaf = _classification_leaf(rule)
        if not _is_expandable_leaf(leaf):
            continue

        leaf_to_rules.setdefault(leaf, []).append(rule)

    if not leaf_to_rules:
        return scored_candidates

    expanded_candidates = []
    included_paths = set()
    for score, rule in scored_candidates:
        path = rule["classification_path"]
        if path in included_paths:
            continue

        expanded_candidates.append((score, rule))
        included_paths.add(path)

        leaf = _classification_leaf(rule)
        sibling_rules = leaf_to_rules.get(leaf, [])
        if len(sibling_rules) <= 1:
            continue

        sibling_score = score - SAME_LEAF_SIBLING_SCORE_OFFSET
        for sibling_rule in sibling_rules[:5]:
            sibling_path = sibling_rule["classification_path"]
            if sibling_path in included_paths:
                continue

            expanded_candidates.append((sibling_score, _copy_candidate_rule(sibling_rule)))
            included_paths.add(sibling_path)

    return expanded_candidates


def _expand_same_parent_scored_candidates(scored_candidates, all_rules):
    parent_to_rules = {}
    for rule in all_rules:
        parent = _classification_parent(rule)
        if not parent:
            continue

        parent_to_rules.setdefault(parent, []).append(rule)

    if not parent_to_rules:
        return scored_candidates

    expanded_candidates = []
    included_paths = set()
    for score, rule in scored_candidates:
        path = rule["classification_path"]
        if path in included_paths:
            continue

        expanded_candidates.append((score, rule))
        included_paths.add(path)

        parent = _classification_parent(rule)
        sibling_rules = parent_to_rules.get(parent, [])
        if not _is_expandable_parent(parent, sibling_rules):
            continue

        sibling_score = score - SAME_PARENT_SIBLING_SCORE_OFFSET
        for sibling_rule in sibling_rules:
            sibling_path = sibling_rule["classification_path"]
            if sibling_path in included_paths:
                continue

            expanded_candidates.append((sibling_score, _copy_candidate_rule(sibling_rule)))
            included_paths.add(sibling_path)

    return expanded_candidates


def _classification_leaf(rule):
    parts = rule.get("classification_parts", [])
    if parts:
        return parts[-1]

    path = str(rule.get("classification_path", ""))
    if not path:
        return ""

    return path.split("/")[-1].strip()


def _classification_parent(rule):
    parts = rule.get("classification_parts", [])
    if parts:
        return tuple(part for part in parts[:-1] if part)

    path = str(rule.get("classification_path", ""))
    if not path:
        return ()

    parts = [part.strip() for part in path.split("/") if part.strip()]
    return tuple(parts[:-1])


def _is_expandable_leaf(leaf):
    normalized_leaf = _normalize_for_match(leaf)
    if not _is_useful_match_term(normalized_leaf):
        return False

    if normalized_leaf in GENERIC_MATCH_TERMS | LOW_INFORMATION_FIELD_TOKENS:
        return False

    if normalized_leaf in {"其他", "其它", "信息", "数据", "管理"}:
        return False

    return len(normalized_leaf) >= 4


def _is_expandable_parent(parent, sibling_rules):
    if not parent or len(sibling_rules) <= 1:
        return False

    if len(sibling_rules) > SAME_PARENT_MAX_SIBLINGS:
        return False

    normalized_parent = _normalize_for_match(parent[-1])
    if not _is_useful_match_term(normalized_parent):
        return False

    if normalized_parent in GENERIC_MATCH_TERMS | LOW_INFORMATION_FIELD_TOKENS:
        return False

    if _is_structural_parent_label(normalized_parent):
        return False

    useful_leaf_count = sum(
        1 for rule in sibling_rules
        if _is_expandable_leaf(_classification_leaf(rule))
    )
    return useful_leaf_count >= 2


def _is_structural_parent_label(value):
    return any(
        marker in value
        for marker in (
            "字典",
            "索引",
            "目录",
            "代码表",
            "映射",
            "基础表",
        )
    )


def _should_generate_search_hints(column_info, scored_candidates):
    mode = _search_hints_mode()
    if mode == "off":
        return False

    if mode == "always":
        return True

    if _is_low_recall_search_hint_case(column_info, scored_candidates):
        return True

    return False


def _should_prepare_search_hints(column_info, scored_candidates):
    if (
        _is_low_semantic_technical_field(column_info)
        or _is_attribute_only_semantic_field(column_info)
        or _is_low_information_generic_field(column_info)
    ):
        return False

    return _should_generate_search_hints(column_info, scored_candidates)


def _search_hint_weight(column_info, scored_candidates):
    return SEARCH_HINT_LOW_RECALL_WEIGHT


def _is_low_recall_search_hint_case(column_info, scored_candidates):
    positive_candidates = [
        (score, rule) for score, rule in scored_candidates
        if score >= WIDE_MIN_CANDIDATE_SCORE
    ]
    top_score = positive_candidates[0][0] if positive_candidates else 0

    if len(positive_candidates) < LOW_RECALL_CANDIDATE_COUNT:
        return True

    if top_score < LOW_RECALL_TOP_SCORE:
        return True

    if _is_ambiguous_column(column_info) and top_score <= LOW_RECALL_TOP_SCORE:
        return True

    return False


def _search_hints_mode():
    mode = os.getenv("LLM_SEARCH_HINTS_MODE", "off").strip().lower()
    if mode not in SEARCH_HINTS_MODES:
        return "off"

    return mode


def _generate_search_hints(column_info, rule_keywords=None):
    try:
        from llm.search_hints import generate_search_hints
    except ImportError:
        return []

    try:
        return generate_search_hints(
            column_info,
            rule_keywords=rule_keywords,
        )
    except Exception:
        return []


def _generate_search_hints_batch(column_infos, rule_keywords=None):
    try:
        from llm.search_hints import generate_search_hints_batch
    except ImportError:
        return {}

    try:
        return generate_search_hints_batch(
            column_infos,
            rule_keywords=rule_keywords,
        )
    except Exception:
        return {}


def _build_search_hint_keyword_bank(classification_rules, limit=160):
    leaf_terms = {}
    branch_terms = {}
    description_terms = {}
    description_counts = {}

    for rule in classification_rules:
        classification_parts = rule.get("classification_parts", [])
        for part in classification_parts[:-1]:
            _add_keyword_bank_term(branch_terms, part, 1)
            for token in _extract_terms(part):
                _add_keyword_bank_term(branch_terms, token, 1)

        leaf = _classification_leaf(rule)
        if not _is_structural_parent_label(_normalize_for_match(leaf)):
            _add_keyword_bank_term(leaf_terms, leaf, 2)
            for token in _extract_terms(leaf):
                _add_keyword_bank_term(leaf_terms, token, 2)

        rule_text = " ".join(
            [
                rule.get("classification_description", ""),
                rule.get("classification_context", ""),
            ]
        )
        for token in _extract_terms(rule_text):
            if not _is_search_hint_bank_term(token):
                continue

            description_counts[token] = description_counts.get(token, 0) + 1
            _add_keyword_bank_term(description_terms, token, 4)

    description_limit = max(80, int(limit * 0.75))
    leaf_limit = max(0, limit - description_limit)
    ranked_description_terms = _rank_keyword_bank_terms(
        description_terms,
        description_counts,
        description_limit,
    )
    ranked_leaf_terms = _rank_keyword_bank_terms(
        leaf_terms,
        {},
        leaf_limit,
    )
    terms = ranked_description_terms + ranked_leaf_terms

    seen = set()
    unique_terms = []
    for term in terms:
        if term in seen:
            continue

        seen.add(term)
        unique_terms.append(term)
        if len(unique_terms) >= limit:
            break

    return {
        "description_terms": ranked_description_terms,
        "leaf_terms": ranked_leaf_terms,
        "branch_terms": _rank_keyword_bank_terms(branch_terms, {}, limit),
        "terms": unique_terms,
    }


def _add_keyword_bank_term(terms, value, score):
    normalized_value = _normalize_for_match(value)
    if not _is_search_hint_bank_term(normalized_value):
        return

    terms[normalized_value] = max(terms.get(normalized_value, 0), score)


def _rank_keyword_bank_terms(terms, counts, limit):
    if counts:
        terms = {
            term: score for term, score in terms.items()
            if counts.get(term, 0) >= 2
        }

    ranked_terms = sorted(
        terms,
        key=lambda term: (
            -terms[term],
            -_search_hint_bank_quality(term, counts.get(term, 1)),
            counts.get(term, 1),
            term,
        ),
    )
    return ranked_terms[:limit]


def _search_hint_bank_quality(term, count):
    length = len(term)
    if re.fullmatch(r"[a-zA-Z0-9_]+", term):
        length = min(length, 8)

    if 2 <= length <= 6:
        quality = 8 - abs(length - 4) * 0.4
    elif 7 <= length <= 10:
        quality = 5 - (length - 7) * 0.4
    elif 11 <= length <= 14:
        quality = 2
    else:
        quality = -3

    quality -= max(0, count - 1) * 0.15
    return quality


def _is_search_hint_bank_term(value):
    if not _is_useful_match_term(value):
        return False

    if value in LOW_INFORMATION_FIELD_TOKENS | GENERIC_TABLE_TOKENS:
        return False

    if value in GENERIC_MATCH_TERMS:
        return False

    if _is_context_fragment(value):
        return False

    if len(value) > 18:
        return False

    if value.startswith(
        (
            "为",
            "以",
            "通过",
            "确保",
            "促进",
            "保障",
            "避免",
            "防止",
            "降低",
            "优化",
            "便于",
            "作为",
            "使用",
            "记录",
            "维护",
            "满足",
            "提供",
            "进行",
            "负责",
            "涵盖",
            "包括",
            "用于",
            "涉及",
        )
    ):
        return False

    return True


def _column_search_hints_key(column_info):
    keys = [key for key, _ in METADATA_FIELD_WEIGHTS]
    values = [column_info.get(key, "") for key in keys]
    return "\n".join(_normalize_cell(value) for value in values)


def _positive_int(value, default):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _has_high_quality_term_match(source_text, rule):
    source_context = _source_context(source_text)
    for term in rule.get("match_terms", []):
        value = term["value"]
        match_weight = _term_match_weight(value, source_context)
        if not match_weight:
            continue

        weighted_score = term["score"] * match_weight
        if weighted_score >= 6:
            return True

        if match_weight >= 1 and _has_strong_token(value):
            return True

    return False


def _is_ambiguous_column(column_info):
    tokens = []
    for value in _metadata_values(column_info):
        tokens.extend(_extract_terms(value))
        tokens.extend(_literal_match_tokens(_normalize_for_match(value)))

    return any(token in AMBIGUOUS_FIELD_TOKENS for token in tokens)


def _is_low_information_generic_field(column_info):
    column_tokens = _field_tokens(column_info.get("column_name", ""))
    semantic_tokens = []
    for value in _metadata_values_for_keys(column_info, SEMANTIC_METADATA_KEYS):
        semantic_tokens.extend(_field_tokens(value))
    table_tokens = _field_tokens(column_info.get("table_name", ""))

    if semantic_tokens and not all(
        token in LOW_INFORMATION_FIELD_TOKENS | GENERIC_TABLE_TOKENS
        for token in semantic_tokens
    ):
        return False

    if column_tokens and not all(
        token in LOW_INFORMATION_FIELD_TOKENS
        for token in column_tokens
    ):
        return False

    if not column_tokens and not semantic_tokens:
        return False

    return not table_tokens or all(token in GENERIC_TABLE_TOKENS for token in table_tokens)


def _is_attribute_only_semantic_field(column_info):
    labels = []
    for value in _metadata_values_for_keys(column_info, SEMANTIC_METADATA_KEYS):
        label = _last_label_part(value)
        if label and label not in labels:
            labels.append(label)

    if not labels:
        return False

    if any(_has_specific_attribute_object(label) for label in labels):
        return False

    return all(
        label in LOW_INFORMATION_FIELD_TOKENS | GENERIC_MATCH_TERMS
        for label in labels
    )


def _has_specific_attribute_object(label):
    for suffix in LOW_INFORMATION_FIELD_TOKENS | GENERIC_MATCH_TERMS:
        if not label.endswith(suffix) or len(label) <= len(suffix) + 1:
            continue

        prefix = label[: -len(suffix)]
        if prefix and prefix not in LOW_INFORMATION_FIELD_TOKENS | GENERIC_MATCH_TERMS:
            return True

    return False


def _last_label_part(value):
    normalized_value = _normalize_for_match(value)
    if not normalized_value:
        return ""

    parts = [
        part for part in re.split(r"[\s,，;；|/／、]+", str(value or "").strip())
        if part.strip()
    ]
    if not parts:
        return normalized_value

    return _normalize_for_match(parts[-1])


def _field_tokens(value):
    tokens = []
    normalized_value = _normalize_for_match(value)
    tokens.extend(_extract_terms(value))
    tokens.extend(_literal_match_tokens(normalized_value))
    return [token for token in dict.fromkeys(tokens) if token]


def _literal_match_tokens(value):
    return re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+", value)


def _longest_common_substring_length(left, right):
    if not left or not right:
        return 0

    previous = [0] * (len(right) + 1)
    longest = 0
    for left_index in range(1, len(left) + 1):
        current = [0] * (len(right) + 1)
        for right_index in range(1, len(right) + 1):
            if left[left_index - 1] != right[right_index - 1]:
                continue

            current[right_index] = previous[right_index - 1] + 1
            longest = max(longest, current[right_index])

        previous = current

    return longest


def _has_strong_token(value):
    if re.fullmatch(r"[a-zA-Z0-9_]+", value):
        return len(value) >= 4

    return len(value) >= 3


def _build_column_search_text(
    column_info,
    extra_values=None,
    extra_weight=SEARCH_HINT_LOW_RECALL_WEIGHT,
):
    entries = _weighted_metadata_entries(column_info)

    if extra_values:
        for value in extra_values:
            normalized_value = _normalize_for_match(value)
            if normalized_value:
                entries.append(
                    {
                        "key": "search_hint",
                        "text": normalized_value,
                        "raw": _normalize_cell(value),
                        "weight": extra_weight,
                    }
                )

    combined_text = "".join(entry["text"] for entry in entries)
    return {
        "combined": combined_text,
        "entries": entries,
    }


def _source_context(source_text):
    if isinstance(source_text, dict):
        return source_text

    text = _normalize_for_match(source_text)
    return {
        "combined": text,
        "entries": [
            {
                "key": "source_text",
                "text": text,
                "raw": str(source_text or ""),
                "weight": 1.0,
            }
        ],
    }


def _term_match_weight(value, source_context):
    normalized_value = _normalize_for_match(value)
    if not normalized_value:
        return 0

    best_weight = 0
    matched_entries = 0
    for entry in source_context["entries"]:
        if normalized_value not in entry["text"]:
            continue

        best_weight = max(best_weight, entry["weight"])
        matched_entries += 1

    if not best_weight:
        return 0

    agreement_bonus = min(0.2, max(0, matched_entries - 1) * 0.1)
    return best_weight + agreement_bonus


def _weighted_metadata_entries(column_info):
    entries = []
    seen_by_key = set()
    for key, base_weight in METADATA_FIELD_WEIGHTS:
        value = _normalize_cell(column_info.get(key))
        if not value:
            continue

        normalized_value = _normalize_for_match(value)
        if not normalized_value:
            continue

        dedupe_key = (key, normalized_value)
        if dedupe_key in seen_by_key:
            continue

        seen_by_key.add(dedupe_key)
        weight = _metadata_value_weight(key, value, base_weight)
        if weight <= 0:
            continue

        entries.append(
            {
                "key": key,
                "text": normalized_value,
                "raw": value,
                "weight": weight,
            }
        )

    return entries


def _metadata_value_weight(key, value, base_weight):
    if key in TYPE_METADATA_KEYS:
        return base_weight

    if key in IDENTIFIER_METADATA_KEYS:
        clarity = _identifier_clarity(value)
    else:
        clarity = _semantic_text_clarity(value)

    return round(base_weight * clarity, 2)


def _identifier_clarity(value):
    normalized_value = _normalize_for_match(value)
    if not normalized_value:
        return 0

    chinese_chunks = re.findall(r"[\u4e00-\u9fff]+", normalized_value)
    if chinese_chunks:
        chinese_length = max(len(chunk) for chunk in chinese_chunks)
        if chinese_length >= 4:
            return 1.1
        if chinese_length >= 2:
            return 0.9
        return 0.4

    ascii_tokens = _ascii_identifier_tokens(str(value))
    useful_tokens = [
        token for token in ascii_tokens
        if token not in LOW_INFORMATION_FIELD_TOKENS | GENERIC_TABLE_TOKENS
    ]
    if not useful_tokens:
        return 0.35

    compact = re.sub(r"[^A-Za-z0-9]", "", str(value))
    if compact.isupper() and len(compact) <= 8:
        return 0.25

    if len(useful_tokens) >= 2:
        return 1.0

    token = useful_tokens[0]
    if len(token) >= 6 and re.search(r"[aeiou]", token):
        return 0.9

    if len(token) >= 4:
        return 0.6

    return 0.35


def _semantic_text_clarity(value):
    normalized_value = _normalize_for_match(value)
    if not normalized_value:
        return 0

    chinese_chunks = re.findall(r"[\u4e00-\u9fff]+", normalized_value)
    if chinese_chunks:
        useful_terms = [
            token for token in _field_tokens(value)
            if token not in LOW_INFORMATION_FIELD_TOKENS | GENERIC_TABLE_TOKENS
        ]
        if not useful_terms:
            return 0.45

        chinese_length = max(len(chunk) for chunk in chinese_chunks)
        if chinese_length >= 4:
            return 1.0
        return 0.8

    ascii_tokens = _ascii_identifier_tokens(str(value))
    useful_tokens = [
        token for token in ascii_tokens
        if token not in LOW_INFORMATION_FIELD_TOKENS | GENERIC_TABLE_TOKENS
    ]
    if len(useful_tokens) >= 2:
        return 0.9
    if useful_tokens:
        return 0.65
    return 0.35


def _ascii_identifier_tokens(value):
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return [
        token.lower()
        for token in re.split(r"[_\W]+", spaced)
        if token
    ]


def _metadata_values(column_info):
    return [entry["raw"] for entry in _weighted_metadata_entries(column_info)]


def _metadata_values_for_keys(column_info, keys):
    values = []
    seen = set()
    for key in keys:
        value = _normalize_cell(column_info.get(key))
        if not value:
            continue

        normalized_value = _normalize_for_match(value)
        if normalized_value in seen:
            continue

        seen.add(normalized_value)
        values.append(value)

    return values


def _semantic_metadata_values(column_info):
    values = []
    seen = set()
    for key in SEMANTIC_METADATA_KEYS:
        value = _normalize_cell(column_info.get(key))
        if not value:
            continue

        normalized_value = _normalize_for_match(value)
        if normalized_value in seen:
            continue

        seen.add(normalized_value)
        values.append(value)

    return values


def _is_low_semantic_technical_field(column_info):
    column_name = _normalize_for_match(column_info.get("column_name", ""))
    descriptions = {
        _normalize_for_match(value)
        for value in _metadata_values_for_keys(column_info, SEMANTIC_METADATA_KEYS)
    }
    technical_names = {
        "created_at",
        "create_time",
        "created_time",
        "updated_at",
        "update_time",
        "updated_time",
        "deleted_at",
        "delete_time",
    }
    technical_descriptions = {
        "记录创建时间",
        "创建时间",
        "记录更新时间",
        "更新时间",
        "删除时间",
    }

    if column_name in technical_names:
        return not descriptions or descriptions.issubset(technical_descriptions)

    return bool(descriptions) and descriptions.issubset(technical_descriptions)


def _build_rule_match_terms(classification_parts, description, context=""):
    terms = {}
    last_part_index = len(classification_parts) - 1

    for index, part in enumerate(classification_parts):
        base_score = 5 if index == last_part_index else 2
        _add_match_term(terms, part, base_score)
        for token in _extract_terms(part):
            _add_match_term(terms, token, min(base_score, 2))

    for token in _extract_terms(description):
        _add_match_term(terms, token, 4)

    for token in _extract_terms(context):
        _add_match_term(terms, token, 3)

    return [
        {"value": value, "score": score}
        for value, score in sorted(
            terms.items(),
            key=lambda item: (item[1], len(item[0]), item[0]),
            reverse=True,
        )
    ]


def _prune_common_match_terms(rules):
    term_counts = {}
    for rule in rules:
        for value in {term["value"] for term in rule.get("match_terms", [])}:
            term_counts[value] = term_counts.get(value, 0) + 1

    max_common_count = max(5, len(rules) // 20)
    for rule in rules:
        pruned_terms = []
        for term in rule.get("match_terms", []):
            if _is_context_fragment(term["value"]):
                continue

            if (
                term["score"] < 4
                and term_counts.get(term["value"], 0) > max_common_count
            ):
                term = {**term, "score": 1}

            pruned_terms.append(term)

        rule["match_terms"] = pruned_terms


def _add_match_term(terms, value, score):
    normalized_value = _normalize_for_match(value)
    if not _is_useful_match_term(normalized_value):
        return

    terms[normalized_value] = max(terms.get(normalized_value, 0), score)


def _extract_terms(value):
    normalized_value = _normalize_cell(value).lower()
    chunks = re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+", normalized_value)
    terms = []

    for chunk in chunks:
        if re.fullmatch(r"[a-zA-Z0-9_]+", chunk):
            terms.extend(_split_ascii_terms(chunk))
            continue

        terms.extend(_split_chinese_terms(chunk))

    return terms


def _split_ascii_terms(value):
    ascii_tokens = [
        token for token in re.split(r"[_\W]+", value)
        if _is_useful_match_term(token)
    ]
    return ascii_tokens


def _split_chinese_terms(value):
    delimiters = (
        "包括",
        "包含",
        "用于",
        "涉及",
        "相关",
        "以及",
        "或者",
        "及",
        "或",
        "和",
        "与",
        "等",
        "的",
    )
    pattern = "|".join(re.escape(delimiter) for delimiter in delimiters)
    parts = re.split(pattern, value)
    terms = []
    for part in parts:
        if not _is_useful_match_term(part):
            continue

        terms.append(part)
        terms.extend(_build_chinese_term_variants(part))

    return list(dict.fromkeys(terms))


def _build_chinese_term_variants(value):
    variants = []

    for suffix in ("信息", "数据", "记录", "内容", "管理"):
        if value.endswith(suffix) and len(value) > len(suffix) + 1:
            variants.append(value[: -len(suffix)])

    if len(value) >= 4:
        variants.append(value[:4])
        variants.append(value[:2])

    return [
        variant for variant in variants
        if _is_useful_match_term(variant)
    ]


def _is_useful_match_term(value):
    if not value or value in GENERIC_MATCH_TERMS:
        return False

    if re.fullmatch(r"[a-zA-Z0-9_]+", value):
        return len(value) >= 2

    return len(value) >= 2


def _is_context_fragment(value):
    return value.endswith(("中", "内", "过程中"))


def _normalize_for_match(value):
    value = _normalize_cell(value).lower()
    return re.sub(r"\s+", "", value)


def _normalize_cell(value):
    if value is None:
        return ""

    if isinstance(value, float) and math.isnan(value):
        return ""

    return str(value).strip()
