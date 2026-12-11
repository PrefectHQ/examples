-- Rolling: rebuilt in full from the last rolling_days days.
select
    r.borough,
    sum(r.requests)                                          as requests,
    p.population,
    round(sum(r.requests) * 10000.0 / p.population, 1)       as requests_per_10k_residents
from {{ ref('fct_requests_daily') }} r
join {{ ref('stg_borough_population') }} p using (borough)
where r.created_date > (
    select max(created_date) from {{ ref('fct_requests_daily') }}
) - {{ var('rolling_days') }}
group by r.borough, p.population
