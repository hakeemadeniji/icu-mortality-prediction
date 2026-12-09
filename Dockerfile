# ICU-MP 2.0: one image, one process. The web app is a static build served by the API,
# so there is no Node.js runtime in production.
#   docker build -t icu-mp:2.0.0 .

# ---- 1. build the clinician web app -----------------------------------------------------
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. service ------------------------------------------------------------------------
FROM python:3.12-slim AS service
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 PORT=8054 \
    WEB_DIST=/app/frontend/dist \
    DEMO_MODE=false \
    FORWARDED_ALLOW_IPS=127.0.0.1
WORKDIR /app/backend
COPY backend/requirements-api.txt ./
RUN pip install -r requirements-api.txt
COPY backend/api ./api
COPY backend/core ./core
COPY backend/fhir ./fhir
COPY backend/hl7v2 ./hl7v2
COPY backend/services ./services
COPY backend/model_registry ./model_registry
COPY backend/main.py ./
COPY --from=web /web/dist /app/frontend/dist
RUN useradd --uid 10001 --no-create-home icump && mkdir -p /app/backend/data && chown icump /app/backend/data
USER icump
VOLUME ["/app/backend/data"]
# 8054 HTTPS-terminated API + web app (behind the hospital reverse proxy) · 2575 HL7 v2 MLLP (optional)
EXPOSE 8054 2575
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8054/health',timeout=4).status==200 else 1)"
# Set FORWARDED_ALLOW_IPS to the reverse proxy's address so client IPs in the audit trail are real.
CMD ["sh", "-c", "exec uvicorn main:app --host \"$HOST\" --port \"$PORT\" --proxy-headers --no-server-header"]
