"""Render the two summary charts without external dependencies."""

from html import escape

INK = "#152536"
TEXT = "#46586B"
GRID = "#DFE6ED"
RUFF = "#385D8E"
CHECKER = "#007463"
BOTH = "#AC600E"
NEITHER = "#D1DAE4"
WIDTH = 1200


class _Chart:
    def __init__(self, height, title, description):
        self.body = [
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
                f'width="{WIDTH}" height="{height}" role="img" aria-labelledby="title desc">'
            ),
            f'<title id="title">{escape(title)}</title>',
            f'<desc id="desc">{escape(description)}</desc>',
            (
                '<g font-family="Inter, Helvetica Neue, Arial, sans-serif" '
                'style="font-variant-numeric: tabular-nums">'
            ),
        ]
        self.rect(0, 0, WIDTH, height, "#FFFFFF")
        self.text(48, 76, title, 34, weight=700)
        self.text(48, 109, description, 18, color=TEXT)

    def text(self, x, y, label, size=16, color=INK, weight=400, anchor="start"):
        self.body.append(
            f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{escape(str(label))}</text>'
        )

    def rect(self, x, y, w, h, color):
        if w > 0:
            self.body.append(
                f'<rect x="{x:.3f}" y="{y}" width="{w:.3f}" height="{h}" fill="{color}"/>'
            )

    def heading(self, study, total):
        self.text(48, 32, study, 15, CHECKER, 700)
        self.text(1152, 32, total, 16, TEXT, 600, "end")

    def legend(self, items):
        for x, color, label in items:
            self.rect(x, 141, 19, 12, color)
            self.text(x + 29, 153, label, 17, weight=500)

    def columns(self, columns):
        for x, label in columns:
            self.text(x, 202, label, 16, TEXT, 600, "end")
        self.rect(48, 215, WIDTH - 96, 1, GRID)

    def footer(self, y, lines):
        for i, line in enumerate(lines):
            self.text(48, y + 28 * i, line, 17, TEXT)

    def save(self, path):
        path.write_text("\n".join([*self.body, "</g>", "</svg>", ""]), encoding="utf-8")


def _paired(models, scores, path):
    n = sum(c.total() for c in scores.values())
    y0, step = 216, 75
    end = y0 + step * len(scores)
    notes = [
        "Each pair uses the same model, workflow and repetition. Gained means only the checker group passed.",
        "Lost means only the Ruff group passed. Same means both passed or both failed. Each workflow appears in several pairs.",
    ]
    chart = _Chart(
        end + 42 + len(notes) * 28,
        "Successful migrations on the first attempt",
        "A pass requires the workflow to load, preserve task dependencies and match the tested behavior in Airflow 2.",
    )
    chart.heading("AIRFLOW 2.11 → 3.4    /    PAIRED RESULTS", f"{n:,} matched pairs")
    chart.legend([(48, RUFF, "Ruff"), (171, CHECKER, "Ruff + readiness checker")])
    chart.text(48, 202, "Runner and model", 16, TEXT, 600)
    chart.columns([(858, "Passed"), (955, "Gained"), (1046, "Lost"), (1148, "Same")])
    left, length = 322, 443
    for percent in (0, 25, 50, 75, 100):
        x = left + length * percent / 100
        chart.text(x, 202, f"{percent}%", 15, TEXT, 500, "middle")
        chart.rect(x, y0, 1, end - y0, GRID)
    for i, (model, counts) in enumerate(scores.items()):
        y = y0 + i * step
        size = min(18, max(12, 435 // max(1, len(model))))
        chart.text(48, y + 29, models[model], 16, TEXT)
        chart.text(48, y + 54, model, size, INK, 600)
        total = counts.total()
        gained, lost = counts[False, True], counts[True, False]
        for offset, hits, color in (
            (18, counts[True, True] + lost, RUFF),
            (43, counts[True, True] + gained, CHECKER),
        ):
            if total:
                chart.rect(left, y + offset, length, 13, "#F0F3F7")
                chart.rect(left, y + offset, length * hits / total, 13, color)
            label = f"{hits}/{total}" if total else "—"
            chart.text(858, y + offset + 13, label, 18, color, 600, "end")
        for x, amount in zip((955, 1046, 1148), (gained, lost, total - gained - lost)):
            chart.text(x, y + 44, amount if total else "—", 20, INK, 600, "end")
        chart.rect(48, y + step - 1, WIDTH - 96, 1, GRID)
    chart.footer(end + 36, notes)
    chart.save(path)


def _signals(outcomes, counts, path):
    n = sum(c.total() for c in counts.values())
    step = 65
    end = 216 + len(counts) * step
    chart = _Chart(
        end + 128,
        "What the tools flagged after migration",
        "We rescanned submissions from both groups. Each bar shows how warnings split within one test outcome.",
    )
    chart.heading("AIRFLOW 2.11 → 3.4    /    CODE REVIEW", f"{n:,} submissions")
    chart.legend(
        [
            (48, CHECKER, "Checker only"),
            (240, BOTH, "Both tools"),
            (408, RUFF, "Ruff only"),
            (565, NEITHER, "Neither tool"),
        ]
    )
    chart.text(48, 202, "Test outcome", 16, TEXT, 600)
    chart.columns(
        [
            (700, "Total"),
            (821, "Checker"),
            (930, "Ruff"),
            (1040, "Both"),
            (1148, "Neither"),
        ]
    )
    for i, (outcome, c) in enumerate(counts.items()):
        y = 216 + i * step
        checker, both, ruff, neither = (
            c[True, False],
            c[True, True],
            c[False, True],
            c[False, False],
        )
        total = sum(c.values())
        chart.text(48, y + 39, outcomes[outcome], 18, INK, 600)
        x = 251
        if total:
            for number, color in [
                (checker, CHECKER),
                (both, BOTH),
                (ruff, RUFF),
                (neither, NEITHER),
            ]:
                width = 350 * number / total
                chart.rect(x, y + 22, width, 21, color)
                x += width
        else:
            chart.text(x, y + 38, "No submissions", 16, TEXT)
        chart.text(700, y + 39, total, 19, INK, 600, "end")
        for col, number, color in [
            (821, checker + both, CHECKER),
            (930, ruff + both, RUFF),
            (1040, both, BOTH),
            (1148, neither, INK),
        ]:
            chart.text(col, y + 39, number if total else "—", 19, color, 600, "end")
        chart.rect(48, y + step - 1, WIDTH - 96, 1, GRID)
    chart.footer(
        end + 36,
        [
            "Checker and Ruff totals each include submissions flagged by both. Each submission counts once per tool.",
            "The checker column counts only its own rules. Inventory notices alone do not count. Submissions may repeat code.",
            "A warning may be unrelated to the failure. A clean scan can still miss an incorrect result.",
        ],
    )
    chart.save(path)


def draw(folder, models, scores, outcomes, signals):
    _paired(models, scores, folder / "paired.svg")
    _signals(outcomes, signals, folder / "signals.svg")
