FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install Python dependencies first so this layer is cached unless requirements.txt changes.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy only the minimal runtime files needed by the investigation worker.
COPY config/ ./config/
COPY sql/ ./sql/
COPY scripts/ ./scripts/

RUN useradd --create-home --shell /bin/sh appuser && chown -R appuser:appuser /app
USER appuser

ENTRYPOINT ["python", "scripts/investigation_worker.py"]
CMD ["--fsds-dir", ""]
