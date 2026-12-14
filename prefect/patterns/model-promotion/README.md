# Promote the best candidate model

Targets Prefect 3.9.8 and Python 3.12+.

A candidate model gets seven of eight predictions right. The current model gets six right. Would you promote the candidate if its one mistake meant missing a positive case?

[Cash App's migration story](https://www.prefect.io/blog/cash-app-gains-flexibility-in-machine-learning-workflows-with-prefect) describes passing results from model workflows to a separate promotion workflow. This example illustrates that handoff with saved predictions and a sample decision rule. Promotion here means returning the selected model's ID and scores.

## How the decision works

For each batch in [`evaluation.json`](evaluation.json), the parent flow starts two evaluation runs against the same labels. Each returns a model ID, accuracy (the fraction of correct predictions), and recall (the fraction of actual positives the model detected). The promotion flow requires **higher accuracy and at least the baseline's recall**. A tie in accuracy keeps the baseline.

| Batch | Baseline | Candidate | Decision |
| --- | --- | --- | --- |
| A | 6 correct, all 4 positives detected | 7 correct, all 4 positives detected | Promote `candidate-v2` |
| B | 6 correct, all 4 positives detected | 7 correct, 3 of 4 positives detected | Keep `baseline-v1` |

The batches are independent. Both start with `baseline-v1` as the current model. In batch B, the candidate's accuracy still beats the baseline, but its recall drops to 75%.

## Run it

From the repo root, run the example with [uv](https://docs.astral.sh/uv/). A temporary local Prefect server tracks the flow runs, so you can run it without a Prefect account.

```bash
cd prefect/patterns/model-promotion
uv run --locked python main.py
```

The script checks both selected IDs against the fixture and prints these results alongside the Prefect logs.

```text
Batch A selected candidate-v2 (accuracy 87.5%, recall 100.0%)
Batch B selected baseline-v1 (accuracy 75.0%, recall 100.0%)
```
