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
MODEL = os.getenv("SEARCH_HINTS_MODEL", "qwen3.6-27b")
TIMEOUT_SECONDS = float(
    os.getenv("SEARCH_HINTS_TIMEOUT_SECONDS", os.getenv("TIMEOUT_SECONDS", "30"))
)
LLM_MAX_RETRIES = _env_int("LLM_MAX_RETRIES", 0, minimum=0)
SEARCH_HINTS_MAX_TOKENS = _env_int("SEARCH_HINTS_MAX_TOKENS", 220, minimum=80)
SEARCH_HINTS_MODES = {"off", "always", "auto"}
_CLIENT = None
_CLIENT_CONFIG = None
GENERIC_HINT_TERMS = {
    "信息",
    "数据",
    "记录",
    "结果",
    "状态",
    "类型",
    "代码",
    "编号",
    "内容",
    "金额",
    "名称",
    "管理",
    "服务",
    "系统",
    "业务",
    "相关",
    "result",
    "status",
    "type",
    "code",
    "amount",
    "name",
    "content",
    "record",
}
GENERIC_ATTRIBUTE_LABELS = {
    "date",
    "time",
    "status",
    "type",
    "code",
    "number",
    "name",
    "amount",
    "result",
    "content",
    "reason",
    "flag",
    "remark",
    "remarks",
    "时间",
    "日期",
    "状态",
    "类型",
    "代码",
    "编号",
    "号码",
    "名称",
    "金额",
    "结果",
    "内容",
    "原因",
    "标志",
    "标识",
    "备注",
    "说明",
}


def generate_search_hints(column_info, rule_keywords=None):
    batch_result = generate_search_hints_batch(
        [column_info],
        rule_keywords=rule_keywords,
    )
    return batch_result.get("0", [])


def generate_search_hints_batch(column_infos, rule_keywords=None):
    column_infos = list(column_infos or [])
    if not column_infos:
        return {}

    if not _is_enabled() or not API_KEY:
        return {str(index): [] for index in range(len(column_infos))}

    client = _build_client()
    increment_metric("search_hints_llm_calls")
    started_at = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=MODEL,
            messages=_build_batch_messages(
                column_infos,
                rule_keywords=rule_keywords,
            ),
            temperature=0,
            max_tokens=SEARCH_HINTS_MAX_TOKENS,
        )
    except Exception as exc:
        cleaned = {str(index): [] for index in range(len(column_infos))}
        _print_debug_error(
            column_infos=column_infos,
            error=exc,
            elapsed_seconds=time.perf_counter() - started_at,
            cleaned=cleaned,
        )
        raise
    finally:
        add_metric("search_hints_llm_seconds", time.perf_counter() - started_at)

    content = response.choices[0].message.content or ""
    parsed = _parse_json_object(content)
    if parsed is None:
        cleaned = {str(index): [] for index in range(len(column_infos))}
        _print_debug_raw_response(
            column_infos=column_infos,
            raw_response=content,
            parsed=None,
            cleaned=cleaned,
        )
        return cleaned

    cleaned = _clean_batch_hints(
        parsed,
        column_infos,
        rule_keywords=rule_keywords,
    )
    _print_debug_raw_response(
        column_infos=column_infos,
        raw_response=content,
        parsed=parsed,
        cleaned=cleaned,
    )
    return cleaned


def _is_enabled():
    return _search_hints_mode() != "off"


def _print_debug_raw_response(column_infos, raw_response, parsed, cleaned):
    if not _truthy_env("SEARCH_HINTS_DEBUG_RAW"):
        return

    print("\n[SearchHintsRaw] batch_input", flush=True)
    for index, column_info in enumerate(column_infos):
        print(
            "  field_id={field_id} table={table} column={column} "
            "description={description}".format(
                field_id=index,
                table=column_info.get("table_name", ""),
                column=column_info.get("column_name", ""),
                description=column_info.get("column_description", ""),
            ),
            flush=True,
        )

    print("[SearchHintsRaw] raw_response:", flush=True)
    print(_truncate_debug_text(raw_response), flush=True)

    if parsed is None:
        print("[SearchHintsRaw] parsed_json: <parse_failed>", flush=True)
    else:
        print("[SearchHintsRaw] parsed_json:", flush=True)
        print(
            _truncate_debug_text(json.dumps(parsed, ensure_ascii=False)),
            flush=True,
        )

    print("[SearchHintsRaw] cleaned_hints:", flush=True)
    print(json.dumps(cleaned, ensure_ascii=False), flush=True)


def _print_debug_error(column_infos, error, elapsed_seconds, cleaned):
    if not _truthy_env("SEARCH_HINTS_DEBUG_RAW"):
        return

    print("\n[SearchHintsRaw] batch_input", flush=True)
    for index, column_info in enumerate(column_infos):
        print(
            "  field_id={field_id} table={table} column={column} "
            "description={description}".format(
                field_id=index,
                table=column_info.get("table_name", ""),
                column=column_info.get("column_name", ""),
                description=column_info.get("column_description", ""),
            ),
            flush=True,
        )

    print("[SearchHintsRaw] request_error:", flush=True)
    print(
        "{error_type}: {error} elapsed={elapsed:.2f}s model={model} "
        "timeout={timeout}s".format(
            error_type=type(error).__name__,
            error=error,
            elapsed=elapsed_seconds,
            model=MODEL,
            timeout=TIMEOUT_SECONDS,
        ),
        flush=True,
    )
    print("[SearchHintsRaw] cleaned_hints:", flush=True)
    print(json.dumps(cleaned, ensure_ascii=False), flush=True)


def _truthy_env(name):
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "y", "on"}


def _truncate_debug_text(value):
    limit = _debug_raw_max_chars()
    text = str(value or "")
    if len(text) <= limit:
        return text

    return text[:limit] + f"... <truncated {len(text) - limit} chars>"


def _debug_raw_max_chars():
    try:
        return max(500, int(os.getenv("SEARCH_HINTS_DEBUG_MAX_CHARS", "6000")))
    except ValueError:
        return 6000


def _search_hints_mode():
    mode = os.getenv("LLM_SEARCH_HINTS_MODE", "off").strip().lower()
    if mode not in SEARCH_HINTS_MODES:
        return "off"

    return mode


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
        max_retries=max(0, LLM_MAX_RETRIES),
    )
    _CLIENT_CONFIG = config
    return _CLIENT


def _build_batch_messages(column_infos, rule_keywords=None):
    rule_keyword_bank = _normalize_rule_keyword_bank(rule_keywords)
    system_prompt = (
        "你负责为多个数据库字段批量生成用于标准分类规则召回的检索提示词。"
        "输入只有字段元数据和规则关键词银行，不包含候选分类。"
        "你的任务不是分类，也不是判断安全等级，不能输出分类路径。"
        "table_name 和 column_name 可能是混乱缩写；只有可读、具体时才作为辅助上下文。"
        "请优先从 rule_keyword_bank.description_terms 中选择可能出现在规则 Excel 分类说明中的检索短语，"
        "而不是改写字段名。"
        "leaf_terms 只在字段对象能直接支持该叶子分类时少量使用。"
        "不要输出高层业务域、机构域、路径层级词，除非字段本身明确表达该域。"
        "短语应优先表达业务对象、用途、场景、风险因素或数据内容。"
        "如果字段只是时间、状态、类型、原因、备注等通用属性，且上下文不能支持具体分类说明词，返回空列表。"
        "但如果通用属性前面有可读、具体的业务对象词，不要只按通用属性理解；"
        "应围绕该对象从 rule_keyword_bank 选择最接近的规则关键词。"
        "不要把通用属性强行扩写成建档时间、业务办理时间、档案生成时间等表面同义词。"
        "可以输出短业务域词辅助区分同名分类，但不能输出完整分类路径。"
        "每个字段最多 4 个短语；不要解释、不要推理过程。"
        "如果字段语义过于泛化且没有上下文，返回空列表。"
        "避免输出泛词，例如'信息''数据''记录''结果''状态''类型''代码''金额''名称'。"
        "只返回一个 JSON 对象，不要输出 Markdown 或解释性前后缀。"
    )
    columns = [
        {
            "field_id": str(index),
            "table_name": column_info.get("table_name", ""),
            "column_name": column_info.get("column_name", ""),
            "column_type": column_info.get("column_type", ""),
            "business_description": column_info.get("column_description", ""),
            "business_term": column_info.get("business_term", ""),
            "业务术语": column_info.get("业务术语", ""),
            "remarks": column_info.get("remarks", ""),
        }
        for index, column_info in enumerate(column_infos)
    ]
    user_prompt = {
        "columns": columns,
        "rule_keyword_bank": {
            "description_terms": rule_keyword_bank["description_terms"][:120],
            "leaf_terms": rule_keyword_bank["leaf_terms"][:40],
        },
        "required_output_schema": {
            "items": [
                {
                    "field_id": "必须与输入 field_id 一致",
                    "search_hints": [
                        "用于规则召回的短词或短语，最多 4 个，不要包含分类路径"
                    ],
                }
            ]
        },
    }

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": json.dumps(user_prompt, ensure_ascii=False),
        },
    ]


def _clean_batch_hints(parsed, column_infos, rule_keywords=None):
    expected_count = len(column_infos)
    rule_keyword_bank = _normalize_rule_keyword_bank(rule_keywords)
    results = {str(index): [] for index in range(expected_count)}
    items = parsed.get("items", [])
    if not isinstance(items, list):
        return results

    for item in items:
        if not isinstance(item, dict):
            continue

        field_id = str(item.get("field_id", "")).strip()
        if field_id not in results:
            continue

        hints = _clean_hint_list(
            item.get("search_hints", []),
            4,
            column_info=column_infos[int(field_id)],
            rule_keyword_bank=rule_keyword_bank,
        )
        if _is_attribute_only_field(column_infos[int(field_id)]):
            hints = []

        results[field_id] = hints

    return results


def _clean_hint_list(values, limit, column_info=None, rule_keyword_bank=None):
    if not isinstance(values, list):
        return []

    rule_keyword_bank = _normalize_rule_keyword_bank(rule_keyword_bank)
    hints = []
    seen = set()
    for value in values:
        normalized_value = _normalize_for_match(value)
        if not _is_useful_hint(normalized_value):
            continue
        if not _is_allowed_bank_hint(
            normalized_value,
            column_info=column_info,
            rule_keyword_bank=rule_keyword_bank,
        ):
            continue
        if normalized_value in seen:
            continue

        seen.add(normalized_value)
        hints.append(normalized_value)
        if len(hints) >= limit:
            break

    return hints


def _is_useful_hint(value):
    if not value or value in GENERIC_HINT_TERMS:
        return False

    if len(value) > 40:
        return False

    if re.fullmatch(r"[a-zA-Z0-9_]+", value):
        return len(value) >= 3 and value not in GENERIC_HINT_TERMS

    return len(value) >= 2


def _normalize_rule_keyword_bank(rule_keywords):
    if isinstance(rule_keywords, dict):
        description_terms = rule_keywords.get("description_terms", [])
        leaf_terms = rule_keywords.get("leaf_terms", [])
        branch_terms = rule_keywords.get("branch_terms", [])
        terms = rule_keywords.get("terms", [])
    else:
        description_terms = rule_keywords or []
        leaf_terms = []
        branch_terms = []
        terms = rule_keywords or []

    description_terms = _unique_normalized_terms(description_terms)
    leaf_terms = _unique_normalized_terms(leaf_terms)
    branch_terms = _unique_normalized_terms(branch_terms)
    terms = _unique_normalized_terms(terms) or _unique_normalized_terms(
        description_terms + leaf_terms
    )
    return {
        "description_terms": description_terms,
        "leaf_terms": leaf_terms,
        "branch_terms": branch_terms,
        "terms": terms,
        "description_term_set": set(description_terms),
        "leaf_term_set": set(leaf_terms),
        "branch_term_set": set(branch_terms),
        "term_set": set(terms),
    }


def _unique_normalized_terms(values):
    terms = []
    seen = set()
    for value in values or []:
        normalized_value = _normalize_for_match(value)
        if not normalized_value or normalized_value in seen:
            continue

        seen.add(normalized_value)
        terms.append(normalized_value)
    return terms


def _is_allowed_bank_hint(value, column_info, rule_keyword_bank):
    if _is_broad_hint_without_source_support(value, column_info):
        return False

    if not rule_keyword_bank["term_set"]:
        return True

    if (
        value in rule_keyword_bank["branch_term_set"]
        and not _hint_has_source_overlap(value, column_info)
    ):
        return False

    if value in rule_keyword_bank["description_term_set"]:
        return True

    if value in rule_keyword_bank["leaf_term_set"]:
        return _hint_has_source_overlap(value, column_info)

    return False


def _is_broad_hint_without_source_support(value, column_info):
    if _hint_has_source_overlap(value, column_info):
        return False

    if value in {
        "基础信息",
        "基本信息",
    }:
        return True

    return value.endswith(
        (
            "信息",
            "管理",
            "服务",
            "业务",
            "资源",
            "保障",
            "登记",
        )
    )


def _hint_has_source_overlap(value, column_info):
    if not column_info:
        return False

    source_values = [
        str(column_info.get(key, ""))
        for key in (
            "column_description",
            "business_term",
            "业务术语",
            "字段注释",
            "remarks",
            "table_description",
            "表注释",
        )
    ]
    source_text = _normalize_for_match(" ".join(source_values))
    if not source_text:
        return False

    if value in source_text or source_text in value:
        return True

    return any(
        len(chunk) >= 3 and chunk in source_text
        for chunk in re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+", value)
    )


def _is_attribute_only_field(column_info):
    labels = _semantic_field_labels(column_info)
    if not labels:
        return False

    if any(_has_specific_attribute_object(label) for label in labels):
        return False

    return all(label in GENERIC_ATTRIBUTE_LABELS for label in labels)


def _has_specific_attribute_object(label):
    for suffix in GENERIC_ATTRIBUTE_LABELS:
        if not label.endswith(suffix) or len(label) <= len(suffix) + 1:
            continue

        prefix = label[: -len(suffix)]
        if prefix and prefix not in GENERIC_HINT_TERMS | GENERIC_ATTRIBUTE_LABELS:
            return True

    return False


def _semantic_field_labels(column_info):
    labels = []
    for key in (
        "business_term",
        "业务术语",
        "字段注释",
        "column_description",
        "remarks",
    ):
        label = _last_label_part(column_info.get(key, ""))
        if label and label not in labels:
            labels.append(label)

    return labels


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


def _normalize_for_match(value):
    return re.sub(r"\s+", "", str(value or "").strip().lower())
