# spec-agent (prototype local)

Agent qui lit un dépôt GitHub et rédige une **spécification technique détaillée** en suivant un **template Markdown** fourni par l'utilisateur.

- Agents : [Strands Agents](https://strandsagents.com), modèles appelés via **LiteLLM**.
- Contexte : le dépôt est emballé une fois par [Repomix](https://repomix.com) et partagé entre les sections, avec **cache de prompt**.
- Orchestration : **Hatchet** auto-hébergé (Hatchet Lite).
- Stockage : S3 (RustFS en local, compatible S3). Le dépôt analysé y est déposé en **zip**.
- Sortie : Markdown avec diagrammes **Mermaid**, **citations** des fichiers sources et **incertitudes** signalées.
- Boucle humaine : relecture, puis régénération d'une section avec le retour du relecteur.
- **Application web** : frontend React servi par nginx, API **FastAPI** (architecture en couches, injection par **Dishka**).
- **Passerelle LiteLLM** devant les modèles, **Langfuse** pour les traces, les coûts et la gestion des prompts.

Ce prototype tourne entièrement avec Docker Compose. La cible ECS n'est pas couverte ici.

## Démarrage

Prérequis : Docker avec Compose v2.

```bash
cp .env.example .env        # renseigner LLM_MODEL, LLM_API_KEY et ADMIN_PASSWORD
docker compose up -d --build
```

Ouvrez ensuite **http://localhost:8080** et connectez-vous avec `ADMIN_EMAIL` / `ADMIN_PASSWORD` (par défaut `admin@example.com` / `ChangeMoi-Spec-Agent-1`, à changer). Le premier démarrage télécharge une dizaine d'images et prend quelques minutes.

La CLI reste disponible et passe par les mêmes workflows :

```bash
docker compose run --rm cli generate --repo pallets/itsdangerous
```

Elle écrit la spec dans `out/<run_id>/spec.md`, avec un `report.json` (citations, incertitudes, tokens).

Sous Linux, pour que les fichiers de `out/` vous appartiennent : `HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose run --rm cli …`.

| Interface | Adresse | Identifiants |
|---|---|---|
| **Application** | http://localhost:8080 | `ADMIN_EMAIL` / `ADMIN_PASSWORD` |
| Langfuse (traces, coûts, prompts) | http://localhost:3000 | `admin@example.com` / `Admin123!!` |
| LiteLLM (passerelle, `/ui`) | http://localhost:4000 | clé `LITELLM_MASTER_KEY` |
| Hatchet (suivi des runs, reprises) | http://localhost:8888 | `admin@example.com` / `Admin123!!` |
| Console S3 (RustFS) | http://localhost:9001 | `specagent` / `specagent-secret` |

### Tester sans clé de modèle

Un faux modèle compatible OpenAI permet de vérifier tout le câblage (application, API, Hatchet, S3, LiteLLM, Langfuse, outils de l'agent, citations, assemblage). Le texte produit n'a aucune valeur. La passerelle LiteLLM est alors branchée sur ce faux modèle.

```bash
LLM_MODEL=openai/mock LLM_API_KEY=mock LLM_API_BASE=http://mock-llm:8080/v1 \
  docker compose --profile mock up -d --build
docker compose --profile mock run --rm cli generate --repo pallets/itsdangerous

# Parcours complet par l'API : connexion, dépôt d'un zip, run, régénération, prompts, traces, agent QA
pip install httpx && python scripts/smoke.py http://localhost:8080 admin@example.com '<ADMIN_PASSWORD>'
```

## Application web

```
navigateur ──► frontend (nginx, :8080) ──/api──► api (FastAPI) ──► Postgres (comptes, templates, runs)
                                                     │  ├──────► S3 (zip du dépôt, sections, spec)
                                                     │  └──────► Hatchet ──► worker (agents Strands)
                                                     └─ prompts, traces ─► Langfuse ◄─ journal ─ LiteLLM ◄── worker
```

L'application est un **portail** : après la connexion, la page d'accueil est un catalogue où chaque application a sa carte. Le compte, le thème et la navigation sont communs. Le générateur de spécifications est la première application, à l'adresse `/apps/specifications` ; les anciennes adresses (`/runs/…`, `/templates/…`) y renvoient.

| Écran | Ce qu'on y fait |
|---|---|
| Catalogue | Les applications disponibles et celles annoncées, recherche et filtre par catégorie |
| Spécifications | Liste des runs, état en direct |
| Nouvelle spécification | Dépôt GitHub ou archive zip, template, langue |
| Run | Suivi des six étapes, **activité en direct** (le texte de chaque section pendant qu'il s'écrit, les fichiers lus et les recherches de l'agent), lecture de la spec (diagrammes rendus, citations cliquables qui ouvrent le code cité), régénération d'une section avec un retour, **chat avec l'agent orchestrateur** pour affiner la spec, historique avec comparaison, rapport, lien vers les traces |
| Templates | Création et modification, avec aperçu du découpage en sections pendant la saisie |
| Prompts | Les prompts des agents (générateur et Agent QA), versionnés dans Langfuse ; un administrateur publie une nouvelle version |
| Observabilité | État de la base, du stockage, de Hatchet, de LiteLLM et de Langfuse, modèles exposés |
| Comptes, Mon compte | Création des comptes par un administrateur, rôles, applications ouvertes à chacun, mots de passe |

### Ajouter une application au portail

1. Créer `frontend/src/apps/<id>/index.tsx` qui exporte un `PortalApp` (voir `frontend/src/apps/types.ts`) : nom, description, icône, menu et routes relatives à `/apps/<id>`.
2. L'ajouter à `APPS` dans `frontend/src/apps/registry.ts`. La carte du catalogue, le menu latéral et les routes en découlent.

3. Côté API, ajouter son identifiant à `APP_IDS` (`backend/src/spec_api/domain/apps.py`) et poser `dependencies=[Depends(app_access("<id>"))]` sur ses routeurs.

`UPCOMING_APPS`, dans le registre du frontend, liste les applications annoncées : une carte « Bientôt », sans écran.

**Accès par application.** Un administrateur accède à tout. Un membre n'ouvre que les applications cochées pour lui dans l'écran Comptes ; les autres apparaissent verrouillées dans le catalogue et leurs routes d'API répondent 403. La migration `0002` laisse aux comptes existants l'accès au générateur de spécifications.

### Agent PO : d'une spécification à un backlog Jira

Deuxième application du portail (`/apps/po`). On charge une spécification (Markdown ou texte, un million de caractères au plus), l'agent la découpe en epics puis rédige les user stories de chaque epic : phrase « En tant que… je veux… afin de… », critères d'acceptation, priorité, estimation en points, partie du document d'où vient la story.

- **Modifier.** Tout se corrige à l'écran : titres, critères, ordre, ajout et suppression d'epics et de stories. L'enregistrement est refusé si le backlog a changé entre-temps (numéro de version).
- **Affiner avec l'agent.** Sur une story, un epic, ou pour demander un nouvel epic : on écrit la demande, l'agent relit le document et rend l'élément modifié. Le backlog est verrouillé pendant qu'il travaille, ce qu'il a touché est encadré ensuite.
- **Envoyer dans Jira.** Un epic après l'autre : l'epic, puis ses stories rattachées par le champ `parent`. Chaque ticket créé garde sa clé : renvoyer le backlog met à jour ce qui a changé, recrée un ticket supprimé dans Jira et ne duplique rien. Un backlog reste dans un seul projet.

Côté code : `src/spec_agent/po.py` et les workflows `po-backlog` et `po-refine` pour le worker ; `domain/po.py`, `application/po.py` et `routers/po.py` pour l'API (table `po_backlogs`, migration `0003_po`) ; `frontend/src/apps/po/` pour l'écran. Les prompts `po-backlog-epics`, `po-backlog-stories` et `po-backlog-refine` se règlent dans Langfuse comme les autres.

### Connexion Jira (commune aux agents)

Jira Cloud, API REST v3, avec l'adresse e-mail d'un compte et son jeton d'API : `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` dans `.env`, puis redémarrer l'API. Le jeton ne quitte pas l'API. Tous les tickets sont créés au nom de ce compte : un compte de service est préférable. `GET /api/v1/jira/status` dit si la connexion fonctionne, `GET /api/v1/jira/projects` liste les projets visibles ; le port `JiraGateway` et `infrastructure/jira.py` servent à toute application qui écrit dans Jira.

Les types de ticket sont retrouvés par leur niveau dans le projet (epic, ticket standard), pas par leur nom : un site Jira en français fonctionne. Les descriptions sont converties de Markdown vers le format de document Atlassian. L'estimation et la priorité sont écrites dans la description de la story, parce que le champ des story points et les noms des priorités varient d'un site à l'autre.
### Agent QA : d'une spécification à la campagne de tests dans Jira (Xray)

Troisième application du portail (`/apps/qa`, identifiant `qa`). Une campagne part d'un document chargé (Markdown, texte, Word `.docx`, PDF, PowerPoint `.pptx` ou HTML) et se déroule en deux étapes.

1. **Extraire les exigences.** L'agent relève toutes les exigences de la spécification (`EX-001`, `EX-002`…) : énoncé, type, priorité, critères d'acceptation, section d'origine et citation exacte, recherchée dans le document. Une exigence trop vague est gardée et marquée « non testable en l'état ». Le principe : le modèle garde le document entier sous les yeux, et seule sa réponse est découpée. La façon de lire dépend de la taille du document :
   - **jusqu'à `QA_SINGLE_PASS_MAX_CHARS` (40 000 caractères), un seul passage** : le document entier part au modèle en un appel. C'est la longueur de la réponse qui limite un appel unique, pas celle du document : si la réponse est coupée, la lecture bascule sur le mode suivant ;
   - **au-delà, par parties avec le document entier** : le document est découpé à ses titres en parties d'environ 6 000 caractères. Chaque appel reçoit le document entier, puis la partie dont il doit relever les exigences. Le modèle comprend ainsi les définitions, les renvois et les exceptions donnés ailleurs. Le document est un préfixe commun à tous les appels, mis en cache de prompt (`PROMPT_CACHE`) : la première partie est lue seule pour écrire le cache, les suivantes partent en parallèle et le relisent à tarif réduit ;
   - **au-delà de `QA_CONTEXT_MAX_CHARS` (250 000 caractères)**, chaque partie ne reçoit que le plan du document. Ce plafond est bien en deçà de la fenêtre du modèle : la qualité de lecture baisse avant que le contexte soit plein.

   **Deux lectures.** Un modèle ne relève pas tout à coup sûr, et ce qu'il manque change d'une lecture à l'autre. Chaque partie (ou le document entier en un seul passage) est donc lue `QA_EXTRACT_PASSES` fois, deux par défaut, de façon indépendante. La première lecture fait foi. D'une lecture suivante, le programme n'ajoute que les exigences dont la citation se retrouve dans le texte, à un endroit qu'aucune exigence déjà gardée ne cite : une relecture ne dédouble rien et n'ajoute rien sans appui dans le document. L'écran indique combien d'exigences ont été retrouvées ainsi. Chaque lecture de plus coûte autant d'appels que la première ; `QA_EXTRACT_PASSES=1` revient à une seule lecture, avec relecture des parties d'au moins 600 caractères qui ne donnent aucune exigence.

   **Consolidation.** Une règle répétée dans deux chapitres sort deux fois, de même qu'une règle que deux lectures ont appuyée sur deux phrases différentes ; le programme regroupe les exigences dont les énoncés se ressemblent (mots communs, et embeddings s'il y en a), le modèle désigne celles qui énoncent la même règle, et le programme applique ses fusions après contrôle. Le modèle ne réécrit rien : il ne peut ni inventer ni perdre une exigence, et l'exigence gardée conserve toutes ses sources.

   Replis : une partie dont la réponse est coupée est redécoupée en deux ; une consolidation en échec laisse les exigences relevées, énoncés identiques réunis. Les parties déjà lues sont gardées quand la tâche est rejouée. L'écran indique le mode suivi (`src/spec_agent/qa_extract.py`). Le cache de prompt dépend du modèle et du fournisseur : sans lui, la lecture par parties d'un long document relit le document à plein tarif à chaque appel, et il vaut mieux baisser `QA_CONTEXT_MAX_CHARS`.
2. **Générer les cas de test.** L'utilisateur coche une ou deux exigences (cinq au plus par lot) et lance la génération. Pour chaque exigence, l'agent cherche les passages utiles dans tous les documents, dresse la liste des points à couvrir (nominal, alternatif, valeurs limites, erreurs, sécurité, données…), écrit les scénarios Gherkin, puis un contrôle vérifie que chaque point est couvert et que chaque scénario est du Gherkin valide (analyseur officiel `gherkin-official`). Ce qui manque est redemandé une fois à l'agent. Ce que la spécification ne tranche pas est listé en hypothèses, et les scénarios qui en dépendent sont étiquetés `@hypothese`.

**Documents de contexte.** À la création ou plus tard (« Affiner avec des documents »), on charge d'autres documents que la spécification : règles métier, glossaire, normes. L'agent relit chaque exigence avec les passages qui la concernent et la précise quand un document le permet. La version d'origine et les passages utilisés restent consultables. Ces documents servent aussi à l'écriture des cas de test.

**Lecture des documents.** `src/spec_agent/qa_docs.py`. Markdown et texte sont lus tels quels. Les Word, PowerPoint et HTML sont lus par [Docling](https://github.com/docling-project/docling), qui en reprend les titres, les listes et les tableaux sans aucun modèle. Les **PDF** sont transcrits en Markdown par un modèle (`src/spec_agent/qa_pdf.py`, alias `spec-reader` de la passerelle, `LLM_MODEL_READER`) : le fichier part tel quel dans un bloc `file`, le même format derrière Bedrock, Anthropic ou OpenRouter, et le modèle rend les titres, les listes, les tableaux et le texte des pages numérisées, qu'il voit en image. Un PDF ne tient pas dans une réponse, donc il est lu **par lots de pages** (`QA_PDF_BATCH_PAGES`, 10 par défaut), de front :

- un lot dont la réponse est coupée est recoupé en deux et relu, jusqu'à la page seule ;
- chaque lot transcrit est gardé sur S3 avec le document (`documents/<doc>/pdf/`) : une tâche rejouée ne paie que les lots qui manquent ;
- chaque lot reçoit aussi la page qui le précède, pour finir la phrase ou retrouver l'en-tête du tableau commencé avant lui ; le modèle marque chaque page transcrite, et le programme écarte la page de contexte si elle a été transcrite malgré la consigne ;
- tous les lots reçoivent le plan du document (ses signets, quand le PDF en a) et la même règle de niveaux de titres, fondée sur leur numérotation, pour que les titres concordent d'un lot à l'autre ;
- au-delà de `QA_MAX_PAGES` (300), le PDF est refusé avant tout appel.

Si le modèle ne peut pas lire le PDF, la lecture simple prend le relais (texte seul) et le suivi le dit. `QA_PDF_READER=docling` confie les PDF aux modèles locaux de Docling (mise en page, tableaux, RapidOCR pour les pages numérisées, `QA_OCR`, `QA_OCR_LANGUAGES`) : les PDF ne quittent alors pas le worker, mais l'image doit être construite avec `WITH_DOCLING=true docker compose build worker` et pèse plusieurs gigaoctets (torch en version CPU, modèles téléchargés à la construction). Par défaut l'image n'embarque ni torch ni modèles. `QA_PDF_READER=simple` ne lit que le texte.

**Passages dans pgvector.** L'ingestion découpe chaque document en passages qui gardent le chemin de leurs titres (un tableau n'est jamais coupé au milieu d'une ligne et son en-tête est répété). Tous les documents, quel que soit leur format, sont découpés par le `HybridChunker` de Docling à partir de leur Markdown : il suit la structure du document (paragraphes, listes, tableaux, blocs de code) plutôt que la taille du texte, réunit les petits éléments d'une même section, et reprend le texte tel quel. Aucun modèle n'est chargé pour cela (`QA_DOCLING=false` : découpage simple sur le Markdown). Chaque passage reçoit ensuite une **phrase de contexte** (`QA_CHUNK_CONTEXT`) : le modèle, qui a le document entier sous les yeux (cache de prompt), écrit en une phrase où le passage se place et ce que désignent ses renvois (« ce délai », « le cas précédent »). La phrase est indexée avec le passage, par les mots et par le sens, mais n'est pas montrée ensuite au modèle comme texte du document. Les phrases sont gardées avec le document : elles ne sont demandées qu'une fois. L'ingestion range les passages dans la table `qa_chunks` de la base de l'application (`src/spec_agent/qa_store.py`), avec leur vecteur d'embeddings (extension [pgvector](https://github.com/pgvector/pgvector)) et leurs mots normalisés. Le Postgres de la pile utilise pour cela l'image `pgvector/pgvector:pg15`. Un document inchangé n'est pas réécrit, un vecteur déjà calculé est repris, et supprimer une campagne supprime ses passages. Les campagnes créées avant ce changement sont rangées en base à leur première utilisation, à partir de leurs textes déjà lus.

**Recherche dans les documents (RAG).** `src/spec_agent/qa_rag.py` : reformulation de l'exigence en plusieurs requêtes, recherche hybride faite par la base (par le sens, distance cosinus entre vecteurs ; par les mots, plein texte PostgreSQL où chaque mot pèse selon sa rareté dans la campagne), fusion par rangs réciproques, reclassement des candidats par le modèle, puis ajout des passages voisins. La recherche par le sens est exacte (pas d'index approché : quelques milliers de passages par campagne) et ne fixe pas la dimension des vecteurs, donc changer de modèle d'embeddings ne demande aucune migration. Les embeddings passent par l'alias `spec-embedder` de la passerelle et demandent `EMBEDDING_MODEL` ; sans lui la recherche reste lexicale et l'écran l'indique.

**Relire et envoyer.** Chaque scénario se modifie, s'exclut ou se supprime, et on peut en ajouter à la main ; le Gherkin est revalidé à l'enregistrement. « Fichiers .feature » télécharge un zip (un fichier par exigence). « Envoyer dans Jira » importe les scénarios dans Xray Cloud (tests de type Cucumber, labels tirés des étiquettes), crée le plan de test de la campagne et, sur option, une exécution de test. Il faut une clé d'API Xray (`XRAY_CLIENT_ID`, `XRAY_CLIENT_SECRET`, créée dans Jira : Applications > Xray > Clés d'API) et `JIRA_BASE_URL` pour les liens.

Les mots-clés Gherkin restent en anglais (`Given`, `When`, `Then`), le texte des étapes est dans la langue de la campagne. Côté worker : workflows Hatchet `qa-extract`, `qa-refine`, `qa-generate` (`src/spec_agent/qa.py`), huit prompts `qa-*` gérés dans Langfuse. Côté API : `/api/v1/qa` (`backend/src/spec_api/presentation/routers/qa.py`), adaptateur `infrastructure/xray.py`.

L'envoi vers Xray n'a été vérifié que contre un faux Xray (profil `mock`) : le premier envoi réel est à faire sur un projet Jira de test.

La fonctionnalité Docling, pgvector et extraction selon la taille a été menée avec Spec Kit : spécification, plan, modèle de données et tâches dans `specs/001-qa-docling-pgvector/`, principes du projet dans `.specify/memory/constitution.md`.

### Suivi en direct

Pendant un run, l'écran de suivi montre ce que fait l'agent, à la manière d'une conversation avec un assistant : le texte de la section s'affiche au fil de l'écriture, et les actions (dossier parcouru, fichier lu, recherche) apparaissent dans des blocs repliables. Les sections étant rédigées en parallèle, une liste donne en une ligne l'action en cours de chacune ; le volet suit la plus récente tant qu'on n'en choisit pas une. La préparation et la relecture (contrôle des citations, cohérence, corrections) ont leur propre fil. Une section en cours de régénération se réécrit sous les yeux dans l'onglet Spécification.

```
worker ──XADD──► Redis (un flux par run) ──XREAD──► api ──Server-Sent Events──► navigateur (EventSource)
```

- `src/spec_agent/live.py` publie les événements : texte du modèle regroupé par petits paquets, début et fin de chaque appel d'outil (arguments et nombre de lignes, jamais le contenu des fichiers), étapes de préparation et de relecture. Une panne de Redis n'interrompt jamais un run.
- `GET /api/v1/runs/{id}/activity` les sert en flux continu ; le navigateur se reconnecte seul et reprend après le dernier événement reçu (`Last-Event-ID`). Un run terminé rejoue son historique, conservé sept jours.
- `EVENTS_REDIS_URL` vide : le suivi en direct est coupé, le reste de l'écran fonctionne comme avant.

### Chat d'affinage : l'agent orchestrateur

Une fois le run terminé, le bouton « Affiner avec l'agent » ouvre un chat à droite de la spécification. On y pose une question sur le code, ou on demande une modification (« détaille cette section », « corrige ce terme partout »).

- **Il cherche, il ne charge pas tout** : l'orchestrateur ne reçoit pas le dépôt dans son contexte. Il travaille avec des outils, comme un développeur : `search_code` (grep), `find_files`, `list_dir`, `read_file`, `read_files` pour le dépôt, `read_sections` et `search_spec` pour la spécification.
- **Deux façons de modifier** : `edit_section` remplace un passage précis (correction ponctuelle, sans nouvel appel au rédacteur) ; `rewrite_section` confie la réécriture d'une section à l'agent rédacteur existant, avec des consignes que l'orchestrateur rédige à partir de ce qu'il a lu. Chaque modification crée une nouvelle version de la section (l'historique et la comparaison fonctionnent comme pour une régénération), puis la spec est réassemblée. Huit sections au plus par message.
- **En direct** : la réponse s'écrit dans le chat avec les actions repliables, et une section confiée au rédacteur se réécrit sous les yeux dans la spec. Les références de la réponse ouvrent le code cité.
- **Technique** : un message lance le workflow Hatchet `chat-turn` (`src/spec_agent/chat.py`). La conversation est conservée sur S3 (`runs/<id>/chat/history.json`), les douze derniers échanges sont rejoués à l'agent. Un seul tour à la fois par run, et pas de régénération manuelle pendant qu'il tourne. Chaque tour a sa trace Langfuse dans la session du run ; les consignes de l'orchestrateur sont le prompt `spec-chat-orchestrator`, modifiable depuis l'écran Prompts.

**Commenter un passage.** Dans l'onglet Spécification, surligner du texte fait apparaître « Commenter ». Le commentaire part à l'agent du chat avec le passage, sa section et quelques mots de contexte avant et après (ancrage par citation, comme le `TextQuoteSelector` du W3C : aucune position dans la page n'est retenue, le repère survit donc à une réécriture). « Envoyer à l'agent » lance le tour tout de suite ; « Garder pour plus tard » empile les commentaires (dix au plus) au-dessus de la zone de saisie du chat, d'où ils partent ensemble. L'agent relit la section, retrouve le passage et le corrige avec `edit_section`.

### API (`backend/`)

FastAPI en quatre couches : `domain` (entités et règles, sans dépendance), `application` (cas d'usage et ports), `infrastructure` (Postgres avec SQLAlchemy asynchrone et Alembic, S3, Hatchet, Langfuse, Argon2), `presentation` (routes, schémas, middlewares). Les dépendances sont assemblées par Dishka dans `ioc.py` ; les tests remplacent les adaptateurs par des doublures en mémoire.

L'API ne charge pas le code du worker : elle déclenche les workflows Hatchet par leur nom et lit les résultats sur S3. `tests/test_api_contract.py` vérifie que les deux côtés restent d'accord.

### Modèles : passerelle LiteLLM

Le worker n'appelle que des alias, `spec-writer`, `spec-indexer`, `spec-reviewer` et, pour l'Agent QA, `spec-reader` (transcription des PDF) et `spec-embedder`, servis par le conteneur `litellm` (`litellm/config.yaml`). Les variables `LLM_MODEL`, `LLM_MODEL_INDEX`, `LLM_MODEL_REVIEW`, `LLM_MODEL_READER`, `LLM_API_KEY` et `LLM_API_BASE` du `.env` désignent désormais le modèle réel **derrière** chaque alias : la clé du fournisseur n'est connue que de la passerelle.

### Observabilité

- **Tracing dans le code (worker)** : `src/spec_agent/tracing.py` initialise le SDK Langfuse, qui repose sur OpenTelemetry. Les fonctions portent le décorateur `@observe` : agent de rédaction et agent de correction (`agent`), outils de lecture du dépôt (`tool`), contrôle des citations et cohérence entre sections (`evaluator`), analyse Mermaid (`guardrail`), pack Repomix et carte du dépôt (`span`). Chaque tâche Hatchet ouvre l'observation racine de son étape.
- **Une trace par run** : toutes les étapes d'un run tombent dans la même trace Langfuse, dont l'identifiant est dérivé du `run_id`, et dans la session du run. Les étapes se rangent sous une racine commune, « spec <run> », émise à la fin du run (ou à son échec) avec la durée complète et le bilan. L'utilisateur de la trace est le compte qui a lancé le run. Une régénération et un tour de chat ont chacun leur propre trace dans cette session. L'onglet Rapport d'un run ouvre directement sa trace.
- **Appels au modèle** : chaque appel est une génération émise par le worker lui-même (`src/spec_agent/llmtrace.py`), sous l'agent ou le contrôle qui l'a lancé. Elle porte le vrai modèle derrière l'alias, ramené au nom que Langfuse reconnaît (`openrouter/anthropic/claude-sonnet-5.5` devient `claude-sonnet-5-5`) : Langfuse calcule donc le coût avec son détail (entrée, sortie, lecture et écriture de cache). Elle est liée au prompt géré et à sa version, et le long bloc de contexte du dépôt y est abrégé. La passerelle LiteLLM n'envoie plus rien à Langfuse : elle n'y connaît que l'alias, sans prompt ni parent, et chaque appel y figurait deux fois. On lit donc dans l'ordre : racine du run, étape, agent, outils et générations.
- **Données capturées** : aucune entrée ni sortie n'est relevée automatiquement, car les fonctions reçoivent la configuration et de gros volumes de code. Chaque observation choisit ce qu'elle expose (titre et consignes d'une section, arguments d'un outil, verdicts).
- **Autres réglages** : `TRACE_STRANDS_SPANS=true` ajoute les spans OpenTelemetry natifs de Strands (ils répètent alors outils et générations). `OTEL_EXPORTER_OTLP_ENDPOINT` double les spans du worker vers un autre collecteur et active le tracing OpenTelemetry de l'API (requêtes HTTP et appels sortants ; les journaux portent alors `trace_id`). Sans clés Langfuse, le tracing du worker est coupé.
- **API** : journaux JSON avec identifiant de requête (repris par nginx et renvoyé dans `X-Request-ID`), métriques Prometheus sur `/metrics` (accessible dans le réseau Docker seulement), sondes `/healthz` et `/readyz`.
- **Hatchet** : détail des étapes et des reprises.

### Gestion des prompts

Les prompts vivent dans Langfuse, sous l'étiquette `production`. Au démarrage, le worker y publie ses prompts par défaut s'ils manquent. Un run fige les versions qu'il emploie à l'étape `plan` et les note dans les métadonnées de chaque section ; une régénération prend la version courante. Si Langfuse ne répond pas, le worker retombe sur les prompts du code.

Une nouvelle version doit garder toutes les variables attendues par le prompt (`{{language}}` par exemple) : sinon la publication est refusée. L'écran demande confirmation avant la mise en production, et « Revenir à la version N » remet un ancien texte en production sous un nouveau numéro.

### Échecs, reprises et relance

- **Cause lisible.** La tâche qui échoue écrit elle-même la cause en une phrase, avec un conseil (`runs/<run>/error.json`, et une copie dans Redis au cas où le stockage est en panne). L'écran l'affiche à la place de l'identifiant technique renvoyé par Hatchet.
- **Reprises.** Chaque étape est rejouée trois fois, après 4 s, 16 s puis 60 s : une coupure brève du stockage ou du modèle ne fait pas échouer le run.
- **Relancer.** Un run échoué ou annulé se relance depuis sa page (`POST /api/v1/runs/{id}/retry`). Le dépôt déjà archivé et les sections déjà rédigées sont gardés ; seules les sections manquantes sont écrites, puis la relecture et l'assemblage sont rejoués.
- **Worker arrêté.** L'écran Observabilité surveille aussi le worker et Redis, et la page d'un run en cours prévient quand aucun worker n'est connecté.
- **Base arrêtée.** L'API répond 503 avec un message clair au lieu d'une erreur interne.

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
    plan --> index["index : carte du depot (tree-sitter)"]
    index --> sections["write-section x N : un agent Strands par section"]
    sections --> review["review : verifier puis corriger"]
    review --> assemble["assemble : spec.md + annexe"]
    sections <-->|"LiteLLM"| llm["Modele"]
    ingest & plan & index & sections & review & assemble <--> s3[("S3")]
    assemble --> out["out/run_id/spec.md"]
```

1. **ingest** télécharge l'archive zip du dépôt à un commit précis et la dépose sur S3 (`runs/<run_id>/repo.zip`). Avec `--zip-key`, le zip déjà présent sur S3 est utilisé tel quel.
2. **plan** découpe le template en sections et prépare le contexte commun avec Repomix (voir plus bas).
3. **write-section** est lancée une fois par section. Chaque tâche rapatrie le zip et le pack depuis S3, puis lance un agent Strands équipé d'outils en lecture seule : `list_dir`, `read_file`, `read_files`, `find_files`, `search_code`, et `file_symbols` quand le dépôt a une carte. La première section tourne seule pour écrire le cache de prompt, les autres le relisent en parallèle. Chaque tâche est rejouée seule en cas d'échec (2 reprises). Une réponse coupée par la limite de tokens est continuée, pas relancée.
4. **index** dresse la carte du dépôt quand il est trop gros pour être donné en entier (voir plus bas).
5. **review** relit toutes les sections : citations confrontées au code, cohérence entre sections, syntaxe des diagrammes, puis correction ciblée (voir plus bas).
6. **assemble** concatène les sections, vérifie les citations et ajoute une annexe de vérification.

Tout l'état d'un run est sur S3 sous `runs/<run_id>/` : `repo.zip`, `template.md`, `plan.json`, `repo-pack.md`, `sections/<id>.md` et `.json`, `spec.md`, `report.json`. Un worker peut donc reprendre n'importe quelle étape sans disque partagé.

### Contexte du dépôt et cache de prompt

Repomix emballe le dépôt en un seul fichier. Selon sa taille en tokens, comparée à `REPO_PACK_MAX_TOKENS` :

| Mode | Quand | Ce que reçoit chaque agent |
|---|---|---|
| Pack complet | le dépôt entier tient dans le budget | tous les fichiers, lignes numérotées ; les outils servent rarement |
| Carte du dépôt | le pack complet ne tient pas (défaut) | la vue d'ensemble et la carte des fichiers (rôle, symboles avec leurs lignes, « utilisé par ») ; le détail passe par les outils. Voir ci-dessous |
| Carte compressée Repomix | `INDEX_ENABLED=false` et le pack compressé tient, au besoin réduit au code | signatures et structure (tree-sitter) ; l'agent lit le détail avec ses outils |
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

### Gros dépôts : dresser la carte une fois, puis rédiger

Quand le dépôt ne tient pas en pack complet, l'étape **`index`** en dresse la carte une seule fois, au lieu de laisser chaque section le réexplorer.

1. **Analyse syntaxique, sans modèle.** tree-sitter relève les symboles de chaque fichier de code (classes, fonctions, méthodes, types, constantes de premier niveau) avec leurs lignes exactes. Pour les documents, ce sont les titres ; pour les fichiers de configuration, les clés principales. Sur un dépôt de 330 fichiers, c'est moins d'une seconde.
2. **Liens entre fichiers.** Un fichier « utilise » un autre s'il emploie un nom que l'autre déclare. On en tire la liste « utilisé par » et un rang (PageRank) : les fichiers centraux gardent plus de symboles dans la carte. C'est une approximation par les noms, pas une résolution des imports.
3. **Un rôle par fichier.** Le modèle `LLM_MODEL_INDEX` écrit une phrase par fichier, par lots de 40, à partir des premières lignes et des symboles. Les rôles sont gardés par empreinte de fichier : sur une nouvelle version du dépôt, seuls les fichiers modifiés sont redécrits.
4. **Vue d'ensemble** rédigée par le modèle principal à partir de la carte.

Le rédacteur reçoit la vue d'ensemble et la carte dans le préfixe commun mis en cache, plafonnée à environ 35 000 tokens. Il lit ensuite le code avec ses outils : `read_files` lit plusieurs passages en un appel, `file_symbols` donne tous les symboles d'un fichier quand la carte les abrège.

La carte est stockée sous `index/<dépôt>/<empreinte du zip>/` et ne dépend pas du template : un autre template, une régénération ou un nouveau run sur le même contenu la réutilisent.

Cette carte remplace une première version où un modèle écrivait une fiche détaillée par fichier. Mesure sur `GanymedeNil/Keypost` (327 fichiers) : 9 appels et environ 0,14 $ au lieu de 103 appels et 0,43 $, et un run complet en 3 min 43 au lieu de 9 min, relecture comprise.

### Relecture : vérifier puis corriger

Après la rédaction, l'étape **`review`** contrôle ce qui a été écrit et ne corrige que ce qui cloche.

1. **Citations confrontées au code.** Pour chaque citation, le modèle `LLM_MODEL_REVIEW` (bon marché) reçoit la phrase et les lignes citées, avec 12 lignes de marge, et répond « exacte », « imprécise » ou « non étayée ». Si la bonne plage est visible dans l'extrait, il la donne et elle est reportée dans la spec sans passer par un agent.
2. **Cohérence entre sections.** Un appel au modèle principal lit toute la spec et relève ce qui se contredit : un décompte et sa liste, un même élément nommé ou chiffré différemment.
3. **Diagrammes.** Chaque bloc Mermaid passe par le vrai analyseur Mermaid (`tools/mermaid-check`, sous Node, sans navigateur).
4. **Correction ciblée.** Pour chaque section qui a des défauts (citation non étayée ou invalide, contradiction, diagramme en erreur), l'agent de rédaction relit le code et renvoie des remplacements, appliqués seulement si le passage d'origine est présent une seule fois. Le reste de la section n'est pas réécrit. La version d'avant relecture est gardée dans `sections/history/`.

Par défaut, les citations seulement imprécises dont la plage n'a pas pu être reportée restent telles quelles et sont comptées dans le rapport. `REVIEW_FIX_IMPRECISE=true` les confie aussi à l'agent. Les citations ne sont pas recontrôlées après correction. Une section régénérée à la main (`regenerate`) n'est pas relue.

Mesures sur deux dépôts créés après septembre 2026, donc inconnus du modèle (Sonnet 5.5 pour la rédaction, Haiku 5.5 pour l'index et le contrôle des citations, workflow Hatchet complet, le 22 décembre 2026) :

| | Keypost, avant | Keypost, après | agent-eval-loop, avant | agent-eval-loop, après |
|---|---|---|---|---|
| Durée du run | 9 min | 3 min 43, puis 2 min 38 index réutilisé | environ 6 min | environ 3 min, index réutilisé |
| Index | 0,43 $ | 0,14 $ | 0,27 $ | 0,10 $ |
| Rédaction | 1,51 $ | 1,51 $ | 1,34 $ | 1,45 $ |
| Relecture | sans objet | 0,51 $ | sans objet | 0,62 $ |
| Citations (invalides) | 348 (0) | 345 (0) | 373 (30) | 486 (0) |
| Contradictions relevées, plages ajustées, passages corrigés | sans objet | 3, 26, 7 | sans objet | 5, 24, 18 |
| Citations exactes selon le juge | 47 sur 63 | 47 sur 63 | 36 sur 49 | 51 sur 63 |
| Couverture selon le juge | 8 sur 10 | non mesurée | 8 sur 10 | 9 sur 10 |

« Avant » : index par fiches, sans relecture. « Après » : carte tree-sitter et relecture. Le juge est Sonnet, qui compare un échantillon de citations au code ; ce n'est pas une relecture humaine, et avec un run par colonne les écarts de quelques points ne sont pas significatifs. Ce que montrent ces chiffres : l'index coûte trois fois moins et le run dure deux à trois fois moins ; la relecture trouve et corrige des contradictions réelles pour environ 0,55 $ ; la précision des citations ne bouge pas sur Keypost et monte sur agent-eval-loop. Avec `REVIEW_FIX_IMPRECISE=true`, un essai a donné 46 sur 56 et 45 sur 56 citations exactes, pour une relecture à 1,00 $ et 0,84 $. Aucun diagramme en erreur n'a été rencontré dans ces runs : le contrôle Mermaid n'a donc été exercé que par les tests.

### Historique : comparaison des variantes de la première version

Ces mesures datent de la première version de l'index, où un modèle écrivait une fiche par fichier. Elles ont conduit au choix « une carte seule plutôt que des fiches dans le prompt », que la carte tree-sitter prolonge. Les réglages `INDEX_MAX_FICHES` et `INDEX_CATALOG` cités n'existent plus.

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

Le réglage « catalogue seul » sur deux dépôts inconnus du modèle donnait alors :

| Dépôt | Fichiers indexés | Durée | Rédaction | Index | Citations (invalides) | Citations exactes | Couverture |
|---|---|---|---|---|---|---|---|
| `GanymedeNil/Keypost` (Go et React) | 326 | 9 min, dont 7 min 30 d'index | environ 1,51 $ | environ 0,43 $ | 348 (0) | 47 sur 63 | 8 sur 10 |
| `relai-ai/agent-eval-loop` (Python et Markdown) | 140 | environ 6 min | environ 1,34 $ | environ 0,27 $ | 373 (30, puis 0 après correction) | 36 sur 49 | 8 sur 10 |

Aucune citation jugée fausse sur Keypost, une sur agent-eval-loop. La couverture est notée par Sonnet à partir du catalogue du dépôt. Défauts relevés : comptages incohérents d'une section à l'autre (« sept surfaces » puis quatre listées), frontend et contenus non-code moins couverts que le backend. Sur le second dépôt, une section citait 30 fichiers par leur seul nom : les chemins abrégés sont désormais complétés automatiquement quand un seul fichier correspond.

### Citations et incertitudes

- L'agent cite ses sources sous la forme `[chemin/fichier.py:L10-L42]`. À l'assemblage, chaque citation est vérifiée : le fichier doit exister et la plage de lignes doit être valide. Les citations invalides sont listées dans l'annexe.
- Ce qui est absent ou déduit sans preuve est signalé par `> ⚠️ **Incertain** : …`.
- Les chemins abrégés (`[app.py:L3]` pour `src/pkg/app.py`) sont complétés quand un seul fichier correspond.
- Les blocs Mermaid sont analysés par le vrai analyseur Mermaid à la relecture. Sans relecture, seul un contrôle minimal est fait (type de diagramme reconnu, bloc fermé).

### Sécurité

- Le code du dépôt analysé n'est **jamais exécuté** : les outils ne font que lire.
- L'extraction du zip ignore les liens symboliques et refuse tout chemin sortant du dossier d'extraction. La taille de l'archive et le nombre de fichiers sont plafonnés.
- Le worker tourne avec un utilisateur non root.
- Application : pas d'inscription libre (les comptes sont créés par un administrateur), mots de passe hachés en Argon2id, session côté serveur dans un cookie `HttpOnly` et `SameSite=Strict`, jeton CSRF exigé sur toute écriture et contrôle de l'en-tête `Origin`, limitation des tentatives de connexion (API et nginx).
- Frontend : politique de sécurité du contenu stricte (aucun script en ligne ni distant), aucun HTML brut injecté, le Markdown produit par le modèle est rendu sans HTML ni image distante, Mermaid en mode `strict`.
- Seul le frontend est publié pour l'application ; l'API et ses métriques restent dans le réseau Docker. Les conteneurs `api` et `frontend` tournent sans privilèges, en lecture seule.
- Les archives déposées sont lues sans être extraites côté API, avec une taille plafonnée (`MAX_UPLOAD_MB`).
- Derrière HTTPS, mettre `COOKIE_SECURE=true`. Le compose publie en HTTP sur la machine locale : pour un autre usage, placer un terminateur TLS devant le frontend.
- Les identifiants du `docker-compose.yml` (Hatchet, Postgres, S3, Langfuse, LiteLLM) sont des valeurs de développement, à ne pas réutiliser ailleurs.

## Configuration

| Variable | Rôle | Défaut |
|---|---|---|
| `LLM_MODEL` | Modèle réel derrière l'alias `spec-writer` | `anthropic/claude-sonnet-5-5` |
| `LLM_API_KEY` | Clé du fournisseur, connue de la passerelle seulement | (vide) |
| `LLM_API_BASE` | URL du fournisseur s'il n'est pas celui par défaut (OpenRouter, endpoint compatible OpenAI) | (vide) |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Premier compte administrateur, créé si la base est vide (12 caractères au moins) | `admin@example.com`, `ChangeMoi-Spec-Agent-1` |
| `COOKIE_SECURE` | Cookie de session réservé à HTTPS | `false` |
| `FRONTEND_PORT` | Port publié de l'application | `8080` |
| `MAX_UPLOAD_MB` | Taille maximale d'une archive déposée | `200` |
| `EMBEDDING_MODEL` | Agent QA : modèle d'embeddings derrière l'alias `spec-embedder` (par exemple `openai/text-embedding-3-small`). Vide : recherche lexicale seule | (vide) |
| `EMBEDDING_API_KEY`, `EMBEDDING_API_BASE` | Clé et URL du fournisseur d'embeddings s'il diffère de celui du modèle | `LLM_API_KEY`, (vide) |
| `XRAY_CLIENT_ID`, `XRAY_CLIENT_SECRET` | Agent QA : clé d'API Xray Cloud pour l'envoi des campagnes | (vide) |
| `JIRA_BASE_URL`, `JIRA_PROJECT_KEY` | Adresse du site Jira Cloud (liens vers les tickets) et projet proposé par défaut | (vide) |
| `MAX_DOCUMENT_MB` | Agent QA : taille maximale d'un document chargé | `25` |
| `QA_SINGLE_PASS_MAX_CHARS` | Agent QA : taille de la spécification (caractères) jusqu'à laquelle elle est lue en un seul appel ; au-delà, lecture par parties puis consolidation | `40000` |
| `QA_CONTEXT_MAX_CHARS` | Agent QA : taille jusqu'à laquelle le document entier est joint à chaque partie d'une lecture par parties (cache de prompt) ; au-delà, seul son plan l'est | `250000` |
| `QA_EXTRACT_PASSES` | Agent QA : nombre de lectures indépendantes de chaque partie (1 à 4) ; une lecture suivante n'ajoute que les exigences qui citent un autre endroit du texte | `2` |
| `QA_CHUNK_CONTEXT` | Agent QA : faire écrire par le modèle, à l'ingestion, une phrase qui situe chaque passage dans son document (`false` : passages indexés par leurs seuls titres) | `true` |
| `QA_PDF_READER` | Agent QA : lecteur des PDF. `model` : transcription par le modèle de lecture, par lots de pages ; `docling` : modèles locaux (image construite avec `WITH_DOCLING=true`) ; `simple` : texte seul | `model` |
| `LLM_MODEL_READER` | Agent QA : modèle qui transcrit les PDF. Il doit accepter les PDF en entrée (Claude, Gemini) | `LLM_MODEL` |
| `QA_PDF_BATCH_PAGES` | Agent QA : pages d'un PDF confiées à un appel ; un lot dont la réponse est coupée est recoupé en deux | `10` |
| `QA_DOCLING` | Agent QA : structure des documents par Docling, sans modèle : lecture des Word, PowerPoint et HTML, découpage de tous les documents en passages (`false` : lecture et découpage simples) | `true` |
| `QA_OCR`, `QA_OCR_LANGUAGES` | Agent QA, lecteur `docling` seulement : reconnaissance de caractères sur les pages numérisées, et langues attendues (alphabet latin) | `true`, `fr,en` |
| `QA_MAX_PAGES` | Agent QA : nombre de pages au-delà duquel un PDF est refusé | `300` |
| `QA_DATABASE_URL` | Agent QA : base PostgreSQL avec pgvector où le worker range les passages | base `specagent` de la pile |
| `LITELLM_MASTER_KEY` | Clé de la passerelle LiteLLM | `sk-spec-agent-dev` |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | Clés du projet Langfuse créé au démarrage | valeurs de développement |
| `PROMPT_CACHE_STRATEGY` | Stratégie de cache de prompt à forcer. Mettre `anthropic` pour un modèle Claude : derrière la passerelle, le worker ne voit qu'un alias et ne pose aucun point de cache sans ce réglage | (vide) |
| `LANGFUSE_IMAGE_TAG` | Version des images Langfuse (serveur et worker) | `4` |
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | Site Jira Cloud, compte qui crée les tickets et son jeton d'API (vide : envoi dans Jira désactivé) | (vide) |
| `JIRA_PROJECT_KEY` | Projet proposé par défaut à l'envoi | (vide) |
| `LLM_MAX_TOKENS` | Plafond de tokens par réponse | `16000` |
| `GITHUB_TOKEN` | Token pour les repos privés | (vide) |
| `SPEC_LANGUAGE` | Langue de rédaction | `français` |
| `WORKER_SLOTS` | Sections rédigées en parallèle (8 : les sections d'un template courant partent toutes ensemble) | `8` |
| `REPO_PACK_MAX_TOKENS` | Budget du pack Repomix (0 pour le désactiver) | `120000` |
| `PROMPT_CACHE` | Cache de prompt | `true` |
| `LLM_MODEL_INDEX` | Modèle qui écrit le rôle de chaque fichier (vide : `LLM_MODEL`) | (vide) |
| `INDEX_ENABLED` | Dresser la carte des dépôts trop gros pour le pack complet | `true` |
| `REVIEW_ENABLED` | Relecture automatique après la rédaction | `true` |
| `REVIEW_FIX_IMPRECISE` | Faire reprendre aussi les citations seulement imprécises | `false` |
| `LLM_MODEL_REVIEW` | Modèle qui confronte les citations au code (vide : `LLM_MODEL_INDEX`) | (vide) |
| `REVIEW_REASONING_CITATIONS` | Effort de raisonnement du contrôle des citations (`none` le coupe : deux fois plus rapide, mais un tiers des verdicts changent, avec bien plus de « partiel » et de « non ») | `low` |
| `REVIEW_REASONING_COHERENCE` | Effort de raisonnement du contrôle de cohérence | `low` |

Les autres variables (secrets de Langfuse, URL publiques des consoles) sont commentées dans `.env.example`.

## Développement

```bash
pip install -e ".[dev]" && pytest                                       # worker
cd backend && pip install -e ".[dev]" && pytest && ruff check . && mypy  # API
cd frontend && npm ci && npm run lint && npm test && npm run build      # frontend (npm run dev pour développer)
```

| Fichier | Contenu |
|---|---|
| `src/spec_agent/workflows.py` | Workflows et tâches Hatchet |
| `src/spec_agent/pipeline.py` | Étapes métier, indépendantes de Hatchet |
| `src/spec_agent/agent.py` | Agent Strands, prompts, outils |
| `src/spec_agent/index.py` | Carte du dépôt : symboles tree-sitter, liens entre fichiers, rôles, vue d'ensemble |
| `src/spec_agent/review.py` | Relecture : citations, cohérence, diagrammes, correction ciblée |
| `tools/mermaid-check/` | Analyse de syntaxe Mermaid sous Node |
| `src/spec_agent/repopack.py` | Pack Repomix et choix du mode de contexte |
| `src/spec_agent/repo.py` | Téléchargement, extraction sûre, exploration du dépôt |
| `src/spec_agent/citations.py` | Vérification des citations et des blocs Mermaid |
| `src/spec_agent/template.py` | Découpage du template |
| `src/spec_agent/prompts.py` | Prompts par défaut, lecture et publication dans Langfuse |
| `src/spec_agent/tracing.py` | Tracing : client Langfuse, trace par run, lien avec les appels journalisés par LiteLLM |
| `src/spec_agent/failures.py` | Cause lisible d'un échec, écrite avec le run |
| `src/spec_agent/runctx.py` | Contexte d'un run (prompts figés, métadonnées des appels) |
| `mock_llm/server.py` | Faux modèle pour les tests de câblage |
| `backend/` | API FastAPI (voir « Application web ») |
| `frontend/` | Application React (Vite, Tailwind) et configuration nginx |
| `litellm/config.yaml` | Alias de modèles et journalisation vers Langfuse |
| `scripts/smoke.py` | Parcours complet par l'API |
| `.github/workflows/ci.yml` | Contrôles à chaque PR : tests du worker, de l'API et du frontend, puis parcours complet avec le faux modèle |

## Limites du prototype

- Application : deux rôles seulement (administrateur, membre), tous les membres voient tous les runs ; pas de SSO ni de double authentification ; la limitation des tentatives de connexion est en mémoire (une seule instance d'API).
- Vérifié avec un vrai modèle (Claude Sonnet 5.5 et Haiku 5.5 via OpenRouter) à travers la passerelle : cache de prompt actif avec `PROMPT_CACHE_STRATEGY=anthropic` (préfixe commun et conversation de chaque agent), coût détaillé dans Langfuse. Ce coût est calculé par Langfuse avec ses propres tarifs : il peut s'écarter de la facture du fournisseur.
- Langfuse 4 (ClickHouse 26.3) : au premier démarrage sur des volumes créés par Langfuse 3, les migrations s'appliquent seules et l'historique est repris en tâche de fond. L'ancienne API `GET /api/public/traces` n'existe plus, l'application lit `/api/public/v2/observations`. `LANGFUSE_IMAGE_TAG` permet d'épingler une version précise.
- Langfuse ajoute ClickHouse et Redis : compter environ 4 Go de mémoire pour la pile complète.
- La carte relie les fichiers par les noms employés, sans résoudre les imports : deux fonctions de même nom dans deux fichiers se confondent en partie. Les langages sans grammaire déclarée dans `index.py` n'ont pas de symboles, seulement un rôle.
- La relecture ne recontrôle pas ses propres corrections, et son contrôle des citations est fait par un petit modèle : c'est un filtre, pas une preuve.
- L'image embarque environ 180 Mo de grammaires tree-sitter et 60 Mo pour l'analyseur Mermaid.
- Agent QA : la transcription des PDF par le modèle n'a pas encore été essayée avec un vrai modèle (seul le format de l'envoi par LiteLLM l'a été) : fidélité du texte, tableaux, pages numérisées et concordance des titres d'un lot à l'autre restent à mesurer sur de vrais PDF ; un modèle peut omettre ou déformer un passage, et un paragraphe à cheval sur deux lots peut rester coupé en deux ; chaque page transcrite coûte ses tokens en entrée et en sortie ; le PDF est envoyé au fournisseur du modèle (`QA_PDF_READER=docling` pour qu'il ne quitte pas le worker) ; un schéma n'est rendu que par une ligne « [Figure : …] » ; la lecture par parties d'une longue spécification, les deux lectures et les phrases de contexte comptent sur le cache de prompt du fournisseur pour rester bon marché ; les deux lectures, les phrases de contexte et le découpage par Docling n'ont pas encore été mesurés avec un vrai modèle (`eval/qa/README.md` décrit le jeu de référence et `scripts/qa_eval.py` la mesure du rappel et de la précision) ; l'affinage ne crée pas de nouvelle exigence, il précise celles qui existent ; régénérer une exigence remplace ses cas de test, modifications comprises.
- Hatchet Lite, RustFS et les secrets par défaut conviennent au développement, pas à la production.
- Le cache de prompt dure environ 5 minutes : une régénération tardive réécrit le cache.
- Agent PO : l'envoi dans Jira est testé contre un Jira simulé, pas encore contre un vrai site Jira Cloud ; la génération est testée avec le faux modèle, pas encore avec un vrai. Les documents Word ou PDF ne sont pas lus (Markdown ou texte seulement). Supprimer une story à l'écran ne supprime pas son ticket dans Jira.

Tout remettre à zéro : `docker compose --profile mock down -v`.
