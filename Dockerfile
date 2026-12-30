# syntax=docker/dockerfile:1

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv build --wheel --out-dir /dist

FROM alerta/alerta-web:9.4.0

USER root
COPY --from=builder /dist/*.whl /tmp/
RUN /venv/bin/pip install --no-cache-dir --no-deps /tmp/*.whl \
    && /venv/bin/pip uninstall -y alerta-telegram \
    && rm -f /tmp/*.whl
USER 1001
