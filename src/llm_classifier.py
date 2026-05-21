import json
import os
import re
import time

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
MODEL = os.getenv("CLASSIFIER_MODEL", os.getenv("MODEL", "qwen3.6-27b"))
TIMEOUT_SECONDS = float(os.getenv("TIMEOUT_SECONDS", "30"))
LLM_MAX_RETRIES = _env_int("LLM_MAX_RETRIES", 0, minimum=0)
CLASSIFIER_CANDIDATE_LIMIT = _env_int("CLASSIFIER_CANDIDATE_LIMIT", 10, minimum=1)
_CLIENT = None
_CLIENT_CONFIG = None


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
            "candidate_rank": rule.get("candidate_rank", index),
            "program_match_score": rule.get("program_match_score"),
            "classification_path": rule["classification_path"],
            "recommended_level": rule["recommended_level"],
            "matched_terms": _matched_terms(source_text, rule),
        }
        for index, rule in enumerate(candidate_rules, start=1)
    ]

    system_prompt = (
        "你是一个数据库字段分类分级 Agent。"
        "分类分级标准 Excel 是唯一权威来源。"
        "你只能从候选 classification_path 中选择一条，不能创造新路径或等级。"
        "table_name 表示字段所属业务对象，优先用于确定分类上下文。"
        "column_name 和 column_description 用于判断这个业务对象下的字段含义。"
        "当 column_name 是 result、status、amount、code、name、content、type、flag、date、time 等通用字段名时，"
        "不要脱离 table_name 单独跳到更具体的业务分类。"
        "candidate_rank 和 program_match_score 来自程序召回，排名越靠前、分数越高，"
        "表示字面匹配越强；如果没有明确冲突，优先选择靠前候选。"
        "matched_terms 是字段文本实际命中的规则词，只能作为辅助证据。"
        "选择前先判断字段角色 field_role："
        "table_attribute 表示字段只是所属表业务对象的普通属性；"
        "content_detail 表示字段本身明确是一类独立内容明细；"
        "process_status 表示字段描述流程状态；"
        "interface_response 表示字段描述接口请求或返回；"
        "transaction_value 表示字段描述金额、数量等交易数值；"
        "identifier_code 表示字段描述编码或标识。"
        "字段名通用且描述也很短时，默认按 table_attribute 处理。"
        "如果字段只是某个表的一列，应优先归到该表对应的业务对象；"
        "只有当 table_name 或 column_description 明确指向另一个更具体对象时，才选择更具体分类。"
        "如果 table_name 含 interface、接口、api，或 column_description 含 返回、响应、response，"
        "应优先考虑接口/查询类候选，不要推断成审批、登记、报销等下游业务结果。"
        "如果 column_description 含 查询结果、query result，应优先考虑查询/信息查询类候选，"
        "不要仅因为候选排名靠前就选择登记、审批、缴费等流程动作。"
        "如果 table_name 指向一个业务表，而 column_name 只是 status、amount、result 等属性，"
        "不要因为字段值类型选择另一个更宽或更窄的业务流程。"
        "如果候选都缺乏足够依据，返回 review_required=true。"
        "basis 不超过 40 个汉字，只说明最关键依据。"
        "只返回一个 JSON 对象，不要输出 Markdown 或解释性前后缀。"
    )

    user_prompt = {
        "column": column_info,
        "candidate_rules": candidate_payload,
        "required_output_schema": {
            "classification_path": "必须来自 candidate_rules",
            "security_level": "优先使用候选规则 recommended_level",
            "basis": "不超过 40 个汉字的匹配依据",
            "confidence": "0 到 1 的数字",
            "review_required": "布尔值",
            "field_role": "table_attribute/content_detail/process_status/interface_response/transaction_value/identifier_code 之一",
        },
    }

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": json.dumps(user_prompt, ensure_ascii=False),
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

        terms.append({
            "value": value,
            "score": term.get("score"),
        })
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
