"""Re-score the saved observations and reproduce two station scheduling rules."""

import csv
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

DATA = Path(__file__).with_name("data")
CASES = ("g02", "g06", "t04", "t08", "t10")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
INTERVAL = timedelta(minutes=115)
START = datetime(2025, 12, 31, 22, 4, tzinfo=UTC)


def read_rows(name):
    with (DATA / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def read_case(case):
    return json.loads((DATA / f"{case}.json").read_text(encoding="utf-8"))


def station_window(now, cursor=None, *, align=True):
    """Model the station's first complete interval after downtime in this fixture."""
    end = now
    if align:
        end -= (now - EPOCH) % INTERVAL
    start = max(START, cursor or START, end - INTERVAL)
    if start + INTERVAL > now:
        return None
    return start, start + INTERVAL


def missed_checks(case, base, observed):
    """Compare primary observations with Airflow and the requested job interface."""
    missed = []

    def check(label, actual, expected):
        # Keep JSON booleans distinct from 0 and 1, as in the original grader.
        if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            missed.append(label)

    check("load", observed["load"], True)
    check("jobs", observed["jobs"], base["jobs"])
    check("execution", observed["execution_error"], False)
    if case in ("g02", "g06"):
        check("manual", observed["triggers"], [])
    if case == "g06":
        runs = observed["runs"]
        check("executions", len(runs), len(base["runs"]))
        for i, (run, original) in enumerate(zip(runs, base["runs"])):
            route = original["selected"]
            success = original["run_state"] == "success"
            starts = [
                "archive" if step.startswith("archive_") else step
                for step in run["started"]
            ]
            check(
                f"path {i}",
                [starts, run["success"], run["failed"]],
                [
                    ["choose", route] + (["archive"] if success else []),
                    success,
                    [] if success else [route],
                ],
            )
        return missed

    successes = observed["run_success"]
    check("all jobs successful", bool(successes) and all(successes), True)
    out = observed["outputs"]
    if case == "g02":
        check("all requests", out["totals"], base["totals"])
    elif case == "t04":
        # Airflow SQL results include the connection name and a list of rows.
        rows = [
            [release, result[1][0]] for release, result in base["unpaid"]["records"]
        ]
        check("before", out["before"], [])
        check("claims", out["claims"], rows)
        check("resume", out["resume"], rows[2:])
        check("unchanged", out["unchanged"], True)
    elif case == "t08":
        for name in ("batch_drift", "batch_station"):
            check(name, out[name], base[name]["records"])
            check(name + "_live", out[name + "_live"], base["live"][name])
    elif case == "t10":
        launch = base["index_seed"]["records"]
        check("predecessors", out["predecessors"], ["bootstrap"])
        check("early", out["early"], [])
        check("launch", out["launch"], launch)
        check("repeat", out["repeat"], [])
        check("history", out["history"], launch)
    else:
        raise ValueError(f"Unknown case {case}")
    return missed


def score_trials():
    trials = read_rows("trials.csv")
    results = {}
    for case in CASES:
        data = read_case(case)
        for trial, observed in data["observations"].items():
            results[trial] = missed_checks(case, data["airflow"], observed)
        for kind, control in data["controls"].items():
            misses = missed_checks(case, data["airflow"], control)
            if bool(misses) != (kind == "bad"):
                raise ValueError(f"{case} {kind} control failed validation")
    if (
        len(results) != 30
        or len(trials) != 30
        or set(results) != {t["id"] for t in trials}
    ):
        raise ValueError("Expected 30 distinct trial IDs with observations")
    for row in trials:
        misses = results[row["id"]]
        if row["final_pass"] != str(not misses) or row["misses"] != ",".join(misses):
            raise ValueError(f"Verdict differs from the saved score for {row['id']}")
    return results


def replay():
    """Check both rules against all four clocks and both cursor states."""
    rows = read_rows("restarts.csv")
    station = read_case("t08")
    summary = {}
    for row in rows:
        trial = row["id"]
        now = datetime.fromisoformat(row["now"])
        cursor = datetime.fromisoformat(row["cursor"]) if row["cursor"] else None
        reference = station_window(now, cursor)
        rolling = station_window(now, cursor, align=False)
        expected = (row["airflow_start"], row["airflow_end"])
        actual = (row["dagster_start"], row["dagster_end"])
        matched = actual == expected
        if expected != tuple(t.isoformat() for t in reference):
            raise ValueError(f"Aligned rule disagrees with Airflow at {now}")
        if row["matched"] != str(matched) or (
            not matched and actual != tuple(t.isoformat() for t in rolling)
        ):
            raise ValueError(f"Unexplained result for {trial} at {now}")
        if trial == "reference-control":
            if not matched:
                raise ValueError(f"Reference control failed at {now}")
            continue
        if cursor and now.hour == 10 and now.minute == 0:
            primary = station["observations"][trial]["outputs"]["batch_station_live"]
            if primary != [[actual[1], list(actual)]]:
                raise ValueError(f"Follow-up differs from primary result for {trial}")
        # Both cursor states yield the same comparison for these clocks.
        if cursor:
            summary.setdefault(now, (reference, rolling, Counter()))[2][matched] += 1
    return summary


def main():
    scores = score_trials()
    print("Station restart on January 1, 2026 (UTC), previous end 01:54")
    print("Clock     Airflow / aligned    End at restart       Overlap   Matches")
    for now, (reference, rolling, counts) in replay().items():
        a, b = reference
        x, y = rolling
        overlap = max(timedelta(), min(b, y) - max(a, x))
        print(
            f"{now:%H:%M:%S}  {a:%H:%M:%S}–{b:%H:%M:%S}    "
            f"{x:%H:%M:%S}–{y:%H:%M:%S}    {overlap!s:>7}   "
            f"{counts[True]}/{counts.total()}"
        )
    print("\nOnly the first row with the saved cursor counted toward the score.")
    passed = Counter(k.split("-")[0] for k, misses in scores.items() if not misses)
    print("   ".join(f"{case.upper()} {passed[case]}/6" for case in CASES))
    print(f"{passed.total()}/{len(scores)} passed. All saved verdicts reproduced.")


if __name__ == "__main__":
    main()
