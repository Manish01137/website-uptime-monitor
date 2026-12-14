# Small, reproducible image for the monitor (and the dashboard).
FROM python:3.12-slim-bookworm

# Don't write .pyc files; print logs immediately (important for `docker logs`)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MONITOR_INTERVAL=300

WORKDIR /app

# Install dependencies first so this layer is cached between code changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as an unprivileged user, and keep the DB / reports / logs on volumes
RUN useradd --create-home monitor \
 && mkdir -p data reports logs \
 && chown -R monitor:monitor /app
USER monitor
VOLUME ["/app/data", "/app/reports", "/app/logs"]

EXPOSE 8000

# Unhealthy if no live check was saved in the last 3 intervals (monitor is stuck).
# start-period gives the first round time to finish.
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 \
  CMD ["python", "monitor.py", "health"]

# Default: run the monitor loop. docker-compose overrides this for the dashboard.
CMD ["python", "monitor.py", "run", "--report"]
