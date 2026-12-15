{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='weather_date', tags=['daily']) }}

select
    day::date                   as weather_date,
    temperature_2m_max          as temp_max_c,
    temperature_2m_min          as temp_min_c,
    precipitation_sum           as precipitation_mm,
    snowfall_sum                as snowfall_cm
from {{ source('raw', 'weather_daily') }}
where day >= '{{ var("start_date") }}'
  and day <  '{{ var("end_date") }}'
