# Web UI Admin — container image
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    FLASK_APP=app.py \
    SERVICE_NAME=webui \
    SERVICE_REGISTRY_FILE=/data/services.json
# services.json and webui.db (users, audit log) live here; mount a volume.
RUN mkdir -p /data

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Every top-level module (tests/ is a folder, so it stays out).
COPY *.py ./
COPY templates ./templates
COPY static ./static

EXPOSE 8080

CMD ["python", "app.py"]