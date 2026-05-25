import copy
import os
import time

from llm.metrics import increment_metric
from llm.classifier import classify_column_with_llm, select_visible_candidate_rules


CONFIDENCE_THRESHOLD = 0.7
UNIQUE_CANDIDATE_AUTO_ACCEPT_MIN_SCORE = 6
STRONG_EXPERIENCE_AUTO_ACCEPT_MIN_SCORE = 3
TABLE_DEFAULT_AUTO_ACCEPT_MIN_CONFIDENCE = 0.8
TABLE_DEFAULT_MODES = {"off", "hint_only", "auto_accept"}
DEFAULT_TABLE_DEFAULT_MODE = "auto_accept"


def classify_column(
    column_info,
    rule_catalog,
    confidence_threshold=CONFIDENCE_THRESHOLD,
    table_default_mode=None,
):
    table_default_mode = _normalize_table_default_mode(table_default_mode)
    total_started_at = time.perf_counter()
    candidate_started_at = time.perf_counter()
    candidate_rules = rule_catalog.get_candidate_rules(column_info)
    if table_default_mode == "hint_only":
        candidate_rules = _merge_table_default_hint_candidate(
            column_info=column_info,
            rule_catalog=rule_catalog,
            candidate_rules=candidate_rules,
        )
    candidate_recall_seconds = time.perf_counter() - candidate_started_at
    visible_candidate_rules = select_visible_candidate_rules(candidate_rules)

    if not visible_candidate_rules:
        result = _build_review_result(
            column_info=column_info,
            candidate_rules=candidate_rules,
            failure_reason="No candidate rules were recalled for this column.",
            llm_result={},
        )
        return _with_runtime_info(
            result=result,
            candidate_recall_seconds=candidate_recall_seconds,
            total_started_at=total_started_at,
            candidate_rules=candidate_rules,
            visible_candidate_rules=visible_candidate_rules,
            llm_result={},
            decision_stage="review_required",
            table_default_mode=table_default_mode,
        )

    program_model = "program_unique_candidate"
    program_result = _build_unique_candidate_result(
        column_info=column_info,
        rule_catalog=rule_catalog,
        candidate_rules=candidate_rules,
        visible_candidate_rules=visible_candidate_rules,
    )
    if not program_result:
        program_model = "program_experience_hint"
        program_result = _build_strong_experience_hint_result(
            column_info=column_info,
            rule_catalog=rule_catalog,
            candidate_rules=candidate_rules,
            visible_candidate_rules=visible_candidate_rules,
        )
    if not program_result and table_default_mode == "auto_accept":
        program_model = "program_table_default"
        program_result = _build_table_default_result(
            column_info=column_info,
            rule_catalog=rule_catalog,
            candidate_rules=candidate_rules,
        )

    if program_result:
        increment_metric("program_auto_accepts")
        return _with_runtime_info(
            result=program_result,
            candidate_recall_seconds=candidate_recall_seconds,
            total_started_at=total_started_at,
            candidate_rules=candidate_rules,
            visible_candidate_rules=visible_candidate_rules,
            llm_result={
                "model": program_model,
                "llm_elapsed_seconds": 0,
            },
            decision_stage=program_model,
            table_default_mode=table_default_mode,
        )

    llm_result = classify_column_with_llm(
        column_info=column_info,
        candidate_rules=visible_candidate_rules,
    )

    validation = _validate_llm_result(
        llm_result=llm_result,
        rule_catalog=rule_catalog,
        confidence_threshold=confidence_threshold,
        candidate_rules=visible_candidate_rules,
    )
    if validation["is_valid"]:
        result = _build_valid_result(
            column_info=column_info,
            llm_result=llm_result,
            matched_rule=validation["matched_rule"],
            level_rule=validation["level_rule"],
            candidate_rules=candidate_rules,
        )
        return _with_runtime_info(
            result=result,
            candidate_recall_seconds=candidate_recall_seconds,
            total_started_at=total_started_at,
            candidate_rules=candidate_rules,
            visible_candidate_rules=visible_candidate_rules,
            llm_result=llm_result,
            decision_stage="llm_accept",
            table_default_mode=table_default_mode,
        )

    result = _build_review_result(
        column_info=column_info,
        candidate_rules=candidate_rules,
        failure_reason=validation["failure_reason"],
        llm_result=llm_result,
    )
    return _with_runtime_info(
        result=result,
        candidate_recall_seconds=candidate_recall_seconds,
        total_started_at=total_started_at,
        candidate_rules=candidate_rules,
        visible_candidate_rules=visible_candidate_rules,
        llm_result=llm_result,
        decision_stage="review_required",
        table_default_mode=table_default_mode,
    )


def _validate_llm_result(llm_result, rule_catalog, confidence_threshold, candidate_rules):
    if llm_result.get("status") != "success":
        return {
            "is_valid": False,
            "failure_reason": llm_result.get("error", "LLM classification failed."),
        }

    classification_path = str(llm_result.get("classification_path", "")).strip()
    security_level = str(llm_result.get("security_level", "")).strip()
    confidence = _to_float(llm_result.get("confidence"))

    if not classification_path:
        return {
            "is_valid": False,
            "failure_reason": "LLM result is missing classification_path.",
        }

    matched_rule = rule_catalog.get_rule_by_path(classification_path)
    if matched_rule is None:
        return {
            "is_valid": False,
            "failure_reason": "LLM returned a classification_path outside the rule Excel.",
        }

    candidate_paths = {
        rule["classification_path"]
        for rule in candidate_rules
    }
    if classification_path not in candidate_paths:
        return {
            "is_valid": False,
            "failure_reason": "LLM returned a classification_path outside this column's candidates.",
        }

    recommended_level = matched_rule.get("recommended_level", "")
    if recommended_level:
        security_level = recommended_level
        llm_result["security_level"] = security_level
    elif not security_level:
        return {
            "is_valid": False,
            "failure_reason": "Matched rule has no recommended level and LLM did not return security_level.",
        }

    level_rule = rule_catalog.get_level_rule(security_level)
    if level_rule is None:
        return {
            "is_valid": False,
            "failure_reason": "LLM returned a security_level outside the level rules.",
        }

    if confidence is None:
        return {
            "is_valid": False,
            "failure_reason": "LLM result is missing a numeric confidence value.",
        }

    if confidence < confidence_threshold:
        return {
            "is_valid": False,
            "failure_reason": "LLM confidence is below threshold.",
        }

    return {
        "is_valid": True,
        "matched_rule": matched_rule,
        "level_rule": level_rule,
    }


def _build_unique_candidate_result(
    column_info,
    rule_catalog,
    candidate_rules,
    visible_candidate_rules,
):
    if len(candidate_rules) != 1 or len(visible_candidate_rules) != 1:
        return None

    matched_rule = candidate_rules[0]
    score = _to_float(matched_rule.get("program_match_score")) or 0
    if score < UNIQUE_CANDIDATE_AUTO_ACCEPT_MIN_SCORE:
        return None

    recommended_level = matched_rule.get("recommended_level", "")
    if not recommended_level:
        return None

    level_rule = rule_catalog.get_level_rule(recommended_level)
    if level_rule is None:
        return None

    llm_result = {
        "basis": "唯一候选规则，程序召回明确。",
        "confidence": 0.95,
        "review_required": False,
    }
    return _build_valid_result(
        column_info=column_info,
        llm_result=llm_result,
        matched_rule=matched_rule,
        level_rule=level_rule,
        candidate_rules=candidate_rules,
    )


def _build_strong_experience_hint_result(
    column_info,
    rule_catalog,
    candidate_rules,
    visible_candidate_rules,
):
    strong_hint_candidates = []
    seen_paths = set()
    for candidate in visible_candidate_rules:
        path = candidate.get("classification_path", "")
        if not path or path in seen_paths:
            continue

        score = _to_float(candidate.get("experience_hint_score"))
        if score is None:
            score = _to_float(candidate.get("program_match_score")) or 0
        if (
            candidate.get("experience_hint_name")
            and score >= STRONG_EXPERIENCE_AUTO_ACCEPT_MIN_SCORE
        ):
            strong_hint_candidates.append(candidate)
            seen_paths.add(path)

    if len(strong_hint_candidates) != 1:
        existing_hint_candidates = [
            candidate for candidate in strong_hint_candidates
            if candidate.get("experience_hint_existing_candidate")
        ]
        if len(existing_hint_candidates) != 1:
            return None
        strong_hint_candidates = existing_hint_candidates

    matched_rule = strong_hint_candidates[0]
    recommended_level = matched_rule.get("recommended_level", "")
    if not recommended_level:
        return None

    level_rule = rule_catalog.get_level_rule(recommended_level)
    if level_rule is None:
        return None

    llm_result = {
        "basis": "强经验规则命中，程序接收。",
        "confidence": 0.9,
        "review_required": False,
    }
    return _build_valid_result(
        column_info=column_info,
        llm_result=llm_result,
        matched_rule=matched_rule,
        level_rule=level_rule,
        candidate_rules=candidate_rules,
    )


def _build_table_default_result(column_info, rule_catalog, candidate_rules):
    default_path = str(column_info.get("default_classification_path", "")).strip()
    if not default_path:
        return None

    if _is_exact_technical_identifier(column_info):
        return None

    confidence = _to_float(column_info.get("table_metadata_confidence"))
    if (
        confidence is not None
        and confidence < TABLE_DEFAULT_AUTO_ACCEPT_MIN_CONFIDENCE
    ):
        return None

    matched_rule = _find_candidate_by_path(candidate_rules, default_path)
    if matched_rule is None:
        return None

    recommended_level = matched_rule.get("recommended_level", "")
    if not recommended_level:
        return None

    level_rule = rule_catalog.get_level_rule(recommended_level)
    if level_rule is None:
        return None

    llm_result = {
        "basis": "表级任务上下文命中，程序接收。",
        "confidence": confidence if confidence is not None else 0.85,
        "review_required": False,
    }
    return _build_valid_result(
        column_info=column_info,
        llm_result=llm_result,
        matched_rule=matched_rule,
        level_rule=level_rule,
        candidate_rules=candidate_rules,
    )


def _merge_table_default_hint_candidate(column_info, rule_catalog, candidate_rules):
    default_path = str(column_info.get("default_classification_path", "")).strip()
    if not default_path or _is_exact_technical_identifier(column_info):
        return candidate_rules

    matched_rule = rule_catalog.get_rule_by_path(default_path)
    if matched_rule is None:
        return candidate_rules

    merged_candidates = [copy.deepcopy(candidate) for candidate in candidate_rules]
    top_score = max(
        [_to_float(candidate.get("program_match_score")) or 0 for candidate in merged_candidates]
        or [0]
    )
    hint_score = round(max(1.5, min(top_score, 8.0)), 2)

    existing_candidate = _find_candidate_by_path(merged_candidates, default_path)
    if existing_candidate is not None:
        existing_candidate["table_default_hint"] = True
        existing_candidate["table_default_hint_score"] = hint_score
        return merged_candidates

    hint_candidate = copy.deepcopy(matched_rule)
    hint_candidate["program_match_score"] = hint_score
    hint_candidate["candidate_rank"] = len(merged_candidates) + 1
    hint_candidate["table_default_hint"] = True
    hint_candidate["table_default_hint_score"] = hint_score
    merged_candidates.append(hint_candidate)
    return merged_candidates


def _find_candidate_by_path(candidate_rules, classification_path):
    for candidate in candidate_rules:
        if candidate.get("classification_path") == classification_path:
            return candidate
    return None


def _is_exact_technical_identifier(column_info):
    column_name = str(column_info.get("column_name", "")).strip().upper()
    return column_name in {"ID", "PK"}


def _build_valid_result(column_info, llm_result, matched_rule, level_rule, candidate_rules):
    confidence = round(_to_float(llm_result.get("confidence")) or 0, 2)
    review_required = bool(llm_result.get("review_required", False))

    return {
        **_column_result_base(column_info),
        "classification_path": matched_rule["classification_path"],
        "security_level": level_rule["security_level"],
        "level_name": level_rule["level_name"],
        "sharing_policy": level_rule["sharing_policy"],
        "open_policy": level_rule["open_policy"],
        "basis": str(llm_result.get("basis", "")).strip(),
        "confidence": confidence,
        "review_required": review_required,
        "failure_reason": "",
        "candidate_paths": _candidate_paths(candidate_rules),
        "candidate_diagnostics": _candidate_diagnostics(candidate_rules),
    }


def _build_review_result(column_info, candidate_rules, failure_reason, llm_result):
    return {
        **_column_result_base(column_info),
        "classification_path": "",
        "security_level": "",
        "level_name": "",
        "sharing_policy": "",
        "open_policy": "",
        "basis": "未形成可信分类结论，需要人工复核。",
        "confidence": 0,
        "review_required": True,
        "failure_reason": failure_reason,
        "candidate_paths": _candidate_paths(candidate_rules),
        "candidate_diagnostics": _candidate_diagnostics(candidate_rules),
        "llm_raw_response": llm_result.get("raw_response", ""),
    }


def _with_runtime_info(
    result,
    candidate_recall_seconds,
    total_started_at,
    candidate_rules,
    visible_candidate_rules,
    llm_result,
    decision_stage,
    table_default_mode,
):
    result["candidate_recall_seconds"] = round(candidate_recall_seconds, 3)
    result["classifier_llm_seconds"] = round(
        _to_float(llm_result.get("llm_elapsed_seconds")) or 0,
        3,
    )
    result["total_elapsed_seconds"] = round(time.perf_counter() - total_started_at, 3)
    result["candidate_count"] = len(candidate_rules)
    result["visible_candidate_count"] = len(visible_candidate_rules)
    result["classifier_model"] = llm_result.get("model", "")
    result["table_default_mode"] = table_default_mode
    result["decision_stage"] = decision_stage
    result["decision_reason"] = _decision_reason(result)
    result["decision_evidence"] = _decision_evidence(
        result=result,
        candidate_rules=candidate_rules,
        llm_result=llm_result,
    )
    result["top_candidate_trace"] = _format_candidate_trace(candidate_rules[:5])
    return result


def _column_result_base(column_info):
    return {
        "table_name": column_info.get("table_name", ""),
        "column_name": column_info.get("column_name", ""),
        "column_type": column_info.get("column_type", ""),
        "column_description": column_info.get("column_description", ""),
        "business_domain": column_info.get("business_domain", ""),
        "subject_type": column_info.get("subject_type", ""),
        "default_classification_path": column_info.get(
            "default_classification_path",
            "",
        ),
        "table_metadata_confidence": column_info.get(
            "table_metadata_confidence",
            "",
        ),
    }


def _candidate_paths(candidate_rules):
    return [
        rule["classification_path"]
        for rule in candidate_rules[:5]
    ]


def _candidate_diagnostics(candidate_rules):
    return [
        {
            "rank": index,
            "score": rule.get("program_match_score"),
            "classification_path": rule["classification_path"],
            "recommended_level": rule.get("recommended_level", ""),
            "sources": _candidate_sources(rule),
            "experience_hint_name": rule.get("experience_hint_name", ""),
            "experience_hint_type": rule.get("experience_hint_type", ""),
            "experience_hint_score": rule.get("experience_hint_score", ""),
            "experience_hint_existing_candidate": bool(
                rule.get("experience_hint_existing_candidate", False)
            ),
            "table_default_hint": bool(rule.get("table_default_hint", False)),
            "table_default_hint_score": rule.get("table_default_hint_score", ""),
            "table_profile_score": rule.get("table_profile_score", ""),
            "table_profile_support": rule.get("table_profile_support", ""),
            "table_profile_support_ratio": rule.get(
                "table_profile_support_ratio",
                "",
            ),
        }
        for index, rule in enumerate(candidate_rules, start=1)
    ]


def _decision_reason(result):
    return result.get("failure_reason") or result.get("basis") or ""


def _decision_evidence(result, candidate_rules, llm_result):
    parts = []
    classification_path = result.get("classification_path", "")
    accepted_candidate = _find_candidate_by_path(candidate_rules, classification_path)
    if accepted_candidate:
        parts.append(
            "accepted_rank={rank}".format(
                rank=accepted_candidate.get("candidate_rank", ""),
            )
        )
        parts.append(
            "accepted_score={score}".format(
                score=accepted_candidate.get("program_match_score", ""),
            )
        )
        sources = _candidate_sources(accepted_candidate)
        if sources:
            parts.append("sources=" + "+".join(sources))

        hint_name = accepted_candidate.get("experience_hint_name", "")
        if hint_name:
            parts.append(f"hint={hint_name}")

        table_profile_score = accepted_candidate.get("table_profile_score")
        if table_profile_score not in (None, ""):
            parts.append(f"table_profile_score={table_profile_score}")
            support = accepted_candidate.get("table_profile_support")
            if support not in (None, ""):
                parts.append(f"table_profile_support={support}")

    model = llm_result.get("model", "")
    if model and not model.startswith("program_"):
        parts.append(f"model={model}")

    table_default_trace = _table_default_trace(result, candidate_rules)
    if table_default_trace:
        parts.extend(table_default_trace)

    return "; ".join(str(part) for part in parts if part)


def _table_default_trace(result, candidate_rules):
    default_path = result.get("default_classification_path", "")
    if not default_path:
        return []

    parts = [f"default_path={default_path}"]
    mode = result.get("table_default_mode", DEFAULT_TABLE_DEFAULT_MODE)
    if mode == "off":
        parts.append("table_default_skipped=mode_off")
        return parts

    if mode == "hint_only":
        if _is_exact_technical_identifier(result):
            parts.append("table_default_skipped=technical_identifier")
        else:
            parts.append("table_default=hint_only")
        return parts

    if result.get("decision_stage") == "program_table_default":
        parts.append("table_default=accepted")
        return parts

    if _is_exact_technical_identifier(result):
        parts.append("table_default_skipped=technical_identifier")
        return parts

    confidence = _to_float(result.get("table_metadata_confidence"))
    if (
        confidence is not None
        and confidence < TABLE_DEFAULT_AUTO_ACCEPT_MIN_CONFIDENCE
    ):
        parts.append("table_default_skipped=low_confidence")
        return parts

    if _find_candidate_by_path(candidate_rules, default_path) is None:
        parts.append("table_default_skipped=not_in_candidates")
        return parts

    parts.append("table_default_skipped=other_decision_won")
    return parts


def _format_candidate_trace(candidate_rules):
    values = []
    for index, candidate in enumerate(candidate_rules, start=1):
        sources = "+".join(_candidate_sources(candidate)) or "semantic_score"
        value = "{rank}:{score}:{sources}:{path}".format(
            rank=index,
            score=candidate.get("program_match_score", ""),
            sources=sources,
            path=candidate.get("classification_path", ""),
        )
        values.append(value)

    return " | ".join(values)


def _candidate_sources(candidate):
    sources = []
    if candidate.get("experience_hint_name"):
        sources.append("experience_hint")
    if candidate.get("table_default_hint"):
        sources.append("table_default_hint")
    if candidate.get("table_profile_score") not in (None, ""):
        sources.append("table_profile")
    if candidate.get("program_match_score") not in (None, ""):
        sources.append("semantic_score")
    return sources


def _normalize_table_default_mode(value):
    mode = str(
        value
        or os.getenv("TABLE_DEFAULT_MODE", DEFAULT_TABLE_DEFAULT_MODE)
        or DEFAULT_TABLE_DEFAULT_MODE
    ).strip().lower()
    if mode not in TABLE_DEFAULT_MODES:
        return DEFAULT_TABLE_DEFAULT_MODE
    return mode


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
