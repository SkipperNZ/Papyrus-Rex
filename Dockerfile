# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
WORKDIR /app

# зависимости — отдельным слоем, кэшируется, пока pyproject.toml/uv.lock не меняются
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev


FROM python:3.12-slim-bookworm
WORKDIR /app

RUN useradd --system --create-home --home-dir /home/prex --shell /usr/sbin/nologin prex

COPY --from=builder /app/.venv /app/.venv
COPY src ./src
ENV PATH="/app/.venv/bin:${PATH}" \
    DB_PATH=/data/prex.db

# config/ и /data сознательно НЕ бейкаются — монтируются при `docker run`
# (config меняется без пересборки образа, /data — постоянное состояние SQLite)
RUN mkdir -p /data /app/config && chown -R prex:prex /data /app/config

USER prex
ENTRYPOINT ["prex"]
CMD ["run-once"]
