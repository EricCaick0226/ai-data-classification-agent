# Generated Reports

Put local evaluation outputs and real run artifacts here.

Typical examples:

```bash
--output reports/shanghai_classifier_test.csv
--output reports/shanghai_candidate_recall_test.csv
--output reports/classification_report.md
```

CSV files in this directory are ignored by git because they are usually
generated artifacts. Keep important benchmark results by renaming them to a
documented summary, moving them into a dedicated tracked folder, or committing
them explicitly after changing `.gitignore`.
