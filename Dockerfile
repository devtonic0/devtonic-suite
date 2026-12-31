# Deploy only the phone's public assets and the forwarding relay, never Suite.
FROM node:22-bookworm-slim AS phone
WORKDIR /build
COPY mobile/package.json mobile/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY mobile/icon.png mobile/session.mjs mobile/link.mjs mobile/markdown.mjs ./
COPY mobile/web/ ./web/
RUN npm run build:web

FROM node:22-bookworm-slim
WORKDIR /app/relay
COPY relay/package.json relay/package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund && npm cache clean --force
COPY relay/server.mjs relay/setup.html relay/setup.js ./
COPY --from=phone /build/dist/phone/ /app/mobile/dist/phone/
USER node
ENV NODE_ENV=production PORT=8080
EXPOSE 8080
CMD ["node", "server.mjs", "--hosted"]
