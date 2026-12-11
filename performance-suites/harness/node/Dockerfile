# Benchmark image for the Node.js server Flags SDK (dd-trace with its OpenFeature provider).
FROM node:26.15.0-bookworm-slim
WORKDIR /bench
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY *.js ./
# Inputs (workflows.yaml, contexts) are mounted at /inputs at run time.
ENV NODE_ENV=production
