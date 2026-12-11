{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='created_date', tags=['daily']) }}

select
    created_date,
    borough,
    complaint_category,
    count(*) as requests
from {{ ref('int_service_requests_enriched') }}
where created_date >= '{{ var("start_date") }}'
  and created_date <  '{{ var("end_date") }}'
group by all
