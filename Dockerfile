FROM node:22-slim AS web
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

FROM python:3.13-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /bin/uv
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
COPY src ./src

FROM base AS test
RUN uv sync --locked
COPY tests ./tests
CMD ["pytest", "-q", "-p", "no:cacheprovider"]

FROM base AS app
COPY --from=web /build/src/healthbot/web/static/app ./src/healthbot/web/static/app
RUN useradd --no-create-home healthbot && install -d -o healthbot /data
USER healthbot
CMD ["sh", "-c", "alembic upgrade head && python -m healthbot.data.demo && exec uvicorn --factory healthbot.main:create_app --host 0.0.0.0 --port 8000"]
