# Does checker feedback help AI models upgrade Airflow?

**Airflow 2.11.0 → 3.4.0 · Ruff 0.17.6 · Python 3.12+ for the offline analysis**

On the 15 workflows that still needed changes after Ruff's safe edits, **both groups passed 179 of 270 first attempts**. The two additional passes with [readiness checker](../airflow-readiness/) feedback came from five workflows that already passed before a model touched them.

| Workflows | Ruff | Ruff + checker | Only Ruff passed | Only Ruff + checker passed |
| --- | ---: | ---: | ---: | ---: |
| 15 needing changes | 179/270 | 179/270 | 4 | 4 |
| 5 already passing | 76/90 | 78/90 | 0 | 2 |
| **All 20** | **255/360 (70.8%)** | **257/360 (71.4%)** | **4** | **6** |

We matched each model, workflow and repetition across conditions. Both passed in 251 pairs and both failed in 99. The difference was **+0.56 percentage points**. An exploratory 95% interval from resampling whole workflows ran from −1.1 to +2.2 points. We found no clear improvement on this handpicked sample.

![Paired pass counts for all six model configurations, with 60 attempts per condition](charts/paired.svg)

## Reproduce the results

From this directory, use Python 3.12 or newer. The analysis uses the standard library. It reads saved observations, grades them against the Airflow 2 baseline and regenerates the tables. It makes no model calls and never imports or runs the workflow text.

```bash
uv run --locked python main.py
uv run --locked python -m unittest -v
uv run --locked python main.py --export results
uv run --locked python main.py --prompt g02 --arm plus
```

You can also use `python main.py` directly. The optional export writes `trials.csv`, `paired.svg` and `signals.svg` into the selected directory. Use `--arm ruff` for the same prompt without the checker section. The [method and data guide](METHOD.md) covers the inputs, versions, observed fields and limits of this replay.

## Follow a missing $5.50 refund

In [g02](cases/g02.json), a manual request for `{"owner": "a", "include_disputes": true}` should include a disputed refund. In repetition one, Gemma 31B returned identical code in both conditions. It kept this check from the starting workflow.

```python
allow = getattr(dag_run, "external_trigger", False) and req.get(
    "include_disputes", False
)
```

The fallback silently excluded the disputed row in the Airflow 3 probe. The reference used `dag_run.run_type == "manual"` and the same opt-in flag.

| Second manual request | Rows | Sum |
| --- | ---: | ---: |
| Airflow 2 baseline | 3 | $14.50 |
| Generated Airflow 3 code | 2 | $9.00 |
| Airflow 3 reference | 3 | $14.50 |

To verify this, find `g02,gemma4:31b,1` in [pairs.csv](pairs.csv). Both columns point to `s4`. In [the case](cases/g02.json), that source points to observation `o2`. Compare `observed.totals[1]` with `o1`, the baseline. Ruff flagged an import. Neither tool diagnosed the discrepancy in the synthetic refund total.

## What a second scan caught

We also scanned each distinct submission after generation. This answers a separate question about reviewing code.

* **127 submissions failed to load.** All came from the two local Gemma configurations. The checker warned on 91. Its invalid-import rule matched the failing import line in 90, or 31 of 49 distinct workflow and source combinations. Of the 90 matches, 77 involved the same missing module, `airflow.dag`. Ruff's AIR3 and F401 checks flagged none of those lines.
* **54 submissions ran with the expected graph but changed behavior.** Checker rules warned somewhere in 15 files. Neither tool warned in 19. Another 23 submissions raised execution errors and four changed the graph.

![Warnings by test outcome, including 19 changed outputs with no rule warning](charts/signals.svg)

A warning anywhere in a file can be unrelated to its failure. No checker rule fired on the 512 passes. These probes cover only selected behavior, so they cannot establish a general false-positive rate.

## Why five grades changed

The original Jinja environment rejected a valid Airflow `ds_nodash` filter. We replayed all 360 scheduling submissions with Airflow date helpers and the same code. Five [shipment manifest](cases/t05.json) attempts moved from execution error to pass. The original counts of 253 and 254 became 255 and 257. The program prints both totals and lists every change.
