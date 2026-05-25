import argparse
import os
import re
import sys
import time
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
SEARCH_HINTS_MODES = {"off", "always", "auto"}
TABLE_CONTEXT_MODES = {"off", "auto"}


def main():
    args = parse_args()
    os.environ["LLM_SEARCH_HINTS_MODE"] = args.search_hints_mode
    if args.show_search_hints_raw:
        os.environ["SEARCH_HINTS_DEBUG_RAW"] = "1"
    sys.path.insert(0, str(SRC_DIR))

    from llm.metrics import get_metrics, reset_metrics
    from rules import (
        WIDE_MIN_CANDIDATE_SCORE,
        _build_column_search_text,
        _column_search_hints_key,
        _partial_chinese_overlap_score,
        _score_rules,
        _search_hint_weight,
        _should_prepare_search_hints,
        _term_match_weight,
        load_rule_catalog,
    )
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
    eval_rows = list(eval_df.iterrows())
    column_infos = [_column_info(row) for _, row in eval_rows]
    table_metadata_status = _prepare_table_metadata(
        args.table_metadata,
        column_infos,
        load_table_metadata,
        enrich_column_infos_with_table_metadata,
    )
    search_hints_started_at = time.perf_counter()
    search_hints_status = rule_catalog.prepare_search_hints(
        column_infos,
        batch_size=args.search_hints_batch_size,
    )
    search_hints_prepare_seconds = time.perf_counter() - search_hints_started_at
    _print_search_hints_status(search_hints_status, search_hints_prepare_seconds)
    table_context_status = {"enabled": False}
    table_context_prepare_seconds = 0.0
    if args.table_context_mode != "off":
        table_context_started_at = time.perf_counter()
        table_context_status = rule_catalog.prepare_table_profiles(
            column_infos,
            candidate_limit=args.candidate_limit,
        )
        table_context_prepare_seconds = (
            time.perf_counter() - table_context_started_at
        )
        _print_table_context_status(
            table_context_status,
            table_context_prepare_seconds,
        )
    if args.show_search_hints or args.show_search_hints_raw:
        _print_search_hints_details(
            eval_rows=eval_rows,
            column_infos=column_infos,
            rule_catalog=rule_catalog,
            candidate_limit=args.candidate_limit,
            helpers={
                "build_column_search_text": _build_column_search_text,
                "column_search_hints_key": _column_search_hints_key,
                "score_rules": _score_rules,
                "should_prepare_search_hints": _should_prepare_search_hints,
                "wide_min_candidate_score": WIDE_MIN_CANDIDATE_SCORE,
            },
        )

    rows = []
    for (_, row), column_info in zip(eval_rows, column_infos):
        candidates = rule_catalog.get_candidate_rules(
            column_info,
            limit=args.candidate_limit,
        )
        rows.append(_compare_candidates(row, column_info, candidates))

    result_df = pd.DataFrame(rows)
    summary = _build_summary(
        result_df=result_df,
        input_path=args.input,
        rules_path=args.rules,
        rule_context_path=args.rule_context,
        candidate_limit=args.candidate_limit,
        search_hints_mode=args.search_hints_mode,
        table_context_mode=args.table_context_mode,
        table_context_status=table_context_status,
        table_context_seconds=table_context_prepare_seconds,
        table_metadata_path=args.table_metadata,
        table_metadata_status=table_metadata_status,
        experience_hints_path=args.experience_hints,
        experience_hints_count=len(rule_catalog.experience_hints),
        metrics=get_metrics(),
    )
    _print_summary(summary, result_df)
    if args.show_miss_diagnostics:
        _print_miss_diagnostics(
            result_df=result_df,
            eval_rows=eval_rows,
            column_infos=column_infos,
            rule_catalog=rule_catalog,
            candidate_limit=args.candidate_limit,
            diagnostic_top=args.diagnostic_top,
            helpers={
                "build_column_search_text": _build_column_search_text,
                "column_search_hints_key": _column_search_hints_key,
                "partial_chinese_overlap_score": _partial_chinese_overlap_score,
                "score_rules": _score_rules,
                "search_hint_weight": _search_hint_weight,
                "should_prepare_search_hints": _should_prepare_search_hints,
                "term_match_weight": _term_match_weight,
            },
        )

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        result_df.to_csv(output_path, index=False)
        print(f"\nDetail CSV: {output_path}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Evaluate candidate recall before final LLM classification."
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
        "--ai-rules",
        dest="rule_context",
        default=None,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=20,
        help="How many candidate rules to recall per column.",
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
        "--experience-hints",
        default=None,
        help=(
            "Optional CSV/XLSX with configurable experience hints for low-semantics "
            "fields such as time/date/id columns."
        ),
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
        "--output",
        default=None,
        help="Optional per-row candidate evaluation CSV output path.",
    )
    parser.add_argument(
        "--show-search-hints",
        action="store_true",
        help=(
            "Print fields that triggered search hints, the returned hints, "
            "and the post-hint candidate rank."
        ),
    )
    parser.add_argument(
        "--show-search-hints-raw",
        action="store_true",
        help=(
            "Print raw search-hints LLM responses, parsed JSON, and cleaned hints."
        ),
    )
    parser.add_argument(
        "--show-miss-diagnostics",
        action="store_true",
        help=(
            "Print score-source diagnostics for candidate misses, including matched "
            "terms and source metadata weights."
        ),
    )
    parser.add_argument(
        "--diagnostic-top",
        type=int,
        default=5,
        help="How many top candidates to show per miss when diagnostics are enabled.",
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
):
    if not table_metadata_path:
        return {"enabled": False}

    metadata_by_table = load_table_metadata(table_metadata_path)
    status = enrich_column_infos_with_table_metadata(
        column_infos,
        metadata_by_table,
    )
    _print_table_metadata_status(table_metadata_path, status)
    return status


def _compare_candidates(row, column_info, candidates):
    expected_path = _clean_value(row["expected_classification_path"])
    expected_review = _to_bool(row["expected_review_required"])
    candidate_paths = [
        candidate["classification_path"]
        for candidate in candidates
    ]
    candidate_rank = _candidate_rank(expected_path, candidate_paths)
    resolvability = _field_resolvability(column_info, candidates)

    return {
        "table_name": _clean_value(row["table_name"]),
        "column_name": _clean_value(row["column_name"]),
        "field_resolvability": resolvability["field_resolvability"],
        "review_reason": resolvability["review_reason"],
        "expected_classification_path": expected_path,
        "expected_review_required": expected_review,
        "candidate_count": len(candidate_paths),
        "candidate_rank": candidate_rank,
        "recall_at_5": _within_rank(candidate_rank, 5),
        "recall_at_10": _within_rank(candidate_rank, 10),
        "recall_at_20": _within_rank(candidate_rank, 20),
        "review_candidate_empty_ok": expected_review and not candidate_paths,
        "top_candidate": candidate_paths[0] if candidate_paths else "",
        "top_5_candidates": " | ".join(candidate_paths[:5]),
    }


def _build_summary(
    result_df,
    input_path,
    rules_path,
    rule_context_path,
    candidate_limit,
    search_hints_mode,
    table_context_mode,
    table_context_status,
    table_context_seconds,
    table_metadata_path,
    table_metadata_status,
    experience_hints_path,
    experience_hints_count,
    metrics,
):
    labeled_df = result_df[result_df["expected_classification_path"].astype(bool)]
    review_df = result_df[result_df["expected_review_required"]]
    auto_df = result_df[result_df["field_resolvability"] == "auto"]
    auto_labeled_df = auto_df[auto_df["expected_classification_path"].astype(bool)]

    return {
        "input": input_path,
        "rules": rules_path,
        "rule_context": rule_context_path or "",
        "candidate_limit": candidate_limit,
        "search_hints_mode": search_hints_mode,
        "table_metadata": table_metadata_path or "",
        "table_metadata_tables": table_metadata_status.get("tables", 0),
        "table_metadata_matched_tables": table_metadata_status.get("matched_tables", 0),
        "table_metadata_matched_columns": table_metadata_status.get("matched_columns", 0),
        "experience_hints": experience_hints_path or "",
        "experience_hints_count": experience_hints_count,
        "table_context_mode": table_context_mode,
        "table_context_tables": table_context_status.get("profiled_tables", 0),
        "table_context_seconds": round(table_context_seconds, 2),
        "search_hints_llm_calls": metrics.get("search_hints_llm_calls", 0),
        "search_hints_llm_seconds": round(metrics.get("search_hints_llm_seconds", 0), 2),
        "total": len(result_df),
        "labeled_total": len(labeled_df),
        "auto_total": len(auto_df),
        "review_recommended_total": int((result_df["field_resolvability"] == "review").sum()),
        "review_expected_total": len(review_df),
        "recall_at_5": _mean(labeled_df["recall_at_5"]),
        "recall_at_10": _mean(labeled_df["recall_at_10"]),
        "recall_at_20": _mean(labeled_df["recall_at_20"]),
        "auto_recall_at_5": _mean(auto_labeled_df["recall_at_5"]),
        "auto_recall_at_10": _mean(auto_labeled_df["recall_at_10"]),
        "auto_recall_at_20": _mean(auto_labeled_df["recall_at_20"]),
        "review_candidate_empty_accuracy": _mean(review_df["review_candidate_empty_ok"]),
        "candidate_miss_count": int((labeled_df["candidate_rank"] == 0).sum()),
    }


def _print_summary(summary, result_df):
    print("Candidate Recall Summary")
    print(f"input: {summary['input']}")
    print(f"rules: {summary['rules']}")
    if summary.get("rule_context"):
        print(f"rule_context: {summary['rule_context']}")
    print(f"candidate_limit: {summary['candidate_limit']}")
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
    print(f"table_context_mode: {summary['table_context_mode']}")
    print(f"table_context_tables: {summary['table_context_tables']}")
    print(f"table_context_seconds: {summary['table_context_seconds']}")
    print(f"search_hints_llm_calls: {summary['search_hints_llm_calls']}")
    print(f"search_hints_llm_seconds: {summary['search_hints_llm_seconds']}")
    print(f"total: {summary['total']}")
    print(f"labeled_total: {summary['labeled_total']}")
    print(f"auto_total: {summary['auto_total']}")
    print(f"review_recommended_total: {summary['review_recommended_total']}")
    print(f"review_expected_total: {summary['review_expected_total']}")
    print(f"recall@5: {summary['recall_at_5']:.4f}")
    print(f"recall@10: {summary['recall_at_10']:.4f}")
    print(f"recall@20: {summary['recall_at_20']:.4f}")
    print(f"auto_recall@5: {summary['auto_recall_at_5']:.4f}")
    print(f"auto_recall@10: {summary['auto_recall_at_10']:.4f}")
    print(f"auto_recall@20: {summary['auto_recall_at_20']:.4f}")
    print(
        "review_candidate_empty_accuracy: "
        f"{summary['review_candidate_empty_accuracy']:.4f}"
    )
    print(f"candidate_miss_count: {summary['candidate_miss_count']}")

    misses = result_df[
        result_df["expected_classification_path"].astype(bool)
        & (result_df["candidate_rank"] == 0)
    ]
    if misses.empty:
        print("\nCandidate misses: 0")
        return

    print(f"\nCandidate misses: {len(misses)}")
    for _, row in misses.iterrows():
        print(
            "- {table}.{column}: expected={expected}; top5={top5}".format(
                table=row["table_name"],
                column=row["column_name"],
                expected=row["expected_classification_path"],
                top5=row["top_5_candidates"],
            )
        )


def _print_search_hints_status(status, elapsed_seconds):
    if not status.get("enabled"):
        return

    print(
        "[SearchHints] mode={mode} hint_columns={candidate_columns} "
        "batch_size={batch_size} batch_calls={batch_calls} "
        "elapsed={elapsed:.2f}s".format(elapsed=elapsed_seconds, **status),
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


def _print_search_hints_details(
    eval_rows,
    column_infos,
    rule_catalog,
    candidate_limit,
    helpers,
):
    build_column_search_text = helpers["build_column_search_text"]
    column_search_hints_key = helpers["column_search_hints_key"]
    score_rules = helpers["score_rules"]
    should_prepare_search_hints = helpers["should_prepare_search_hints"]
    wide_min_candidate_score = helpers["wide_min_candidate_score"]

    details = []
    for position, ((_, row), column_info) in enumerate(
        zip(eval_rows, column_infos),
        start=1,
    ):
        source_text = build_column_search_text(column_info)
        scored_rules = score_rules(source_text, rule_catalog.classification_rules)
        if not should_prepare_search_hints(column_info, scored_rules):
            continue

        positive_candidates = [
            (score, rule) for score, rule in scored_rules
            if score >= wide_min_candidate_score
        ]
        key = column_search_hints_key(column_info)
        hints = rule_catalog.search_hints_by_key.get(key, [])
        candidates = rule_catalog.get_candidate_rules(
            column_info,
            limit=candidate_limit,
        )
        expected_path = _clean_value(row["expected_classification_path"])
        candidate_paths = [
            candidate["classification_path"]
            for candidate in candidates
        ]

        details.append(
            {
                "position": position,
                "table_name": column_info.get("table_name", ""),
                "column_name": column_info.get("column_name", ""),
                "description": column_info.get("column_description", ""),
                "expected_path": expected_path,
                "hints": hints,
                "initial_top_score": positive_candidates[0][0]
                if positive_candidates
                else 0,
                "initial_positive_count": len(positive_candidates),
                "initial_top_5": [
                    rule["classification_path"]
                    for _, rule in positive_candidates[:5]
                ],
                "candidate_rank_after_hints": _candidate_rank(
                    expected_path,
                    candidate_paths,
                ),
                "top_5_after_hints": candidate_paths[:5],
            }
        )

    print(f"\nSearch Hints Details: {len(details)} triggered fields")
    if not details:
        return

    for detail in details:
        print(
            "- #{position} {table}.{column}: {description}".format(
                position=detail["position"],
                table=detail["table_name"],
                column=detail["column_name"],
                description=detail["description"],
            )
        )
        print(f"  expected: {detail['expected_path']}")
        print(
            "  initial: top_score={score} positive_count={count}".format(
                score=round(detail["initial_top_score"], 2),
                count=detail["initial_positive_count"],
            )
        )
        print(
            "  hints: "
            + (" | ".join(detail["hints"]) if detail["hints"] else "<empty>")
        )
        print(
            "  rank_after_hints: "
            + str(detail["candidate_rank_after_hints"])
        )
        print(
            "  initial_top5: "
            + (
                " | ".join(detail["initial_top_5"])
                if detail["initial_top_5"]
                else "<empty>"
            )
        )
        print(
            "  top5_after_hints: "
            + (
                " | ".join(detail["top_5_after_hints"])
                if detail["top_5_after_hints"]
                else "<empty>"
            )
        )


def _print_miss_diagnostics(
    result_df,
    eval_rows,
    column_infos,
    rule_catalog,
    candidate_limit,
    diagnostic_top,
    helpers,
):
    misses = result_df[
        result_df["expected_classification_path"].astype(bool)
        & (result_df["candidate_rank"] == 0)
    ]
    if misses.empty:
        print("\nMiss Diagnostics: 0")
        return

    build_column_search_text = helpers["build_column_search_text"]
    column_search_hints_key = helpers["column_search_hints_key"]
    partial_chinese_overlap_score = helpers["partial_chinese_overlap_score"]
    search_hint_weight = helpers["search_hint_weight"]
    should_prepare_search_hints = helpers["should_prepare_search_hints"]
    score_rules = helpers["score_rules"]
    term_match_weight = helpers["term_match_weight"]

    diagnostic_top = max(1, diagnostic_top)
    print(f"\nMiss Diagnostics: {len(misses)}")
    for result_index, miss in misses.iterrows():
        position = int(result_index) + 1
        _, row = eval_rows[int(result_index)]
        column_info = column_infos[int(result_index)]
        expected_path = _clean_value(row["expected_classification_path"])

        base_source = build_column_search_text(column_info)
        base_scores = score_rules(base_source, rule_catalog.classification_rules)
        hints = []
        source_text = base_source
        if should_prepare_search_hints(column_info, base_scores):
            hints_key = column_search_hints_key(column_info)
            hints = rule_catalog.search_hints_by_key.get(hints_key, [])
            if hints:
                source_text = build_column_search_text(
                    column_info,
                    extra_values=hints,
                    extra_weight=search_hint_weight(column_info, base_scores),
                )

        candidates = rule_catalog.get_candidate_rules(
            column_info,
            limit=candidate_limit,
        )
        expected_rule = rule_catalog.get_rule_by_path(expected_path)

        print(
            "\n- #{position} {table}.{column}: {description}".format(
                position=position,
                table=column_info.get("table_name", ""),
                column=column_info.get("column_name", ""),
                description=column_info.get("column_description", ""),
            )
        )
        print(f"  expected: {expected_path}")
        print(
            "  hints_used: "
            + (" | ".join(hints) if hints else "<empty>")
        )
        print("  source_entries:")
        for entry in source_text.get("entries", []):
            print(
                "    - {key} weight={weight}: {raw}".format(
                    key=entry.get("key", ""),
                    weight=entry.get("weight", 0),
                    raw=entry.get("raw", ""),
                )
            )

        if expected_rule:
            expected_score = _score_single_rule(
                source_text=source_text,
                rule=expected_rule,
                term_match_weight=term_match_weight,
                partial_chinese_overlap_score=partial_chinese_overlap_score,
            )
            expected_bonus = _partial_overlap_bonus(
                source_text=source_text,
                rule=expected_rule,
                term_match_weight=term_match_weight,
                partial_chinese_overlap_score=partial_chinese_overlap_score,
            )
            expected_terms = _matched_term_details(
                source_text=source_text,
                rule=expected_rule,
                term_match_weight=term_match_weight,
                limit=8,
            )
            expected_rank = _scored_rule_rank(
                expected_path,
                score_rules(source_text, rule_catalog.classification_rules),
            )
            print(
                "  expected_score: {score:.2f}; raw_rank={rank}; "
                "partial_bonus={bonus:.2f}; matched_terms: {terms}".format(
                    score=expected_score,
                    rank=expected_rank or 0,
                    bonus=expected_bonus,
                    terms=_format_term_details(expected_terms),
                )
            )
        else:
            print("  expected_score: <expected path not found in rules>")

        print(f"  top{min(diagnostic_top, len(candidates))}_candidates:")
        for candidate in candidates[:diagnostic_top]:
            candidate_bonus = _partial_overlap_bonus(
                source_text=source_text,
                rule=candidate,
                term_match_weight=term_match_weight,
                partial_chinese_overlap_score=partial_chinese_overlap_score,
            )
            details = _matched_term_details(
                source_text=source_text,
                rule=candidate,
                term_match_weight=term_match_weight,
                limit=8,
            )
            print(
                "    {rank}. score={score} {path}".format(
                    rank=candidate.get("candidate_rank", ""),
                    score=candidate.get("program_match_score", ""),
                    path=candidate.get("classification_path", ""),
                )
            )
            print(
                "       partial_bonus={bonus:.2f}; matched_terms: {terms}".format(
                    bonus=candidate_bonus,
                    terms=_format_term_details(details),
                )
            )


def _score_single_rule(source_text, rule, term_match_weight, partial_chinese_overlap_score):
    score = 0
    directly_matched_terms = set()

    for term in rule.get("negative_terms", []):
        match_weight = term_match_weight(term, source_text)
        if match_weight:
            score -= 4 * match_weight

    for term in rule.get("match_terms", []):
        value = term["value"]
        match_weight = term_match_weight(value, source_text)
        if not match_weight:
            continue

        score += term["score"] * match_weight
        directly_matched_terms.add(value)

    score += partial_chinese_overlap_score(
        source_text=source_text,
        rule=rule,
        directly_matched_terms=directly_matched_terms,
    )
    return score


def _partial_overlap_bonus(
    source_text,
    rule,
    term_match_weight,
    partial_chinese_overlap_score,
):
    directly_matched_terms = {
        term["value"] for term in rule.get("match_terms", [])
        if term_match_weight(term["value"], source_text)
    }
    return partial_chinese_overlap_score(
        source_text=source_text,
        rule=rule,
        directly_matched_terms=directly_matched_terms,
    )


def _scored_rule_rank(expected_path, scored_rules):
    if not expected_path:
        return 0

    for rank, (_, rule) in enumerate(scored_rules, start=1):
        if rule.get("classification_path") == expected_path:
            return rank

    return 0


def _matched_term_details(source_text, rule, term_match_weight, limit):
    details = []
    for term in rule.get("match_terms", []):
        value = term["value"]
        match_weight = term_match_weight(value, source_text)
        if not match_weight:
            continue

        matched_sources = [
            entry.get("key", "")
            for entry in source_text.get("entries", [])
            if value in entry.get("text", "")
        ]
        details.append(
            {
                "value": value,
                "term_score": term["score"],
                "match_weight": match_weight,
                "contribution": term["score"] * match_weight,
                "sources": matched_sources,
            }
        )

    details.sort(
        key=lambda item: (
            item["contribution"],
            item["term_score"],
            len(item["value"]),
            item["value"],
        ),
        reverse=True,
    )
    return details[:limit]


def _format_term_details(details):
    if not details:
        return "<none>"

    formatted = []
    for detail in details:
        formatted.append(
            "{value}={term_score}x{match_weight:.2f}->{contribution:.2f}@{sources}".format(
                value=detail["value"],
                term_score=detail["term_score"],
                match_weight=detail["match_weight"],
                contribution=detail["contribution"],
                sources="+".join(detail["sources"]) if detail["sources"] else "?",
            )
        )
    return " | ".join(formatted)


def _candidate_rank(expected_path, candidate_paths):
    if not expected_path:
        return 0

    for index, candidate_path in enumerate(candidate_paths, start=1):
        if candidate_path == expected_path:
            return index

    return 0


def _within_rank(rank, threshold):
    return bool(rank and rank <= threshold)


def _field_resolvability(column_info, candidates):
    reasons = []
    if _is_low_information_field(column_info):
        reasons.append("low_information_field")

    if not candidates:
        reasons.append("no_candidate")

    if candidates and _candidate_signal_is_weak(candidates):
        reasons.append("weak_candidate_signal")

    if reasons:
        return {
            "field_resolvability": "review",
            "review_reason": "|".join(reasons),
        }

    return {
        "field_resolvability": "auto",
        "review_reason": "",
    }


def _candidate_signal_is_weak(candidates):
    top_score = _to_float(candidates[0].get("program_match_score"))
    if top_score is None:
        return False

    if top_score < 2:
        return True

    if len(candidates) == 1 and top_score < 3:
        return True

    return False


def _is_low_information_field(column_info):
    labels = [
        _clean_value(column_info.get("column_name")),
        _last_label_part(column_info.get("column_description")),
    ]
    labels = [_normalize_for_diag(label) for label in labels if label]
    if not labels:
        return True

    semantic_label = _normalize_for_diag(_last_label_part(column_info.get("column_description")))
    if semantic_label and _has_specific_object_with_generic_suffix(semantic_label):
        return False

    useful_labels = [
        label for label in labels
        if not _is_generic_low_information_label(label)
    ]
    return not useful_labels


def _has_specific_object_with_generic_suffix(label):
    for suffix in _LOW_INFORMATION_LABELS | _GENERIC_LABELS:
        if not label.endswith(suffix) or len(label) <= len(suffix) + 1:
            continue

        prefix = label[: -len(suffix)]
        if prefix and not _is_generic_low_information_label(prefix):
            return True

    return False


def _is_generic_low_information_label(label):
    if not label:
        return True

    if label in _LOW_INFORMATION_LABELS | _GENERIC_LABELS:
        return True

    ascii_label = re.sub(r"[^a-z0-9_]", "", label)
    if ascii_label and ascii_label in _LOW_INFORMATION_LABELS:
        return True

    return False


def _last_label_part(value):
    parts = [
        part for part in re.split(r"[\s,，;；|/／、]+", str(value or "").strip())
        if part.strip()
    ]
    if not parts:
        return value

    return parts[-1]


def _normalize_for_diag(value):
    return re.sub(r"\s+", "", str(value or "").strip().lower())


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_LOW_INFORMATION_LABELS = {
    "id",
    "no",
    "code",
    "date",
    "time",
    "status",
    "type",
    "flag",
    "remark",
    "remarks",
    "back",
    "back1",
    "back2",
    "back3",
    "编号",
    "代码",
    "时间",
    "日期",
    "状态",
    "类型",
    "标志",
    "标识",
    "备注",
    "说明",
    "情况",
    "原因",
}


_GENERIC_LABELS = {
    "信息",
    "数据",
    "记录",
    "内容",
    "结果",
    "名称",
    "姓名",
    "管理",
    "业务",
}


def _mean(series):
    if len(series) == 0:
        return 0.0

    return float(series.mean())


def _to_bool(value):
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _clean_value(value):
    return str(value or "").strip()


if __name__ == "__main__":
    main()
