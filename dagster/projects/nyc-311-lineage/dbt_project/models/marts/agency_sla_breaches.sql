-- Include every agency with a matching target and a non-null p90 time to close.
-- Only rows where is_breaching = true count as breaches.
select
    r.agency,
    r.agency_name,
    r.closed_requests,
    r.p90_hours_to_close,
    t.target_hours_p90,
    r.p90_hours_to_close > t.target_hours_p90 as is_breaching
from {{ ref('fct_agency_response_times') }} r
join {{ ref('agency_sla_targets') }} t using (agency)
where r.p90_hours_to_close is not null
