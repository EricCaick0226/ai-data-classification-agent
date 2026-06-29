# Evaluation

This project separates candidate recall evaluation from final LLM classification. If the correct rule path is not recalled into the candidate set, prompt tuning cannot fix the final decision.

## Dataset

The main evaluation reference is a Shanghai hospital style metadata sample with 219 rows. The workflow keeps blind input and rule-normalized answer data separate so evaluation does not depend on answer-like input fields.

## Metrics

### `recall@20`

Whether the expected classification path appears in the top 20 recalled candidates.

Known result:

```text
recall@20 = 1.0
```

### `visible_recall@7`

Whether the expected classification path appears in the candidate window visible to the LLM.

Known result:

```text
visible_recall@7 = 1.0
```

### Auto-Accept Handling

In `auto_accept` mode, eligible table-default and deterministic context decisions can be accepted programmatically.

Known result:

```text
218/219 rows handled automatically
```

## How To Interpret These Results

These metrics show that the retrieval and candidate-selection layer can expose the correct rule path to the decision layer. They should not be described as unrestricted final classification accuracy.

The strongest claim supported by these numbers is:

> On the Shanghai hospital style sample, the correct rule path was consistently recalled into the candidate set and into the visible LLM candidate window.

## Suggested Evaluation Commands

Candidate recall evaluation:

```bash
python3 scripts/evaluate_candidates.py \
  --input data/shanghai/shanghai_hospital_eval_rule_levels.csv \
  --rules /path/to/classification_rules.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --experience-hints configs/hints/healthcare_experience_hints_sample.csv
```

Full evaluation with LLM classification:

```bash
python3 scripts/evaluate.py \
  --input data/shanghai/shanghai_hospital_eval_rule_levels.csv \
  --rules /path/to/classification_rules.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --experience-hints configs/hints/healthcare_experience_hints_sample.csv \
  --table-metadata configs/hints/shanghai_table_metadata_sample.csv \
  --table-default-mode auto_accept
```

## Future Evaluation

If vector retrieval is added later, compare these variants with the same metrics:

- Baseline lexical and rule-context retrieval.
- Experience-hint enhanced retrieval.
- Vector-added hybrid retrieval.
- Reduced-hint retrieval.
