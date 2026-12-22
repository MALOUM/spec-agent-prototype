# spec-agent (prototype local)

Agent qui lit un dépôt GitHub et rédige une **spécification technique détaillée** en suivant un **template Markdown** fourni par l'utilisateur.

- Agents : [Strands Agents](https://strandsagents.com), modèles appelés via **LiteLLM**.
- Contexte : le dépôt est emballé une fois par [Repomix](https://repomix.com) et partagé entre les sections, avec **cache de prompt**.
- Orchestration : **Hatchet** auto-hébergé (Hatchet Lite).
- Stockage : S3 (RustFS en local, compatible S3). Le dépôt analysé y est déposé en **zip**.
- Sortie : Markdown avec diagrammes **Mermaid**, **citations** des fichiers sources et **incertitudes** signalées.
- Boucle humaine : relecture, puis régénération d'une section avec le retour du relecteur.

Ce prototype tourne entièrement avec Docker Compose. La cible ECS n'est pas couverte ici.

## Démarrage

Prérequis : Docker avec Compose v2.

```bash
cp .env.example .env        # renseigner LLM_MODEL et LLM_API_KEY
docker compose up -d --build
docker compose run --rm cli generate --repo pallets/itsdangerous
```

La spec est écrite dans `out/<run_id>/spec.md`, avec un `report.json` (citations, incertitudes, tokens).

Sous Linux, pour que les fichiers de `out/` vous appartiennent : `HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose run --rm cli …`.

| Interface | Adresse | Identifiants |
|---|---|---|
| Hatchet (suivi des runs, reprises) | http://localhost:8888 | `admin@example.com` / `Admin123!!` |
| Console S3 (RustFS) | http://localhost:9001 | `specagent` / `specagent-secret` |

### Tester sans clé de modèle

Un faux modèle compatible OpenAI permet de vérifier tout le câblage (Hatchet, S3, outils de l'agent, citations, assemblage). Le texte produit n'a aucune valeur.

```bash
LLM_MODEL=openai/mock LLM_API_KEY=mock LLM_API_BASE=http://mock-llm:8080/v1 \
  docker compose --profile mock up -d --build
docker compose --profile mock run --rm cli generate --repo pallets/itsdangerous
```

## Commandes

```bash
# Générer (branche par défaut, template fourni)
docker compose run --rm cli generate --repo owner/name

# Choisir la ref, le template et la langue
docker compose run --rm cli generate --repo owner/name --ref v2.1.0 \
  --template /app/templates/mon-template.md --language anglais

# Partir d'un zip déjà déposé sur S3 (mode cible) ; --repo ne sert alors que de libellé
docker compose run --rm cli generate --zip-key depots/mon-repo.zip --repo owner/name

# Boucle humaine : régénérer une section avec un retour de relecture
docker compose run --rm cli regenerate --run-id <run_id> --section architecture \
  --feedback "Détaille le flux d'authentification et ajoute un diagramme de séquence."

# Récupérer à nouveau la spec d'un run
docker compose run --rm cli fetch --run-id <run_id>
```

Le dossier `templates/` est monté dans le conteneur : déposez-y vos templates et passez `--template /app/templates/<fichier>.md`.

Repo privé : renseignez `GITHUB_TOKEN` dans `.env` (accès en lecture au contenu).

## Écrire un template

Voir [`templates/spec-template.md`](templates/spec-template.md).

- Chaque titre de niveau 2 (`## …`) est une **section**, rédigée par un agent dédié.
- Le commentaire HTML placé sous le titre (`<!-- … -->`) est la **consigne** donnée à l'agent.
- Le texte hors commentaire est conservé tel quel en tête de la section.
- Ce qui précède la première section (titre, introduction) est repris en tête de la spec. `{{repo}}` est remplacé par le nom du dépôt.

## Fonctionnement

```mermaid
flowchart LR
    cli["CLI"] -->|"template + declenchement"| hatchet["Hatchet Lite"]
    hatchet --> ingest["ingest : zip du repo vers S3"]
    ingest --> plan["plan : sections du template + pack Repomix"]
    plan --> sections["write-section x N : un agent Strands par section"]
    sections --> assemble["assemble : spec.md + verification"]
    sections <-->|"LiteLLM"| llm["Modele"]
    ingest & plan & sections & assemble <--> s3[("S3")]
    assemble --> out["out/run_id/spec.md"]
```

1. **ingest** télécharge l'archive zip du dépôt à un commit précis et la dépose sur S3 (`runs/<run_id>/repo.zip`). Avec `--zip-key`, le zip déjà présent sur S3 est utilisé tel quel.
2. **plan** découpe le template en sections et prépare le contexte commun avec Repomix (voir plus bas).
3. **write-section** est lancée une fois par section. Chaque tâche rapatrie le zip et le pack depuis S3, puis lance un agent Strands équipé de quatre outils en lecture seule : `list_dir`, `read_file`, `find_files`, `search_code`. La première section tourne seule pour écrire le cache de prompt, les autres le relisent en parallèle. Chaque tâche est rejouée seule en cas d'échec (2 reprises). Une réponse coupée par la limite de tokens est continuée, pas relancée.
4. **assemble** concatène les sections, vérifie les citations et ajoute une annexe de vérification.

Tout l'état d'un run est sur S3 sous `runs/<run_id>/` : `repo.zip`, `template.md`, `plan.json`, `repo-pack.md`, `sections/<id>.md` et `.json`, `spec.md`, `report.json`. Un worker peut donc reprendre n'importe quelle étape sans disque partagé.

### Contexte du dépôt et cache de prompt

Repomix emballe le dépôt en un seul fichier. Selon sa taille en tokens, comparée à `REPO_PACK_MAX_TOKENS` :

| Mode | Quand | Ce que reçoit chaque agent |
|---|---|---|
| Pack complet | le dépôt entier tient dans le budget | tous les fichiers, lignes numérotées ; les outils servent rarement |
| Index (catalogue) | le pack complet ne tient pas (défaut) | la vue d'ensemble et le catalogue des fichiers, qui servent de carte ; le détail passe par les outils. Voir ci-dessous |
| Carte compressée | `INDEX_ENABLED=false` et le pack compressé tient, au besoin réduit au code | signatures et structure (tree-sitter) ; l'agent lit le détail avec ses outils |
| Outils seuls | `INDEX_ENABLED=false` et rien ne tient, ou `REPO_PACK_MAX_TOKENS=0` | l'arborescence ; tout passe par les outils |

Ce contexte est placé dans le prompt système, identique pour toutes les sections d'un run : il est facturé une fois en écriture de cache, puis relu à tarif réduit. Le cache est activé pour les modèles Claude (en direct ou derrière OpenRouter ou un proxy LiteLLM) et laissé au choix de Strands pour les autres.

Mesures sur `pallets/itsdangerous` (49 fichiers, 7 sections, Claude Sonnet 5.5 via OpenRouter) :

| | Avant (outils seuls, sans cache) | Après (pack complet + cache) |
|---|---|---|
| Tokens en entrée | 398 671, plein tarif | 457 042, dont 390 312 lus depuis le cache et 66 702 écrits |
| Tokens en sortie | 42 618 | 43 881 |
| Appels d'outils | 90 | 0 |
| Durée | 1 min 50 | 2 min 10 |
| Citations (invalides) | 341 (0) | 391 (0) |

Sur un dépôt plus gros, `pallets/flask` (230 fichiers, 383 509 tokens en pack complet), le mode carte compressée du code (84 855 tokens) a donné : 7 sections en 2 min 10, 121 appels d'outils, 287 citations toutes valides, 7 079 627 tokens en entrée dont 6 798 803 lus depuis le cache et 280 716 écrits, 52 215 en sortie. La carte est relue à chaque appel d'outil : sans cache, ce mode coûterait très cher.

Repomix est lancé avec le fichier de configuration du projet (`repomix.config.json`), jamais avec celui du dépôt analysé, et son contrôle de sécurité écarte les fichiers qui semblent contenir des secrets.

### Gros dépôts : indexer une fois, puis rédiger

Quand le dépôt ne tient pas en pack complet, il est lu **une seule fois** au lieu d'être réexploré par chaque section.

1. **`index`** (étape du workflow) découpe les fichiers en petits lots et lance une tâche Hatchet `index-batch` par lot, en parallèle. Chaque tâche est un appel simple au modèle `LLM_MODEL_INDEX`, sans boucle d'agent : il lit les fichiers numérotés et écrit une **fiche** par fichier (rôle, symboles avec leurs lignes, dépendances, notes). Un fichier sans fiche valide est repris seul.
2. Un catalogue (une ligne par fichier, avec « utilisé par ») et une vue d'ensemble sont construits à partir des fiches.
3. À la rédaction, le rédacteur reçoit la vue d'ensemble et le catalogue (préfixe commun, mis en cache), qui lui servent de **carte**. Il va ensuite lire le code lui-même avec ses outils, dont `read_files` qui lit plusieurs passages en un appel. C'est le réglage par défaut (`INDEX_MAX_FICHES=0`, `INDEX_CATALOG=compact`).
4. En option (`INDEX_MAX_FICHES=8` par exemple), un petit appel choisit les fiches utiles à la section et les joint au message. La section couvre un peu plus large et coûte un peu moins, mais elle recopie parfois une erreur de fiche sans relire le code.

L'index est stocké sous `index/<dépôt>/<empreinte du zip>/` et ne dépend pas du template : un autre template, une régénération ou un nouveau run sur le même contenu le réutilisent. Une indexation interrompue reprend là où elle s'est arrêtée.

Comparaison sur `pallets/flask` (230 fichiers), les 7 sections du template fourni, via OpenRouter, le 22 décembre 2026. Un seul run par variante : les écarts faibles ne sont pas significatifs.

| Variante | Coût de rédaction | Appels d'outils | Citations (invalides) | Citations exactes | Exactitude | Couverture | Clarté | Erreurs relevées |
|---|---|---|---|---|---|---|---|---|
| Catalogue seul, Sonnet (**défaut**) | 1,29 $ | 63 | 402 (0) | 35 sur 42 | 8,1 | 8,3 | 8,0 | 10 |
| Outils seuls, Sonnet (pas d'index) | 1,34 $ | 164 | 373 (0) | 25 sur 42 | 8,1 | 7,9 | 8,3 | 12 |
| Catalogue compact + 8 fiches, Sonnet | 1,16 $ | 27 | 450 (0) | 23 sur 41 | 8,0 | 8,4 | 8,0 | 13 |
| Catalogue complet + 20 fiches, Sonnet | 1,60 $ | 32 | 574 (0) | 36 sur 42 | 7,6 | 9,1 | 7,7 | 16 |
| Catalogue complet + 20 fiches, Haiku | 0,10 $ | 17 | 365 (0) | 30 sur 42 | 6,9 | 6,9 | 6,4 | 22 |
| Outils seuls, Haiku | 0,05 $ | 68 | 338 (0) | 28 sur 42 | 7,4 | 5,7 | 7,3 | 13 |

- **Coût** : calculé à partir des tokens mesurés (Sonnet 5.5 à 2 $ et 10 $ par million, Haiku 5.5 à 0,10 $ et 0,50 $, lecture de cache à 10 %, écriture à 125 %), sélection des fiches comprise. L'indexation s'ajoute une fois par version du dépôt : 223 fiches, 71 appels, 547 000 tokens en entrée et 337 000 en sortie sur Haiku, plus la vue d'ensemble, soit environ 0,32 $.
- **Citations exactes** : 42 citations tirées au hasard par variante, comparées par Sonnet aux lignes citées. « Exacte » veut dire que l'extrait montre bien ce que la phrase affirme ; les autres pointent au bon endroit avec des lignes décalées ou une affirmation plus large. Deux citations sur 251 ont été jugées fausses.
- **Exactitude, couverture, clarté** : notes sur 10 données par Sonnet, section par section, sans savoir quelle variante il lit. C'est un juge automatique, pas une relecture humaine.

Ce qu'on en retient :

- Les fiches jointes au prompt augmentent la couverture mais font baisser l'exactitude : les deux variantes Sonnet avec fiches annoncent onze ou neuf signaux blinker quand `signals.py` en déclare dix, probablement parce que le rédacteur s'appuie sur la fiche sans relire le fichier. Le catalogue seul oblige à lire le code et donne le moins d'erreurs relevées.
- Avec le cache de prompt et `read_files`, les outils seuls coûtent à peu près autant que l'index, sans rien préparer. L'index apporte surtout des citations plus précises et 2,6 fois moins d'appels d'outils.
- Haiku à la rédaction coûte 13 à 25 fois moins, avec des sections nettement moins complètes.
- Dans le coût Sonnet, la sortie pèse environ 0,50 $ et les écritures de cache 0,55 $ : c'est là que se trouvent les prochains gains.

Le « utilisé par » du catalogue complet est déduit des dépendances déclarées dans les fiches, pas d'un vrai graphe d'appels. Avec le réglage par défaut, seuls le rôle de chaque fichier et la vue d'ensemble servent : l'indexation pourrait produire des fiches bien plus courtes.

Sur deux dépôts créés après septembre 2026, donc inconnus du modèle, avec le réglage par défaut et le workflow Hatchet complet :

| Dépôt | Fichiers indexés | Durée | Rédaction | Index | Citations (invalides) | Citations exactes | Couverture |
|---|---|---|---|---|---|---|---|
| `GanymedeNil/Keypost` (Go et React) | 326 | 9 min, dont 7 min 30 d'index | environ 1,51 $ | environ 0,43 $ | 348 (0) | 47 sur 63 | 8 sur 10 |
| `relai-ai/agent-eval-loop` (Python et Markdown) | 140 | environ 6 min | environ 1,34 $ | environ 0,27 $ | 373 (30, puis 3 après correction) | 36 sur 49 | 8 sur 10 |

Aucune citation jugée fausse sur Keypost, une sur agent-eval-loop. La couverture est notée par Sonnet à partir du catalogue du dépôt. Défauts relevés : comptages incohérents d'une section à l'autre (« sept surfaces » puis quatre listées), frontend et contenus non-code moins couverts que le backend. Sur le second dépôt, une section citait 30 fichiers par leur seul nom : les chemins abrégés sont désormais complétés automatiquement quand un seul fichier correspond.

### Citations et incertitudes

- L'agent cite ses sources sous la forme `[chemin/fichier.py:L10-L42]`. À l'assemblage, chaque citation est vérifiée : le fichier doit exister et la plage de lignes doit être valide. Les citations invalides sont listées dans l'annexe.
- Ce qui est absent ou déduit sans preuve est signalé par `> ⚠️ **Incertain** : …`.
- Les blocs Mermaid font l'objet d'un contrôle minimal (type de diagramme reconnu, bloc fermé). Ils ne sont pas rendus.

### Sécurité

- Le code du dépôt analysé n'est **jamais exécuté** : les outils ne font que lire.
- L'extraction du zip ignore les liens symboliques et refuse tout chemin sortant du dossier d'extraction. La taille de l'archive et le nombre de fichiers sont plafonnés.
- Le worker tourne avec un utilisateur non root.
- Les identifiants du `docker-compose.yml` (Hatchet, Postgres, S3) sont des valeurs de développement, à ne pas réutiliser ailleurs.

## Configuration

| Variable | Rôle | Défaut |
|---|---|---|
| `LLM_MODEL` | Identifiant LiteLLM du modèle | `anthropic/claude-sonnet-5-5` |
| `LLM_API_KEY` | Clé du fournisseur ou du proxy LiteLLM | (vide) |
| `LLM_API_BASE` | URL d'un proxy LiteLLM ou d'un endpoint compatible OpenAI | (vide) |
| `LLM_MAX_TOKENS` | Plafond de tokens par réponse | `16000` |
| `GITHUB_TOKEN` | Token pour les repos privés | (vide) |
| `SPEC_LANGUAGE` | Langue de rédaction | `français` |
| `WORKER_SLOTS` | Sections rédigées en parallèle | `4` |
| `REPO_PACK_MAX_TOKENS` | Budget du pack Repomix (0 pour le désactiver) | `120000` |
| `PROMPT_CACHE` | Cache de prompt | `true` |
| `LLM_MODEL_INDEX` | Modèle de l'indexation (vide : `LLM_MODEL`) | (vide) |
| `INDEX_ENABLED` | Indexer les dépôts trop gros pour le pack complet | `true` |
| `INDEX_MAX_FICHES` | Fiches détaillées jointes à chaque section (0 : catalogue seul) | `0` |
| `INDEX_CATALOG` | `compact` (chemin et rôle) ou `full` (symboles et « utilisé par ») | `compact` |

Pour passer par un proxy LiteLLM : `LLM_MODEL=openai/<alias du proxy>`, `LLM_API_BASE=http://<proxy>:4000`, `LLM_API_KEY=<clé virtuelle>`.

## Développement

```bash
pip install -e ".[dev]"
pytest
```

| Fichier | Contenu |
|---|---|
| `src/spec_agent/workflows.py` | Workflows et tâches Hatchet |
| `src/spec_agent/pipeline.py` | Étapes métier, indépendantes de Hatchet |
| `src/spec_agent/agent.py` | Agent Strands, prompts, outils |
| `src/spec_agent/index.py` | Fiches par fichier, catalogue, vue d'ensemble, sélection par section |
| `src/spec_agent/repopack.py` | Pack Repomix et choix du mode de contexte |
| `src/spec_agent/repo.py` | Téléchargement, extraction sûre, exploration du dépôt |
| `src/spec_agent/citations.py` | Vérification des citations et des blocs Mermaid |
| `src/spec_agent/template.py` | Découpage du template |
| `mock_llm/server.py` | Faux modèle pour les tests de câblage |

## Limites du prototype

- Pas d'interface de relecture : la boucle humaine passe par la CLI.
- Le mode index n'a pas de fiches par module ni de graphe de dépendances tree-sitter : les flux qui traversent plusieurs modules reposent sur la vue d'ensemble et sur les lectures de l'agent. Pas de réindexation incrémentale par fichier modifié : un nouveau commit réindexe tout.
- Pas de rendu Mermaid pour valider la syntaxe des diagrammes.
- Hatchet Lite et RustFS conviennent au développement, pas à la production.
- Le cache de prompt dure environ 5 minutes : une régénération tardive réécrit le cache.

Tout remettre à zéro : `docker compose --profile mock down -v`.
