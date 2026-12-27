# The calls server: Druks's program on Pipecat that carries phone calls. It runs
# beside Druks as its own Compose service. The build context is the repository's
# druks-calls/ directory.
FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

COPY --from=docker.io/astral/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82 /uv /usr/local/bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

COPY calls/ ./calls/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

USER nobody
EXPOSE 8002
CMD ["sh", "-c", "exec uvicorn calls.app:app --host 127.0.0.1 --port \"${PORT:-8002}\""]
