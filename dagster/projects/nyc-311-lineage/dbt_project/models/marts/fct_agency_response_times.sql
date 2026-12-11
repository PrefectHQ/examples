-- Rolling: rebuilt in full from the last rolling_days days.
select
    agency,
    any_value(agency_name)                                  as agency_name,
    count(*)                                                as requests,
    count(closed_at)                                        as closed_requests,
    round(count(closed_at) / count(*), 3)                   as pct_closed,
    round(median(hours_to_close), 1)                        as median_hours_to_close,
    round(quantile_cont(hours_to_close, 0.9), 1)            as p90_hours_to_close
from {{ ref('int_service_requests_enriched') }}
where created_date > (
    select max(created_date) from {{ ref('int_service_requests_enriched') }}
) - {{ var('rolling_days') }}
group by agency
