FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABRIDGE_ENV=production

WORKDIR /app

# Create non-root runtime user and persistent storage directories
RUN groupadd -r databridge && useradd -r -g databridge -d /app databridge \
    && mkdir -p /app/data/raw_uploads /app/data/backups /app/logs \
    && chown -R databridge:databridge /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=databridge:databridge . .

USER databridge

VOLUME ["/app/data", "/app/logs"]

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["python", "-m", "scripts.healthcheck"]

STOPSIGNAL SIGINT

CMD ["python", "-m", "scripts.serve"]
