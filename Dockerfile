# Teleon marketing agent - headless. Runs `mktagent daemon`: one run every day at schedule.daily_time,
# then the spreadsheet is emailed. Data and spreadsheets live in mounted volumes (see docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    MKT_NOTIFY=off MKT_WINTASKS=off
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-compile . && rm -rf /root/.cache

# Defaults; mount ./config over this to use your own settings.
COPY config ./config
RUN mkdir -p /app/data /app/output && chmod 777 /app/data /app/output

# Any non-root uid works (docker-compose passes the host user's uid so the files stay yours).
USER 10001
HEALTHCHECK --interval=1h --timeout=20s CMD python -c "import sqlite3; sqlite3.connect('/app/data/agent.db').execute('select 1')"
CMD ["python", "-m", "mktagent", "daemon"]
