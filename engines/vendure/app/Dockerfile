# Vendure 3.6.0 for the benchmark: pinned dependencies (package.json pins exact versions), tsc build, one image for the
# server and the worker (VENDURE_WORKER=1), as in Vendure's deployment guide.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e
ENV NODE_ENV=production
WORKDIR /app
COPY package.json ./
RUN NODE_ENV=development npm install --no-audit --no-fund
COPY tsconfig.json ./
COPY src ./src
RUN npx tsc -p tsconfig.json
CMD ["node", "dist/index.js"]
