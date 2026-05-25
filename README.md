# Metadata Classification Agent

This project is a single-task agent for database column classification and sensitivity-level judgment.

It reads database column metadata, loads a replaceable classification-rule Excel file, uses an OpenAI-compatible LLM API to map each column to an allowed classification path, validates the result against the rule Excel, and generates a standardized Markdown report.

## Input Files

### Column metadata

CSV or Excel file with required columns:

| Column | Meaning |
|---|---|
| `table_name` | Database table name |
| `column_name` | Database column name |
| `column_type` | Database column type |
| `column_description` | Business description of the column |

Chinese aliases are also accepted for convenience: `表名`, `字段名`, `字段类型`, `字段描述`, `列名`, `列类型`, `列描述`.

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

Set these environment variables before calling the API:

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

The Shanghai healthcare workflow uses three optional context configuration
files. They are plain configuration, not labels generated from the evaluation
answers.

| Config | Default sample | Purpose |
|---|---|---|
| Rule context | `configs/rule_context/shanghai_rule_context.xlsx` | Adds searchable terms for standard rule paths |
| Experience hints | `configs/hints/healthcare_experience_hints_sample.csv` | Adds industry field-object experience such as doctor, patient, time, address, and institution fields |
| Table metadata | `configs/hints/shanghai_table_metadata_sample.csv` | Adds table-level task context and default business path priors |

`TABLE_DEFAULT_MODE` controls how strongly the table metadata
`default_classification_path` is used:

| Mode | Behavior |
|---|---|
| `auto_accept` | Accept eligible table defaults programmatically |
| `hint_only` | Add the table default as LLM evidence, but do not accept it in code |
| `off` | Ignore the table default path for classification decisions |

Install dependencies:

```bash
pip install -r requirements.txt
```

## Run

For real metadata without expected labels, write a CSV result with trace fields:

```bash
python3 scripts/classify.py \
  --input data/shanghai/shanghai_hospital_unlabeled.csv \
  --rules /path/to/分类分级标准.xlsx \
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
  --rules /path/to/分类分级标准.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --experience-hints configs/hints/healthcare_experience_hints_sample.csv \
  --table-metadata configs/hints/shanghai_table_metadata_sample.csv \
  --table-default-mode hint_only \
  --output reports/classification_report.md
```

The Agent now uses the same context pipeline as the evaluation scripts:
rule context enriches candidate recall, experience hints handle reusable
industry patterns, and table metadata supplies task/table-level priors.

If `DASHSCOPE_API_KEY` is not set, the Agent still loads rules, applies
programmatic context hints, builds candidates, and generates a Markdown report.
Columns that cannot be accepted by deterministic context rules are marked
`review_required=true`.

## Output

The Markdown report includes:

- total column count
- classified column count
- review-required column count
- security-level summary
- review-required list with candidate paths
- detailed classification table with `classification_path`, `security_level`,
  `level_name`, `sharing_policy`, `open_policy`, `basis`, `decision_stage`,
  `decision_evidence`, `confidence`, and `review_required`

Evaluation CSV outputs also include `decision_reason`, `top_candidate_trace`,
and enriched candidate diagnostics so each automatic acceptance or review can
be traced back to experience hints, table defaults, table profile evidence, or
semantic candidate scoring.
