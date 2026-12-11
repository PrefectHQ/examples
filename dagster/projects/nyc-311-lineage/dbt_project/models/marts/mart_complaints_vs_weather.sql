-- Does the weather move 311 volume? Heat complaints when it's cold,
-- noise when it's warm, street complaints after snow.
{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='created_date', tags=['daily']) }}
with daily as (
    select
        created_date,
        count(*)                                         as total_requests,
        count(*) filter (complaint_category = 'heat')    as heat_requests,
        count(*) filter (complaint_category = 'noise')   as noise_requests,
        count(*) filter (complaint_category = 'street')  as street_requests
    from {{ ref('int_service_requests_enriched') }}
    where created_date >= '{{ var("start_date") }}'
      and created_date <  '{{ var("end_date") }}'
    group by created_date
)

select
    d.created_date,
    w.temp_max_c,
    w.temp_min_c,
    w.precipitation_mm,
    w.snowfall_cm,
    d.total_requests,
    d.heat_requests,
    d.noise_requests,
    d.street_requests
from daily d
join {{ ref('stg_weather_daily') }} w on w.weather_date = d.created_date
