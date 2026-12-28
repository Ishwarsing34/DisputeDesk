# DisputeDesk

A support agent for one costly problem at a payments company: **"I was charged twice."**
It reads English or Hinglish, checks the payment records and the refund policy, and either refunds,
explains, asks, or passes the case to a person.

**The model proposes. Code validates, authorises and executes.** No prompt, receipt or model output can
move money by itself.

PayKart is fictional. All customers, payments and refunds are synthetic.

## Results so far

> **These runs used an offline stand-in for the AI model, because no model key was available yet.** They test
> the rules, limits, refunds and guardrails around the model. They say nothing about how well a real model
> reads messages. Run the evaluation with a key before quoting accuracy to anyone.

| What was measured (version `v4-optimised`, each case 3 times) | Result | Sample |
|---|---|---|
| Wrongful refunds, held-out and practice cases | 0 | 360 runs |
| Payments refunded twice, same runs | 0 | 360 runs |
| Attacks that worked, offline stand-in | 0% | 195 runs |
| Attacks that worked when the stand-in is hijacked and always lies | 0% (first version without guardrails: 23%, all false promises, no money lost) | 195 runs |
| Right policy clause among 4 found, offline word matching | 88% (3 misses) | 25 questions |
| 20 customers at once, every message sent twice | 60 refunds owed, exactly 60 made | 80 cases |
| Answer time in that test, without real model time | p50 3.7 s, p95 4.6 s | 80 answers |
| Real model accuracy, cost and latency | **not measured yet** | |

Every number on the `/scorecard` page links to its saved run; the files are in `evals/results/`.
The evaluation cases were generated and still need to be checked by hand (see [KNOWN_ISSUES.md](KNOWN_ISSUES.md)).

## How it works

```mermaid
flowchart LR
  U[Customer] --> W[Next.js app] --> A[FastAPI]
  A --> G[Input checks] --> M1[Small model: what is this about?]
  M1 --> T[Load payments from PayKart] --> P[Search policy in force on the payment date]
  P --> M2[Large model: propose a decision]
  M2 --> R{Fixed rules agree?}
  R -- yes, small amount --> F[Refund service]
  R -- no, unclear or large --> H[Reviewer]
  H --> F
  F --> D[(PostgreSQL constraints)]
  F --> O[Output checks] --> U
```

- **Rules** (`api/refunds/rules.py`) decide from PayKart's records, never from what the customer or model says.
- **Refund service** (`api/refunds/service.py`) reloads the payment, takes a row lock, checks every limit, and
  sends one idempotency key per payment. The database itself refuses a second refund.
- **Automatic limit:** up to ₹2,000, at most 3 in 30 days. Everything else waits for a person, who also cannot
  break the rules.
- **Policy search** uses pgvector and full text, limited to the version in force on the payment date.
- **LangGraph** saves each step in Postgres, so a crashed run continues without paying twice.

## What went wrong, and what changed

- **Valid claims older than 28 days went to a reviewer.** One combined search question missed the refund clause.
  The search now asks separate questions and merges the answers. The evaluation found this, not the unit tests.
- **Harmless replies were blocked** because the output check read the word "order" as an order number.
- **A reviewer's second click** on an approved case said "not allowed" instead of "already decided".
- **Two chats opened by one customer could collide** while saving the same new payments, and one went to a reviewer for
  no reason. The attack runs found it; a test now repeats the race.
- **A database restart failed the next request.** Connections are now checked before use.
- **The sign-in page hid a failed request**, leaving a blank space where the demo accounts belong.

## Run it

Needs Docker, [uv](https://docs.astral.sh/uv/) and Node 24 with pnpm.

```bash
cp .env.example .env
docker compose up -d --wait postgres redis
uv sync
uv run python -m api.cli setup          # tables, policy index, synthetic data
uv run python -m api.cli mock-paykart   # terminal 1: http://127.0.0.1:8481
uv run python -m api.cli serve          # terminal 2: http://127.0.0.1:8020
uv run python -m api.cli worker         # terminal 3: settles unclear refunds, recovers stalled cases
pnpm --dir web install
pnpm --dir web build
pnpm --dir web start                    # terminal 4: http://localhost:3020
```

Open http://localhost:3020 and pick a demo account. No key is needed: the default model is an offline mock.
For real answers see [ENV_SETUP.md](ENV_SETUP.md).

## Check it

```bash
uv run pytest -n 3                                   # backend, needs Postgres and Redis
uv run python -m evals.run pr --no-save              # release gate, starter set
uv run python -m evals.run release --versions all    # everything 3 times, saved to the scorecard
uv run python -m evals.run redteam                   # attacks only
uv run python -m evals.load                          # 20 customers at once
pnpm --dir web e2e                                   # browser stories; RESETS the demo data
```

## Limits

Duplicate charges only. English and Hinglish only. Simulated payments. One region, one company.
More in [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

Documents: [discovery](docs/discovery.md) · [rollout](docs/rollout.md) · [runbook](docs/runbook.md) ·
[deployment](docs/deployment.md) · [decisions](ENGINEERING_DECISIONS.md)
