FROM node:22-bookworm-slim AS node-runtime
WORKDIR /railway-sdk
COPY backend/railway_sandbox/package.json ./package.json
RUN npm install --omit=dev --no-package-lock
FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /railway-sdk/node_modules ./railway_sandbox/node_modules
COPY backend/railway_sandbox/package.json ./railway_sandbox/package.json
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY backend/tests ./tests
COPY backend/railway_sandbox/sandbox.mjs ./railway_sandbox/sandbox.mjs
COPY demo_websites ./demo_websites
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
