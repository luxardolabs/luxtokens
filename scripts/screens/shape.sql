-- `make docs-shape`: four whole weeks of real spend (Saturday to Friday) as 15-minute blocks, for
-- scripts/screens/shape.py. Names never leave the database: a session is a number drawn at random,
-- a repo and a host their place by spend; shape.py keeps only totals. Read-only.
-- first: the first day, a Saturday, as YYYY-MM-DD; zone: the zone its days are counted in.
WITH spend AS (
  SELECT time AT TIME ZONE :'zone' AS at, session_id, repository, host_name, value,
         coalesce(attributes->>'query_source', '') = 'subagent' AS subagent
  FROM claude_metric
  WHERE name = 'claude_code.cost.usage'
    AND time >= (:'first'::timestamp AT TIME ZONE :'zone')
    AND time < ((:'first'::timestamp + interval '28 days') AT TIME ZONE :'zone')
),
sessions AS (
  SELECT session_id, row_number() OVER (ORDER BY random()) AS n FROM spend GROUP BY 1
),
repos AS (
  SELECT repository, row_number() OVER (ORDER BY sum(value) DESC) AS n FROM spend GROUP BY 1
),
hosts AS (
  SELECT host_name, row_number() OVER (ORDER BY sum(value) DESC) AS n FROM spend GROUP BY 1
)
SELECT floor(extract(epoch FROM at - :'first'::timestamp) / 900)::int AS block,
       s.n AS session, r.n AS repo, h.n AS host,
       coalesce(sum(value) FILTER (WHERE NOT subagent), 0) AS main,
       coalesce(sum(value) FILTER (WHERE subagent), 0) AS subagents
FROM spend
JOIN sessions s ON s.session_id IS NOT DISTINCT FROM spend.session_id
JOIN repos r ON r.repository IS NOT DISTINCT FROM spend.repository
JOIN hosts h ON h.host_name IS NOT DISTINCT FROM spend.host_name
GROUP BY 1, 2, 3, 4
ORDER BY 1, 2, 3, 4;
