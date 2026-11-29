# One image for the API, the worker and the one-off graph seed (docker-compose.yml).
FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir uv

# Install the locked dependencies first, so code changes reuse this layer.
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/requirements.txt \
    && uv pip install --system --no-cache -r /tmp/requirements.txt

COPY src/ src/
COPY data/ data/
COPY scripts/ scripts/
RUN uv pip install --system --no-cache --no-deps -e . \
    && useradd --create-home --uid 10001 app

USER app
EXPOSE 8000

CMD ["uvicorn", "rootcause.main:app", "--host", "0.0.0.0", "--port", "8000"]
