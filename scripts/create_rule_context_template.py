import argparse
from pathlib import Path

import pandas as pd


CLASSIFICATION_COLUMNS = [
    "classification_path",
    "资源属性",
    "类",
    "项",
    "目",
    "推荐数据级别",
    "分类说明",
    "来源页码",
    "来源表",
    "备注",
]

CONTEXT_COLUMNS = [
    "classification_path",
    "资源属性",
    "类",
    "项",
    "目",
    "数据范围及示例",
    "字段关键词",
    "业务场景关键词",
    "对象类型",
    "数据加工程度",
    "影响对象",
    "影响程度",
    "推荐数据级别",
    "是否原文",
    "来源页码",
    "来源表",
    "置信度",
    "备注",
]


def main():
    args = parse_args()
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with pd.ExcelWriter(output_path) as writer:
        pd.DataFrame(columns=CLASSIFICATION_COLUMNS).to_excel(
            writer,
            index=False,
            sheet_name="classification_rules",
        )
        pd.DataFrame(columns=CONTEXT_COLUMNS).to_excel(
            writer,
            index=False,
            sheet_name="rule_context",
        )

    print(f"Rule context Excel template written: {output_path}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Create an empty rule context Excel workbook template."
    )
    parser.add_argument(
        "--output",
        default="configs/rule_context/rule_context_template.xlsx",
        help="Path to write the rule context Excel template.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    main()
