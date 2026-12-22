# Image de base surchargeable (miroir d'entreprise) : --build-arg PYTHON_IMAGE=...
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install .

COPY alembic.ini ./
COPY alembic ./alembic

# L'API n'a besoin d'aucun privilège : utilisateur dédié, système de fichiers en lecture seule
# (voir docker-compose.yml), seul /tmp est inscriptible.
RUN useradd --create-home --uid 10001 api
USER api

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=2)"]

# Les migrations passent avant le démarrage : l'API ne sert jamais sur un schéma en retard.
CMD ["sh", "-c", "alembic upgrade head && exec spec-api"]
