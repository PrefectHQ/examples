-- Agencies whose 90th-percentile time to close is over their target. An
-- agency that closed nothing in the window has no p90 to judge, so it's left out.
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
