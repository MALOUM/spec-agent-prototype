# Outils Node : Repomix (pack du dépôt donné en contexte aux agents) et l'analyseur Mermaid
# (contrôle de syntaxe des diagrammes à la relecture).
ARG NODE_IMAGE=node:22-slim
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${NODE_IMAGE} AS node
RUN npm install --global repomix@1.19.0
WORKDIR /opt/mermaid-check
COPY tools/mermaid-check/package.json ./
RUN npm install --omit=dev

FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY templates ./templates
COPY repomix.config.json ./

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/repomix/bin/repomix.cjs /usr/local/bin/repomix && repomix --version
COPY --from=node /opt/mermaid-check /opt/mermaid-check
COPY tools/mermaid-check/check.mjs /opt/mermaid-check/check.mjs
RUN printf '%s' '["flowchart LR\n  a --> b"]' | node /opt/mermaid-check/check.mjs

# L'agent lit le repo analysé en lecture seule et n'exécute jamais son code :
# pas besoin de root.
RUN useradd --create-home agent && mkdir -p /work /out && chown agent:agent /work /out
USER agent

CMD ["spec-agent-worker"]
