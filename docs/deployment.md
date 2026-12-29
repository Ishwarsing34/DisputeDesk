# Deployment

Nothing has been deployed. These are the steps for the planned setup: Vercel for `web/`, any container host for the backend.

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
