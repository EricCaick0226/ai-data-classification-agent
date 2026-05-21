import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from agent_executor import execute_tool


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = PROJECT_ROOT / "data" / "sample_column_metadata.csv"
DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "classification_report.md"


def create_plan(input_path, rules_path, output_path):
    return [
        {
            "step": 1,
            "tool_name": "read_column_metadata",
            "purpose": "Read database column metadata from CSV or Excel.",
            "args": {"file_path": input_path},
        },
        {
            "step": 2,
            "tool_name": "load_rule_catalog",
            "purpose": "Load classification and level rules from rule Excel.",
            "args": {"excel_path": rules_path},
        },
        {
            "step": 3,
            "tool_name": "classify_column",
            "purpose": "Classify each column with single-column LLM classification.",
            "args": {},
        },
        {
            "step": 4,
            "tool_name": "generate_report",
            "purpose": "Generate standardized Markdown classification report.",
            "args": {"output_path": output_path},
        },
    ]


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
):
    agent_name = "ColumnClassificationAgent"

    print(f"\nAgent: {agent_name}")
    print("[Agent] Building a single-task column classification plan...")

    plan = create_plan(
        input_path=input_path,
        rules_path=rules_path,
        output_path=output_path,
    )
    for step in plan:
        print(f"[Agent] {step['step']}. {step['tool_name']}: {step['purpose']}")

    print("\n[Executor] Calling tool: read_column_metadata")
    metadata_result = execute_tool("read_column_metadata", file_path=input_path)
    if metadata_result["status"] != "success":
        return _error_result(agent_name, "Failed to read column metadata.", metadata_result)

    column_infos = metadata_result["result"]
    print(f"[Executor] Loaded {len(column_infos)} columns.")

    print("\n[Executor] Calling tool: load_rule_catalog")
    rules_result = execute_tool("load_rule_catalog", excel_path=rules_path)
    if rules_result["status"] != "success":
        return _error_result(agent_name, "Failed to load rule Excel.", rules_result)

    rule_catalog = rules_result["result"]
    print(
        "[Executor] Loaded "
        f"{len(rule_catalog.classification_rules)} classification rules and "
        f"{len(rule_catalog.level_rules)} level rules."
    )
    if rule_catalog.match_profile_status:
        print(
            "[Executor] LLM match profile: "
            f"{rule_catalog.match_profile_status['source']}, "
            f"updated_rules={rule_catalog.match_profile_status['updated_rules']}."
        )

    search_hints_status = rule_catalog.prepare_search_hints(
        column_infos,
        batch_size=_search_hints_batch_size(),
    )
    if search_hints_status.get("enabled"):
        print(
            "[Executor] LLM search hints: "
            f"{search_hints_status['mode']}, "
            f"weak_columns={search_hints_status['candidate_columns']}, "
            f"batch_calls={search_hints_status['batch_calls']}."
        )

    classification_results = _classify_each_column(
        column_infos=column_infos,
        rule_catalog=rule_catalog,
    )

    print(f"[Executor] Processed {len(classification_results)} columns.")

    print("\n[Executor] Calling tool: generate_report")
    report_result = execute_tool(
        "generate_report",
        results=classification_results,
        output_path=output_path,
    )
    if report_result["status"] != "success":
        return _error_result(agent_name, "Failed to generate report.", report_result)

    report_path = report_result["result"]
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
        },
        "plan": plan,
        "tools_used": [
            "read_column_metadata",
            "load_rule_catalog",
            "classify_column",
            "generate_report",
        ],
        "summary": summary,
        "results": classification_results,
        "message": "Column classification completed.",
    }


def _classify_each_column(column_infos, rule_catalog):
    print("\n[Executor] Calling tool: classify_column for each column")
    workers = _classifier_workers()
    if workers > 1 and len(column_infos) > 1:
        print(f"[Executor] Classifier workers: {workers}")
        return _classify_each_column_parallel(
            column_infos=column_infos,
            rule_catalog=rule_catalog,
            workers=workers,
        )

    classification_results = []
    for column_info in column_infos:
        classification_results.append(_classify_one_column(column_info, rule_catalog))

    return classification_results


def _classify_each_column_parallel(column_infos, rule_catalog, workers):
    classification_results = [None] * len(column_infos)
    futures = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for index, column_info in enumerate(column_infos):
            future = executor.submit(_classify_one_column, column_info, rule_catalog)
            futures[future] = index

        for future in as_completed(futures):
            classification_results[futures[future]] = future.result()

    return classification_results


def _classify_one_column(column_info, rule_catalog):
    classify_result = execute_tool(
        "classify_column",
        column_info=column_info,
        rule_catalog=rule_catalog,
    )

    if classify_result["status"] == "success":
        return classify_result["result"]

    return _classification_error_result(
        column_info=column_info,
        failure_reason=classify_result.get("message", "Classification failed."),
    )


def _classification_error_result(column_info, failure_reason):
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
        "candidate_paths": [],
    }


def _search_hints_batch_size():
    try:
        return max(1, int(os.getenv("SEARCH_HINTS_BATCH_SIZE", "5")))
    except ValueError:
        return 5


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
    )

    print("\nFinal Agent Result:")
    print(json.dumps(final_result, indent=2, ensure_ascii=False, default=str))
