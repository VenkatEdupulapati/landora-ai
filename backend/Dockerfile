FROM python:3.12-slim

ARG INSTALL_CLOUD_EXTRAS=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# System geospatial runtime libraries (GDAL / PROJ / GEOS)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gdal-bin \
    libgdal-dev \
    libgeos-dev \
    libproj-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt requirements-worker.txt requirements-cloud.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt -r requirements-worker.txt \
    && if [ "${INSTALL_CLOUD_EXTRAS}" = "true" ]; then pip install -r requirements-cloud.txt; fi

COPY . .

RUN groupadd --system landora && useradd --system --gid landora --home /app landora \
    && mkdir -p /data/landcover /data/roads /data/buildings /data/water /data/protected /data/historical /data/elevation /data/outputs /data/cache \
    && chown -R landora:landora /app /data

USER landora

ENV API_HOST=0.0.0.0 \
    API_PORT=8000 \
    DATA_DIR=/data \
    DB_PATH=/data/app.db

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD sh -c "curl -fsS http://127.0.0.1:${PORT:-${API_PORT:-8000}}/health || exit 1"

CMD ["sh", "-c", "uvicorn main:app --host ${API_HOST} --port ${PORT:-${API_PORT:-8000}} --workers ${WEB_CONCURRENCY:-1} --proxy-headers"]
