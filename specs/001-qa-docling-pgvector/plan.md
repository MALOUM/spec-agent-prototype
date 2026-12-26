# Implementation Plan: Agent QA, ingestion Docling, passages dans pgvector, extraction selon la taille

**Branch**: `claude/project-thread-mt4vxs` | **Date**: 2026-12-25 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/001-qa-docling-pgvector/spec.md`

## Summary

L'ingestion de l'Agent QA lit les documents avec Docling (structure, tableaux, OCR des pages numérisées) et enregistre les passages dans une table pgvector du Postgres de la pile. La recherche hybride se fait en base. L'extraction des exigences choisit son mode d'après la taille de la spécification : un seul appel au modèle sous un seuil réglable (20 000 caractères), lecture par parties puis consolidation au-dessus. Détail des choix dans [research.md](./research.md).

## Technical Context

**Language/Version**: Python 3.12 (worker et API), TypeScript 6 et React 19 (écrans)

**Primary Dependencies**: Strands Agents, LiteLLM, Hatchet ; ajoutés au worker : `docling[rapidocr]` 2.x (extra facultatif), `psycopg[binary]` 3, `pgvector` 0.5 ; API : FastAPI, SQLAlchemy, Alembic, Dishka

**Storage**: PostgreSQL 15 avec l'extension pgvector (image `pgvector/pgvector:pg15`), table `qa_chunks` ; S3 (RustFS) pour les documents et les résultats, comme aujourd'hui

**Testing**: pytest (worker, API), vitest (écrans), parcours `scripts/smoke.py` sur la pile Docker avec le faux modèle

**Target Platform**: Docker Compose sur Linux et macOS, sans GPU

**Project Type**: application web (worker, API, frontend)

**Performance Goals**: recherche de passages sous 2 s pour 5 000 passages, hors appels au modèle ; un document sous le seuil : un seul appel d'extraction

**Constraints**: profil `mock` sans aucune clé ; aucun téléchargement de modèle à l'exécution ; Docling et les embeddings sont facultatifs (repli sur la lecture simple et la recherche par mots)

**Scale/Scope**: campagnes de 1 à 13 documents, jusqu'à 500 pages par document, quelques milliers de passages par campagne, 400 exigences au plus

## Constitution Check

| Principe | Respect | Remarque |
|---|---|---|
| I. Applications autonomes | Oui | Seul l'Agent QA change. Le changement d'image Postgres touche toute la pile mais reste sur la même version majeure. |
| II. L'API ne charge pas le code du worker | Oui, avec un écart écrit | Le worker écrit dans une table de la base de l'application. Contrat dans `contracts/qa_chunks.md`, vérifié par un test. Voir « Complexity Tracking ». |
| III. Rien sans source | Oui | La consolidation garde toutes les sources ; un contrôle par programme empêche d'inventer ou de perdre une exigence. |
| IV. Échecs visibles, pas rejoués à l'identique | Oui | Replis : lecture simple si Docling échoue, mode découpé si la réponse est coupée, dédoublonnage par programme si la consolidation échoue, recherche par mots sans embeddings. |
| V. Vérifié avant d'être annoncé | Oui | Tests à chaque étape, parcours Docker étendu (PDF, map-reduce, pgvector). Vrai modèle et OCR à vérifier sur le Mac. |

Revu après la conception (phase 1) : pas d'autre écart.

## Project Structure

### Documentation (this feature)

```text
specs/001-qa-docling-pgvector/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── api.md
│   └── qa_chunks.md
├── checklists/requirements.md
└── tasks.md
```

### Source Code (repository root)

```text
src/spec_agent/
├── qa_docs.py        # modifié : lecture par Docling (PDF, DOCX, PPTX, HTML), OCR, repli sur la lecture simple, tableaux gardés entiers
├── qa_store.py       # nouveau : passages dans pgvector (écriture, recherche par sens et par mots, voisins)
├── qa_rag.py         # modifié : l'index s'appuie sur qa_store ; reformulation, fusion et reclassement inchangés
├── qa_extract.py     # nouveau : choix du mode, un seul passage, map, consolidation (sorti de qa.py)
├── qa.py             # modifié : ingestion et orchestration ; l'extraction part dans qa_extract.py
├── prompts.py        # modifié : prompt qa-consolidate-requirements
└── config.py         # modifié : QA_DATABASE_URL, QA_SINGLE_PASS_MAX_CHARS, QA_DOCLING, QA_OCR, QA_OCR_LANGUAGES, QA_MAX_PAGES

backend/
├── alembic/versions/0004_qa_chunks.py           # nouveau : table qa_chunks
├── src/spec_api/infrastructure/db/models.py     # modifié : QaChunkRow (schéma et cascade seulement)
├── src/spec_api/domain/qa.py                    # modifié : formats acceptés
└── tests/

frontend/src/apps/qa/     # modifié : formats au dépôt, mode d'extraction, passages, OCR, sources multiples

docker/db-init.sh         # modifié : extension vector dans la base specagent
docker-compose.yml        # modifié : image pgvector, QA_DATABASE_URL, le worker attend l'API
Dockerfile                # modifié : extra docling, torch CPU, modèles téléchargés à la construction
mock_llm/server.py        # modifié : consolidation simulée
scripts/smoke.py          # modifié : PDF avec tableau, map-reduce, passages en base
tests/                    # test_qa.py complété, test_qa_store.py, test_qa_extract.py
```

**Structure Decision**: on garde la structure du dépôt (worker à la racine, `backend/`, `frontend/`). Deux modules nouveaux dans le worker pour ne pas grossir `qa.py` : `qa_store.py` (base) et `qa_extract.py` (modes d'extraction).

## Ordre de réalisation

1. **Socle** : image pgvector, extension, migration, `qa_store.py`, réglages. Sans cela rien d'autre ne se teste.
2. **Passages en base (US4)** : l'ingestion écrit dans pgvector, la recherche lit en base, suppression en cascade, campagnes existantes réingérées.
3. **Un seul passage (US1)** puis **map-reduce (US2)** : `qa_extract.py`, prompt de consolidation, faux modèle.
4. **Docling et OCR (US3)** : lecteur, repli, image Docker.
5. **Écrans, parcours, documentation.**

Docling vient en dernier parce qu'il alourdit l'image et le temps de construction : les étapes 1 à 3 se vérifient vite sans lui.

## Risques

- **Image du worker** : torch CPU et les modèles Docling ajoutent environ 2 Go (estimation) et plusieurs minutes de construction, y compris dans la CI. Si la CI dépasse 30 minutes, l'image de CI se construit sans l'extra Docling (`--build-arg WITH_DOCLING=false`) et le PDF du parcours passe par la lecture simple.
- **Mémoire** : Docling et l'OCR demandent de l'ordre de 2 à 4 Go pendant la lecture d'un gros PDF. À mesurer sur le Mac.
- **Volume Postgres existant** : même version majeure, donc lisible par la nouvelle image. À vérifier sur le Mac de Fares, où les volumes ont un historique.
- **Qualité de la consolidation** : dépend du regroupement préalable. Seuil de similarité réglable dans le code, à ajuster sur la spécification de 88 000 caractères.

## Complexity Tracking

| Écart | Pourquoi | Alternative plus simple écartée |
|---|---|---|
| Le worker écrit dans la base de l'application | La demande place les passages dans pgvector, et c'est le worker qui lit, découpe et cherche | Passer par l'API pour chaque écriture et chaque recherche : un aller-retour HTTP par requête, et l'API devrait porter la logique de recherche |
| Deux lecteurs de documents (Docling et lecture simple) | Repli exigé (FR-003), tests unitaires sans torch, Markdown lu sans modèle | Docling seul : la CI et tout document que Docling refuse seraient bloqués |
