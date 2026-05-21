import json
import os
import re
import time
from threading import Lock

from llm_metrics import add_metric, increment_metric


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
CLASSIFIER_CANDIDATE_LIMIT = _env_int("CLASSIFIER_CANDIDATE_LIMIT", 7, minimum=1)
CLASSIFIER_MAX_TOKENS = _env_int("CLASSIFIER_MAX_TOKENS", 300, minimum=100)
_CLIENT = None
_CLIENT_CONFIG = None
_CLIENT_LOCK = Lock()


def select_visible_candidate_rules(candidate_rules):
    return list(candidate_rules[:CLASSIFIER_CANDIDATE_LIMIT])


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
            "path": rule["classification_path"],
            "level": rule["recommended_level"],
            "terms": _matched_terms(source_text, rule),
        }
        for index, rule in enumerate(candidate_rules, start=1)
    ]

    system_prompt = (
        "你是数据库字段分类器。标准 Excel 是唯一权威。"
        "只能从候选 path 中选一条，不能创造路径或等级。"
        "优先用 table_name 判断业务对象；column_name/description 判断字段含义。"
        "result/status/amount/code/content/name/type 等通用字段，默认是所属表的属性，"
        "不要脱离 table_name 跳到别的业务。"
        "rank/score 是程序召回依据，terms 是实际命中词；没有明确冲突时优先靠前候选。"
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


def _build_column_text(column_info):
    values = [
        str(column_info.get(key, ""))
        for key in (
            "table_name",
            "column_name",
            "column_type",
            "column_description",
            "remarks",
        )
    ]
    return _normalize_for_match(" ".join(values))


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
