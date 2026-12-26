# Tasks: Agent QA, ingestion Docling, passages dans pgvector, extraction selon la taille

**Input**: `specs/001-qa-docling-pgvector/` (spec.md, plan.md, research.md, data-model.md, contracts/)

**Tests**: demandés par la constitution (principe V) : chaque histoire vient avec les siens.

## Format: `[ID] [P?] [Story] Description`

`[P]` : peut se faire en parallèle (fichiers différents, pas de dépendance).

## Phase 1: Setup

- [x] T001 Remplacer l'image `postgres:15.6` par `pgvector/pgvector:pg15` (services `postgres` et `db-init`) dans `docker-compose.yml`
- [x] T002 Créer l'extension `vector` dans la base `specagent` dans `docker/db-init.sh` (rejouable)
- [x] T003 [P] Ajouter `psycopg[binary]`, `pgvector` et l'extra `docling` (`docling[rapidocr]`) dans `pyproject.toml`
- [x] T004 [P] Ajouter les réglages `QA_DATABASE_URL`, `QA_SINGLE_PASS_MAX_CHARS`, `QA_DOCLING`, `QA_OCR`, `QA_OCR_LANGUAGES`, `QA_MAX_PAGES` dans `src/spec_agent/config.py`, `docker-compose.yml` et `.env.example`

## Phase 2: Foundational (bloque toutes les histoires)

- [x] T005 Migration `backend/alembic/versions/0004_qa_chunks.py` (table, index, cascade, colonne `tsv` générée) et `QaChunkRow` dans `backend/src/spec_api/infrastructure/db/models.py`
- [x] T006 `src/spec_agent/qa_store.py` : connexion, remplacement des passages d'un document, recherche par sens, recherche par mots, voisins, comptage, message clair si la table ou l'extension manque
- [x] T007 [P] Tests de `qa_store` sur un Postgres réel avec pgvector dans `tests/test_qa_store.py` (ignorés si aucune base de test n'est joignable) et service Postgres pgvector dans le job worker de `.github/workflows/ci.yml`
- [x] T008 [P] Test de contrat des colonnes de `qa_chunks` entre worker et API dans `tests/test_api_contract.py`
- [x] T009 Le worker attend l'API saine (`depends_on`) dans `docker-compose.yml`

## Phase 3: User Story 4 - Passages enregistrés en base (P2, faite d'abord : les autres s'appuient dessus)

**Test indépendant** : créer une campagne, voir ses passages en base, générer des cas de test, supprimer la campagne, ne plus rien trouver.

- [x] T010 [US4] Tests : ingestion qui écrit en base, document ajouté sans recalcul des autres, repli sans embeddings, cloisonnement entre campagnes, dans `tests/test_qa.py`
- [x] T011 [US4] `ingest_documents` écrit les passages par `qa_store` (empreinte par passage, vecteurs recalculés si le modèle change) dans `src/spec_agent/qa.py`
- [x] T012 [US4] `RagIndex` cherche en base (sens et mots), garde reformulation, fusion, reclassement et voisins, dans `src/spec_agent/qa_rag.py` ; retrait de l'index S3 et du BM25 en mémoire
- [x] T013 [US4] Campagne sans passages en base : réingestion depuis `text.md` dans `src/spec_agent/qa.py`
- [x] T014 [P] [US4] Suppression en cascade vérifiée et `chunks` dans le résumé, dans `backend/tests/test_qa_api.py` et `backend/src/spec_api/application/qa.py`

## Phase 4: User Story 1 - Un seul passage sous le seuil (P1)

**Test indépendant** : document sous le seuil, un seul appel d'extraction, sources et citations présentes.

- [x] T015 [US1] Tests : choix du mode au seuil (inclus), un seul appel, bascule si la réponse est coupée, dans `tests/test_qa_extract.py`
- [x] T016 [US1] Créer `src/spec_agent/qa_extract.py` : y déplacer l'extraction de `qa.py`, ajouter `choose_mode` et l'extraction en un seul passage avec bascule
- [x] T017 [US1] Écrire `extraction` dans `requirements.json` et `extraction_mode` dans le résumé ; ligne dans le suivi en direct

## Phase 5: User Story 2 - Découpage puis consolidation au-dessus du seuil (P1)

**Test indépendant** : document au-dessus du seuil, une règle répétée dans deux chapitres donne une exigence à deux sources.

- [x] T018 [US2] Tests : regroupement des candidates, fusion avec toutes les sources, numéro inconnu ou fusionné deux fois refusé, consolidation en échec, reprise qui garde les groupes lus, dans `tests/test_qa_extract.py`
- [x] T019 [P] [US2] Prompt `qa-consolidate-requirements` dans `src/spec_agent/prompts.py`
- [x] T020 [US2] Regroupement des candidates par similarité et consolidation par lots, avec contrôle par programme et repli, dans `src/spec_agent/qa_extract.py`
- [x] T021 [P] [US2] Consolidation simulée dans `mock_llm/server.py`
- [x] T022 [US2] Champs `sources` et `merged_from` des exigences, lus par l'API sans perte, dans `backend/tests/test_qa_api.py`

## Phase 6: User Story 3 - Lecture par Docling, tableaux et OCR (P2)

**Test indépendant** : PDF avec tableau, le texte lu contient le tableau, une exigence en cite une ligne.

- [x] T023 [US3] Tests : lecteur Docling simulé, repli sur la lecture simple, document sans texte, tableau jamais coupé au milieu d'une ligne, formats acceptés, dans `tests/test_qa.py`
- [x] T024 [US3] Lecture par Docling (`DocumentConverter`, `DocumentStream`, limites de pages et de taille, OCR RapidOCR et langues) avec repli, et `meta.json` par document, dans `src/spec_agent/qa_docs.py`
- [x] T025 [US3] Découpage qui garde les tableaux entiers et répète l'en-tête, dans `src/spec_agent/qa_docs.py`
- [x] T026 [US3] `Dockerfile` : extra `docling`, torch CPU, modèles téléchargés à la construction, `DOCLING_ARTIFACTS_PATH`, argument `WITH_DOCLING`
- [x] T027 [P] [US3] Formats `.pptx`, `.html`, `.htm` acceptés dans `backend/src/spec_api/domain/qa.py` et `backend/tests/test_qa_api.py`
- [x] T028 [US3] `readers` et `ocr_documents` dans le résumé de la campagne, dans `src/spec_agent/qa.py`

## Phase 7: Écrans, parcours, documentation

- [x] T029 [P] Écrans : formats au dépôt, mode d'extraction, nombre de passages, document lu par OCR, sources multiples d'une exigence, dans `frontend/src/apps/qa/` avec leurs tests
- [x] T030 Parcours : PDF avec tableau, campagne en map-reduce, passages en base puis supprimés, dans `scripts/smoke.py` ; réglages de la CI dans `.github/workflows/ci.yml`
- [x] T031 [P] README et `.env.example` : Docling, OCR, pgvector, seuil, limites connues
- [ ] T032 Dérouler `quickstart.md` avec un vrai modèle sur le Mac (88 000 caractères, PDF numérisé, taille de l'image) : non faisable dans l'environnement de développement, noté dans la PR

## Dependencies & Execution Order

- Phase 1, puis phase 2 : bloquent tout le reste.
- US4 (phase 3) avant US1 et US2 : l'extraction et la consolidation utilisent les passages et les embeddings en base.
- US1 avant US2 : même module, le mode découpé prolonge le choix du mode.
- US3 est indépendante des phases 4 et 5 ; placée après parce qu'elle alourdit l'image.
- Phase 7 à la fin.

## Implementation Strategy

Livrable intermédiaire après la phase 5 : pgvector et les deux modes d'extraction fonctionnent avec la lecture actuelle des documents. Docling et l'OCR s'ajoutent ensuite sans rien changer au reste.

## Écarts constatés à la réalisation

- T003 : pas de paquet Python `pgvector` (vecteurs passés en texte) ; l'extra Docling prend `docling-slim` avec les seuls formats et modèles utiles.
- T005 : pas de modèle SQLAlchemy `QaChunkRow` dans l'API, dont les tests tournent sur SQLite ; la table est décrite par la migration seule et supprimée en cascade par la base.
- T008 : le test de contrat des colonnes est dans `tests/test_qa_store.py`, avec les tests sur PostgreSQL.
- T009 : le worker attend `db-init` (extension créée), pas l'API ; une table encore absente donne un message clair.
- T020 : le modèle désigne les fusions sans réécrire d'énoncé.

## Phase 8 : amendement du 2026-12-25 (document entier à chaque appel)

- [x] T033 `_complete` accepte un contexte commun, envoyé comme préfixe mis en cache, dans `src/spec_agent/index.py`
- [x] T034 Mode `in_context`, prompt `qa-extract-in-context`, premier appel seul puis parallèle, dans `src/spec_agent/qa_extract.py`, `qa.py`, `prompts.py`
- [x] T035 Contrôle de complétude (partie sans exigence relue une fois) dans `src/spec_agent/qa.py`
- [x] T036 Seuil à 40 000, `QA_CONTEXT_MAX_CHARS`, dans `config.py`, `docker-compose.yml`, `.env.example`
- [x] T037 Poids de rareté des mots dans la recherche lexicale, dans `src/spec_agent/qa_store.py`
- [x] T038 Tests (`tests/test_qa_extract.py`, `tests/test_qa_store.py`), écrans, parcours, README

## Phase 9 : amendement du 2026-12-26 (deux lectures, passages situés, découpage par Docling)

- [x] T039 Lectures répétées : `quote_span`, `merge_passes`, `read_passes`, réglage `QA_EXTRACT_PASSES`, dans `src/spec_agent/qa_extract.py`, `qa.py`, `config.py`
- [x] T040 Phrase de contexte : prompt `qa-chunk-context`, `qa_rag.contextualize`, champ `Chunk.context`, colonne `context` de `qa_chunks`, `contexts.json`, réglage `QA_CHUNK_CONTEXT`, dans `src/spec_agent/qa_rag.py`, `qa_docs.py`, `qa_store.py`, `qa.py`, `prompts.py`, `backend/alembic/versions/0004_qa_chunks.py`
- [x] T041 Découpage par le `HybridChunker` de Docling, rattachement aux sections, repli sur le découpage du Markdown, dans `src/spec_agent/qa_docs.py`, `qa.py`, `pyproject.toml`
- [x] T042 `QA_CONTEXT_MAX_CHARS` à 250 000 dans `config.py`, `docker-compose.yml`, `.env.example`
- [x] T043 Mesure contre un jeu de référence : `scripts/qa_eval.py`, `eval/qa/README.md`, `eval/qa/exemple/`
- [x] T044 Résumé de la campagne (`recovered`, `situated`, `chunkers`) dans l'API et à l'écran
- [x] T045 Tests (`tests/test_qa_extract.py`, `tests/test_qa_ingest.py`, `tests/test_qa_store.py`, API, écran), faux modèle, parcours de la pile, README
- [ ] T046 Mesurer avec un vrai modèle sur de vraies spécifications (rappel avec une et deux lectures, recherche avec et sans phrase de contexte, coût)

## Phase 10 : amendement du 2026-12-26 (PDF transcrits par un modèle, découpage structurel pour tous)

- [x] T047 Fichiers joints à un appel (`files` de `index._complete`, bloc `file`, contenu absent des traces)
- [x] T048 Lecture des PDF par lots de pages : `src/spec_agent/qa_pdf.py`, prompt `qa-pdf-read`, réglages `QA_PDF_READER`, `LLM_MODEL_READER`, `QA_PDF_BATCH_PAGES`, alias `spec-reader` de la passerelle
- [x] T049 Lots gardés sur S3 (`documents/<doc>/pdf/`), tokens de lecture comptés dans la tâche, repli sur la lecture simple, dans `src/spec_agent/qa.py` et `qa_docs.py`
- [x] T050 Découpage de tous les documents par le `HybridChunker` depuis leur Markdown (`qa_docs.markdown_document`, `markdown_pieces`)
- [x] T051 Docling sans modèle dans les dépendances de base, lecteur de PDF local en option (`WITH_DOCLING=false` par défaut), `pyproject.toml`, `Dockerfile`, `docker-compose.yml`
- [x] T052 Tests (`tests/test_qa_pdf.py`, lecture et ingestion), faux modèle, parcours de la pile, écran, README, `.env.example`
- [ ] T053 Essayer la transcription avec un vrai modèle sur de vrais PDF (tableaux, pages numérisées, long document) par OpenRouter puis par Bedrock

Écart : la colonne `context` est ajoutée dans la migration `0004_qa_chunks` elle-même, pas dans une migration suivante, parce que cette migration n'est encore sur aucune base (PR 12 non fusionnée). Une base où `0004` a déjà été appliquée depuis cette branche doit la rejouer (`alembic downgrade 0003_qa` puis `upgrade head`).
