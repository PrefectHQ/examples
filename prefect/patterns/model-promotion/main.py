import json
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

from prefect import flow, get_run_logger
from prefect.testing.utilities import prefect_test_harness


@dataclass(frozen=True)
class ModelScore:
    model_id: str
    accuracy: float


@flow(flow_run_name="evaluate-{model_id}")
def evaluate_candidate(
    model_id: str, labels: list[int], predictions: list[int]
) -> ModelScore:
    accuracy = mean(
        label == prediction
        for label, prediction in zip(labels, predictions, strict=True)
    )
    get_run_logger().info("%s accuracy: %.1f%%", model_id, accuracy * 100)
    return ModelScore(model_id=model_id, accuracy=accuracy)


@flow
def promote_best_model(scores: list[ModelScore]) -> ModelScore:
    return max(scores, key=lambda candidate: candidate.accuracy)


@flow
def model_promotion(
    labels: list[int], predictions_by_model: dict[str, list[int]]
) -> ModelScore:
    scores = [
        evaluate_candidate(model_id, labels, predictions)
        for model_id, predictions in predictions_by_model.items()
    ]
    return promote_best_model(scores)


if __name__ == "__main__":
    fixture = json.loads(Path(__file__).with_name("evaluation.json").read_text())
    with prefect_test_harness():
        winner = model_promotion(fixture["labels"], fixture["predictions_by_model"])

    expected = fixture["expected_model_id"]
    if winner.model_id != expected:
        raise RuntimeError(f"Expected {expected}, selected {winner.model_id}")
    print(f"Selected {winner.model_id} (accuracy: {winner.accuracy:.1%})")
