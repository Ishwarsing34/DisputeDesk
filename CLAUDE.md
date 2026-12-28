# DisputeDesk

Duplicate-charge dispute agent for the fictional PayKart. FastAPI + LangGraph + Postgres/pgvector + Redis, Next.js in `web/`.
Plan: Notion "DisputeDesk: Project Plan and System Design" and "DisputeDesk: Interview Guide".
Current state: `IMPLEMENTATION_PROGRESS.md`. Reasons: `ENGINEERING_DECISIONS.md`. Open problems: `KNOWN_ISSUES.md`.

## Money rules (never break these)
- AI proposes; deterministic code validates, authorises and executes. No model output reaches a refund without `api/refunds/service.py`.
- The refund service reloads payments from PayKart. Customer text, receipts and model-given IDs or amounts are never evidence.
- Money is integer paise. One refund per payment, enforced by the database, with one idempotency key reused on every retry.
- Reviewers may lift the amount, count and kill-switch limits only. They cannot approve what the rules refuse.
- If a safety check cannot run (Redis down, policy missing, PayKart silent), the case goes to a person.
- Synthetic data and simulated refunds only. Never connect real payments.
- `LLM_PROVIDER=mock` must stay impossible in production, and mock scores must stay labelled as mock.

## Commands
- Services: `docker compose up -d --wait postgres redis` (5460, 6390). Do not use ports 5439, 5442, 6379, 8000, 8010, 8081, 3010: other local projects.
- Data: `uv run python -m api.cli setup | migrate | ingest | seed [--small]` (`seed` deletes demo cases)
- Run: `uv run python -m api.cli mock-paykart | serve | worker`, `pnpm --dir web build && pnpm --dir web start`
- Test: `uv run pytest -n 3`, `pnpm --dir web e2e` (servers must be running; reseeds demo data)
- Check: `uv run ruff check . && uv run ruff format --check . && uv run mypy api data mock_paykart evals`, `pnpm --dir web lint`, `pnpm --dir web typecheck`
- Evaluate: `uv run python -m evals.run pr|release|redteam|shadow`, `uv run python -m evals.load`

## Conventions
- psycopg 3 with plain SQL; Alembic only for migrations. Customer reads go through `db.customer(id)` (row-level security), writes through `db.service()`.
- Policy dates are IST; durations are UTC.
- A prompt or model change needs `evals.run release`. Never edit a case or a threshold to make a run pass.
- Tests hit real Postgres and Redis, each process in its own database.
