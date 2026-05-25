import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
DEFAULT_INPUT = PROJECT_ROOT / "data" / "examples" / "sample_column_metadata.csv"
DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "classification_results.csv"
SEARCH_HINTS_MODES = {"off", "always", "auto"}
TABLE_CONTEXT_MODES = {"off", "auto"}
TABLE_DEFAULT_MODES = {"off", "hint_only", "auto_accept"}
RESULT_COLUMNS = [
    "table_name",
    "column_name",
    "column_type",
    "column_description",
    "classification_path",
    "security_level",
    "level_name",
    "sharing_policy",
    "open_policy",
    "basis",
    "confidence",
    "review_required",
    "failure_reason",
    "table_default_mode",
    "decision_stage",
    "decision_reason",
    "decision_evidence",
    "top_candidate_trace",
    "candidate_paths",
    "candidate_count",
    "visible_candidate_count",
    "candidate_recall_seconds",
    "classifier_llm_seconds",
    "total_elapsed_seconds",
    "classifier_model",
]


def main():
    args = parse_args()
    os.environ["LLM_SEARCH_HINTS_MODE"] = args.search_hints_mode
    sys.path.insert(0, str(SRC_DIR))

    from classifier import classify_column
    from csv_analyzer import read_column_metadata
    from hints.table_metadata import (
        enrich_column_infos_with_table_metadata,
        load_table_metadata,
    )
    from report_generator import generate_report
    from rules import load_rule_catalog

    started_at = time.perf_counter()
    column_infos = read_column_metadata(args.input)
    table_metadata_status = _prepare_table_metadata(
        table_metadata_path=args.table_metadata,
        column_infos=column_infos,
        load_table_metadata=load_table_metadata,
        enrich_column_infos_with_table_metadata=enrich_column_infos_with_table_metadata,
    )
    rule_catalog = load_rule_catalog(
        args.rules,
        rule_context_path=args.rule_context,
        experience_hints_path=args.experience_hints,
    )
    search_hints_status = rule_catalog.prepare_search_hints(
        column_infos,
        batch_size=args.search_hints_batch_size,
    )

    table_context_status = {"enabled": False}
    table_context_seconds = 0.0
    if args.table_context_mode != "off":
        table_context_started_at = time.perf_counter()
        table_context_status = rule_catalog.prepare_table_profiles(column_infos)
        table_context_seconds = time.perf_counter() - table_context_started_at

    results = _classify_rows(
        column_infos=column_infos,
        rule_catalog=rule_catalog,
        classify_column=classify_column,
        workers=args.classifier_workers,
        table_default_mode=args.table_default_mode,
    )
    output_df = pd.DataFrame(
        [_flatten_result(result) for result in results],
        columns=RESULT_COLUMNS,
    )
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_df.to_csv(output_path, index=False)

    if args.report_output:
        generate_report(results, args.report_output)

    elapsed_seconds = time.perf_counter() - started_at
    _print_summary(
        output_df=output_df,
        input_path=args.input,
        output_path=output_path,
        table_metadata_status=table_metadata_status,
        search_hints_status=search_hints_status,
        table_context_status=table_context_status,
        table_context_seconds=table_context_seconds,
        table_default_mode=args.table_default_mode,
        experience_hints_count=len(rule_catalog.experience_hints),
        elapsed_seconds=elapsed_seconds,
    )


def parse_args():
    parser = argparse.ArgumentParser(
        description="Classify unlabeled column metadata and write result CSV."
    )
    parser.add_argument(
        "--input",
        default=str(DEFAULT_INPUT),
        help="CSV or Excel file containing database column metadata.",
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="Rule Excel path.",
    )
    parser.add_argument(
        "--rule-context",
        default=None,
        help="Optional workbook that adds searchable context for rule paths.",
    )
    parser.add_argument(
        "--search-hints-mode",
        choices=sorted(SEARCH_HINTS_MODES),
        default="off",
        help="Whether to use LLM-generated search hints for candidate recall.",
    )
    parser.add_argument(
        "--search-hints-batch-size",
        type=int,
        default=_env_int("SEARCH_HINTS_BATCH_SIZE", 3),
        help="How many search-hint columns to send in one request.",
    )
    parser.add_argument(
        "--table-context-mode",
        choices=sorted(TABLE_CONTEXT_MODES),
        default="off",
        help="Whether to add generic same-table candidate context.",
    )
    parser.add_argument(
        "--table-metadata",
        default=None,
        help="Optional CSV/XLSX with table-level business context and priors.",
    )
    parser.add_argument(
        "--table-default-mode",
        choices=sorted(TABLE_DEFAULT_MODES),
        default=os.getenv("TABLE_DEFAULT_MODE", "auto_accept"),
        help=(
            "How to use table metadata default_classification_path: "
            "auto_accept accepts eligible defaults, hint_only exposes it as "
            "LLM evidence only, off ignores it."
        ),
    )
    parser.add_argument(
        "--experience-hints",
        default=None,
        help="Optional CSV/XLSX with configurable industry experience hints.",
    )
    parser.add_argument(
        "--classifier-workers",
        type=int,
        default=_env_int("CLASSIFIER_WORKERS", 3),
        help="How many classifier LLM requests to run concurrently.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Result CSV output path.",
    )
    parser.add_argument(
        "--report-output",
        default=None,
        help="Optional Markdown report output path.",
    )
    return parser.parse_args()


def _prepare_table_metadata(
    table_metadata_path,
    column_infos,
    load_table_metadata,
    enrich_column_infos_with_table_metadata,
):
    if not table_metadata_path:
        return {"enabled": False}

    metadata_by_table = load_table_metadata(table_metadata_path)
    return enrich_column_infos_with_table_metadata(column_infos, metadata_by_table)


def _classify_rows(
    column_infos,
    rule_catalog,
    classify_column,
    workers,
    table_default_mode,
):
    workers = max(1, int(workers or 1))
    if workers == 1 or len(column_infos) <= 1:
        return [
            classify_column(
                column_info,
                rule_catalog,
                table_default_mode=table_default_mode,
            )
            for column_info in column_infos
        ]

    results = [None] * len(column_infos)
    futures = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for index, column_info in enumerate(column_infos):
            future = executor.submit(
                classify_column,
                column_info,
                rule_catalog,
                table_default_mode=table_default_mode,
            )
            futures[future] = index

        for future in as_completed(futures):
            results[futures[future]] = future.result()

    return results


def _flatten_result(result):
    flattened = {
        column: result.get(column, "")
        for column in RESULT_COLUMNS
    }
    flattened["candidate_paths"] = " | ".join(result.get("candidate_paths", []))
    return flattened


def _print_summary(
    output_df,
    input_path,
    output_path,
    table_metadata_status,
    search_hints_status,
    table_context_status,
    table_context_seconds,
    table_default_mode,
    experience_hints_count,
    elapsed_seconds,
):
    print("Classification Summary")
    print(f"input: {input_path}")
    print(f"output: {output_path}")
    print(f"total: {len(output_df)}")
    print(f"classified: {int(output_df['classification_path'].astype(bool).sum())}")
    print(f"review_required: {int(output_df['review_required'].sum())}")
    print(f"table_default_mode: {table_default_mode}")
    print(f"experience_hints_count: {experience_hints_count}")
    if table_metadata_status.get("enabled"):
        print(f"table_metadata_tables: {table_metadata_status.get('tables', 0)}")
        print(
            "table_metadata_matched_columns: "
            f"{table_metadata_status.get('matched_columns', 0)}"
        )
    if search_hints_status.get("enabled"):
        print(f"search_hints_mode: {search_hints_status.get('mode', '')}")
        print(f"search_hints_batch_calls: {search_hints_status.get('batch_calls', 0)}")
    if table_context_status.get("enabled"):
        print(f"table_context_tables: {table_context_status.get('profiled_tables', 0)}")
        print(f"table_context_seconds: {round(table_context_seconds, 2)}")
    print(f"elapsed_seconds: {round(elapsed_seconds, 2)}")
    print("")
    print("decision_stage_counts:")
    print(output_df["decision_stage"].value_counts().to_string())

    review_df = output_df[output_df["review_required"]]
    if review_df.empty:
        return

    print("")
    print("review_required_rows:")
    print(
        review_df[
            [
                "table_name",
                "column_name",
                "column_description",
                "failure_reason",
                "decision_evidence",
            ]
        ].to_string(index=False)
    )


def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


if __name__ == "__main__":
    main()
