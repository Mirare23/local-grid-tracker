FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY static ./static
COPY bot.py cli_test.py ./

# World-writable so the container can run as the VPS user's uid (see docker-compose.yml).
# In practice these are replaced by the bind mounts.
RUN mkdir -p data/scans data/bot_scans reports && chmod -R 777 data reports

EXPOSE 8001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
