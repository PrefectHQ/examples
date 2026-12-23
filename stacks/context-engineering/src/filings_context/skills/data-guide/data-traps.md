# Data traps

## Net income includes businesses the company sold

`quarterly_net_margin` divides all net income by revenue. When a company sells a
business, the gain is part of net income, but the sold business is no longer part
of revenue. The margin jumps for one quarter and says nothing about the business
that is left. SAMPLE-TOOLS has this in the third quarter of 2026.

**What to do:** before you compare how profitable companies are, call
`search_filings` for each one with the query `continuing discontinued operations`.
If the filing splits net income, divide income from continuing operations by
revenue, give that margin, and say what the reported one was.

## An empty result with `section="mdna"` doesn't mean the company said nothing

Section labels come from the part and item numbers in the filing. Most companies
put Management's Discussion and Analysis (MD&A) in Part I, Item 2, which gets the
label `mdna`. Some put the same discussion in Part I, Item 1, together with the
financial statements. That text gets the label `financial_statements`, and the
filing has no `mdna` chunks at all.

**What to do:** search again with the same query and ticker and no `section`. If
that finds the discussion, answer from it and mention where the company put it.
SAMPLE-BANK is filed this way.

## A filing tags the quarter and the year to date with the same name

The financial statements show three months and nine months side by side, and both
carry the same tag. `get_metric` returns the three months. A number you read in
the text may cover the longer period.

**What to do:** use `get_metric` for revenue and net margin, and name the period
when you quote any other number.
