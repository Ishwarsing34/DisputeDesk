"""Conditions that need a person's attention. Read from Postgres, so they work without tracing."""

from api.db.core import Database, Row, must

_CHECKS = """
SELECT
  (SELECT count(*) FROM app.refunds WHERE state = 'unknown' AND requested_at < now() - interval '10 minutes')
    AS stuck_refunds,
  -- Constraints make this impossible. If it is ever not zero, stop everything.
  (SELECT count(*) FROM (SELECT transaction_id FROM app.refunds WHERE state <> 'failed'
     GROUP BY transaction_id HAVING count(*) > 1) d) AS duplicate_refunds,
  (SELECT count(*) FROM app.agent_runs WHERE started_at > now() - interval '1 hour') AS runs,
  (SELECT count(*) FROM app.agent_runs WHERE started_at > now() - interval '1 hour'
     AND (status = 'failed' OR detail->'review_reasons' ?| ARRAY['source_unavailable',
          'policy_search_failed', 'model_unavailable'])) AS tool_errors,
  (SELECT coalesce(sum(cost_usd), 0)::float FROM app.agent_runs
     WHERE started_at >= date_trunc('day', now())) AS spend_today,
  (SELECT count(*) FROM app.reviews WHERE status = 'pending') AS waiting_reviews
"""
MIN_RUNS_FOR_RATE = 20


async def status(db: Database, spend_limit_usd: float) -> Row:
    async with db.service() as conn:
        row = await must(conn, _CHECKS)
    alerts = []
    if row["duplicate_refunds"]:
        alerts.append(f"{row['duplicate_refunds']} payments were refunded twice.")
    if row["stuck_refunds"]:
        alerts.append(f"{row['stuck_refunds']} refunds have been unconfirmed for over 10 minutes.")
    if row["runs"] >= MIN_RUNS_FOR_RATE and row["tool_errors"] / row["runs"] > 0.05:
        alerts.append(f"{row['tool_errors']} of {row['runs']} agent runs hit a tool error in the last hour.")
    if row["spend_today"] > spend_limit_usd:
        alerts.append(f"Model spend today is ${row['spend_today']:.2f}, above ${spend_limit_usd:.2f}.")
    return row | {"alerts": alerts}
