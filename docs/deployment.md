# Deployment

The free demo is live at https://disputedesk-chi.vercel.app. The rest is the full setup: Vercel for `web/`, any container host for the backend.

## Free demo

Website on Vercel, database on Neon, and one free Render service that runs the API, the worker and the mock PayKart in one process
(`python -m api.cli hosted`, settings in [`render.yaml`](../render.yaml)). A small Redis runs inside the same container (`hosted.sh`), because Render
allows one free Redis per account and nothing in ours has to survive a restart.
Tested locally on 29 December 2026 with 512 MB and a tenth of a CPU: ready in 30 s, about 100 MB used, one real Gemini refund in 15 s.

Type every key and password into the provider's own page or into `.env.neon` (git ignores it). Never put them in the repository or a chat.

**1. Neon.** Create a project in Singapore with Postgres 17 or 18. Copy the **direct** connection string, not the pooled one (no `-pooler` in the host name).

**2. Fill the database, from your computer.** Create `.env.neon` in the project folder. Make up two long random passwords, letters and digits only:

```
DATABASE_OWNER_URL=<the string from Neon>
DATABASE_URL=postgresql://disputedesk_app:<password 1>@<same host>/<same database>?sslmode=require
PAYKART_DATABASE_URL=postgresql://paykart_app:<password 2>@<same host>/<same database>?sslmode=require
DEMO_PASSWORD=<a new password for the demo accounts>
```

```powershell
uv run --env-file .env.neon python -m api.cli setup
```

If this hangs, your network probably has broken IPv6. Give it the IPv4 address for this window and try again:

```powershell
$env:PGHOSTADDR = (Resolve-DnsName <host> -Type A | Where-Object IPAddress | Select-Object -First 1).IPAddress
```

The owner's address stays on your computer. Render only gets the two restricted ones. Run `setup` again after a release that changes
tables or the policy. To reset the demo, use `seed` instead of `setup`: it deletes all demo cases.

**3. Render.** New, Blueprint, and choose this repository. It asks for four values: `DATABASE_URL` and `PAYKART_DATABASE_URL` from
`.env.neon`, `GEMINI_API_KEY`, and `WEB_ORIGIN` (the site's address from step 4; put `https://example.com` until you have it).
Copy the service's address, `https://....onrender.com`. `/health/ready` there should say `"database": true, "redis": true`.

**4. Vercel.** Import this repository, set the root directory to `web`, add `API_ORIGIN` with the Render address, and deploy.
Then set `WEB_ORIGIN` on Render to the exact Vercel address, with `https://` and no slash at the end. Sign-in fails until they match.

**5. Check.** Sign in as Riya Sharma, report the double charge, and see the progress lines appear one by one.

What to expect from the free plan:
- The service sleeps after 15 idle minutes. The next visitor waits a minute or more; the sign-in page says so.
- The worker sleeps too. A refund with an unclear result is settled after the next visit, and still paid only once.
- Free Gemini allows 500 calls a day, about 150 chats, shared by all visitors and by your own evaluations. After that, cases go to the reviewer.
- All visitors share the demo accounts, and one sign-in limit of 30 a minute.
- The scorecard shows only runs saved in the Neon database. Evaluations save to the database in `.env`, so new runs must be copied over.

## Full setup

**Database.** PostgreSQL 17 with pgvector. `DATABASE_OWNER_URL` creates roles and tables and is used only by the setup command.
The running app uses the restricted role in `DATABASE_URL`.

**Backend.** One image (`Dockerfile`), three processes:

| Process | Command | Count |
|---|---|---|
| Release step | `python -m api.cli migrate && python -m api.cli ingest` | once per release |
| API | `python -m api.cli serve --host 0.0.0.0 --port 8020` | 1 or more |
| Worker | `python -m api.cli worker` | 1 |

For the demo, also run `python -m api.cli mock-paykart --host 0.0.0.0` on a private address, and `seed` once.
Health checks: `/health/live` and `/health/ready`.

**Production settings.** `APP_ENV=production`, `LLM_PROVIDER=anthropic` or `gemini` on a paid plan (the API refuses to start with the mock), `WEB_ORIGIN` set to the
exact https address of the site, and new values for every password and key.
Set uvicorn's `FORWARDED_ALLOW_IPS` to your proxy's addresses. Without it, every visitor shares one sign-in rate limit.
Do not use `*` unless the API can only be reached through that proxy.

**Web.** Vercel project with root directory `web` and one variable, `API_ORIGIN`, the backend's https address.
The browser talks only to the site, which forwards `/api/*`.
Check on the first deployment that progress lines appear one by one; a proxy that buffers would show them all at once.

**Everything in containers, on one machine:** `docker compose --profile app up --build`
