# Medical Metadata Classification Agent

A single-task Agent for medical metadata classification and sensitivity-level judgment.

The system maps database column metadata to a standard classification path and security level. It treats the classification-rule Excel workbook as the authority, recalls allowed candidate paths, enriches candidates with rule and table context, and lets the LLM choose only from the visible candidate set.

## Problem Background

Medical databases often contain large numbers of fields with inconsistent names, abbreviations, and incomplete descriptions. Manual classification and sensitivity-level judgment are slow, hard to audit, and difficult to keep aligned with a standard rule workbook.

This project focuses on a controlled automation workflow:

- Use the rule workbook as the source of truth.
- Recall and rank candidate classification paths before calling the LLM.
- Prevent the LLM from inventing categories outside the rule workbook.
- Emit traceable results for review and later error analysis.

## Key Features

- Rule-constrained LLM classification: the model can only choose from candidate paths derived from the rule Excel.
- Multi-source context enrichment: `rule_context`, `table_metadata`, and `experience_hints` add rule-side semantics, table-level business context, and reusable healthcare field experience.
- Chinese medical metadata optimization: scoring gives more weight to business terms, field comments, and table comments than noisy table or column names.
- Auditable output: reports include classification path, security level, basis, confidence, decision evidence, candidate trace, and `review_required`.
- Evaluation workflow: candidate recall and visible candidate recall can be measured before relying on final LLM decisions.

## Architecture

```text
Column metadata
      |
      v
Input normalization
      |
      v
Rule Excel loading and validation
      |
      v
Candidate recall and semantic scoring
      |
      +--> rule_context
      +--> table_metadata
      +--> experience_hints
      |
      v
Visible candidate selection
      |
      v
Constrained LLM decision
      |
      v
Validation, trace output, and review_required
```

See [docs/architecture.md](docs/architecture.md) for details.

## Input Files

### Column Metadata

CSV or Excel file with required columns:

| Column | Meaning |
|---|---|
| `table_name` | Database table name |
| `column_name` | Database column name |
| `column_type` | Database column type |
| `column_description` | Business description of the column |

Chinese aliases are also accepted: `表名`, `字段名`, `字段类型`, `字段描述`, `列名`, `列类型`, `列描述`.

### Rule Excel

The rule Excel uses a fixed template.

Classification sheet required columns:

| Column |
|---|
| `一级分类` |
| `二级分类` |
| `三级分类` |
| `四级分类` |
| `五级分类` |
| `推荐分级` |
| `分类说明` |

Level sheet required columns:

| Column |
|---|
| `安全等级` |
| `等级名称` |
| `共享属性` |
| `开放属性` |

The rule Excel is the authority. The LLM may only choose from candidate `classification_path` values derived from the Excel rules.

## Configuration

Install dependencies:

```bash
pip install -r requirements.txt
```

Set these environment variables before calling the LLM API:

```bash
export DASHSCOPE_API_KEY="your-api-key"
export OPENAI_BASE_URL="http://mc-llm-api.dev.mchz.com.cn/v1"
export TIMEOUT_SECONDS="30"
```

Optional task-specific model overrides:

```bash
export CLASSIFIER_MODEL="qwen3.6-27b"
export SEARCH_HINTS_MODEL="qwen3.6-27b"
export LLM_MAX_RETRIES="0"
export SEARCH_HINTS_BATCH_SIZE="3"
export SEARCH_HINTS_TIMEOUT_SECONDS="90"
export SEARCH_HINTS_MAX_TOKENS="220"
export CLASSIFIER_WORKERS="3"
export CLASSIFIER_CANDIDATE_LIMIT="7"
export CLASSIFIER_MAX_TOKENS="300"
export TABLE_DEFAULT_MODE="auto_accept"
```

Check model availability and latency before running larger evaluations:

```bash
python3 scripts/check_llm.py --models qwen3.6-27b
```

## Context Configuration

The healthcare workflow uses three optional context configuration files. They are plain configuration, not labels generated from the evaluation answers.

| Config | Default sample | Purpose |
|---|---|---|
| Rule context | `configs/rule_context/shanghai_rule_context.xlsx` | Adds searchable terms for standard rule paths |
| Experience hints | `configs/hints/healthcare_experience_hints_sample.csv` | Adds industry field-object experience such as doctor, patient, time, address, and institution fields |
| Table metadata | `configs/hints/shanghai_table_metadata_sample.csv` | Adds table-level task context and default business path priors |

`TABLE_DEFAULT_MODE` controls how strongly the table metadata `default_classification_path` is used:

| Mode | Behavior |
|---|---|
| `auto_accept` | Accept eligible table defaults programmatically |
| `hint_only` | Add the table default as LLM evidence, but do not accept it in code |
| `off` | Ignore the table default path for classification decisions |

## Run

For real metadata without expected labels, write a CSV result with trace fields:

```bash
python3 scripts/classify.py \
  --input data/shanghai/shanghai_hospital_unlabeled.csv \
  --rules /path/to/classification_rules.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --experience-hints configs/hints/healthcare_experience_hints_sample.csv \
  --table-metadata configs/hints/shanghai_table_metadata_sample.csv \
  --table-context-mode auto \
  --table-default-mode hint_only \
  --output reports/classification_results.csv
```

For a smaller Markdown demo report:

```bash
python agent_demo.py \
  --input data/examples/sample_column_metadata.csv \
  --rules /path/to/classification_rules.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --experience-hints configs/hints/healthcare_experience_hints_sample.csv \
  --table-metadata configs/hints/shanghai_table_metadata_sample.csv \
  --table-default-mode hint_only \
  --output reports/classification_report.md
```

If `DASHSCOPE_API_KEY` is not set, the Agent still loads rules, applies programmatic context hints, builds candidates, and generates a Markdown report. Columns that cannot be accepted by deterministic context rules are marked `review_required=true`.

## Output

Classification outputs include:

- `classification_path`
- `security_level`
- `level_name`
- `sharing_policy`
- `open_policy`
- `basis`
- `confidence`
- `review_required`
- `decision_stage`
- `decision_evidence`
- `top_candidate_trace`
- `visible_candidate_count`

Evaluation CSV outputs also include `decision_reason` and enriched candidate diagnostics so each automatic acceptance or review can be traced back to experience hints, table defaults, table profile evidence, or semantic candidate scoring.

## Evaluation Highlights

On a Shanghai hospital style metadata sample with 219 rows:

- Candidate recall reached `recall@20 = 1.0`.
- Visible candidate recall reached `visible_recall@7 = 1.0`.
- In `auto_accept` mode, the system automatically handled `218/219` rows.

These are candidate-recall and automation metrics, not a claim that every final LLM decision is correct. See [docs/evaluation.md](docs/evaluation.md) for definitions.

## Design Decisions

- The rule workbook is authoritative, so LLM output is constrained to known candidate paths.
- Candidate recall is evaluated separately from final classification so retrieval failures can be diagnosed before prompt tuning.
- Context is split into separate layers to avoid turning configuration files into hidden answer keys.
- Vector retrieval is treated as future work and should be added as another candidate-recall source, not as a replacement for the rule system.

## Documentation

- [docs/architecture.md](docs/architecture.md): system architecture and pipeline.
- [docs/evaluation.md](docs/evaluation.md): evaluation data, metrics, and interpretation.

## Limitations and Future Work

- Add lexical and similar-word retrieval for broader candidate recall.
- Add vector retrieval over rule descriptions and context terms.
- Compare baseline, hint-enhanced, and vector-enhanced retrieval with the same metrics.
- Keep rule validation as the final guardrail even if retrieval sources expand.
