# Multi-stage Dockerfile for 墨词 MoCi (Phase 2)
# Stage 1: Build React + Vite frontend bundle
FROM node:22-alpine AS web-builder

WORKDIR /app/web
COPY web/package.json web/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi
COPY web/ ./
RUN npm run build

# Stage 2: Python 3.12 runtime serving FastAPI + built web/dist
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MOCI_DATA_DIR=/data \
    MOCI_ENV=production

WORKDIR /app

# Install Python dependencies
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy backend code, optional Phase 1 reference assets, and built frontend
COPY backend/ ./backend/
COPY --from=web-builder /app/web/dist ./web/dist

# Ensure persistent data directory exists and is mounted as a volume
RUN mkdir -p /data /data/backups
VOLUME ["/data"]

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1

# Single worker is REQUIRED (in-process asyncio.Lock, enrichment worker, scheduler, SQLite WAL)
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
