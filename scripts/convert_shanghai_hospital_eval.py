import argparse
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = PROJECT_ROOT / "data" / "shanghai" / "上海医院.csv"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "shanghai" / "shanghai_hospital_eval.csv"

METADATA_COLUMNS = [
    "table_name",
    "column_name",
    "column_type",
    "column_description",
]
EXPECTED_COLUMNS = [
    "expected_classification_path",
    "expected_security_level",
    "expected_review_required",
]
SOURCE_COLUMNS = [
    "表名",
    "表注释",
    "字段名",
    "字段注释",
    "业务术语",
    "安全级别",
    "一级业务目录",
    "二级业务目录",
    "三级业务目录",
    "四级业务目录",
]


def main():
    args = parse_args()
    source_df = pd.read_csv(args.input, encoding=args.encoding).fillna("")
    _validate_source_columns(source_df)

    rows = []
    skipped_rows = []
    for index, row in source_df.iterrows():
        converted = _convert_row(row)
        if not converted["expected_classification_path"] or not converted["expected_security_level"]:
            skipped_rows.append(index + 2)
            continue

        rows.append(converted)

    output_df = pd.DataFrame(rows, columns=METADATA_COLUMNS + EXPECTED_COLUMNS)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_df.to_csv(output_path, index=False)

    print(f"Input: {args.input}")
    print(f"Output: {output_path}")
    print(f"Source rows: {len(source_df)}")
    print(f"Converted rows: {len(output_df)}")
    print(f"Skipped rows: {len(skipped_rows)}")
    if skipped_rows:
        print("Skipped source row numbers: " + ", ".join(str(value) for value in skipped_rows))


def parse_args():
    parser = argparse.ArgumentParser(
        description="Convert Shanghai hospital metadata into evaluation CSV format."
    )
    parser.add_argument(
        "--input",
        default=str(DEFAULT_INPUT),
        help="Source Shanghai hospital metadata CSV.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Output evaluation CSV path.",
    )
    parser.add_argument(
        "--encoding",
        default="utf-8-sig",
        help="Source CSV encoding.",
    )
    return parser.parse_args()


def _validate_source_columns(df):
    missing_columns = [
        column for column in SOURCE_COLUMNS
        if column not in df.columns
    ]
    if missing_columns:
        raise ValueError(
            "Source CSV is missing required columns: "
            + ", ".join(missing_columns)
        )


def _convert_row(row):
    description = _description(row)
    return {
        "table_name": _clean_value(row.get("表名")),
        "column_name": _clean_value(row.get("字段名")),
        "column_type": "",
        "column_description": description,
        "expected_classification_path": _classification_path(row),
        "expected_security_level": _security_level(row.get("安全级别")),
        "expected_review_required": False,
    }


def _description(row):
    values = [
        _clean_value(row.get("表注释")),
        _clean_value(row.get("业务术语")),
        _clean_value(row.get("字段注释")),
    ]
    return " ".join(value for value in values if value)


def _classification_path(row):
    parts = [
        _normalize_path_part(row.get(column))
        for column in ("一级业务目录", "二级业务目录", "三级业务目录", "四级业务目录")
    ]
    return " / ".join(part for part in parts if part)


def _security_level(value):
    cleaned = _clean_value(value)
    if not cleaned:
        return ""

    if cleaned.endswith("级"):
        return cleaned

    try:
        number = float(cleaned)
    except ValueError:
        return cleaned

    if number.is_integer():
        return f"{int(number)}级"

    return f"{cleaned}级"


def _normalize_path_part(value):
    return (
        _clean_value(value)
        .replace("（", "(")
        .replace("）", ")")
    )


def _clean_value(value):
    return str(value or "").strip()


if __name__ == "__main__":
    main()
