import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from classifier import classify_column
from csv_analyzer import read_column_metadata
from hints.table_metadata import (
    enrich_column_infos_with_table_metadata,
    load_table_metadata,
)
from report_generator import generate_report
from rules import load_rule_catalog


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = PROJECT_ROOT / "data" / "examples" / "sample_column_metadata.csv"
DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "classification_report.md"
SEARCH_HINTS_MODES = {"off", "always", "auto"}
TABLE_CONTEXT_MODES = {"off", "auto"}
TABLE_DEFAULT_MODES = {"off", "hint_only", "auto_accept"}


def create_plan(
    input_path,
    rules_path,
    output_path,
    rule_context_path=None,
    experience_hints_path=None,
    table_metadata_path=None,
    search_hints_mode="off",
    table_context_mode="auto",
    table_default_mode="auto_accept",
):
    plan = [
        {
            "step": 1,
            "name": "read_column_metadata",
            "purpose": "Read database column metadata from CSV or Excel.",
            "args": {"file_path": input_path},
        },
        {
            "step": 2,
            "name": "load_rule_catalog",
            "purpose": (
                "Load classification and level rules, then apply rule context "
                "and experience hints."
            ),
            "args": {
                "excel_path": rules_path,
                "rule_context_path": rule_context_path or "",
                "experience_hints_path": experience_hints_path or "",
            },
        },
        {
            "step": 3,
            "name": "prepare_context",
            "purpose": (
                "Apply table metadata, optional search hints, and same-table "
                "candidate profiles."
            ),
            "args": {
                "table_metadata_path": table_metadata_path or "",
                "search_hints_mode": search_hints_mode,
                "table_context_mode": table_context_mode,
                "table_default_mode": table_default_mode,
            },
        },
        {
            "step": 4,
            "name": "classify_column",
            "purpose": (
                "Classify each column with program hints first, then LLM when "
                "needed."
            ),
            "args": {},
        },
        {
            "step": 5,
            "name": "generate_report",
            "purpose": "Generate standardized Markdown classification report.",
            "args": {"output_path": output_path},
        },
    ]
    return plan


def build_summary(classification_results, report_path):
    total_columns = len(classification_results)
    review_required_columns = sum(
        1 for result in classification_results
        if result.get("review_required") is True
    )
    classified_columns = sum(
        1 for result in classification_results
        if result.get("classification_path")
    )

    return {
        "total_columns": total_columns,
        "classified_columns": classified_columns,
        "review_required_columns": review_required_columns,
        "report_path": report_path,
    }


def run_agent(
    input_path,
    rules_path,
    output_path,
    rule_context_path=None,
    experience_hints_path=None,
    table_metadata_path=None,
    search_hints_mode="off",
    search_hints_batch_size=None,
    table_context_mode="auto",
    table_default_mode="auto_accept",
    classifier_workers=None,
):
    agent_name = "ColumnClassificationAgent"
    search_hints_mode = search_hints_mode or os.getenv("LLM_SEARCH_HINTS_MODE", "off")
    os.environ["LLM_SEARCH_HINTS_MODE"] = search_hints_mode
    search_hints_batch_size = (
        search_hints_batch_size
        if search_hints_batch_size is not None
        else _search_hints_batch_size()
    )

    print(f"\nAgent: {agent_name}")
    print("[Agent] Building a single-task column classification plan...")

    plan = create_plan(
        input_path=input_path,
        rules_path=rules_path,
        output_path=output_path,
        rule_context_path=rule_context_path,
        experience_hints_path=experience_hints_path,
        table_metadata_path=table_metadata_path,
        search_hints_mode=search_hints_mode,
        table_context_mode=table_context_mode,
        table_default_mode=table_default_mode,
    )
    for step in plan:
        print(f"[Agent] {step['step']}. {step['name']}: {step['purpose']}")

    print("\n[Executor] Reading column metadata")
    try:
        column_infos = read_column_metadata(input_path)
    except Exception as exc:
        return _error_result(
            agent_name,
            "Failed to read column metadata.",
            {"message": str(exc)},
        )

    print(f"[Executor] Loaded {len(column_infos)} columns.")

    try:
        table_metadata_status = _apply_table_metadata(table_metadata_path, column_infos)
    except Exception as exc:
        return _error_result(
            agent_name,
            "Failed to load table metadata.",
            {"message": str(exc)},
        )
    if table_metadata_status.get("enabled"):
        print(
            "[Executor] Table metadata: "
            f"tables={table_metadata_status['tables']}, "
            f"matched_tables={table_metadata_status['matched_tables']}, "
            f"matched_columns={table_metadata_status['matched_columns']}."
        )

    print("\n[Executor] Loading rule catalog")
    try:
        rule_catalog = load_rule_catalog(
            rules_path,
            rule_context_path=rule_context_path,
            experience_hints_path=experience_hints_path,
        )
    except Exception as exc:
        return _error_result(
            agent_name,
            "Failed to load rule Excel.",
            {"message": str(exc)},
        )

    print(
        "[Executor] Loaded "
        f"{len(rule_catalog.classification_rules)} classification rules and "
        f"{len(rule_catalog.level_rules)} level rules."
    )
    if rule_catalog.experience_hints:
        print(
            f"[Executor] Loaded {len(rule_catalog.experience_hints)} "
            "experience hints."
        )

    search_hints_status = rule_catalog.prepare_search_hints(
        column_infos,
        batch_size=search_hints_batch_size,
    )
    if search_hints_status.get("enabled"):
        print(
            "[Executor] LLM search hints: "
            f"{search_hints_status['mode']}, "
            f"weak_columns={search_hints_status['candidate_columns']}, "
            f"batch_calls={search_hints_status['batch_calls']}."
        )

    table_context_status = {"enabled": False}
    if table_context_mode != "off":
        table_context_status = rule_catalog.prepare_table_profiles(column_infos)
        print(
            "[Executor] Table context: "
            f"tables={table_context_status['tables']}, "
            f"profiled_tables={table_context_status['profiled_tables']}."
        )

    classification_results = _classify_each_column(
        column_infos=column_infos,
        rule_catalog=rule_catalog,
        workers=classifier_workers,
        table_default_mode=table_default_mode,
    )

    print(f"[Executor] Processed {len(classification_results)} columns.")

    print("\n[Executor] Generating report")
    try:
        report_path = generate_report(classification_results, output_path)
    except Exception as exc:
        return _error_result(
            agent_name,
            "Failed to generate report.",
            {"message": str(exc)},
        )

    summary = build_summary(classification_results, report_path)

    print("\n[Agent] Task completed.")
    print(f"Total columns: {summary['total_columns']}")
    print(f"Classified columns: {summary['classified_columns']}")
    print(f"Review required columns: {summary['review_required_columns']}")
    print(f"Report path: {summary['report_path']}")

    return {
        "agent_name": agent_name,
        "status": "success",
        "input": {
            "column_metadata_path": input_path,
            "rule_excel_path": rules_path,
            "rule_context_path": rule_context_path or "",
            "experience_hints_path": experience_hints_path or "",
            "table_metadata_path": table_metadata_path or "",
        },
        "plan": plan,
        "steps_used": [
            "read_column_metadata",
            "load_rule_catalog",
            "prepare_context",
            "classify_columns",
            "generate_report",
        ],
        "context": {
            "table_metadata": table_metadata_status,
            "search_hints": search_hints_status,
            "table_context": table_context_status,
            "table_default_mode": table_default_mode,
        },
        "summary": summary,
        "results": classification_results,
        "message": "Column classification completed.",
    }


def _apply_table_metadata(table_metadata_path, column_infos):
    if not table_metadata_path:
        return {
            "enabled": False,
            "tables": 0,
            "matched_tables": 0,
            "matched_columns": 0,
        }

    metadata_by_table = load_table_metadata(table_metadata_path)
    return enrich_column_infos_with_table_metadata(column_infos, metadata_by_table)


def _classify_each_column(
    column_infos,
    rule_catalog,
    workers=None,
    table_default_mode="auto_accept",
):
    print("\n[Executor] Classifying columns")
    workers = workers or _classifier_workers()
    if workers > 1 and len(column_infos) > 1:
        print(f"[Executor] Classifier workers: {workers}")
        return _classify_each_column_parallel(
            column_infos=column_infos,
            rule_catalog=rule_catalog,
            workers=workers,
            table_default_mode=table_default_mode,
        )

    classification_results = []
    for column_info in column_infos:
        classification_results.append(
            _classify_one_column(
                column_info,
                rule_catalog,
                table_default_mode=table_default_mode,
            )
        )

    return classification_results


def _classify_each_column_parallel(
    column_infos,
    rule_catalog,
    workers,
    table_default_mode,
):
    classification_results = [None] * len(column_infos)
    futures = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for index, column_info in enumerate(column_infos):
            future = executor.submit(
                _classify_one_column,
                column_info,
                rule_catalog,
                table_default_mode,
            )
            futures[future] = index

        for future in as_completed(futures):
            classification_results[futures[future]] = future.result()

    return classification_results


def _classify_one_column(
    column_info,
    rule_catalog,
    table_default_mode="auto_accept",
):
    try:
        return classify_column(
            column_info,
            rule_catalog,
            table_default_mode=table_default_mode,
        )
    except Exception as exc:
        return _classification_error_result(
            column_info=column_info,
            failure_reason=str(exc),
            table_default_mode=table_default_mode,
        )


def _classification_error_result(
    column_info,
    failure_reason,
    table_default_mode="auto_accept",
):
    return {
        "table_name": column_info.get("table_name", ""),
        "column_name": column_info.get("column_name", ""),
        "column_type": column_info.get("column_type", ""),
        "column_description": column_info.get("column_description", ""),
        "classification_path": "",
        "security_level": "",
        "level_name": "",
        "sharing_policy": "",
        "open_policy": "",
        "basis": "分类工具调用失败，需要人工复核。",
        "confidence": 0,
        "review_required": True,
        "failure_reason": failure_reason,
        "table_default_mode": table_default_mode,
        "candidate_paths": [],
    }


def _search_hints_batch_size():
    try:
        return max(1, int(os.getenv("SEARCH_HINTS_BATCH_SIZE", "3")))
    except ValueError:
        return 3


def _classifier_workers():
    try:
        return max(1, int(os.getenv("CLASSIFIER_WORKERS", "3")))
    except ValueError:
        return 3


def _error_result(agent_name, message, details):
    return {
        "agent_name": agent_name,
        "status": "error",
        "message": message,
        "details": details,
    }


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run the Excel-rule-driven column classification agent."
    )
    parser.add_argument(
        "--input",
        default=None,
        help="CSV or Excel file containing database column metadata.",
    )
    parser.add_argument(
        "--rules",
        default=None,
        help="Excel file containing classification and level rules.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Markdown report output path.",
    )
    parser.add_argument(
        "--rule-context",
        default=None,
        help="Optional workbook that adds searchable context for rule paths.",
    )
    parser.add_argument(
        "--experience-hints",
        default=None,
        help="Optional CSV/XLSX with configurable industry experience hints.",
    )
    parser.add_argument(
        "--table-metadata",
        default=None,
        help=(
            "Optional CSV/XLSX with table-level business context and default "
            "path priors."
        ),
    )
    parser.add_argument(
        "--search-hints-mode",
        choices=sorted(SEARCH_HINTS_MODES),
        default=os.getenv("LLM_SEARCH_HINTS_MODE", "off"),
        help="Whether to use LLM-generated search hints for candidate recall.",
    )
    parser.add_argument(
        "--search-hints-batch-size",
        type=int,
        default=_search_hints_batch_size(),
        help="How many columns to send in one search-hint request.",
    )
    parser.add_argument(
        "--table-context-mode",
        choices=sorted(TABLE_CONTEXT_MODES),
        default="auto",
        help="Whether to add generic same-table candidate context.",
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
        "--classifier-workers",
        type=int,
        default=_classifier_workers(),
        help="How many classifier LLM requests to run concurrently.",
    )
    return parser.parse_args()


def resolve_paths(args):
    input_path = args.input or _prompt_path(
        label="column metadata file",
        default_path=DEFAULT_INPUT,
    )
    rules_path = args.rules or _prompt_path(
        label="rule Excel file",
        default_path=DEFAULT_RULES,
    )
    output_path = args.output or _prompt_path(
        label="Markdown report output",
        default_path=DEFAULT_OUTPUT,
    )

    return input_path, rules_path, output_path


def _prompt_path(label, default_path):
    prompt = f"Please enter {label} path [default: {default_path}]: "
    value = input(prompt).strip()
    return value or str(default_path)


if __name__ == "__main__":
    args = parse_args()
    input_path, rules_path, output_path = resolve_paths(args)
    final_result = run_agent(
        input_path=input_path,
        rules_path=rules_path,
        output_path=output_path,
        rule_context_path=args.rule_context,
        experience_hints_path=args.experience_hints,
        table_metadata_path=args.table_metadata,
        search_hints_mode=args.search_hints_mode,
        search_hints_batch_size=args.search_hints_batch_size,
        table_context_mode=args.table_context_mode,
        table_default_mode=args.table_default_mode,
        classifier_workers=args.classifier_workers,
    )

    print("\nFinal Agent Result:")
    print(json.dumps(final_result, indent=2, ensure_ascii=False, default=str))
