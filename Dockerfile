FROM python:3.12-slim

LABEL maintainer="your-team"
LABEL description="Expiry Reminder — sends email alerts for expiring certs, licenses, and services"

WORKDIR /app

# Install dependencies first (layer cached separately from app code)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY expiry.py .
RUN chmod +x expiry.py

# Data and config are mounted from the host — these are just documentation
VOLUME ["/opt/expiry-reminder/data", "/opt/expiry-reminder/config"]

ENV EXPIRY_CONFIG=/opt/expiry-reminder/config/config.yaml
ENV EXPIRY_DB=/opt/expiry-reminder/data/reminders.db

# Health check — verifies the DB is accessible
HEALTHCHECK --interval=5m --timeout=10s --retries=3 \
    CMD python expiry.py list > /dev/null 2>&1 || exit 1

CMD ["python", "expiry.py", "scheduler"]
