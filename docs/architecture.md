# Architecture

This project is a controlled metadata classification Agent. It combines deterministic rule processing with LLM-based decision making while keeping the rule workbook as the authority.

## Pipeline

1. **Input normalization**
   - Load CSV or Excel metadata.
   - Normalize Chinese and English column aliases into fields such as `table_name`, `column_name`, `column_type`, and `column_description`.

2. **Rule loading**
   - Load the classification-rule workbook.
   - Build valid `classification_path` values from the rule rows.
   - Load security-level metadata such as level name, sharing policy, and open policy.

3. **Candidate recall**
   - Score each rule path against metadata evidence.
   - Candidate scoring uses field names, table names, types, descriptions, business terms, and Chinese comments.
   - The system gives stronger weight to business terms and readable descriptions than noisy identifiers.

4. **Context enrichment**
   - `rule_context` adds rule-side semantic terms and disambiguation evidence.
   - `table_metadata` adds table-level business context and optional default-path priors.
   - `experience_hints` adds reusable healthcare field-object experience.

5. **Visible candidate selection**
   - The full candidate set is narrowed to a visible candidate window for the LLM.
   - The visible set preserves high-rank rules and important context-driven candidates.

6. **Constrained LLM decision**
   - The LLM receives field evidence and visible candidates.
   - It must return one candidate path or mark the row for review.
   - It cannot invent a path outside the candidate list.

7. **Validation and trace output**
   - Results are validated against the rule catalog.
   - Output includes `decision_stage`, `decision_evidence`, `top_candidate_trace`, `confidence`, and `review_required`.

## Context Layers

### `rule_context`

Rule-side semantic expansion. It makes standard rule paths easier to retrieve by adding searchable terms and disambiguation context that may not exist in the original rule workbook.

### `table_metadata`

Table-level business context. It describes what a table is about and can provide weak priors for low-information fields, but it should not replace field-level evidence.

### `experience_hints`

Reusable healthcare field-object experience. It captures patterns such as patient, doctor, institution, address, time, and status fields.

## Why This Is Not Pure LLM Classification

Pure LLM classification can generate plausible but invalid paths. This system constrains the model with rule-derived candidates, then records trace evidence so each decision can be reviewed.

## Future Retrieval Layer

Vector retrieval can be added later as another candidate source. The intended direction is hybrid retrieval: lexical matching, similar-word retrieval, vector recall, rule-context matching, and reranking before constrained LLM selection.
