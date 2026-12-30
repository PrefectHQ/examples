"""Regrade recorded Airflow observations. Workflow source is data only."""

import argparse
import csv
import json
import random
from collections import Counter
from itertools import product
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent
MODELS = {
    "gpt-6.3-astra": "Codex",
    "gpt-6.2-sol": "Codex",
    "claude-sonnet-5-5": "Claude Code",
    "claude-opus-5-5": "Claude Code",
    "gemma4:26b": "Local Gemma",
    "gemma4:31b": "Local Gemma",
}
WORKFLOWS = [f"{group}{i:02}" for group in "gt" for i in range(1, 11)]
ARMS = ("ruff", "plus")
OUTCOMES = {
    "pass": "Passed",
    "output": "Changed behavior",
    "load": "Failed to load",
    "execution": "Runtime error",
    "graph": "Changed task graph",
}


def prompt(case, arm):
    text = (ROOT / "instruction.txt").read_text()
    text += f"Requirement: {case['requirement']}\n"
    for name, source in sorted(case["starter"].items()):
        text += f"\n--- {name} ---\n{source}\n"
    text += "\nRuff diagnostics for the starting code:\n"
    text += ("\n".join(case["ruff"]) or "None.") + "\n"
    if arm == "plus":
        text += "\nReadiness checker diagnostics for the same code:\n"
        text += ("\n".join(case["checker"]) or "None.") + "\n"
    return text


def grade(expected, actual):
    if not actual["loaded"]:
        return "load"
    if expected["shape"] != actual["shape"]:
        return "graph"
    if "error" in actual:
        return "execution"
    return "pass" if expected["observed"] == actual["observed"] else "output"


def evaluate(case, source):
    observations = case["observations"]
    baseline = observations[case["baseline"]]
    actual = observations[source["observation"]]
    prior = observations[source.get("original", source["observation"])]
    lines = source.get("import_lines", [])
    checker = source.get("checker", [])
    ruff = source.get("ruff", [])
    matched = any(
        line in lines and code == "invalid-sdk-import" for line, code in checker
    )
    return {
        "outcome": grade(baseline, actual),
        "before": grade(baseline, prior),
        "checker_warning": bool(checker),
        "ruff_warning": bool(ruff),
        "import_match": matched,
        "airflow_dag": matched and "No module named 'airflow.dag'" in actual["error"],
        "ruff_same_line": any(line in lines for line, _ in ruff),
    }


def load_cases():
    return {
        key: json.loads((ROOT / "cases" / f"{key}.json").read_text())
        for key in WORKFLOWS
    }


def regrade(cases, records):
    """Expand each complete pair into two trials, refusing any change in coverage."""
    remaining = set(product(WORKFLOWS, MODELS, range(1, 4)))
    sources = {(key, name) for key, case in cases.items() for name in case["sources"]}
    trials = []
    for row in records:
        key = row["workflow"]
        pair = key, row["model"], int(row["rep"])
        if pair not in remaining or row["first"] not in ARMS:
            raise ValueError(f"Duplicate or invalid pair {pair}")
        remaining.remove(pair)
        case = cases[key]
        obs = case["observations"]
        baseline = obs[case["baseline"]]
        if grade(baseline, obs[case["reference_result"]]) != "pass":
            raise ValueError(f"Reference failed for {key}")
        starter = grade(baseline, obs[case["starter_result"]])
        for arm in ARMS:
            name = row[arm]
            source = case["sources"][name]
            sources.discard((key, name))
            trials.append(
                dict(
                    workflow=key,
                    model=row["model"],
                    rep=pair[2],
                    arm=arm,
                    source=name,
                    guidance=case["guidance"],
                    starter=starter,
                    **evaluate(case, source),
                )
            )
    if remaining or sources:
        raise ValueError(
            f"{len(remaining)} missing pairs, {len(sources)} unused sources"
        )
    return trials


def paired(trials, field="outcome"):
    pairs = {}
    for row in trials:
        pair = row["workflow"], row["model"], row["rep"]
        arms = pairs.setdefault(pair, {})
        if row["arm"] in arms:
            raise ValueError(f"Duplicate arm for {pair}")
        arms[row["arm"]] = row
    result = []
    for key, arms in pairs.items():
        if set(arms) != set(ARMS):
            raise ValueError(f"Incomplete pair {key}")
        a, b = arms["ruff"], arms["plus"]
        result.append(
            {
                "workflow": a["workflow"],
                "model": a["model"],
                "guidance": a["guidance"],
                "control": a["starter"] == "pass",
                "ruff": a[field] == "pass",
                "plus": b[field] == "pass",
                "identical": a["source"] == b["source"],
            }
        )
    return result


def counts(pairs):
    return Counter((p["ruff"], p["plus"]) for p in pairs)


def interval(pairs):
    # Keep all six models and all three repetitions together for each workflow.
    deltas = [
        mean(p["plus"] - p["ruff"] for p in pairs if p["workflow"] == k)
        for k in WORKFLOWS
    ]
    rng = random.Random(426)
    estimates = sorted(
        100 * sum(rng.choices(deltas, k=len(deltas))) / len(deltas)
        for _ in range(20_000)
    )
    return tuple(round(estimates[i], 1) for i in (499, 19499))


def signals(trials):
    results = {outcome: Counter() for outcome in OUTCOMES}
    for r in trials:
        results[r["outcome"]][r["checker_warning"], r["ruff_warning"]] += 1
    return results


def show_group(label, pairs):
    c = counts(pairs)
    both = c[True, True]
    ruff = c[True, False]
    plus = c[False, True]
    same = sum(p["identical"] for p in pairs)
    print(
        f"{label:46} {len(pairs):5} {both + ruff:5} {both + plus:5} {ruff:6} {plus:6}"
        f" {both:5} {c[False, False]:5} {same:9}"
    )


def report(cases, trials):
    pairs = paired(trials)
    print(f"{'Group':46} Pairs  Ruff  Plus R only P only  Both  Fail Identical")
    show_group("Before correction", paired(trials, "before"))
    show_group("Corrected", pairs)
    for key, labels in [
        ("control", {False: "Needed changes", True: "Already passing"}),
        (
            "guidance",
            {
                "rule": "Specific rule",
                "inventory": "Inventory only",
                "none": "No extra finding",
            },
        ),
        ("model", {m: m for m in MODELS}),
        ("workflow", {k: f"{k} {v['title']}" for k, v in cases.items()}),
    ]:
        print()
        for value, label in labels.items():
            show_group(label, [p for p in pairs if p[key] == value])
    delta = 100 * mean(p["plus"] - p["ruff"] for p in pairs)
    lower, upper = interval(pairs)
    print(f"\nPlus minus Ruff {delta:+.2f} percentage points")
    print(f"Exploratory workflow bootstrap 95% interval [{lower:+.1f}, {upper:+.1f}]")
    print("\nOutcome       Total   Ruff only   Checker only   Both   Neither")
    for outcome, c in signals(trials).items():
        print(
            f"{outcome:12} {c.total():6} {c[False, True]:11} {c[True, False]:14}"
            f" {c[True, True]:6} {c[False, False]:9}"
        )
    failures = [t for t in trials if t["outcome"] == "load"]
    unique = {(t["workflow"], t["source"]): t for t in failures}
    for label, rows in [
        ("attempts", failures),
        ("distinct sources within workflows", unique.values()),
    ]:
        print(f"\nImport line matches for {len(rows)} failed loads ({label})")
        print(
            "Checker",
            sum(r["import_match"] for r in rows),
            "including airflow.dag",
            sum(r["airflow_dag"] for r in rows),
            "• Ruff",
            sum(r["ruff_same_line"] for r in rows),
        )
    print("\nChanged grades")
    for t in trials:
        if t["before"] != t["outcome"]:
            print(
                t["workflow"],
                t["model"],
                t["rep"],
                t["arm"],
                t["before"],
                "→",
                t["outcome"],
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prompt", choices=WORKFLOWS, help="Print one workflow prompt and exit"
    )
    parser.add_argument("--arm", choices=ARMS, default="ruff")
    parser.add_argument(
        "--export", type=Path, help="Write trial scores and both SVGs to this directory"
    )
    args = parser.parse_args()
    cases = load_cases()
    if args.prompt:
        print(prompt(cases[args.prompt], args.arm), end="")
        return
    with (ROOT / "pairs.csv").open(newline="") as stream:
        trials = regrade(cases, csv.DictReader(stream))
    report(cases, trials)
    if args.export:
        from figures import draw

        args.export.mkdir(parents=True, exist_ok=True)
        with (args.export / "trials.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(trials[0]), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(trials)
        pairs = paired(trials)
        scores = {m: counts(p for p in pairs if p["model"] == m) for m in MODELS}
        draw(args.export, MODELS, scores, OUTCOMES, signals(trials))


if __name__ == "__main__":
    main()
