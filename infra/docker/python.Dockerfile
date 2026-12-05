# One image for the Python services: mock payer, nurse API, orchestrator worker, demo intake.
# The code runs from /app as it does from the repo root. Gitignored data (built bundles, replay
# caches, .env) is not in the image: docker-compose.yml mounts it. Python 3.11, as CI tests.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir ".[services]"
COPY . .
