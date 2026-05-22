from pathlib import Path
import re

import pandas as pd


REQUIRED_COLUMNS = (
    "hint_name",
    "match_type",
    "classification_path",
)
OPTIONAL_COLUMNS = (
    "score",
    "insert_policy",
    "column_regex",
    "label_regex",
    "notes",
)
TIME_LABELS = {
    "date",
    "time",
    "datetime",
    "日期",
    "时间",
    "年月日",
}
IDENTIFIER_LABELS = {
    "id",
    "pk",
    "key",
    "主键",
    "编号",
    "序号",
    "流水号",
}


def load_experience_hints(path):
    if not path:
        return []

    hint_path = Path(path)
    if not hint_path.exists():
        raise FileNotFoundError(f"Experience hints file not found: {hint_path}")

    if hint_path.suffix.lower() in {".xlsx", ".xls"}:
        df = pd.read_excel(hint_path).fillna("")
    else:
        df = pd.read_csv(hint_path).fillna("")

    missing_columns = [
        column for column in REQUIRED_COLUMNS
        if column not in df.columns
    ]
    if missing_columns:
        raise ValueError(
            "Experience hints file is missing required columns: "
            + ", ".join(missing_columns)
        )

    hints = []
    for _, row in df.iterrows():
        hint = {}
        for column in REQUIRED_COLUMNS + OPTIONAL_COLUMNS:
            if column in df.columns:
                hint[column] = _clean_value(row.get(column))

        if hint.get("hint_name") and hint.get("classification_path"):
            hint["score"] = _to_float(hint.get("score"), default=1.5)
            _validate_regex(hint.get("column_regex"))
            _validate_regex(hint.get("label_regex"))
            hints.append(hint)

    return hints


def matching_experience_hints(column_info, experience_hints):
    matched = []
    if not experience_hints:
        return matched

    for hint in experience_hints:
        if _matches_configured_pattern(column_info, hint):
            matched.append(hint)
            continue

        match_type = _clean_value(hint.get("match_type")).lower()
        if match_type == "time" and _looks_like_time_field(column_info):
            matched.append(hint)
        elif match_type == "identifier" and _looks_like_identifier_field(column_info):
            matched.append(hint)

    return matched


def _matches_configured_pattern(column_info, hint):
    column_regex = _clean_value(hint.get("column_regex"))
    label_regex = _clean_value(hint.get("label_regex"))
    if not column_regex and not label_regex:
        return False

    column_name = _clean_value(column_info.get("column_name"))
    if column_regex and re.search(column_regex, column_name, flags=re.IGNORECASE):
        return True

    label_text = " ".join(_field_labels(column_info))
    if label_regex and re.search(label_regex, label_text, flags=re.IGNORECASE):
        return True

    return False


def _looks_like_time_field(column_info):
    labels = _field_labels(column_info)
    if any(label in TIME_LABELS for label in labels):
        return True

    column_name = _clean_value(column_info.get("column_name")).upper()
    if re.search(r"(^|_)(SJ|RQ|DATE|TIME|DATETIME)($|_)", column_name):
        return True

    return False


def _looks_like_identifier_field(column_info):
    labels = _field_labels(column_info)
    if any(label in IDENTIFIER_LABELS for label in labels):
        return True

    column_name = _clean_value(column_info.get("column_name")).upper()
    if column_name in {"ID", "PK"}:
        return True

    if re.search(r"(^|_)(ID|NO|BH|XH|KEY|PK)($|_)", column_name):
        return True

    return False


def _field_labels(column_info):
    labels = []
    for key in ("column_name", "column_description", "字段注释", "remarks"):
        value = _clean_value(column_info.get(key))
        if not value:
            continue

        for part in re.split(r"[/／,，;；\s]+", value):
            part = part.strip()
            if part:
                labels.append(part.lower())

    return labels


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _validate_regex(value):
    value = _clean_value(value)
    if not value:
        return

    try:
        re.compile(value)
    except re.error as error:
        raise ValueError(f"Invalid experience hint regex {value!r}: {error}") from error


def _clean_value(value):
    if value is None:
        return ""

    return str(value).strip()
