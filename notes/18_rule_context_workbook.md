# Rule Context Workbook

Generate one workbook with exactly two sheets:

- `classification_rules`
- `rule_context`

`classification_rules` defines the classification tree. It can be used directly
when no human Excel is available.

Required columns:

```text
classification_path,资源属性,类,项,目,推荐数据级别,分类说明,来源页码,来源表,备注
```

`rule_context` defines searchable context for each path. It supplements a human
rule Excel during candidate recall.

Required columns:

```text
classification_path,资源属性,类,项,目,数据范围及示例,字段关键词,业务场景关键词,对象类型,数据加工程度,影响对象,影响程度,推荐数据级别,是否原文,来源页码,来源表,置信度,备注
```

Optional AI-assisted generation prompt:

```text
你要从《DB31/T 1545-2025 上海市卫生健康数据分类分级要求》原文生成规则 Excel。

请输出一个 Excel 工作簿，包含两个 sheet：
1. classification_rules
2. rule_context

classification_rules:
- 每行一个标准分类路径。
- 分类路径只能来自 PDF 附录 A/B 原文。
- 不要根据字段样例新增分类路径。
- 表头必须包含：
classification_path,资源属性,类,项,目,推荐数据级别,分类说明,来源页码,来源表,备注

rule_context:
- 每行一个分类路径下的数据范围、示例或语义关键词。
- 优先抽取 PDF 附录 B 的“数据范围及示例”原文。
- 字段关键词可以从原文示例中拆分，也可以少量扩展同义词，但必须标注是否原文和置信度。
- 表头必须包含：
classification_path,资源属性,类,项,目,数据范围及示例,字段关键词,业务场景关键词,对象类型,数据加工程度,影响对象,影响程度,推荐数据级别,是否原文,来源页码,来源表,置信度,备注

约束：
- source 信息用“是否原文”表示：pdf 或 ai_inferred。
- confidence/置信度用 0-1 小数。
- 如果原文没有，就留空，不要编。
- classification_path 必须和资源属性/类/项/目一致。
- 数据范围及示例、字段关键词、业务场景关键词使用中文分号“；”分隔。
```

Use only the rule context workbook as the rule source:

```bash
python3 scripts/evaluate_candidates.py \
  --input data/shanghai/shanghai_hospital_eval_rule_levels.csv \
  --rules path/to/rule_context.xlsx \
  --limit 20 \
  --candidate-limit 20 \
  --search-hints-mode off
```

Use human Excel plus rule context workbook:

```bash
python3 scripts/evaluate_candidates.py \
  --input data/shanghai/shanghai_hospital_eval_rule_levels.csv \
  --rules /Users/ericcai/Desktop/internfiles/分类分级标准.xlsx \
  --rule-context configs/rule_context/shanghai_rule_context.xlsx \
  --limit 20 \
  --candidate-limit 20 \
  --search-hints-mode off
```
