-- One day per run: Dagster passes the partition window as vars.
{{ config(materialized='incremental', incremental_strategy='delete+insert', unique_key='created_date', tags=['daily']) }}

select
    unique_key::bigint                              as request_id,
    created_date::timestamp                         as created_at,
    closed_date::timestamp                          as closed_at,
    partition_date                                  as created_date,
    upper(trim(agency))                             as agency,
    agency_name,
    complaint_type,
    descriptor,
    status,
    coalesce(nullif(upper(trim(borough)), ''), 'UNSPECIFIED') as borough,
    incident_zip,
    latitude::double                                as latitude,
    longitude::double                               as longitude
from {{ source('raw', 'service_requests') }}
where partition_date >= '{{ var("start_date") }}'
  and partition_date <  '{{ var("end_date") }}'
