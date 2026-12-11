# Promote the best candidate model

Targets Prefect 3.9.5 and Python 3.12+.

[Cash App's migration story](https://www.prefect.io/blog/cash-app-gains-flexibility-in-machine-learning-workflows-with-prefect) describes model workflows that pass performance results to a separate workflow to choose which model to promote. This example illustrates that handoff with fixture predictions. Promotion here means returning the selected model ID and its score.

The parent flow starts two evaluation runs against the same labels in [`evaluation.json`](evaluation.json). The baseline gets six of eight labels right (75.0%), and the challenger gets seven of eight right (87.5%). Each evaluation returns its model ID and accuracy. The promotion flow receives both results, selects the highest accuracy, and keeps the first candidate if scores tie.

## Run it

From the repo root, run the example with [uv](https://docs.astral.sh/uv/). A temporary local Prefect server tracks the flow runs, so you can run it without a Prefect account.

```bash
cd prefect/patterns/model-promotion
uv run --locked python main.py
```

The script checks the selected ID against the expected winner and prints:

```text
Selected candidate-v2 (accuracy: 87.5%)
```
