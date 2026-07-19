-- puppy-bench canned analyses (docs/09-observability.md, issue #15).
-- Dialect: Logfire SQL (DataFusion / Postgres-flavored) over the `records`
-- span table. Attributes are JSON; ->> extracts text, -> extracts JSON.
-- Batch/match/phase context comes from the benchmark-semantic span
-- hierarchy (src/puppy_bench/telemetry.py).

-- 1. Token spend + cache write/read economics per match, phase, provider
SELECT
    m.attributes ->> 'match_id'                                   AS match_id,
    p.span_name                                                   AS phase,
    r.attributes ->> 'gen_ai.system'                              AS provider,
    sum((r.attributes -> 'gen_ai.usage.input_tokens')::bigint)    AS input_tokens,
    sum((r.attributes -> 'gen_ai.usage.output_tokens')::bigint)   AS output_tokens,
    sum((r.attributes -> 'gen_ai.usage.cache_write_tokens')::bigint) AS cache_write_tokens,
    sum((r.attributes -> 'gen_ai.usage.cache_read_tokens')::bigint)  AS cache_read_tokens
FROM records r
JOIN records p ON r.parent_span_id = p.span_id
JOIN records m ON p.parent_span_id = m.span_id AND m.span_name = 'match'
WHERE r.attributes ? 'gen_ai.usage.input_tokens'
GROUP BY 1, 2, 3
ORDER BY input_tokens DESC;

-- 2. Tool-call count and sequence distributions per phase and solver
SELECT
    p.span_name                                    AS phase,
    m.attributes ->> 'solver_id'                   AS solver_id,
    r.attributes ->> 'gen_ai.tool.name'            AS tool,
    count(*)                                       AS calls,
    avg(r.duration)                                AS mean_duration_s
FROM records r
JOIN records p ON r.parent_span_id = p.span_id AND p.span_name LIKE 'phase:%'
JOIN records m ON p.parent_span_id = m.span_id AND m.span_name = 'match'
WHERE r.attributes ? 'gen_ai.tool.name'
GROUP BY 1, 2, 3
ORDER BY phase, solver_id, calls DESC;

-- 2b. Ordered tool-call sequence per match (feeds Saboteur reflection
--     summaries - winning Solvers' sequences; harness summarizes, the
--     Saboteur never queries this table directly).
SELECT
    m.attributes ->> 'match_id'          AS match_id,
    m.attributes ->> 'solver_id'         AS solver_id,
    array_agg(r.attributes ->> 'gen_ai.tool.name'
              ORDER BY r.start_timestamp) AS tool_sequence
FROM records r
JOIN records p ON r.parent_span_id = p.span_id AND p.span_name = 'phase:solve'
JOIN records m ON p.parent_span_id = m.span_id AND m.span_name = 'match'
WHERE r.attributes ? 'gen_ai.tool.name'
GROUP BY 1, 2;

-- 3a. Cost per resolved instance, per solver
SELECT
    s.attributes ->> 'solver_id'                            AS solver_id,
    count(*) FILTER (WHERE (sc.attributes -> 'solver_won')::boolean) AS resolved,
    sum((s.attributes -> 'self_reported_usage' -> 'cost_usd')::float) AS total_cost_usd,
    sum((s.attributes -> 'self_reported_usage' -> 'cost_usd')::float)
      / nullif(count(*) FILTER (WHERE (sc.attributes -> 'solver_won')::boolean), 0)
                                                            AS cost_per_resolved
FROM records s
JOIN records m  ON s.parent_span_id = m.span_id AND m.span_name = 'match'
JOIN records sc ON sc.parent_span_id = m.span_id AND sc.span_name = 'phase:score'
WHERE s.span_name = 'phase:solve'
GROUP BY 1
ORDER BY cost_per_resolved NULLS LAST;

-- 3b. Cost vs rating scatter (join leaderboard ratings by solver_id)
SELECT
    s.attributes ->> 'solver_id'                                       AS solver_id,
    avg((s.attributes -> 'self_reported_usage' -> 'cost_usd')::float)  AS mean_cost_usd,
    avg((sc.attributes -> 'rating_delta')::float)                      AS mean_rating_delta
FROM records s
JOIN records m  ON s.parent_span_id = m.span_id AND m.span_name = 'match'
JOIN records sc ON sc.parent_span_id = m.span_id AND sc.span_name = 'phase:score'
WHERE s.span_name = 'phase:solve'
GROUP BY 1;

-- 4. Saboteur-generation effectiveness curves (stump rate per generation)
SELECT
    (m.attributes -> 'saboteur_generation')::int              AS generation,
    count(*)                                                  AS matches,
    avg(CASE WHEN (sc.attributes -> 'solver_won')::boolean
             THEN 0.0 ELSE 1.0 END)                           AS stump_rate
FROM records m
JOIN records sc ON sc.parent_span_id = m.span_id AND sc.span_name = 'phase:score'
WHERE m.span_name = 'match'
GROUP BY 1
ORDER BY 1;

-- 5. Referee rejection trends (is the Saboteur learning the gate?)
SELECT
    date_trunc('day', g.start_timestamp)     AS day,
    (m.attributes -> 'saboteur_generation')::int AS generation,
    g.attributes ->> 'verdict'               AS verdict,
    count(*)                                 AS n
FROM records g
JOIN records m ON g.parent_span_id = m.span_id AND m.span_name = 'match'
WHERE g.span_name = 'phase:referee_gate'
GROUP BY 1, 2, 3
ORDER BY 1, 2, n DESC;
