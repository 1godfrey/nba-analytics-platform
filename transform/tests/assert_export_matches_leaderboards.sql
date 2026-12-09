-- The export is exactly one document holding every leaderboards row, one board
-- per (period, stat), with the contract fields set. Reads each model once
-- (LEADERBOARDS is a slow view stack).
with exported as (
    select
        count(distinct b.seq) as docs,
        count(distinct b.seq, b.index) as boards,
        count(*) as leaders,
        max(d.doc:schema_version::varchar) as schema_version,
        max(d.doc:data_through::date) as data_through
    from {{ ref('leaderboards_export') }} as d,
        lateral flatten(input => d.doc:boards) as b,
        lateral flatten(input => b.value:leaders) as l
),

expected as (
    select
        count(distinct period, stat) as boards,
        count(*) as leaders,
        max(period_end) as data_through
    from {{ ref('leaderboards') }}
)

select e.*, x.boards as expected_boards, x.leaders as expected_leaders, x.data_through as expected_data_through
from exported as e
cross join expected as x
where e.docs <> 1
   or e.boards <> x.boards
   or e.leaders <> x.leaders
   or e.schema_version is distinct from '1'
   or e.data_through is distinct from x.data_through
