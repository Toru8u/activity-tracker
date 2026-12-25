FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install locked dependencies + server extra without editable dev overhead
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY deploy/grafana/provisioning ./grafana-defaults

RUN uv sync --locked --no-dev --extra server \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /data /grafana-provisioning \
    && chown -R appuser:appuser /app /data /grafana-provisioning

ENV PATH="/app/.venv/bin:$PATH"
ENV ACTIVITY_TRACKER_RULES_PATH="/data/rules.local.json"
ENV GRAFANA_PROVISIONING_SOURCE="/app/grafana-defaults"

USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3)" || exit 1

CMD ["uvicorn", "activity_tracker.server.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
