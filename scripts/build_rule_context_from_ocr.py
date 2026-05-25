import argparse
import json
import re
from pathlib import Path

import pandas as pd


DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
DEFAULT_OCR_DIR = Path("/private/tmp/shanghai_ocr_full")
DEFAULT_OUTPUT = Path("configs/rule_context/shanghai_rule_context_generated.xlsx")

CLASSIFICATION_COLUMNS = [
    "一级分类",
    "二级分类",
    "三级分类",
    "四级分类",
    "五级分类",
    "推荐分级",
    "分类说明",
]

CLASSIFICATION_OUTPUT_COLUMNS = [
    "classification_path",
    "资源属性",
    "类",
    "项",
    "目",
    "推荐数据级别",
    "分类说明",
    "来源页码",
    "来源表",
    "备注",
]

CONTEXT_OUTPUT_COLUMNS = [
    "classification_path",
    "资源属性",
    "类",
    "项",
    "目",
    "数据范围及示例",
    "字段关键词",
    "业务场景关键词",
    "对象类型",
    "数据加工程度",
    "影响对象",
    "影响程度",
    "推荐数据级别",
    "是否原文",
    "来源页码",
    "来源表",
    "置信度",
    "备注",
]

GENERIC_TERMS = {
    "信息",
    "数据",
    "记录",
    "管理",
    "服务",
    "系统",
    "业务",
    "内容",
    "情况",
    "相关",
    "包括",
    "以及",
    "和",
    "与",
    "或",
    "等",
}

TABLE_NOISE = {
    "数据分类",
    "数据范围及示例",
    "数据加工程度",
    "影响对象",
    "影响程度",
    "数据级别",
    "数据分级",
    "类",
    "项",
    "目",
}

EXAMPLE_COLUMN_MIN_X = 0.32
EXAMPLE_COLUMN_MAX_X = 0.62
ITEM_COLUMN_MAX_X = 0.34

def main():
    args = parse_args()
    rules_df = _read_human_rules(args.rules)
    ocr_pages = _read_ocr_pages(Path(args.ocr_dir))

    classification_rows = []
    context_rows = []
    for _, row in rules_df.iterrows():
        parts = _classification_parts(row)
        if not parts:
            continue

        path = " / ".join(parts)
        recommended_level = _clean(row.get("推荐分级"))
        description = _clean(row.get("分类说明"))
        split = _split_rule_context_path(parts)
        context = _find_pdf_context(parts, ocr_pages)

        classification_rows.append(
            {
                "classification_path": path,
                **split,
                "推荐数据级别": _normalize_level(recommended_level),
                "分类说明": description,
                "来源页码": context["pages"],
                "来源表": context["table"],
                "备注": "分类路径来自标准Excel；上下文来自PDF OCR" if context["text"] else "分类路径来自标准Excel",
            }
        )

        context_rows.append(
            {
                "classification_path": path,
                **split,
                "数据范围及示例": context["text"],
                "字段关键词": _field_keywords(parts, description, context["text"]),
                "业务场景关键词": _business_keywords(parts, context["text"]),
                "对象类型": _infer_object_type(parts, context["text"]),
                "数据加工程度": _infer_processing(context["text"]),
                "影响对象": _infer_impact_object(context["text"]),
                "影响程度": _infer_impact_degree(context["text"]),
                "推荐数据级别": _normalize_level(context["level"] or recommended_level),
                "是否原文": "pdf" if context["text"] else "ai_inferred",
                "来源页码": context["pages"],
                "来源表": context["table"],
                "置信度": context["confidence"],
                "备注": context["note"],
            }
        )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(output_path) as writer:
        pd.DataFrame(classification_rows, columns=CLASSIFICATION_OUTPUT_COLUMNS).to_excel(
            writer,
            index=False,
            sheet_name="classification_rules",
        )
        pd.DataFrame(context_rows, columns=CONTEXT_OUTPUT_COLUMNS).to_excel(
            writer,
            index=False,
            sheet_name="rule_context",
        )

    print(f"Rule context Excel written: {output_path}")
    print(f"classification_rules rows: {len(classification_rows)}")
    print(f"rule_context rows: {len(context_rows)}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Build a rule context workbook from standard paths plus PDF OCR text."
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="Human standard Excel used only as the complete classification path list.",
    )
    parser.add_argument(
        "--ocr-dir",
        default=str(DEFAULT_OCR_DIR),
        help="Directory containing OCR txt files produced by scripts/ocr_pages.swift.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Output rule context Excel path.",
    )
    return parser.parse_args()


def _read_human_rules(path):
    raw_df = pd.read_excel(path, sheet_name="分类", header=None).fillna("")
    header_index = _find_header_index(raw_df, CLASSIFICATION_COLUMNS)
    if header_index is None:
        raise ValueError("Could not find 分类 sheet header in rule Excel.")

    headers = [_clean(value) for value in raw_df.iloc[header_index].tolist()]
    df = raw_df.iloc[header_index + 1 :].copy()
    df.columns = headers
    return df


def _find_header_index(raw_df, required_columns):
    required = set(required_columns)
    for index, row in raw_df.iterrows():
        values = {_clean(value) for value in row.tolist()}
        if required.issubset(values):
            return index
    return None


def _read_ocr_pages(ocr_dir):
    pages = []
    ocr_dir = Path(ocr_dir)
    json_paths = list(ocr_dir.glob("page_*.json"))
    if json_paths:
        for path in sorted(json_paths, key=_page_number):
            page = _page_number(path)
            if page < 18 or page > 49:
                continue

            page_data = json.loads(path.read_text(encoding="utf-8"))
            geometry_lines = _normalize_geometry_lines(page_data.get("lines", []))
            text = "\n".join(line["text"] for line in geometry_lines)
            pages.append(
                {
                    "page": page,
                    "standard_page": page - 3,
                    "table": _infer_table_name(text),
                    "lines": [line["text"] for line in geometry_lines],
                    "geometry_lines": geometry_lines,
                    "geometry_items": _extract_geometry_items(geometry_lines),
                    "text": text,
                }
            )
        return pages

    for path in sorted(ocr_dir.glob("page_*.txt"), key=_page_number):
        page = _page_number(path)
        if page < 18 or page > 49:
            continue

        text = path.read_text(encoding="utf-8")
        pages.append(
            {
                "page": page,
                "standard_page": page - 3,
                "table": _infer_table_name(text),
                "lines": [_clean(line) for line in text.splitlines() if _clean(line)],
                "text": text,
            }
        )
    return pages


def _page_number(path):
    match = re.search(r"page_(\d+)", Path(path).name)
    return int(match.group(1)) if match else 0


def _infer_table_name(text):
    if "表B.1" in text or "基础资源" in text[:80]:
        return "表B.1"
    if "表B.2" in text or "业务资源" in text[:80]:
        return "表B.2"
    if "表B.3" in text or "主题资源" in text[:80]:
        return "表B.3"
    return ""


def _classification_parts(row):
    parts = [_clean(row.get(column)) for column in CLASSIFICATION_COLUMNS[:5]]
    return [part for part in parts if part]


def _split_rule_context_path(parts):
    return {
        "资源属性": parts[0] if len(parts) > 0 else "",
        "类": parts[1] if len(parts) > 1 else "",
        "项": parts[2] if len(parts) > 2 else "",
        "目": " / ".join(parts[3:]) if len(parts) > 3 else "",
    }


def _find_pdf_context(parts, ocr_pages):
    leaf = parts[-1]
    leaf_terms = _candidate_leaf_terms(leaf)
    expected_table = _expected_table_for_parts(parts)
    has_geometry_pages = any(page.get("geometry_items") for page in ocr_pages)
    best = {
        "text": "",
        "pages": "",
        "table": "",
        "level": "",
        "confidence": 0.35,
        "note": "未在PDF OCR中定位到明确上下文，保留分类说明和路径关键词。",
    }

    for page in ocr_pages:
        if expected_table and page.get("table") and page["table"] != expected_table:
            continue

        geometry_context = _find_geometry_context(parts, page)
        if geometry_context and len(geometry_context["text"]) > len(best["text"]):
            best = geometry_context
            continue

        if has_geometry_pages:
            continue

        lines = page["lines"]
        for index, line in enumerate(lines):
            if not _line_matches_leaf(line, leaf_terms):
                continue

            window = _context_window(lines, index)
            if len(window) <= len(best["text"]):
                continue

            best = {
                "text": window,
                "pages": str(page["standard_page"]),
                "table": page["table"],
                "level": _max_level(window),
                "confidence": 0.75,
                "note": "PDF OCR邻近文本自动抽取，需后续人工/LLM复核。",
            }

    return best


def _expected_table_for_parts(parts):
    if not parts:
        return ""
    resource = _clean(parts[0])
    if resource == "基础资源":
        return "表B.1"
    if resource == "业务资源":
        return "表B.2"
    if resource == "主题资源":
        return "表B.3"
    return ""


def _find_geometry_context(parts, page):
    items = page.get("geometry_items") or []
    if not items:
        return None

    leaf = parts[-1]
    leaf_terms = _candidate_leaf_terms(leaf)
    best_item = None
    best_score = 0
    for item in items:
        title = item.get("title", "")
        if not _line_matches_leaf(title, leaf_terms):
            continue

        examples = item.get("examples", "")
        if not examples:
            continue

        score = len(examples) + 40 * _item_title_overlap(title, leaf)
        if score > best_score:
            best_item = item
            best_score = score

    if not best_item:
        return None

    return {
        "text": best_item["examples"],
        "pages": str(page["standard_page"]),
        "table": page["table"],
        "level": _max_level("；".join(best_item.get("levels", []))),
        "confidence": 0.88,
        "note": "PDF OCR坐标列抽取。",
    }


def _normalize_geometry_lines(raw_lines):
    lines = []
    for raw in raw_lines:
        text = _clean(raw.get("text"))
        if not text:
            continue

        lines.append(
            {
                "text": text,
                "x": float(raw.get("x") or 0),
                "y": float(raw.get("y") or 0),
                "width": float(raw.get("width") or 0),
                "height": float(raw.get("height") or 0),
                "confidence": float(raw.get("confidence") or 0),
            }
        )

    return sorted(lines, key=lambda line: (line["y"], line["x"]))


def _extract_geometry_items(lines):
    item_labels = _geometry_item_labels(lines)
    if not item_labels:
        return []

    example_lines = [
        line for line in lines
        if _is_example_column_line(line)
    ]
    level_lines = [
        line["text"] for line in lines
        if _clean(line["text"]).startswith("一般数据")
    ]
    items = []
    assigned_examples = _partition_example_lines_by_item_labels(example_lines, item_labels)
    for index, item in enumerate(item_labels):
        selected = assigned_examples[index] if index < len(assigned_examples) else []
        examples = _join_phrases(_merge_wrapped_example_lines(selected), limit=500)
        items.append(
            {
                "code": item["code"],
                "title": item["title"],
                "examples": examples,
                "levels": level_lines,
                "y": item["y"],
            }
        )

    return items


def _geometry_item_labels(lines):
    labels = []
    sorted_lines = sorted(lines, key=lambda line: (line["y"], line["x"]))
    for index, line in enumerate(sorted_lines):
        text = _clean(line["text"])
        if line["x"] > ITEM_COLUMN_MAX_X:
            continue

        match = re.match(r"^(\d{3})\s*(.+)$", text)
        if not match:
            continue

        title_parts = [match.group(2)]
        title_ys = [line["y"]]
        for following in sorted_lines[index + 1 :]:
            if following["y"] - line["y"] > 0.045:
                break
            if following["x"] > ITEM_COLUMN_MAX_X:
                continue
            following_text = _clean(following["text"])
            if re.match(r"^\d{3}\s*", following_text):
                break
            if _is_table_noise(following_text):
                continue
            title_parts.append(following_text)
            title_ys.append(following["y"])

        labels.append(
            {
                "code": match.group(1),
                "title": _clean_item_title("".join(title_parts)),
                "y": sum(title_ys) / len(title_ys),
            }
        )

    return labels


def _clean_item_title(value):
    value = _clean(value)
    value = re.sub(r"[；;，,。]+$", "", value)
    return value


def _is_example_column_line(line):
    text = _clean(line.get("text"))
    if not text or _is_table_noise(text):
        return False
    if text.startswith("DB 31/T"):
        return False
    if text.startswith("表") or "分类分级表" in text:
        return False
    if _looks_like_level_or_grading(text):
        return False
    if re.match(r"^\d{3}\s*", text):
        return False
    if re.match(r"^[0-9OIZl]{1,2}\s*[\u4e00-\u9fff]{2,}$", text):
        return False
    x = float(line.get("x") or 0)
    return EXAMPLE_COLUMN_MIN_X <= x < EXAMPLE_COLUMN_MAX_X


def _partition_example_lines_by_item_labels(example_lines, item_labels):
    example_lines = sorted(example_lines, key=lambda line: line["y"])
    item_labels = sorted(item_labels, key=lambda item: item["y"])
    item_count = len(item_labels)
    line_count = len(example_lines)
    if not item_count:
        return []
    if not line_count:
        return [[] for _ in item_labels]
    if line_count < item_count:
        assigned = [[] for _ in item_labels]
        for line in example_lines:
            nearest = min(
                range(item_count),
                key=lambda index: abs(line["y"] - item_labels[index]["y"]),
            )
            assigned[nearest].append(line)
        return assigned

    prefix_y = [0.0]
    for line in example_lines:
        prefix_y.append(prefix_y[-1] + line["y"])

    block_cost_cache = {}

    def block_cost(start, end, item_index):
        cache_key = (start, end, item_index)
        if cache_key in block_cost_cache:
            return block_cost_cache[cache_key]

        count = end - start
        center_y = (prefix_y[end] - prefix_y[start]) / count
        label_y = item_labels[item_index]["y"]
        y_cost = abs(center_y - label_y) * 1000
        span = example_lines[end - 1]["y"] - example_lines[start]["y"]
        cost = y_cost + span * 20
        block_cost_cache[cache_key] = cost
        return cost

    dp = [[float("inf")] * (line_count + 1) for _ in range(item_count + 1)]
    split = [[None] * (line_count + 1) for _ in range(item_count + 1)]
    dp[0][0] = 0
    for item_index in range(1, item_count + 1):
        for end in range(item_index, line_count + 1):
            for start in range(item_index - 1, end):
                previous = dp[item_index - 1][start]
                if previous == float("inf"):
                    continue
                cost = previous + block_cost(start, end, item_index - 1)
                if cost < dp[item_index][end]:
                    dp[item_index][end] = cost
                    split[item_index][end] = start

    assigned = [[] for _ in item_labels]
    end = line_count
    for item_index in range(item_count, 0, -1):
        start = split[item_index][end]
        if start is None:
            return [example_lines]
        assigned[item_index - 1] = example_lines[start:end]
        end = start
    return assigned


def _merge_wrapped_example_lines(lines):
    merged = []
    previous_line = None
    for line in lines:
        text = _clean(line["text"] if isinstance(line, dict) else line)
        if not text:
            continue

        if (
            merged
            and previous_line is not None
            and isinstance(line, dict)
            and _looks_like_wrapped_continuation(previous_line, line)
        ):
            merged[-1] += text
            previous_line = line
            continue

        merged.append(text)
        previous_line = line if isinstance(line, dict) else None

    return merged


def _looks_like_wrapped_continuation(left, right):
    left_text = _clean(left.get("text") if isinstance(left, dict) else left)
    right_text = _clean(right.get("text") if isinstance(right, dict) else right)
    if not left_text or not right_text:
        return False
    if re.search(r"[，,；;。]$", left_text):
        return False
    if len(left_text) < 10:
        return False
    if left_text[-1] not in {"评", "接", "上", "海", "情", "效", "剂", "在", "开", "检", "医"}:
        return False
    if right_text[0] not in {"估", "种", "市", "况", "果", "量", "情", "查", "师"}:
        return False

    if isinstance(left, dict) and isinstance(right, dict):
        if abs(float(left.get("x") or 0) - float(right.get("x") or 0)) > 0.04:
            return False
        if float(right.get("y") or 0) - float(left.get("y") or 0) > 0.035:
            return False

    return True


def _candidate_leaf_terms(leaf):
    normalized = _normalize(leaf)
    terms = {normalized}
    stripped = re.sub(r"^\d+", "", normalized)
    if stripped:
        terms.add(stripped)
    for token in _extract_terms(leaf):
        if len(token) >= 3:
            terms.add(_normalize(token))
    return {term for term in terms if len(term) >= 3}


def _line_matches_leaf(line, leaf_terms):
    normalized_line = _normalize(line)
    return any(term in normalized_line for term in leaf_terms)


def _item_title_overlap(title, leaf):
    normalized_title = _normalize(title)
    normalized_leaf = _normalize(leaf)
    if not normalized_title or not normalized_leaf:
        return 0
    if normalized_leaf in normalized_title or normalized_title in normalized_leaf:
        return max(len(normalized_title), len(normalized_leaf))
    best = 0
    for title_token in _extract_terms(title):
        for leaf_token in _extract_terms(leaf):
            best = max(best, _longest_common_substring_length(title_token, leaf_token))
    return best


def _context_window(lines, index):
    selected = []
    start = max(0, index - 1)
    for offset in range(start, min(len(lines), index + 9)):
        line = lines[offset]
        if offset > index and _looks_like_next_item(line):
            break
        if _is_table_noise(line):
            continue
        selected.append(_strip_item_code(line))

    return _join_phrases(selected, limit=360)


def _looks_like_next_item(line):
    if re.match(r"^\d{3}\s*\S", line):
        return True
    if re.match(r"^\d{2}\s+\S", line):
        return True
    return False


def _is_table_noise(line):
    cleaned = _clean(line)
    return cleaned in TABLE_NOISE or cleaned.startswith("DB 31/T")


def _looks_like_level_or_grading(line):
    cleaned = _clean(line)
    if cleaned in {"原始数据", "统计数据", "融合数据", "标签数据", "脱敏数据"}:
        return True
    if cleaned in {"个人", "组织", "无"}:
        return True
    if cleaned in {"一般危害", "严重危害", "特别严重危害"}:
        return True
    if re.match(r"^一般数据\s*[1-8]\s*级$", cleaned):
        return True
    return False


def _strip_item_code(line):
    return re.sub(r"^\d{3}\s*", "", _clean(line))


def _join_phrases(values, limit):
    seen = set()
    selected = []
    for value in values:
        for part in re.split(r"[，,；;。]", value):
            part = _clean(part)
            if not part or part in seen:
                continue
            seen.add(part)
            selected.append(part)
    text = "；".join(selected)
    text = _repair_common_ocr_splits(text)
    return text[:limit]


def _repair_common_ocr_splits(text):
    replacements = {
        "随访；信息": "随访信息",
        "开展情；": "开展情况；",
        "上海；市": "上海市",
        "专业医；师": "专业医师",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def _field_keywords(parts, description, context):
    terms = []
    for value in list(parts) + [description, context]:
        terms.extend(_extract_terms(value))
    return "；".join(_unique_terms(terms, limit=24))


def _business_keywords(parts, context):
    terms = []
    for value in parts[:4] + [context]:
        terms.extend(_extract_terms(value))
    return "；".join(_unique_terms(terms, limit=12))


def _extract_terms(value):
    value = _clean(value)
    chunks = re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+", value)
    terms = []
    for chunk in chunks:
        if re.fullmatch(r"[a-zA-Z0-9_]+", chunk):
            for token in re.split(r"[_\W]+", chunk):
                if len(token) >= 2:
                    terms.append(token.lower())
            continue

        for part in re.split(r"包括|包含|用于|涉及|相关|以及|或者|及|或|和|与|等|的|，|、|；|。", chunk):
            part = _clean(part)
            if len(part) >= 2 and part not in GENERIC_TERMS:
                terms.append(part)
                if len(part) >= 4:
                    terms.append(part[:4])
    return terms


def _unique_terms(values, limit):
    selected = []
    seen = set()
    for value in values:
        normalized = _normalize(value)
        if not normalized or normalized in seen or normalized in GENERIC_TERMS:
            continue
        seen.add(normalized)
        selected.append(value)
        if len(selected) >= limit:
            break
    return selected


def _infer_object_type(parts, context):
    text = " ".join(parts + [context])
    if "机构" in text or "单位" in text or "组织" in text:
        return "组织"
    if "个人" in text:
        return "个人"
    if "无" in text:
        return "无"
    return ""


def _infer_processing(context):
    values = [value for value in ("原始数据", "统计数据", "融合数据", "标签数据", "脱敏数据") if value in context]
    return "；".join(values)


def _infer_impact_object(context):
    values = [value for value in ("个人", "组织", "无") if value in context]
    return "；".join(values)


def _infer_impact_degree(context):
    values = [value for value in ("特别严重危害", "严重危害", "一般危害", "无") if value in context]
    return "；".join(values)


def _max_level(text):
    levels = [int(match) for match in re.findall(r"一般数据\s*([1-8])\s*级", text)]
    if not levels:
        levels = [int(match) for match in re.findall(r"([1-8])\s*级", text)]
    return f"一般数据{max(levels)}级" if levels else ""


def _normalize_level(value):
    cleaned = _clean(value)
    if not cleaned:
        return ""
    match = re.search(r"([1-8])\s*级", cleaned)
    if match:
        return f"一般数据{match.group(1)}级"
    return cleaned


def _normalize(value):
    return re.sub(r"\s+", "", _clean(value)).lower()


def _longest_common_substring_length(left, right):
    left = _normalize(left)
    right = _normalize(right)
    if not left or not right:
        return 0

    previous = [0] * (len(right) + 1)
    best = 0
    for left_index, left_char in enumerate(left, start=1):
        current = [0] * (len(right) + 1)
        for right_index, right_char in enumerate(right, start=1):
            if left_char == right_char:
                current[right_index] = previous[right_index - 1] + 1
                best = max(best, current[right_index])
        previous = current
    return best


def _clean(value):
    if pd.isna(value):
        return ""
    return str(value or "").strip()


if __name__ == "__main__":
    main()
