# checkov:skip=CKV_DOCKER_2:Healthchecks are defined in docker-compose.yml
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Install security updates for the OS packages now, instead of waiting for
# the next python:3.12-slim release. Build with --pull to start from the newest base.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py db.py sites.py checker.py probe.py collector.py ./
COPY templates ./templates

# Do not run as root inside the container.
RUN useradd --system --no-create-home appuser
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
