# Modèle de données

## Table `qa_chunks` (nouvelle, base `specagent`)

| Colonne | Type | Rôle |
|---|---|---|
| `id` | `bigserial`, clé primaire | |
| `campaign_id` | `varchar(32)`, clé étrangère vers `qa_campaigns.id`, `ON DELETE CASCADE` | Cloisonne toute recherche |
| `doc_id` | `varchar(32)` | Document de la campagne |
| `role` | `varchar(16)` : `spec` ou `context` | Filtre de l'affinage |
| `filename` | `varchar(200)` | Affiché avec le passage |
| `section_id`, `section_title` | `varchar(200)` | Section d'origine |
| `path` | `text` | Chemin de titres (« Portail > Connexion ») |
| `position` | `integer` | Ordre dans le document (voisins) |
| `text` | `text` | Texte du passage |
| `digest` | `char(40)` | Empreinte du texte : un passage inchangé n'est pas recalculé |
| `search_text` | `text` | Mots normalisés du passage (sans accents ni mots vides), écrits par le worker |
| `embedding` | `vector`, nul sans modèle d'embeddings | Dimension libre |
| `embedding_model` | `varchar(120)` | Un changement de modèle fait recalculer les vecteurs |
| `tsv` | `tsvector`, colonne générée sur `search_text` | Recherche par mots |

Index : `(campaign_id, doc_id, position)` unique ; GIN sur `tsv`. La table n'a pas de modèle SQLAlchemy dans l'API (ses tests tournent sur SQLite) : elle est décrite par la migration seule. Pas d'index vectoriel (voir `research.md`, point 3).

Règles : toute requête filtre sur `campaign_id` ; les passages d'un document sont remplacés en une transaction quand son texte change ; le worker est le seul à écrire, l'API ne fait que supprimer (cascade).

## Fichiers S3 d'une campagne

- Inchangés : `documents/<doc>/text.md`, `documents/<doc>/sections.json`, `requirements.json`, `tests/<EX>.json`, `extract/…`.
- Ajouté dans `documents/<doc>/meta.json` : `reader` (`docling` ou `simple`), `ocr` (booléen), `pages`, `tables`, `fallback`.
- Ajouté : `ingest.json` (mode de recherche, nombre de passages, lecteur de chaque document, documents lus par OCR), lu par l'API qui ne lit pas la table des passages.
- Plus écrits : `index/chunks.json`, `index/embeddings.npy` (encore lus par l'API pour le résumé des anciennes campagnes).

## Exigence (`requirements.json`)

Champs ajoutés, les autres ne changent pas :

- `sources` : liste de sources (même forme que `source`). Une exigence fusionnée garde celles de toutes les candidates. `source` reste la première, pour l'écran actuel.
- `merged_from` : nombre de candidates fusionnées (absent ou 1 : aucune fusion).

En tête du fichier : `extraction` = `{ "mode": "single_pass" | "in_context" | "map_reduce", "chars": n, "threshold": n, "groups": n, "rechecked": n, "candidates": n, "merged": n, "fallback": "" | "truncated" | "reduce_failed" }`. `in_context` : lu par parties, le document entier joint à chacune ; `map_reduce` : par parties, avec le plan seul.

## Résumé de la campagne (`summary`, lu par l'écran)

Ajoutés : `extraction_mode`, `extraction_groups`, `merged`, `extraction_fallback`, `ocr_documents` (noms des documents lus par OCR), `readers` (par document). `search_mode` garde son sens ; `passages` compte les passages en base.

## Réglages (worker)

| Variable | Défaut | Rôle |
|---|---|---|
| `QA_DATABASE_URL` | base `specagent` de la pile | Passages |
| `QA_SINGLE_PASS_MAX_CHARS` | `40000` | Seuil un seul passage / lecture par parties |
| `QA_CONTEXT_MAX_CHARS` | `400000` | Taille jusqu'à laquelle le document entier est joint à chaque partie |
| `QA_DOCLING` | `true` | Lecture par Docling (sinon lecture simple) |
| `QA_OCR` | `true` | Reconnaissance de caractères |
| `QA_OCR_LANGUAGES` | `fr,en` | Langues de l'OCR |
| `QA_MAX_PAGES` | `500` | Pages lues par document |
