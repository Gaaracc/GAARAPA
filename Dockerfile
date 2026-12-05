FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --frozen || uv sync --no-dev

COPY src ./src
COPY tools ./tools
COPY scripts ./scripts
COPY rules ./rules
COPY knowledge ./knowledge
COPY config ./config

CMD ["uv", "run", "python", "-m", "src.main"]
