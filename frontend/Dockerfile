FROM node:26-bookworm-slim AS dependencies
WORKDIR /app
RUN npm install --global pnpm@11.17.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./

FROM dependencies AS build
RUN pnpm install --frozen-lockfile
COPY . .
ARG VITE_API_BASE_URL=/api/servicio
ARG VITE_MAX_UPLOAD_MB=4
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL} VITE_MAX_UPLOAD_MB=${VITE_MAX_UPLOAD_MB}
RUN pnpm run build

FROM dependencies AS production-dependencies
RUN pnpm install --prod --frozen-lockfile

FROM node:26-bookworm-slim
WORKDIR /app
ENV NODE_ENV=production HOST=0.0.0.0
COPY --from=production-dependencies --chown=node:node /app/node_modules ./node_modules
COPY --from=build --chown=node:node /app/package.json ./package.json
COPY --from=build --chown=node:node /app/build ./build
USER node
EXPOSE 3000
CMD ["node", "node_modules/@react-router/serve/bin.cjs", "build/server/index.js"]
