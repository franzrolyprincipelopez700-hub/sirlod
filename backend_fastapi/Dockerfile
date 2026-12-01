FROM python:3.12-slim-bookworm AS dependencies
WORKDIR /build
RUN python -m venv /opt/venv
COPY pyproject.toml README.md ./
COPY app ./app
RUN /opt/venv/bin/python -m pip install --no-cache-dir .

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PATH=/opt/venv/bin:${PATH} PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN groupadd --system sirlod && useradd --system --gid sirlod sirlod \
    && chown sirlod:sirlod /app
COPY --from=dependencies /opt/venv /opt/venv
COPY --chown=sirlod:sirlod app ./app
COPY --chown=sirlod:sirlod scripts ./scripts
USER sirlod
EXPOSE 3000
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-3000}\""]
