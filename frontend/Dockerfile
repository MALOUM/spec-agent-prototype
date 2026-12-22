# syntax=docker/dockerfile:1
ARG NODE_IMAGE=node:22-slim
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.29-alpine

# --- construction : types, lint, tests, puis bundle statique ---------------------
FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run lint && npm test && npm run build

# --- exécution : nginx sans privilèges, fichiers statiques et relais vers l'API ---
FROM ${NGINX_IMAGE}
# Le système de fichiers du conteneur est monté en lecture seule : la configuration rendue au
# démarrage (variables d'environnement) et les fichiers temporaires vont dans /tmp.
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp \
    API_UPSTREAM=api:8000 \
    MAX_UPLOAD_MB=200
COPY nginx/nginx.conf /etc/nginx/nginx.conf
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY nginx/site.conf.template nginx/proxy.inc.template /etc/nginx/templates/
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=5 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
