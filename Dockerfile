# Rentque Copilot API. Built and run by Railway (see railway.json).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# Dependencies first (cached layer), then the package itself.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY copilot ./copilot
RUN uv sync --frozen --no-dev --no-editable

RUN useradd --system --uid 10001 copilot
USER copilot

# `::` = all IPv4 and IPv6 interfaces: Railway's private network is IPv6.
CMD ["sh", "-c", "exec uvicorn copilot.api.app:create_app --factory --host :: --port ${PORT:-8000} --no-access-log"]
