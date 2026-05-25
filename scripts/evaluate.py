import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
DEFAULT_INPUT = PROJECT_ROOT / "data" / "examples" / "eval_column_metadata.csv"
DEFAULT_RULES = Path("/Users/ericcai/Desktop/internfiles/分类分级标准.xlsx")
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
RESULT_COLUMNS = [
    "table_name",
    "column_name",
    "expected_classification_path",
    "actual_classification_path",
    "expected_security_level",
    "actual_security_level",
    "expected_review_required",
    "actual_review_required",
    "path_ok",
    "level_ok",
    "review_ok",
    "all_ok",
    "confidence",
    "failure_reason",
    "table_default_mode",
    "expected_candidate_rank",
    "top_5_candidates",
    "basis",
    "decision_stage",
    "decision_reason",
    "decision_evidence",
    "top_candidate_trace",
    "candidate_count",
    "visible_candidate_count",
    "candidate_recall_seconds",
    "classifier_llm_seconds",
    "total_elapsed_seconds",
    "classifier_model",
]
SEARCH_HINTS_MODES = {"off", "always", "auto"}
TABLE_CONTEXT_MODES = {"off", "auto"}
TABLE_DEFAULT_MODES = {"off", "hint_only", "auto_accept"}


def main():
    args = parse_args()
    os.environ["LLM_SEARCH_HINTS_MODE"] = args.search_hints_mode
    sys.path.insert(0, str(SRC_DIR))

    from classifier import classify_column
    from llm.metrics import get_metrics, reset_metrics
    from rules import load_rule_catalog
    from hints.table_metadata import (
        enrich_column_infos_with_table_metadata,
        load_table_metadata,
    )

    eval_df = _read_eval_input(args.input)
    eval_df = _slice_eval_input(
        df=eval_df,
        offset=args.offset,
        limit=args.limit,
    )
    rule_catalog = load_rule_catalog(
        args.rules,
        rule_context_path=args.rule_context,
        experience_hints_path=args.experience_hints,
    )

    reset_metrics()
    started_at = time.perf_counter()
    eval_rows = list(eval_df.iterrows())
    column_infos = [_column_info(row) for _, row in eval_rows]
    table_metadata_status = _prepare_table_metadata(
        args.table_metadata,
        column_infos,
        load_table_metadata,
        enrich_column_infos_with_table_metadata,
        quiet=args.quiet,
    )
    search_hints_status = rule_catalog.prepare_search_hints(
        column_infos,
        batch_size=args.search_hints_batch_size,
    )
    if not args.quiet:
        _print_search_hints_status(search_hints_status)
    table_context_status = {"enabled": False}
    table_context_seconds = 0.0
    if args.table_context_mode != "off":
        table_context_started_at = time.perf_counter()
        table_context_status = rule_catalog.prepare_table_profiles(column_infos)
        table_context_seconds = time.perf_counter() - table_context_started_at
        if not args.quiet:
            _print_table_context_status(table_context_status, table_context_seconds)

    results = _evaluate_rows(
        eval_rows=eval_rows,
        column_infos=column_infos,
        rule_catalog=rule_catalog,
        classify_column=classify_column,
        workers=args.classifier_workers,
        quiet=args.quiet,
        table_default_mode=args.table_default_mode,
    )

    elapsed_seconds = time.perf_counter() - started_at
    result_df = pd.DataFrame(results, columns=RESULT_COLUMNS)
    metrics = get_metrics()
    summary = _build_summary(
        result_df=result_df,
        input_path=args.input,
        rules_path=args.rules,
        rule_context_path=args.rule_context,
        elapsed_seconds=elapsed_seconds,
        metrics=metrics,
        search_hints_mode=args.search_hints_mode,
        table_context_mode=args.table_context_mode,
        table_context_status=table_context_status,
        table_context_seconds=table_context_seconds,
        table_metadata_path=args.table_metadata,
        table_metadata_status=table_metadata_status,
        table_default_mode=args.table_default_mode,
        experience_hints_path=args.experience_hints,
        experience_hints_count=len(rule_catalog.experience_hints),
        classifier_workers=args.classifier_workers,
    )

    _print_summary(summary, result_df)

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        result_df.to_csv(output_path, index=False)
        print(f"\nDetail CSV: {output_path}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Evaluate column classification against expected labels."
    )
    parser.add_argument(
        "--input",
        default=str(DEFAULT_INPUT),
        help="Evaluation CSV with metadata columns and expected_* labels.",
    )
    parser.add_argument(
        "--rules",
        default=str(DEFAULT_RULES),
        help="Rule Excel path.",
    )
    parser.add_argument(
        "--rule-context",
        default=None,
        help=(
            "Optional rule context workbook with classification_rules and "
            "rule_context sheets. With --rules, it supplements matching paths."
        ),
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
        help=(
            "Optional CSV/XLSX with table_name, table_business_description, "
            "subject_type, business_domain, default_classification_path, "
            "and confidence columns."
        ),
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
        help=(
            "Optional CSV/XLSX with configurable experience hints for low-semantics "
            "fields such as time/date/id columns."
        ),
    )
    parser.add_argument(
        "--classifier-workers",
        type=int,
        default=_env_int("CLASSIFIER_WORKERS", 3),
        help="How many classifier LLM requests to run concurrently.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional per-row evaluation CSV output path.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only evaluate this many rows after applying --offset.",
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Skip this many rows before evaluation.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-row progress logs.",
    )
    return parser.parse_args()


def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _read_eval_input(input_path):
    df = pd.read_csv(input_path).fillna("")
    required_columns = METADATA_COLUMNS + EXPECTED_COLUMNS
    missing_columns = [
        column for column in required_columns
        if column not in df.columns
    ]
    if missing_columns:
        raise ValueError(
            "Evaluation input is missing required columns: "
            + ", ".join(missing_columns)
        )

    return df


def _slice_eval_input(df, offset, limit):
    if offset < 0:
        raise ValueError("--offset must be >= 0.")

    if limit is not None and limit < 0:
        raise ValueError("--limit must be >= 0.")

    if limit is None:
        return df.iloc[offset:].copy()

    return df.iloc[offset : offset + limit].copy()


def _column_info(row):
    return {
        column: _clean_value(row[column])
        for column in METADATA_COLUMNS
    }


def _prepare_table_metadata(
    table_metadata_path,
    column_infos,
    load_table_metadata,
    enrich_column_infos_with_table_metadata,
    quiet,
):
    if not table_metadata_path:
        return {"enabled": False}

    metadata_by_table = load_table_metadata(table_metadata_path)
    status = enrich_column_infos_with_table_metadata(
        column_infos,
        metadata_by_table,
    )
    if not quiet:
        _print_table_metadata_status(table_metadata_path, status)
    return status


def _evaluate_rows(
    eval_rows,
    column_infos,
    rule_catalog,
    classify_column,
    workers,
    quiet,
    table_default_mode,
):
    workers = max(1, int(workers or 1))
    total_rows = len(eval_rows)
    if workers == 1 or total_rows <= 1:
        return _evaluate_rows_sequential(
            eval_rows=eval_rows,
            column_infos=column_infos,
            rule_catalog=rule_catalog,
            classify_column=classify_column,
            quiet=quiet,
            table_default_mode=table_default_mode,
        )

    if not quiet:
        print(f"[Classifier] workers={workers}", flush=True)

    results = [None] * total_rows
    futures = {}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for index, ((_, row), column_info) in enumerate(zip(eval_rows, column_infos)):
            if not quiet:
                _print_row_start(index + 1, total_rows, column_info)

            future = executor.submit(
                _classify_and_compare,
                classify_column,
                column_info,
                rule_catalog,
                row,
                table_default_mode,
            )
            futures[future] = index

        for future in as_completed(futures):
            index = futures[future]
            compared, elapsed_seconds = future.result()
            results[index] = compared
            if not quiet:
                _print_row_finish(
                    compared=compared,
                    elapsed_seconds=elapsed_seconds,
                )

    return results


def _evaluate_rows_sequential(
    eval_rows,
    column_infos,
    rule_catalog,
    classify_column,
    quiet,
    table_default_mode,
):
    results = []
    total_rows = len(eval_rows)
    for position, ((_, row), column_info) in enumerate(
        zip(eval_rows, column_infos),
        start=1,
    ):
        if not quiet:
            _print_row_start(position, total_rows, column_info)

        compared, elapsed_seconds = _classify_and_compare(
            classify_column=classify_column,
            column_info=column_info,
            rule_catalog=rule_catalog,
            row=row,
            table_default_mode=table_default_mode,
        )
        results.append(compared)

        if not quiet:
            _print_row_finish(
                compared=compared,
                elapsed_seconds=elapsed_seconds,
            )

    return results


def _classify_and_compare(
    classify_column,
    column_info,
    rule_catalog,
    row,
    table_default_mode,
):
    row_started_at = time.perf_counter()
    actual = classify_column(
        column_info,
        rule_catalog,
        table_default_mode=table_default_mode,
    )
    compared = _compare_result(row, actual)
    return compared, time.perf_counter() - row_started_at


def _print_row_start(position, total_rows, column_info):
    table_name = column_info.get("table_name", "")
    column_name = column_info.get("column_name", "")
    print(
        f"[{position}/{total_rows}] Classifying {table_name}.{column_name} ...",
        flush=True,
    )


def _print_search_hints_status(status):
    if not status.get("enabled"):
        return

    print(
        "[SearchHints] mode={mode} weak_columns={candidate_columns} "
        "batch_size={batch_size} batch_calls={batch_calls}".format(**status),
        flush=True,
    )


def _print_table_context_status(status, elapsed_seconds):
    if not status.get("enabled"):
        return

    print(
        "[TableContext] tables={tables} profiled_tables={profiled_tables} "
        "elapsed={elapsed:.2f}s".format(elapsed=elapsed_seconds, **status),
        flush=True,
    )


def _print_table_metadata_status(path, status):
    if not status.get("enabled"):
        print(f"[TableMetadata] path={path} loaded=0 matched_columns=0", flush=True)
        return

    print(
        "[TableMetadata] "
        f"path={path} "
        f"tables={status.get('tables', 0)} "
        f"matched_tables={status.get('matched_tables', 0)} "
        f"matched_columns={status.get('matched_columns', 0)}",
        flush=True,
    )


def _print_row_finish(compared, elapsed_seconds):
    status = "ok" if compared["all_ok"] else "mismatch"
    if compared["actual_review_required"]:
        status = "review"

    reason = compared["failure_reason"]
    if reason:
        reason = f" reason={reason}"

    print(
        "  -> {table}.{column} {status} path={path} level={level} review={review} "
        "rank={rank} elapsed={elapsed:.2f}s{reason}".format(
            table=compared["table_name"],
            column=compared["column_name"],
            status=status,
            path=compared["actual_classification_path"] or "<empty>",
            level=compared["actual_security_level"] or "<empty>",
            review=compared["actual_review_required"],
            rank=compared["expected_candidate_rank"],
            elapsed=elapsed_seconds,
            reason=reason,
        ),
        flush=True,
    )
    print(
        "     candidates={candidate_count}/{visible_count} "
        "recall={candidate_recall:.2f}s llm={llm_elapsed:.2f}s "
        "model={model}".format(
            candidate_count=compared["candidate_count"],
            visible_count=compared["visible_candidate_count"],
            candidate_recall=compared["candidate_recall_seconds"],
            llm_elapsed=compared["classifier_llm_seconds"],
            model=compared["classifier_model"] or "<unknown>",
        ),
        flush=True,
    )
    decision = compared.get("decision_stage") or "<unknown>"
    evidence = compared.get("decision_evidence") or ""
    print(
        "     decision={decision} evidence={evidence}".format(
            decision=decision,
            evidence=_truncate_trace(evidence),
        ),
        flush=True,
    )


def _compare_result(row, actual):
    expected_path = _clean_value(row["expected_classification_path"])
    expected_level = _clean_value(row["expected_security_level"])
    expected_review = _to_bool(row["expected_review_required"])
    actual_path = _clean_value(actual.get("classification_path", ""))
    actual_level = _clean_value(actual.get("security_level", ""))
    actual_review = bool(actual.get("review_required", False))
    candidate_diagnostics = actual.get("candidate_diagnostics", [])
    expected_candidate_rank = _candidate_rank(
        expected_path=expected_path,
        candidate_diagnostics=candidate_diagnostics,
    )

    path_ok = actual_path == expected_path
    level_ok = actual_level == expected_level
    review_ok = actual_review == expected_review

    return {
        "table_name": _clean_value(row["table_name"]),
        "column_name": _clean_value(row["column_name"]),
        "expected_classification_path": expected_path,
        "actual_classification_path": actual_path,
        "expected_security_level": expected_level,
        "actual_security_level": actual_level,
        "expected_review_required": expected_review,
        "actual_review_required": actual_review,
        "path_ok": path_ok,
        "level_ok": level_ok,
        "review_ok": review_ok,
        "all_ok": path_ok and level_ok and review_ok,
        "confidence": actual.get("confidence", 0),
        "failure_reason": actual.get("failure_reason", ""),
        "table_default_mode": actual.get("table_default_mode", ""),
        "expected_candidate_rank": expected_candidate_rank,
        "top_5_candidates": _format_top_candidates(candidate_diagnostics, 5),
        "basis": actual.get("basis", ""),
        "decision_stage": actual.get("decision_stage", ""),
        "decision_reason": actual.get("decision_reason", ""),
        "decision_evidence": actual.get("decision_evidence", ""),
        "top_candidate_trace": actual.get("top_candidate_trace", ""),
        "candidate_count": actual.get("candidate_count", len(candidate_diagnostics)),
        "visible_candidate_count": actual.get("visible_candidate_count", 0),
        "candidate_recall_seconds": actual.get("candidate_recall_seconds", 0),
        "classifier_llm_seconds": actual.get("classifier_llm_seconds", 0),
        "total_elapsed_seconds": actual.get("total_elapsed_seconds", 0),
        "classifier_model": actual.get("classifier_model", ""),
    }


def _build_summary(
    result_df,
    input_path,
    rules_path,
    rule_context_path,
    elapsed_seconds,
    metrics,
    search_hints_mode,
    table_context_mode,
    table_context_status,
    table_context_seconds,
    table_metadata_path,
    table_metadata_status,
    table_default_mode,
    experience_hints_path,
    experience_hints_count,
    classifier_workers,
):
    total = len(result_df)
    classified = int(result_df["actual_classification_path"].astype(bool).sum())
    review_required = int(result_df["actual_review_required"].sum())

    return {
        "input": input_path,
        "rules": rules_path,
        "rule_context": rule_context_path or "",
        "search_hints_mode": search_hints_mode,
        "table_metadata": table_metadata_path or "",
        "table_metadata_tables": table_metadata_status.get("tables", 0),
        "table_metadata_matched_tables": table_metadata_status.get("matched_tables", 0),
        "table_metadata_matched_columns": table_metadata_status.get("matched_columns", 0),
        "table_default_mode": table_default_mode,
        "experience_hints": experience_hints_path or "",
        "experience_hints_count": experience_hints_count,
        "table_context_mode": table_context_mode,
        "table_context_tables": table_context_status.get("profiled_tables", 0),
        "table_context_seconds": round(table_context_seconds, 2),
        "classifier_workers": classifier_workers,
        "total": total,
        "classified": classified,
        "review_required": review_required,
        "path_accuracy": _mean(result_df["path_ok"]),
        "level_accuracy": _mean(result_df["level_ok"]),
        "review_accuracy": _mean(result_df["review_ok"]),
        "all_accuracy": _mean(result_df["all_ok"]),
        "search_hints_llm_calls": metrics.get("search_hints_llm_calls", 0),
        "search_hints_llm_seconds": round(metrics.get("search_hints_llm_seconds", 0), 2),
        "program_auto_accepts": metrics.get("program_auto_accepts", 0),
        "classifier_llm_calls": metrics.get("classifier_llm_calls", 0),
        "classifier_llm_seconds": round(metrics.get("classifier_llm_seconds", 0), 2),
        "elapsed_seconds": round(elapsed_seconds, 2),
    }


def _print_summary(summary, result_df):
    print("Evaluation Summary")
    print(f"input: {summary['input']}")
    print(f"rules: {summary['rules']}")
    if summary.get("rule_context"):
        print(f"rule_context: {summary['rule_context']}")
    print(f"search_hints_mode: {summary['search_hints_mode']}")
    if summary.get("table_metadata"):
        print(f"table_metadata: {summary['table_metadata']}")
        print(f"table_metadata_tables: {summary['table_metadata_tables']}")
        print(
            "table_metadata_matched_tables: "
            f"{summary['table_metadata_matched_tables']}"
        )
        print(
            "table_metadata_matched_columns: "
            f"{summary['table_metadata_matched_columns']}"
        )
    if summary.get("experience_hints"):
        print(f"experience_hints: {summary['experience_hints']}")
        print(f"experience_hints_count: {summary['experience_hints_count']}")
    print(f"table_default_mode: {summary['table_default_mode']}")
    print(f"table_context_mode: {summary['table_context_mode']}")
    print(f"table_context_tables: {summary['table_context_tables']}")
    print(f"table_context_seconds: {summary['table_context_seconds']}")
    print(f"classifier_workers: {summary['classifier_workers']}")
    print(f"total: {summary['total']}")
    print(f"classified: {summary['classified']}")
    print(f"review_required: {summary['review_required']}")
    print(f"path_accuracy: {summary['path_accuracy']:.4f}")
    print(f"level_accuracy: {summary['level_accuracy']:.4f}")
    print(f"review_accuracy: {summary['review_accuracy']:.4f}")
    print(f"all_accuracy: {summary['all_accuracy']:.4f}")
    print(f"search_hints_llm_calls: {summary['search_hints_llm_calls']}")
    print(f"search_hints_llm_seconds: {summary['search_hints_llm_seconds']}")
    print(f"program_auto_accepts: {summary['program_auto_accepts']}")
    print(f"classifier_llm_calls: {summary['classifier_llm_calls']}")
    print(f"classifier_llm_seconds: {summary['classifier_llm_seconds']}")
    print(f"elapsed_seconds: {summary['elapsed_seconds']}")

    mismatches = result_df[~result_df["all_ok"]]
    if mismatches.empty:
        print("\nMismatches: 0")
        return

    print(f"\nMismatches: {len(mismatches)}")
    for _, row in mismatches.iterrows():
        print(
            "- {table}.{column}: expected=({expected_path}, {expected_level}, review={expected_review}) "
            "actual=({actual_path}, {actual_level}, review={actual_review}) "
            "candidate_rank={candidate_rank} reason={reason}".format(
                table=row["table_name"],
                column=row["column_name"],
                expected_path=row["expected_classification_path"],
                expected_level=row["expected_security_level"],
                expected_review=row["expected_review_required"],
                actual_path=row["actual_classification_path"],
                actual_level=row["actual_security_level"],
                actual_review=row["actual_review_required"],
                candidate_rank=row["expected_candidate_rank"],
                reason=row["failure_reason"],
            )
        )


def _mean(series):
    if len(series) == 0:
        return 0.0

    return float(series.mean())


def _to_bool(value):
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _candidate_rank(expected_path, candidate_diagnostics):
    if not expected_path:
        return 0

    for candidate in candidate_diagnostics:
        if candidate.get("classification_path") == expected_path:
            return candidate.get("rank", 0)

    return 0


def _format_top_candidates(candidate_diagnostics, limit):
    values = []
    for candidate in candidate_diagnostics[:limit]:
        sources = "+".join(candidate.get("sources", [])) or "semantic_score"
        values.append(
            "{rank}:{score}:{sources}:{path}".format(
                rank=candidate.get("rank", ""),
                score=candidate.get("score", ""),
                sources=sources,
                path=candidate.get("classification_path", ""),
            )
        )

    return " | ".join(values)


def _truncate_trace(value, limit=180):
    value = str(value or "").strip()
    if len(value) <= limit:
        return value

    return value[: limit - 3] + "..."


def _clean_value(value):
    return str(value or "").strip()


if __name__ == "__main__":
    main()
