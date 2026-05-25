import time

from llm.metrics import increment_metric
from llm.classifier import classify_column_with_llm, select_visible_candidate_rules


CONFIDENCE_THRESHOLD = 0.7
UNIQUE_CANDIDATE_AUTO_ACCEPT_MIN_SCORE = 6
STRONG_EXPERIENCE_AUTO_ACCEPT_MIN_SCORE = 3
TABLE_DEFAULT_AUTO_ACCEPT_MIN_CONFIDENCE = 0.8


def classify_column(column_info, rule_catalog, confidence_threshold=CONFIDENCE_THRESHOLD):
    total_started_at = time.perf_counter()
    candidate_started_at = time.perf_counter()
    candidate_rules = rule_catalog.get_candidate_rules(column_info)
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
    if not program_result:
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
    return result


def _column_result_base(column_info):
    return {
        "table_name": column_info.get("table_name", ""),
        "column_name": column_info.get("column_name", ""),
        "column_type": column_info.get("column_type", ""),
        "column_description": column_info.get("column_description", ""),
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
        }
        for index, rule in enumerate(candidate_rules, start=1)
    ]


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
