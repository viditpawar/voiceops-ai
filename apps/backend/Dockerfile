# syntax=docker/dockerfile:1.7
# One image, several entrypoints: voiceops-api, voiceops-worker, voiceops-sim, alembic.

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
RUN pip install --no-cache-dir uv==0.13.13
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY voiceops ./voiceops
COPY alembic.ini ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/app/.venv/bin:$PATH"
RUN groupadd --system --gid 10001 voiceops \
    && useradd --system --uid 10001 --gid voiceops --home-dir /app --shell /usr/sbin/nologin voiceops
WORKDIR /app
COPY --from=builder --chown=voiceops:voiceops /app /app
# The only writable path under a read-only root filesystem (ECS task volume / Compose tmpfs).
RUN chmod 1777 /tmp
VOLUME ["/tmp"]
USER 10001:10001
EXPOSE 8000 9101
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)" || exit 1
CMD ["voiceops-api"]
