# Next.js standalone build (next.config.ts sets output: "standalone").
FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# These are read at build time: NEXT_PUBLIC_* are compiled into the browser
# bundle, and the /api proxy target into the server (next.config.ts). By
# default the browser calls /api on this same origin and the server forwards
# it to the API container.
ARG NEXT_PUBLIC_API_URL=/api
ARG NEXT_PUBLIC_AUTH_REQUIRED=true
# true for the public demo: no key prompt, an anonymous visitor ID, daily limits.
ARG NEXT_PUBLIC_PUBLIC_MODE=false
ARG API_INTERNAL_URL=http://api:8000
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL \
    NEXT_PUBLIC_AUTH_REQUIRED=$NEXT_PUBLIC_AUTH_REQUIRED \
    NEXT_PUBLIC_PUBLIC_MODE=$NEXT_PUBLIC_PUBLIC_MODE \
    API_INTERNAL_URL=$API_INTERNAL_URL \
    NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:22-alpine AS run
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
RUN addgroup -S app && adduser -S app -G app
COPY --from=build --chown=app:app /app/.next/standalone ./
COPY --from=build --chown=app:app /app/.next/static ./.next/static
COPY --from=build --chown=app:app /app/public ./public
USER app
EXPOSE 3000
CMD ["node", "server.js"]
