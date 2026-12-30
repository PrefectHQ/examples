"""Fixed probes for this deletion, not a sample of real search traffic."""

# One topic for each deleted tutorial page. A surviving page can also answer it.
TUTORIAL = (
    "What do I need to install for the Jaffle Shop tutorial?",
    "How do I configure DuckDB for the sample dbt project?",
    "How can I inspect dbt models in the Dagster UI before building them?",
    "How do I replace a dbt seed with a source backed by a Python asset?",
    "How do I plot order counts in a downstream asset with Plotly?",
)

# A hit requires this specific surviving page, not just any live page.
CURRENT = {
    "How do I scaffold a dbt component definition?": "index.md",
    "How do I load dbt tests as asset checks?": "reference.md",
    "How do I orchestrate dbt Cloud jobs?": "dbt-cloud.md",
    "Can Dagster+ import an existing dbt project that isn't already using Dagster?": "using-dbt-with-dagster-plus/serverless/index.md",
    "Which CI/CD files change after importing a Dagster project that includes dbt?": "using-dbt-with-dagster-plus/serverless/dagster-with-dbt.md",
}

UNRELATED = "Kubernetes pod eviction thresholds"
