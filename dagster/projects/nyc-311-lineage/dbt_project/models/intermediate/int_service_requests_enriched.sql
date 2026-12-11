-- Adds the fields every mart needs: the request day, a coarse complaint
-- category, and how long the request took to close.
{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='created_date', tags=['daily']) }}

select
    request_id,
    created_at,
    closed_at,
    created_date,
    agency,
    agency_name,
    complaint_type,
    case
        when complaint_type ilike 'noise%'                     then 'noise'
        when complaint_type in ('HEAT/HOT WATER', 'HEATING')   then 'heat'
        when complaint_type ilike '%street%'
          or complaint_type ilike '%sidewalk%'
          or complaint_type ilike '%pothole%'                  then 'street'
        when complaint_type ilike '%parking%'
          or complaint_type ilike '%vehicle%'                  then 'parking'
        when complaint_type ilike '%sanitation%'
          or complaint_type ilike '%dirty%'
          or complaint_type ilike '%litter%'
          or complaint_type ilike '%graffiti%'                 then 'sanitation'
        when complaint_type ilike '%water%'
          or complaint_type ilike '%sewer%'                    then 'water'
        else 'other'
    end as complaint_category,
    status,
    borough,
    date_diff('minute', created_at, closed_at) / 60.0 as hours_to_close
from {{ ref('stg_service_requests') }}
where created_date >= '{{ var("start_date") }}'
  and created_date <  '{{ var("end_date") }}'
