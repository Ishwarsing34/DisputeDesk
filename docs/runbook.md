# Runbook

**First move for anything involving money:** sign in as the admin, open the review queue, choose *Turn automatic decisions off*.
New cases then wait for people. Refunds already requested still settle.

Every response carries `x-request-id`, and errors show it as "Reference". Search logs and `app.audit_log.correlation_id` for it.
The worker writes a log line with `"message": "alert"` each minute a problem lasts. Connect that to your paging tool.

## Quality drops
Signs: reviewers overturn more cases, "The AI and the rules disagree" grows.
1. Run `uv run python -m evals.run release` against the deployed model and compare with `evals/baseline.json`.
2. If a version caused it, set `AGENT_VERSION` back and restart the API and worker.
3. Add the failing cases to `evals/cases/dev.json` before fixing.

## Cost spikes
Alert: "Model spend today is ...". Check tokens per case in `app.agent_runs`. Lower `CUSTOMER_DAILY_TOKEN_BUDGET` or
`CASE_TOKEN_BUDGET`; cases over budget go to a person. If it is an attack, turn automatic decisions off.

## Model provider is down
The agent retries, tries the fallback model, then sends cases to people ("The AI was not available"). Nothing is lost.
Staff the queue. No restart is needed when the provider returns.

## A refund is stuck
Alert: "refunds have been unconfirmed". PayKart did not say whether it paid.
1. **Never create a second refund by hand.** The worker asks PayKart again with the same key every 20 seconds.
2. Check that the worker is running and that PayKart answers.
3. Look: `SELECT id, transaction_id, state, attempts, requested_at FROM app.refunds WHERE state IN ('requested','unknown');`
4. If PayKart declined it, the case returns to the review queue, where a person may retry the same refund.

## "Payments were refunded twice"
This should be impossible. Turn automatic decisions off, keep the database as it is, and compare `app.refunds` with PayKart's records.

## Redis is down
Automatic refunds stop and go to review. Chat keeps working, with rate limits per process. Restart Redis; nothing needs restoring.

## Roll back
Redeploy the previous image. Migrations only add things, so the previous version runs on the newer schema.
Do not downgrade the database during an incident.
