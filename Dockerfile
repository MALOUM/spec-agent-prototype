FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

COPY templates ./templates

# L'agent lit le repo analysé en lecture seule et n'exécute jamais son code :
# pas besoin de root.
RUN useradd --create-home agent && mkdir -p /work /out && chown agent:agent /work /out
USER agent

CMD ["spec-agent-worker"]
