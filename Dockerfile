FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY bot.py cli_test.py ./

# Saved client reports live in /app/reports (REPORTS_DIR), served at /reports/<file>.html.
# World-writable so the container can run as the VPS user's uid (see docker-compose.yml).
# In practice these are replaced by the bind mounts.
ENV REPORTS_DIR=/app/reports
RUN mkdir -p /app/data/scans /app/data/bot_scans /app/reports && chmod -R 777 /app/data /app/reports

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
