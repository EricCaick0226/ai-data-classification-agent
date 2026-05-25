import json
import os
import re
import time
from threading import Lock

from llm.metrics import add_metric, increment_metric


def _env_int(name, default, minimum=None):
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default

    if minimum is not None:
        return max(minimum, value)

    return value


API_KEY = os.getenv("DASHSCOPE_API_KEY")
BASE_URL = os.getenv("OPENAI_BASE_URL", "http://mc-llm-api.dev.mchz.com.cn/v1")
MODEL = os.getenv("CLASSIFIER_MODEL", "qwen3.6-27b")
TIMEOUT_SECONDS = float(os.getenv("TIMEOUT_SECONDS", "30"))
LLM_MAX_RETRIES = _env_int("LLM_MAX_RETRIES", 0, minimum=0)
CLASSIFIER_CANDIDATE_LIMIT = _env_int("CLASSIFIER_CANDIDATE_LIMIT", 12, minimum=1)
CLASSIFIER_BASE_CANDIDATE_LIMIT = _env_int(
    "CLASSIFIER_BASE_CANDIDATE_LIMIT",
    8,
    minimum=1,
)
CLASSIFIER_CANDIDATE_SCAN_LIMIT = _env_int(
    "CLASSIFIER_CANDIDATE_SCAN_LIMIT",
    20,
    minimum=1,
)
CLASSIFIER_MAX_TOKENS = _env_int("CLASSIFIER_MAX_TOKENS", 300, minimum=100)
_CLIENT = None
_CLIENT_CONFIG = None
_CLIENT_LOCK = Lock()


def select_visible_candidate_rules(candidate_rules):
    candidate_rules = list(candidate_rules or [])
    if len(candidate_rules) <= CLASSIFIER_CANDIDATE_LIMIT:
        return candidate_rules

    visible_rules = []
    included_paths = set()
    base_limit = min(CLASSIFIER_BASE_CANDIDATE_LIMIT, CLASSIFIER_CANDIDATE_LIMIT)
    scanned_rules = candidate_rules[:CLASSIFIER_CANDIDATE_SCAN_LIMIT]

    _append_visible_candidates(
        visible_rules,
        included_paths,
        candidate_rules[:base_limit],
    )
    _append_visible_candidates(
        visible_rules,
        included_paths,
        [rule for rule in scanned_rules if _is_experience_hint_candidate(rule)],
    )
    _append_visible_candidates(
        visible_rules,
        included_paths,
        [rule for rule in scanned_rules if _is_table_default_hint_candidate(rule)],
    )
    _append_visible_candidates(
        visible_rules,
        included_paths,
        [rule for rule in scanned_rules if _is_strong_field_match_candidate(rule)],
    )
    _append_visible_candidates(
        visible_rules,
        included_paths,
        [rule for rule in scanned_rules if _is_table_profile_candidate(rule)][:2],
    )
    _append_visible_candidates(
        visible_rules,
        included_paths,
        scanned_rules,
    )
    return visible_rules[:CLASSIFIER_CANDIDATE_LIMIT]


def _append_visible_candidates(visible_rules, included_paths, candidates):
    for rule in candidates:
        if len(visible_rules) >= CLASSIFIER_CANDIDATE_LIMIT:
            return

        path = rule.get("classification_path", "")
        if not path or path in included_paths:
            continue

        visible_rules.append(rule)
        included_paths.add(path)


def _is_experience_hint_candidate(rule):
    return bool(rule.get("experience_hint_name"))


def _is_table_profile_candidate(rule):
    return rule.get("table_profile_score") is not None


def _is_table_default_hint_candidate(rule):
    return bool(rule.get("table_default_hint"))


def _is_strong_field_match_candidate(rule):
    if (
        _is_table_profile_candidate(rule)
        or _is_experience_hint_candidate(rule)
        or _is_table_default_hint_candidate(rule)
    ):
        return False

    try:
        return float(rule.get("program_match_score") or 0) >= 6
    except (TypeError, ValueError):
        return False


def classify_column_with_llm(column_info, candidate_rules):
    if not API_KEY:
        return {
            "status": "error",
            "error": "DASHSCOPE_API_KEY is not set.",
            "model": MODEL,
            "llm_elapsed_seconds": 0.0,
            "visible_candidate_count": 0,
        }

    visible_candidate_rules = select_visible_candidate_rules(candidate_rules)
    if not visible_candidate_rules:
        return {
            "status": "error",
            "error": "No candidate rules were recalled for this column.",
            "model": MODEL,
            "llm_elapsed_seconds": 0.0,
            "visible_candidate_count": 0,
        }

    client = _build_client()
    messages = _build_messages(column_info, visible_candidate_rules)
    started_at = time.perf_counter()

    try:
        increment_metric("classifier_llm_calls")
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            temperature=0,
            max_tokens=CLASSIFIER_MAX_TOKENS,
        )
    except Exception as exc:
        elapsed_seconds = time.perf_counter() - started_at
        add_metric("classifier_llm_seconds", elapsed_seconds)
        return {
            "status": "error",
            "error": f"LLM request failed: {exc}",
            "model": MODEL,
            "llm_elapsed_seconds": elapsed_seconds,
            "visible_candidate_count": len(visible_candidate_rules),
        }

    elapsed_seconds = time.perf_counter() - started_at
    add_metric("classifier_llm_seconds", elapsed_seconds)
    content = response.choices[0].message.content or ""
    parsed = _parse_json_object(content)
    if parsed is None:
        return {
            "status": "error",
            "error": "LLM response is not valid JSON.",
            "raw_response": content,
            "model": MODEL,
            "llm_elapsed_seconds": elapsed_seconds,
            "visible_candidate_count": len(visible_candidate_rules),
        }

    parsed["status"] = "success"
    parsed["raw_response"] = content
    parsed["model"] = MODEL
    parsed["llm_elapsed_seconds"] = elapsed_seconds
    parsed["visible_candidate_count"] = len(visible_candidate_rules)
    return parsed


def _build_client():
    global _CLIENT, _CLIENT_CONFIG

    try:
        import httpx
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError(
            "OpenAI API dependencies are not installed. "
            "Run: pip install -r requirements.txt"
        ) from exc

    base_url = BASE_URL.rstrip("/")
    if not base_url.endswith("/v1"):
        base_url = f"{base_url}/v1"

    config = (API_KEY, base_url, TIMEOUT_SECONDS, LLM_MAX_RETRIES)
    with _CLIENT_LOCK:
        if _CLIENT is not None and _CLIENT_CONFIG == config:
            return _CLIENT

        _CLIENT = OpenAI(
            api_key=API_KEY,
            base_url=base_url,
            http_client=httpx.Client(timeout=httpx.Timeout(TIMEOUT_SECONDS, connect=5)),
            max_retries=LLM_MAX_RETRIES,
        )
        _CLIENT_CONFIG = config
        return _CLIENT


def _build_messages(column_info, candidate_rules):
    source_text = _build_column_text(column_info)
    candidate_payload = [
        {
            "rank": rule.get("candidate_rank", index),
            "score": rule.get("program_match_score"),
            "source_tags": _candidate_source_tags(rule),
            "evidence": _candidate_evidence(rule),
            "path": rule["classification_path"],
            "level": rule["recommended_level"],
            "description_terms": _description_terms(rule, source_text),
            "context_terms": _context_terms(rule, source_text),
            "terms": _matched_terms(source_text, rule),
        }
        for index, rule in enumerate(candidate_rules, start=1)
    ]

    system_prompt = (
        "你是数据库字段分类器。标准 Excel 是唯一权威。"
        "只能从候选 path 中选一条，不能创造路径或等级。"
        "table_name、column_name、column_type、description 都是证据。"
        "如果 table/column 是缩写、编码或泛词，降低权重；可读、具体的中文业务描述权重更高。"
        "核心任务是比较字段业务语义与候选 path、description_terms、context_terms 的匹配程度。"
        "description_terms 来自人工规则 Excel；context_terms 来自可选补充规则表，只能辅助判断。"
        "source_tags/evidence 解释候选来源：field_match 是字段证据，experience_hint 是配置经验，"
        "table_default_hint 是表级默认路径提示，table_profile 是同表主题。"
        "明确字段对象或 experience_hint 与 table_default_hint/table_profile 冲突时，"
        "优先字段对象和 experience_hint；table_default_hint/table_profile 只能辅助低语义字段。"
        "rank/score 是程序召回参考；没有明确语义冲突时优先靠前候选。"
        "当宽泛业务域候选与更具体的数据对象候选冲突时，优先匹配字段中明确出现的具体对象。"
        "interface/api/返回/响应/query result 优先接口或查询类候选。"
        "候选都不合适才 review_required=true。"
        "只返回 JSON，basis 不超过 30 个汉字。"
    )

    user_prompt = {
        "field": {
            "table_name": column_info.get("table_name", ""),
            "column_name": column_info.get("column_name", ""),
            "column_type": column_info.get("column_type", ""),
            "description": column_info.get("column_description", ""),
            "business_term": column_info.get("business_term", ""),
            "业务术语": column_info.get("业务术语", ""),
            "table_description": column_info.get("table_description", ""),
            "table_business_description": column_info.get("table_business_description", ""),
            "business_domain": column_info.get("business_domain", ""),
            "subject_type": column_info.get("subject_type", ""),
            "表注释": column_info.get("表注释", ""),
            "remarks": column_info.get("remarks", ""),
        },
        "candidates": candidate_payload,
        "output": {
            "classification_path": "must equal one candidate path",
            "security_level": "use candidate level",
            "basis": "short Chinese reason",
            "confidence": "number 0-1",
            "review_required": "boolean",
        },
    }

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": json.dumps(
                user_prompt,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        },
    ]


def _candidate_source_tags(rule):
    tags = []
    if (
        (
            not _is_experience_hint_candidate(rule)
            and not _is_table_profile_candidate(rule)
            and not _is_table_default_hint_candidate(rule)
        )
        or rule.get("experience_hint_existing_candidate")
    ):
        tags.append("field_match")
    if _is_experience_hint_candidate(rule):
        tags.append("experience_hint")
    if _is_table_default_hint_candidate(rule):
        tags.append("table_default_hint")
    if _is_table_profile_candidate(rule):
        tags.append("table_profile")
    return tags


def _candidate_evidence(rule):
    evidence = []
    if "field_match" in _candidate_source_tags(rule):
        evidence.append("field_match score={score}".format(
            score=rule.get("program_match_score", ""),
        ))
    if _is_experience_hint_candidate(rule):
        evidence.append(
            "experience_hint={name}, type={match_type}, score={score}".format(
                name=rule.get("experience_hint_name", ""),
                match_type=rule.get("experience_hint_type", ""),
                score=rule.get("experience_hint_score", ""),
            )
        )
    if _is_table_default_hint_candidate(rule):
        evidence.append(
            "table_default_hint score={score}".format(
                score=rule.get("table_default_hint_score", ""),
            )
        )
    if _is_table_profile_candidate(rule):
        evidence.append(
            "table_profile support={support}, ratio={ratio}".format(
                support=rule.get("table_profile_support", ""),
                ratio=rule.get("table_profile_support_ratio", ""),
            )
        )
    return evidence


def _build_column_text(column_info):
    values = [
        str(column_info.get(key, ""))
        for key in (
            "table_name",
            "column_name",
            "column_type",
            "column_description",
            "business_term",
            "业务术语",
            "字段注释",
            "remarks",
            "table_description",
            "table_business_description",
            "table_comment",
            "表注释",
            "business_domain",
            "subject_type",
        )
    ]
    return _normalize_for_match(" ".join(values))


def _description_terms(rule, source_text, limit=6):
    terms = _extract_compact_terms(rule.get("classification_description", ""))
    if not terms:
        return []

    matched_terms = [
        term for term in terms
        if _normalize_for_match(term) in source_text
    ]
    selected_terms = []
    for term in matched_terms + terms:
        if term in selected_terms:
            continue

        selected_terms.append(term)
        if len(selected_terms) >= limit:
            break

    return selected_terms


def _context_terms(rule, source_text, limit=8):
    terms = _extract_compact_terms(rule.get("classification_context", ""))
    if not terms:
        return []

    matched_terms = [
        term for term in terms
        if _normalize_for_match(term) in source_text
    ]
    selected_terms = []
    for term in matched_terms + terms:
        if term in selected_terms:
            continue

        selected_terms.append(term)
        if len(selected_terms) >= limit:
            break

    return selected_terms


def _extract_compact_terms(value):
    chunks = re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+", str(value or "").lower())
    terms = []
    for chunk in chunks:
        if re.fullmatch(r"[a-zA-Z0-9_]+", chunk):
            parts = [
                part for part in re.split(r"[_\W]+", chunk)
                if _is_useful_description_term(part)
            ]
        else:
            parts = _split_chinese_description_terms(chunk)

        for part in parts:
            if part not in terms:
                terms.append(part)

    return terms


def _split_chinese_description_terms(value):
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
    return [
        part for part in re.split(pattern, value)
        if _is_useful_description_term(part)
    ]


def _is_useful_description_term(value):
    generic_terms = {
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
    normalized_value = _normalize_for_match(value)
    if not normalized_value or normalized_value in generic_terms:
        return False

    if len(normalized_value) > 18:
        return False

    if re.fullmatch(r"[a-zA-Z0-9_]+", normalized_value):
        return len(normalized_value) >= 2

    return len(normalized_value) >= 2


def _matched_terms(source_text, rule, limit=6):
    terms = []
    for term in rule.get("match_terms", []):
        value = str(term.get("value", "")).strip()
        if not value:
            continue

        if _normalize_for_match(value) not in source_text:
            continue

        terms.append(f"{value}:{term.get('score')}")
        if len(terms) >= limit:
            break

    return terms


def _normalize_for_match(value):
    return re.sub(r"\s+", "", str(value).strip().lower())


def _parse_json_object(content):
    content = str(content or "").strip()
    try:
        parsed = json.loads(content)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", content):
        try:
            parsed, _ = decoder.raw_decode(content[match.start():])
        except json.JSONDecodeError:
            continue

        if isinstance(parsed, dict):
            return parsed

    return None
