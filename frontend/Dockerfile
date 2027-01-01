FROM node:24-alpine AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM node:24-alpine
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3101
WORKDIR /app
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static .next/static
USER node
EXPOSE 3101
# asks under the first allowed host name, or proxy.ts would refuse the check
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --start-interval=2s \
    CMD host="${ALLOWED_HOSTS:-127.0.0.1:3101}"; \
    wget -q -O /dev/null --header "Host: ${host%%,*}" http://127.0.0.1:3101/icon.svg
CMD ["node", "server.js"]
