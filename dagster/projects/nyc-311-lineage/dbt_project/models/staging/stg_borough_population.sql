-- The source has one row per borough plus an "NYC Total" row, with a column
-- per decade. Keep the 2020 census count for the five boroughs.
select
    upper(trim(borough))        as borough,
    "_2020"::bigint             as population
from {{ source('raw', 'borough_population') }}
where age_group = 'Total Population'
  and trim(borough) <> 'NYC Total'
