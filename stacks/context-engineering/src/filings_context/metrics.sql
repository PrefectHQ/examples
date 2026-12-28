-- The only place metrics are defined. The server returns the definition with
-- every value, so an agent never has to guess what a number means.
CREATE OR REPLACE TABLE metrics AS
WITH quarter AS (
    -- A 10-Q tags the quarter and the year to date with the same concept.
    -- Keep the quarter. If a number appears twice, keep the less rounded one.
    SELECT f.filing_id, f.concept, arg_min(f.value, f.scale) AS value
    FROM facts f
    JOIN filings USING (filing_id)
    WHERE f.period_end = filings.period_end
      AND date_diff('day', f.period_start, f.period_end) BETWEEN 80 AND 100
    GROUP BY ALL
),
amounts AS (
    SELECT
        filing_id,
        -- Companies tag the same line differently. Banks often report revenue after
        -- interest expense, and some filers tag net income only as ProfitLoss, which
        -- includes the share that belongs to minority owners.
        coalesce(
            max(value) FILTER (concept = 'us-gaap:RevenuesNetOfInterestExpense'),
            max(value) FILTER (concept = 'us-gaap:Revenues'),
            max(value) FILTER (
                concept = 'us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax'
            )
        ) AS revenue,
        coalesce(
            max(value) FILTER (concept = 'us-gaap:NetIncomeLoss'),
            max(value) FILTER (concept = 'us-gaap:ProfitLoss')
        ) AS net_income
    FROM quarter
    GROUP BY filing_id
)
SELECT
    'quarterly_revenue' AS metric,
    'Total company revenue for the three months ending on period_end.' AS definition,
    'USD' AS unit,
    filing_id,
    revenue AS value
FROM amounts
WHERE revenue IS NOT NULL
UNION ALL
-- Net income includes any gain from selling a business. The data guide covers what
-- that does to this ratio (skills/data-guide/data-traps.md).
SELECT
    'quarterly_net_margin',
    'Net income divided by revenue for the three months ending on period_end.',
    'ratio',
    filing_id,
    round(net_income / revenue, 4)
FROM amounts
WHERE revenue > 0 AND net_income IS NOT NULL;
