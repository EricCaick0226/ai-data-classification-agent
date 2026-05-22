import argparse
import re
from pathlib import Path

import pandas as pd


DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
DEFAULT_OCR_DIR = Path("/private/tmp/shanghai_ocr_full")
DEFAULT_OUTPUT = Path("data/shanghai_ai_rules.xlsx")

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
        split = _split_ai_path(parts)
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

    print(f"AI rule Excel written: {output_path}")
    print(f"classification_rules rows: {len(classification_rows)}")
    print(f"rule_context rows: {len(context_rows)}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Build a full AI-rule workbook from standard paths plus PDF OCR text."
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
        help="Output AI rule Excel path.",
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
    for path in sorted(Path(ocr_dir).glob("page_*.txt"), key=_page_number):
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


def _split_ai_path(parts):
    return {
        "资源属性": parts[0] if len(parts) > 0 else "",
        "类": parts[1] if len(parts) > 1 else "",
        "项": parts[2] if len(parts) > 2 else "",
        "目": " / ".join(parts[3:]) if len(parts) > 3 else "",
    }


def _find_pdf_context(parts, ocr_pages):
    leaf = parts[-1]
    leaf_terms = _candidate_leaf_terms(leaf)
    best = {
        "text": "",
        "pages": "",
        "table": "",
        "level": "",
        "confidence": 0.35,
        "note": "未在PDF OCR中定位到明确上下文，保留分类说明和路径关键词。",
    }

    for page in ocr_pages:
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
    noise = {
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
    return _clean(line) in noise or line.startswith("DB 31/T")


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
    return text[:limit]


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
    if "患者" in text:
        return "患者"
    if "健康人" in text:
        return "健康人"
    if "医务人员" in text:
        return "医务人员"
    if "管理者" in text:
        return "管理者"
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


def _clean(value):
    if pd.isna(value):
        return ""
    return str(value or "").strip()


if __name__ == "__main__":
    main()
