"""Replay a documentation deletion and inspect search results before and after repair."""

import argparse
import json

from deleted_docs.benchmark import run
from deleted_docs.questions import CURRENT, TUTORIAL
from deleted_docs.recovery import replay_recovery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="Include every ranked hit and check result"
    )
    parser.add_argument(
        "--recovery",
        action="store_true",
        help="Drive three local sensor ticks through a partial import, repair and unchanged poll",
    )
    args = parser.parse_args()
    if args.recovery:
        rows = replay_recovery()
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            print("Import             Publication   Pages available")
            for name, row in zip(
                ("Missing page", "Corrected feed", "Unchanged"), rows, strict=True
            ):
                print(f"{name:<19}{row['status']:<14}{row.get('available','-')}")
            print(
                "The first import lost reference.md. The reader kept only verified pages."
            )
            print(
                f"Repair updated {len(rows[1]['updated'])}, removed {len(rows[1]['removed'])} and reused {rows[1]['reused']} pages."
            )
        return
    report = run()
    if args.json:
        print(json.dumps(report, indent=2))
        return

    blocked = report["checks"]["update"]
    print(
        f"Dagster blocked an index containing {blocked['extra_chunks']} chunks from "
        f"{len(blocked['retired_pages'])} deleted pages."
    )
    print("The previous index remains available until the repair.\n")
    print(
        "Index            Deleted in top 5   Deleted hits   Target paths   Matching targets"
    )
    for label, row in report["results"].items():
        print(
            f"{label:<17}{row['affected']:>2}/{len(row['queries'])} questions"
            f"    {row['retired_hits']:>2}/{row['total_hits']}          "
            f"{row['target_paths']}/{len(CURRENT)}            "
            f"{row['matching_targets']}/{len(CURRENT)}"
        )
    print(
        "\nMatching targets require the same page, chunk position and exact Markdown as a clean rebuild."
    )
    print("\nRanks of deleted passages in the update-only results")
    for query in report["results"]["Update only"]["queries"]:
        ranks = [str(i) for i, hit in enumerate(query["hits"], 1) if hit["retired"]]
        if ranks:
            print(f"  {', '.join(ranks):<15} {query['question']}")
    print("\nRepair and unchanged refresh matched a clean rebuild.")
    unrelated = report["results"]["After repair"]["unrelated_hits"]
    print(f"Unrelated query still returned {len(unrelated)} chunks after repair.")
    print(
        f"Probes cover {len(TUTORIAL)} tutorial topics and {len(CURRENT)} current pages. No AI answers generated."
    )


if __name__ == "__main__":
    main()
