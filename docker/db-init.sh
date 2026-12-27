#!/bin/sh
# Crée, si elles manquent, les bases de l'API, de LiteLLM et de Langfuse dans le Postgres partagé.
# Rejouable sans risque : s'exécute à chaque `docker compose up`, y compris sur un volume existant.
set -eu

export PGPASSWORD="$POSTGRES_PASSWORD"
run() { psql -v ON_ERROR_STOP=1 -h postgres -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"; }

for name in specagent litellm langfuse; do
  if ! run -tAc "SELECT 1 FROM pg_roles WHERE rolname = '$name'" | grep -q 1; then
    run -c "CREATE ROLE $name LOGIN PASSWORD '$name'"
  fi
  if ! run -tAc "SELECT 1 FROM pg_database WHERE datname = '$name'" | grep -q 1; then
    run -c "CREATE DATABASE $name OWNER $name"
    echo "base $name créée"
  else
    echo "base $name déjà présente"
  fi
done

# Agent QA : les passages des documents sont rangés dans pgvector. L'extension se crée avec le
# compte administrateur ; la table, elle, vient des migrations de l'API.
psql -v ON_ERROR_STOP=1 -h postgres -U "$POSTGRES_USER" -d specagent -c "CREATE EXTENSION IF NOT EXISTS vector"
echo "extension vector présente dans specagent"
