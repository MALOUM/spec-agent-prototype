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

# Agent QA : par défaut, les PDF sont transcrits par le modèle de lecture, et l'image n'embarque
# ni torch ni modèles. `--build-arg WITH_DOCLING=true` ajoute le lecteur de PDF local de Docling
# (mise en page, tableaux, RapidOCR pour les pages numérisées), pour `QA_PDF_READER=docling` :
# les PDF ne quittent alors pas le worker. Torch est pris en version CPU et les modèles sont
# téléchargés ici : rien à télécharger à l'exécution. L'image pèse alors plusieurs gigaoctets.
ARG WITH_DOCLING=false
ENV DOCLING_ARTIFACTS_PATH=/opt/docling-models HF_HUB_OFFLINE=1 OMP_NUM_THREADS=4
RUN if [ "$WITH_DOCLING" = "true" ]; then \
      pip install --extra-index-url https://download.pytorch.org/whl/cpu ".[docling]" \
      && HF_HUB_OFFLINE=0 docling-tools models download -o "$DOCLING_ARTIFACTS_PATH" \
           layout tableformer rapidocr --rapidocr-backend-lang onnxruntime:latin \
      && chmod -R a+rX "$DOCLING_ARTIFACTS_PATH" ; \
    fi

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
