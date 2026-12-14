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
    recall: float


@flow(flow_run_name="evaluate-{model_id}")
def evaluate_candidate(
    model_id: str, labels: list[int], predictions: list[int]
) -> ModelScore:
    pairs = list(zip(labels, predictions, strict=True))
    positives = labels.count(1)
    if not positives:
        raise ValueError("Recall requires at least one positive label")

    accuracy = mean(label == prediction for label, prediction in pairs)
    recall = sum(label == prediction == 1 for label, prediction in pairs) / positives
    get_run_logger().info(
        "%s accuracy %.1f%%, recall %.1f%%", model_id, accuracy * 100, recall * 100
    )
    return ModelScore(model_id=model_id, accuracy=accuracy, recall=recall)


@flow
def promote_best_model(baseline: ModelScore, candidate: ModelScore) -> ModelScore:
    logger = get_run_logger()
    if candidate.accuracy <= baseline.accuracy:
        logger.info("Keep the baseline because accuracy did not improve.")
        return baseline
    if candidate.recall < baseline.recall:
        logger.info("Keep the baseline because the candidate missed more positives.")
        return baseline
    logger.info("Promote the candidate because accuracy improved and recall held up.")
    return candidate


@flow
def model_promotion(
    labels: list[int], baseline_predictions: list[int], candidate_predictions: list[int]
) -> ModelScore:
    baseline = evaluate_candidate("baseline-v1", labels, baseline_predictions)
    candidate = evaluate_candidate("candidate-v2", labels, candidate_predictions)
    return promote_best_model(baseline, candidate)


if __name__ == "__main__":
    batches = json.loads(Path(__file__).with_name("evaluation.json").read_text())
    with prefect_test_harness():
        for name, batch in batches.items():
            winner = model_promotion(
                batch["labels"],
                batch["baseline_predictions"],
                batch["candidate_predictions"],
            )
            expected = batch["expected_model_id"]
            if winner.model_id != expected:
                raise RuntimeError(
                    f"{name} expected {expected}, selected {winner.model_id}"
                )
            print(
                f"{name} selected {winner.model_id} "
                f"(accuracy {winner.accuracy:.1%}, recall {winner.recall:.1%})"
            )
