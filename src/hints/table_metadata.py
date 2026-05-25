from pathlib import Path

import pandas as pd


TABLE_NAME_COLUMN = "table_name"
TABLE_METADATA_COLUMNS = (
    "table_business_description",
    "subject_type",
    "business_domain",
    "default_classification_path",
    "confidence",
)


def load_table_metadata(path):
    if not path:
        return {}

    metadata_path = Path(path)
    if not metadata_path.exists():
        raise FileNotFoundError(f"Table metadata file not found: {metadata_path}")

    if metadata_path.suffix.lower() in {".xlsx", ".xls"}:
        df = pd.read_excel(metadata_path).fillna("")
    else:
        df = pd.read_csv(metadata_path).fillna("")

    if TABLE_NAME_COLUMN not in df.columns:
        raise ValueError(
            "Table metadata file is missing required column: table_name"
        )

    metadata_by_table = {}
    for _, row in df.iterrows():
        table_name = _clean_value(row.get(TABLE_NAME_COLUMN))
        if not table_name:
            continue

        metadata = {}
        for column in TABLE_METADATA_COLUMNS:
            if column in df.columns:
                metadata[column] = _clean_value(row.get(column))

        if any(metadata.values()):
            metadata_by_table[table_name] = metadata

    return metadata_by_table


def enrich_column_infos_with_table_metadata(column_infos, metadata_by_table):
    if not metadata_by_table:
        return {
            "enabled": False,
            "tables": 0,
            "matched_tables": 0,
            "matched_columns": 0,
        }

    matched_tables = set()
    matched_columns = 0
    for column_info in column_infos:
        table_name = _clean_value(column_info.get(TABLE_NAME_COLUMN))
        metadata = metadata_by_table.get(table_name)
        if not metadata:
            continue

        matched_tables.add(table_name)
        matched_columns += 1
        _merge_metadata(column_info, metadata)

    return {
        "enabled": True,
        "tables": len(metadata_by_table),
        "matched_tables": len(matched_tables),
        "matched_columns": matched_columns,
    }


def _merge_metadata(column_info, metadata):
    table_description = metadata.get("table_business_description", "")
    business_domain = metadata.get("business_domain", "")
    subject_type = metadata.get("subject_type", "")
    default_classification_path = metadata.get("default_classification_path", "")
    confidence = metadata.get("confidence", "")

    if table_description:
        column_info["table_business_description"] = table_description

    if business_domain:
        column_info["business_domain"] = business_domain

    if subject_type:
        column_info["subject_type"] = subject_type

    if default_classification_path:
        column_info["default_classification_path"] = default_classification_path

    if confidence:
        column_info["table_metadata_confidence"] = confidence


def _clean_value(value):
    if value is None:
        return ""

    return str(value).strip()
