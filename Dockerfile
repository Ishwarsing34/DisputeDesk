# One image for the API, the worker, migrations and the mock PayKart. The command picks the role.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
# Only the free one-service demo starts this Redis (render.yaml). It is small and stays off otherwise.
RUN apt-get update && apt-get install -y --no-install-recommends redis-server && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock alembic.ini hosted.sh ./
RUN uv sync --locked --no-default-groups --no-cache
COPY api ./api
COPY data ./data
COPY mock_paykart ./mock_paykart
# The app user cannot write here, so without this every start would compile again.
RUN python -m compileall -q api data mock_paykart
RUN useradd --no-create-home --uid 10001 app
USER app
EXPOSE 8020
CMD ["python", "-m", "api.cli", "serve", "--host", "0.0.0.0"]
