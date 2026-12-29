# Environment setup

Everything runs without any key (offline mock). To use real services, edit `.env` (never committed; ignored by Git).
Paste keys into that file yourself, not into a chat.

## What you need to provide

| Priority | Variable | Get it from | Unlocks |
|---|---|---|---|
| 1 | `GEMINI_API_KEY` | https://aistudio.google.com, API keys. Has a free tier | Real answers, real accuracy and latency |
| or | `ANTHROPIC_API_KEY` | https://platform.claude.com, API keys. Paid; set a spend limit first | The same, with Claude |
| 2 | `LANGFUSE_PROJECT_ID`, `LANGFUSE_SECRET_KEY` | https://cloud.langfuse.com, project settings | Traces of every agent run |
| 3 | `VOYAGE_API_KEY` | https://dashboard.voyageai.com | Better policy search |

**Gemini free tier.** Google may use free-tier content to improve its products, so send only this project's synthetic data and never type
real personal details in the chat. Limits are per project and model, and are shown at https://aistudio.google.com/rate-limit. Put the lower
requests-per-minute number in `LLM_REQUESTS_PER_MINUTE`: calls then wait their turn, evaluations run one case at a time, and no latency is reported.
On 29 December 2026 the daily limits were 500 calls for `gemini-3.5-flash-lite` and 20 for `gemini-3.6-flash` (the fallback), for all programs
that use the same Google project together. A starter evaluation needs about 260, so only one fits in a day. The count restarts at midnight Pacific time.
`gemini-3.5-flash-lite` does every job by default. With billing on, `LLM_LARGE_MODEL=gemini-3.8-flash` gives harder cases a larger model;
run `evals.run release` after that change.

Note on Claude models: the default large model, `claude-opus-5-6`, needs an organisation with 30-day data retention. With zero data
retention, set `LLM_LARGE_MODEL=claude-opus-5-5`. If a model refuses a request, the case goes to a person.

## After adding keys

1. **Model.** Set the key and `LLM_PROVIDER=gemini` (or `anthropic`), then run in this order. The later commands use far more calls.
   ```bash
   uv run pytest tests/test_live.py -v                          # one small check per provider
   uv run python -m evals.run pr --sample 10                    # ten cases per suite, never saved; prints the number of calls
   uv run python -m evals.run pr --no-save                      # starter set; prints cost per correct decision
   uv run python -m evals.run release --versions all            # full comparison, saved to the scorecard
   uv run --group judge python -m evals.judge replies           # are replies supported by the records?
   uv run --group judge python -m evals.judge deepteam          # generated attacks
   ```
   Use the cost printed by `pr` to decide whether to run `release`: it has about 30 times as many runs with `--versions all`.
   Restart the API and worker to use the real model in the app.
2. **Voyage.** Set `VOYAGE_API_KEY` and `EMBEDDING_PROVIDER=voyage`, then rebuild the index: `uv run python -m api.cli ingest`
3. **Langfuse.** Set both variables and restart. Outside the EU region, also set `LANGFUSE_HOST`. Send one chat message and look for its trace.
4. **CI.** Add `ANTHROPIC_API_KEY` as a GitHub repository secret for the nightly job. It runs, and costs money, every night.

## Every backend variable (`.env`)

Scope: L = local, P = production. Secret values are marked ●.

| Variable | Required | Used by | Purpose and format | Scope |
|---|---|---|---|---|
| `APP_ENV` | no | all | `local`, `test` or `production` | L P |
| `LOG_LEVEL` | no | all | `INFO`, `WARNING`, ... | L P |
| `WEB_ORIGIN` | in P | API | Exact address of the web app; https in production | L P |
| `DATABASE_URL` ● | **yes** | API, worker | `postgresql://disputedesk_app:...`; restricted role, you choose the password | L P |
| `DATABASE_OWNER_URL` ● | for setup | setup, evals | Owner of the database; creates roles and tables | L P |
| `DATABASE_POOL_SIZE` | no | API, worker | Connections per process, 2 to 50, default 10 | L P |
| `REDIS_URL` ● | **yes** | API, worker | `redis://host:port/db` | L P |
| `PAYKART_API_KEY` ● | **yes** | API, worker, mock | Any random string; shared by the app and the mock | L P |
| `PAYKART_BASE_URL` | no | API, worker | Address of the mock PayKart | L P |
| `PAYKART_DATABASE_URL` ● | for the mock | mock, setup, evals | `postgresql://paykart_app:...` | L P |
| `PAYKART_TIMEOUT_S` | no | API, worker | Seconds, default 3 | L P |
| `LLM_PROVIDER` | in P | API, worker, evals | `mock`, `gemini` or `anthropic`; the mock is refused in production | L P |
| `ANTHROPIC_API_KEY` ● | with `anthropic` | API, worker, evals | Model access | L P |
| `GEMINI_API_KEY` ● | with `gemini` | API, worker, evals | Model access | L P |
| `LLM_REQUESTS_PER_MINUTE` | no | API, worker, evals | Gemini only: whole number, per model and per process. Empty means no limit | L |
| `LLM_SMALL_REQUESTS_PER_MINUTE` | no | API, worker, evals | The same for the small model alone, when its limit is higher | L |
| `LLM_SMALL_MODEL`, `LLM_LARGE_MODEL`, `LLM_FALLBACK_MODEL` | no | API, worker, evals | Empty means the provider's defaults in `api/config.py` | L P |
| `EMBEDDING_PROVIDER` | no | API, setup | `local` or `voyage`; run `ingest` after a change | L P |
| `VOYAGE_API_KEY` ● | with `voyage` | API, setup | Embeddings and reranking | L P |
| `AGENT_VERSION` | no | API, worker | `v1-baseline` to `v4-optimised` | L P |
| `AGENT_MAX_STEPS` | no | API, worker | Steps per run, 4 to 20 | L P |
| `CASE_TOKEN_BUDGET`, `CUSTOMER_DAILY_TOKEN_BUDGET` | no | API, worker | Over budget, a person takes the case | L P |
| `DAILY_SPEND_ALERT_USD` | no | worker | Alert threshold | L P |
| `AUTO_REFUND_LIMIT_PAISE` | no | API, worker | Paise; `200000` is ₹2,000 | L P |
| `AUTO_REFUND_MAX_PER_30_DAYS` | no | API, worker | Default 3 | L P |
| `RATE_LIMIT_MESSAGES_PER_MINUTE`, `RATE_LIMIT_LOGINS_PER_MINUTE` | no | API | Default 10 each | L P |
| `SESSION_TTL_HOURS` | no | API | Default 12 | L P |
| `DEMO_PASSWORD` ● | for `seed` | seed | Password of all demo accounts; you choose it | L, demo |
| `RATE_LIMIT_NEW_DEMOS_PER_HOUR` | no | API | Default 40, all visitors together | L P |
| `DEMO_LOGIN` | no | API | `true` shows one-click demo accounts (never the admin) | L, demo |
| `LANGFUSE_PROJECT_ID`, `LANGFUSE_SECRET_KEY` ● | no | API, worker | Tracing; set both or neither | L P |
| `LANGFUSE_HOST` | no | API, worker | Region address | L P |
| `FORWARDED_ALLOW_IPS` | in P | uvicorn | Your proxy's addresses, so rate limits see real visitors | P |

Docker Compose also reads `POSTGRES_OWNER_PASSWORD`, `APP_DB_PASSWORD` and `PAYKART_DB_PASSWORD`; the defaults match `.env.example`.

## Web variable (`web/.env.local`, or the Vercel project)

| Variable | Required | Purpose | Scope |
|---|---|---|---|
| `API_ORIGIN` | in P | Address of the backend, default `http://127.0.0.1:8020`. Read when the app is built | L P |

A missing or impossible setting stops the backend at start with a list of what to fix.
