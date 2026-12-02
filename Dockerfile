FROM node:22-bookworm-slim AS frontend
WORKDIR /build/react-dashboard
COPY react-dashboard/package*.json ./
RUN npm ci
COPY react-dashboard/ ./
COPY app/data/strategy_catalog.json /build/app/data/strategy_catalog.json
RUN npm run build

FROM python:3.12-slim
ARG INSTALL_DEMO=0
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LITE_STATE_DIR=/app/state PLAYWRIGHT_BROWSERS_PATH=/opt/lite-browsers
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_DEMO" = "1" ]; then pip install --no-cache-dir -r requirements-demo.txt && python -m playwright install --with-deps chromium; fi
COPY app/ ./app/
COPY --from=frontend /build/react-dashboard/dist ./react-dashboard/dist
RUN useradd --uid 10001 --create-home lite && mkdir -p /app/state && chown -R lite:lite /app
USER lite
EXPOSE 8001
CMD ["python", "-m", "uvicorn", "app.api_server:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
