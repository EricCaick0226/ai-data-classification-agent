import argparse
from pathlib import Path

import pandas as pd


CLASSIFICATION_SHEET = "classification_rules"
CONTEXT_SHEET = "rule_context"

CLASSIFICATION_COLUMNS = [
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

CONTEXT_COLUMNS = [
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

SOURCE_VALUES = {"", "pdf", "ai_inferred"}


def main():
    args = parse_args()
    workbook_path = Path(args.input)
    xls = pd.ExcelFile(workbook_path)
    errors = []
    warnings = []

    classification_df = _read_sheet(
        xls=xls,
        sheet_name=CLASSIFICATION_SHEET,
        required_columns=CLASSIFICATION_COLUMNS,
        errors=errors,
    )
    context_df = _read_sheet(
        xls=xls,
        sheet_name=CONTEXT_SHEET,
        required_columns=CONTEXT_COLUMNS,
        errors=errors,
    )

    if errors:
        _print_result(workbook_path, classification_df, context_df, errors, warnings)
        raise SystemExit(1)

    _validate_classification_rules(classification_df, errors, warnings)
    _validate_rule_context(classification_df, context_df, errors, warnings)
    _print_result(workbook_path, classification_df, context_df, errors, warnings)
    if errors:
        raise SystemExit(1)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Validate a rule context Excel workbook."
    )
    parser.add_argument(
        "--input",
        required=True,
        help="Rule context Excel workbook path.",
    )
    return parser.parse_args()


def _read_sheet(xls, sheet_name, required_columns, errors):
    if sheet_name not in xls.sheet_names:
        errors.append(f"missing sheet: {sheet_name}")
        return pd.DataFrame(columns=required_columns)

    df = pd.read_excel(xls, sheet_name=sheet_name).fillna("")
    missing = [column for column in required_columns if column not in df.columns]
    if missing:
        errors.append(f"{sheet_name} missing columns: {', '.join(missing)}")

    return df


def _validate_classification_rules(df, errors, warnings):
    paths = [_clean(value) for value in df.get("classification_path", [])]
    empty_count = sum(1 for path in paths if not path)
    if empty_count:
        errors.append(f"classification_rules has {empty_count} empty classification_path values")

    duplicated = _duplicated_values(path for path in paths if path)
    if duplicated:
        errors.append(
            "classification_rules has duplicated paths: "
            + " | ".join(duplicated[:10])
        )

    missing_parts = 0
    for _, row in df.iterrows():
        if not _clean(row.get("classification_path")):
            continue
        parts = [_clean(row.get(column)) for column in ("资源属性", "类", "项", "目")]
        if not any(parts):
            missing_parts += 1

    if missing_parts:
        warnings.append(
            f"classification_rules has {missing_parts} rows without split path columns"
        )


def _validate_rule_context(classification_df, context_df, errors, warnings):
    rule_paths = {
        _clean(value)
        for value in classification_df.get("classification_path", [])
        if _clean(value)
    }
    context_paths = [
        _clean(value)
        for value in context_df.get("classification_path", [])
    ]
    empty_count = sum(1 for path in context_paths if not path)
    if empty_count:
        errors.append(f"rule_context has {empty_count} empty classification_path values")

    unknown_paths = sorted(
        {
            path for path in context_paths
            if path and path not in rule_paths
        }
    )
    if unknown_paths:
        errors.append(
            "rule_context contains paths not in classification_rules: "
            + " | ".join(unknown_paths[:10])
        )

    _validate_source_values(context_df, errors)
    _validate_confidence_values(context_df, errors, warnings)


def _validate_source_values(df, errors):
    bad_values = sorted(
        {
            _clean(value)
            for value in df.get("是否原文", [])
            if _clean(value) not in SOURCE_VALUES
        }
    )
    if bad_values:
        errors.append("rule_context has invalid 是否原文 values: " + " | ".join(bad_values))


def _validate_confidence_values(df, errors, warnings):
    if "置信度" not in df.columns:
        return

    missing_count = 0
    invalid_values = []
    for value in df["置信度"]:
        cleaned = _clean(value)
        if not cleaned:
            missing_count += 1
            continue

        try:
            confidence = float(cleaned)
        except ValueError:
            invalid_values.append(cleaned)
            continue

        if confidence < 0 or confidence > 1:
            invalid_values.append(cleaned)

    if missing_count:
        warnings.append(f"rule_context has {missing_count} empty confidence values")

    if invalid_values:
        errors.append(
            "rule_context has invalid confidence values: "
            + " | ".join(invalid_values[:10])
        )


def _duplicated_values(values):
    seen = set()
    duplicated = []
    for value in values:
        if value in seen and value not in duplicated:
            duplicated.append(value)
        seen.add(value)
    return duplicated


def _clean(value):
    return str(value or "").strip()


def _print_result(workbook_path, classification_df, context_df, errors, warnings):
    print(f"Rule Context Workbook Validation: {workbook_path}")
    print(f"classification_rules rows: {len(classification_df)}")
    print(f"rule_context rows: {len(context_df)}")
    if warnings:
        print("\nWarnings:")
        for warning in warnings:
            print(f"- {warning}")
    if errors:
        print("\nErrors:")
        for error in errors:
            print(f"- {error}")
    else:
        print("\nOK")


if __name__ == "__main__":
    main()
