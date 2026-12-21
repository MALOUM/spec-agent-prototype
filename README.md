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
| Carte compressée | seul le pack compressé tient, au besoin réduit au code (sans documentation ni données) | signatures et structure (tree-sitter) ; l'agent lit le détail avec ses outils |
| Outils seuls | rien ne tient, ou `REPO_PACK_MAX_TOKENS=0` | l'arborescence ; tout passe par les outils |

Ce contexte est placé dans le prompt système, identique pour toutes les sections d'un run : il est facturé une fois en écriture de cache, puis relu à tarif réduit. Le cache est activé pour les modèles Claude (en direct ou derrière OpenRouter ou un proxy LiteLLM) et laissé au choix de Strands pour les autres.

Mesures sur `pallets/itsdangerous` (49 fichiers, 7 sections, Claude Sonnet 5.5 via OpenRouter) :

| | Avant (outils seuls, sans cache) | Après (pack complet + cache) |
|---|---|---|
| Tokens en entrée | 398 671, plein tarif | 457 042, dont 390 312 lus depuis le cache et 66 702 écrits |
| Tokens en sortie | 42 618 | 43 881 |
| Appels d'outils | 90 | 0 |
| Durée | 1 min 50 | 2 min 10 |
| Citations (invalides) | 341 (0) | 391 (0) |

Sur un dépôt plus gros, `pallets/flask` (230 fichiers, 383 509 tokens en pack complet), le mode carte compressée du code (84 855 tokens) a donné : 7 sections en 2 min 10, 141 appels d'outils, 287 citations toutes valides, 7 079 627 tokens en entrée dont 6 798 803 lus depuis le cache et 280 716 écrits, 52 215 en sortie. La carte est relue à chaque appel d'outil : sans cache, ce mode coûterait très cher.

Repomix est lancé avec le fichier de configuration du projet (`repomix.config.json`), jamais avec celui du dépôt analysé, et son contrôle de sécurité écarte les fichiers qui semblent contenir des secrets.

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
| `src/spec_agent/repopack.py` | Pack Repomix et choix du mode de contexte |
| `src/spec_agent/repo.py` | Téléchargement, extraction sûre, exploration du dépôt |
| `src/spec_agent/citations.py` | Vérification des citations et des blocs Mermaid |
| `src/spec_agent/template.py` | Découpage du template |
| `mock_llm/server.py` | Faux modèle pour les tests de câblage |

## Limites du prototype

- Pas d'interface de relecture : la boucle humaine passe par la CLI.
- Un agent par section, sans passe de synthèse par module. Les modes « carte compressée » et « outils seuls » des gros dépôts n'ont été testés qu'avec le faux modèle.
- Pas de rendu Mermaid pour valider la syntaxe des diagrammes.
- Hatchet Lite et RustFS conviennent au développement, pas à la production.
- Le cache de prompt dure environ 5 minutes : une régénération tardive réécrit le cache.

Tout remettre à zéro : `docker compose --profile mock down -v`.
