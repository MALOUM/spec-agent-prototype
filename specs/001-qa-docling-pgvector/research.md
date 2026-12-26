# Recherche : Agent QA, Docling, pgvector, extraction selon la taille

Vérifié le 2026-12-25 (documentation Docling, index PyPI). Rien n'a encore été exécuté : les points marqués « à mesurer » le seront pendant l'implémentation.

## 1. Lecture des documents : Docling

- **Décision** : `docling` 2.x (2.159 au 2026-12-25) dans le worker, par `DocumentConverter` et `DocumentStream` (le document vient de S3, en mémoire). Export en Markdown (`export_to_markdown`), que le découpage actuel par titres sait déjà lire.
- **Pourquoi** : imposé par la demande ; Docling garde titres, listes, tableaux et ordre de lecture, pour PDF, DOCX, PPTX, HTML.
- **Markdown et texte** : pas de Docling. Ces fichiers sont déjà du texte structuré, la lecture actuelle est exacte et ne charge aucun modèle.
- **Dépendance facultative** : extra `spec-agent[docling]`, installé dans l'image Docker. Il prend `docling-slim` avec les seuls formats et modèles utiles (PDF, Office, HTML, modèles locaux, RapidOCR en ONNX), sans les modèles de vision ni d'audio du paquet `docling` complet. S'il manque ou s'il échoue sur un document, la lecture simple actuelle (`python-docx`, `pypdf`) prend le relais (FR-003). Les tests unitaires de la CI n'installent pas Docling ; le parcours Docker l'exerce sur un petit PDF.
- **Torch** : roues CPU (`--extra-index-url https://download.pytorch.org/whl/cpu`), pas de GPU dans la pile.
- **Modèles** : téléchargés à la construction de l'image (`docling-tools models download`), lus par `DOCLING_ARTIFACTS_PATH`. Aucun téléchargement à l'exécution, le conteneur peut tourner sans réseau.
- **Garde-fous** : `max_num_pages` et `max_file_size` passés à `convert` (réglages `QA_MAX_PAGES`, 500 par défaut, et la limite de dépôt existante) ; `OMP_NUM_THREADS` laissé à 4.
- **Alternatives écartées** : Docling partout, y compris Markdown (charge des modèles pour rien) ; service `docling-serve` séparé (un conteneur de plus, sans besoin de le partager aujourd'hui).
- **À mesurer** : taille ajoutée à l'image (estimation : 2 Go), temps de lecture d'un PDF de 100 pages sur le Mac.

## 2. Reconnaissance de caractères

- **Décision** : RapidOCR (ONNX), `do_ocr=True` par défaut, langues `QA_OCR_LANGUAGES=fr,en`, coupure par `QA_OCR=false`. RapidOCR ne lit qu'une langue par passage : le modèle « latin » (français, anglais et autres langues à alphabet latin) est celui embarqué dans l'image. Docling ne passe l'OCR que sur les zones sans couche de texte ; un PDF né numérique n'est pas ralenti.
- **Pourquoi** : pas de dépendance système (Tesseract demande des paquets et des données de langue), plus léger qu'EasyOCR, et la sélection automatique de Docling ne prend jamais Tesseract.
- **Alternatives écartées** : EasyOCR (modèles plus lourds), Tesseract (paquets système), modèle de vision par la passerelle (coût par page, données envoyées au fournisseur).
- **Trace** : un document est marqué « lu par OCR » quand au moins une page n'avait pas de couche de texte (FR-018).

## 3. Passages : pgvector

- **Décision** : table `qa_chunks` dans la base `specagent` du Postgres de la pile. Image `pgvector/pgvector:pg15` à la place de `postgres:15.6` (même version majeure, le volume existant reste lisible). Extension créée par `docker/db-init.sh` (superutilisateur), table créée par la migration Alembic `0004_qa_chunks`.
- **Colonne vecteur sans dimension fixe** (`vector`), recherche exacte filtrée par campagne. Une campagne compte au plus quelques milliers de passages : la recherche exacte y répond en millisecondes, donne un rappel parfait et n'impose pas la dimension du modèle d'embeddings (1536, 3072, 64 pour le faux modèle). Un index HNSW exigerait une dimension fixe et ne sert qu'au-delà de centaines de milliers de lignes par requête.
- **Recherche lexicale en base** : le worker écrit les mots normalisés du passage (sans accents ni mots vides) ; colonne `tsv` générée dessus avec index GIN, requête en OU sur les mots, classée par `ts_rank_cd`. Remplace le BM25 en mémoire. Limite : ce classement ne pondère pas la rareté des termes.
- **Ce qui reste en Python** : reformulation en plusieurs requêtes, fusion par rangs réciproques, reclassement par le modèle, ajout des passages voisins (par position).
- **Accès du worker** : `psycopg` 3 synchrone, URL `QA_DATABASE_URL`. Les vecteurs voyagent sous leur forme texte (`[0.1,0.2]`), donc sans le paquet Python `pgvector`. Le worker n'écrit que dans `qa_chunks`. L'API supprime les passages d'une campagne (clé étrangère `ON DELETE CASCADE`).
- **Écart avec la constitution (II)** : le worker et l'API partagent maintenant une table. Le contrat est écrit (`contracts/qa_chunks.md`) et vérifié par un test, comme le contrat des workflows.
- **Alternatives écartées** : base vectorielle séparée (un service de plus), index sur S3 comme aujourd'hui (relu en entier à chaque recherche, contraire à la demande), dimension fixe avec HNSW (casse au changement de modèle).

## 4. Découpage en passages

- **Décision** : garder le découpage actuel (`qa_docs.chunk_document`, par sections et chemin de titres, 1 200 caractères), appliqué au Markdown rendu par Docling. Un tableau n'est jamais coupé au milieu d'une ligne ; s'il dépasse la taille d'un passage, son en-tête est répété dans chaque morceau.
- **Pourquoi** : les sections servent aussi à l'extraction (source d'une exigence) ; un seul découpage pour les deux usages. Le `HybridChunker` de Docling compte en tokens d'un tokenizer à charger et ne connaît pas nos sections.
- **Alternative écartée** : `HybridChunker` de Docling (second découpage, tokenizer supplémentaire).

## 5. Extraction selon la taille

- **Seuil** : `QA_SINGLE_PASS_MAX_CHARS`, 20 000 par défaut, comparé au texte de la spécification. Mesure du 23 décembre : une section dense donne une exigence pour 160 caractères environ ; 20 000 caractères donnent de l'ordre de 125 exigences, soit environ 12 000 tokens de sortie, sous `LLM_MAX_TOKENS` (16 000).
- **Un seul passage** : le prompt d'extraction actuel, avec toutes les sections du document. Si la réponse atteint la limite de sortie, bascule sur le mode découpé (FR-013).
- **Map** : l'extraction par groupes actuelle (6 000 caractères, parallèle, groupes gardés entre reprises).
- **Reduce** : nouveau prompt `qa-consolidate-requirements`. Le programme regroupe d'abord les exigences candidates qui se ressemblent (similarité des énoncés, par embeddings s'ils existent, sinon par mots) ; seuls les groupes d'au moins deux candidates partent au modèle, par lots. Le modèle répond par des fusions (`garder`, `fusionner`) et ne réécrit rien : l'exigence gardée conserve son énoncé. Le programme vérifie que chaque numéro cité existe et n'est fusionné qu'une fois, garde toutes les sources, laisse intactes les candidates non citées. Ainsi la consolidation ne peut ni inventer ni perdre une exigence (FR-012), et son coût dépend du nombre de doublons probables, pas de la taille du document.
- **Repli** : consolidation en échec, le dédoublonnage actuel (énoncés identiques) s'applique (FR-013).
- **Alternatives écartées** : envoyer toute la liste au modèle pour réécriture (réponse aussi longue que la liste, risque de coupure et de pertes) ; seuil en tokens (demande un tokenizer, sans gain).

## 6. Campagnes existantes

- **Décision** : pas de migration des index S3. Si `qa_chunks` n'a aucune ligne pour une campagne, l'ingestion est rejouée à partir des textes déjà lus (`text.md` sur S3), sans relire les originaux.

## 7. Amendement : lecture par parties avec le document entier (2026-12-25)

- **Décision** : au-dessus du seuil, chaque appel reçoit le document entier puis sa portion (`IN_CONTEXT`). Le découpage par parties avec le plan seul (`MAP_REDUCE`) ne sert plus qu'aux documents qui dépassent `QA_CONTEXT_MAX_CHARS`.
- **Pourquoi** : le défaut du map-reduce est que chaque partie est lue sans son contexte (définitions, exceptions, renvois), et la consolidation ne répare que les doublons. Garder le document sous les yeux du modèle supprime ce défaut au lieu de le compenser. Ce qui limite un appel est la longueur de la réponse : on ne découpe donc que la réponse.
- **Coût** : le document est un préfixe identique d'un appel à l'autre. Pour Claude, il porte une marque de cache (`cache_control`) ; les autres fournisseurs reconnaissent seuls un préfixe répété. Le premier appel est lancé seul pour écrire le cache, les suivants en parallèle. Sans cache, le document est relu à plein tarif à chaque appel.
- **Complétude** : une partie d'au moins 600 caractères sans exigence est relue une fois, avec une consigne qui le dit.
- **Recherche par les mots** : poids IDF par mot, calculé dans la requête SQL (rareté dans la campagne), multiplié par `ts_rank`. Remplace le classement `ts_rank_cd` sans pondération.
- **Alternatives écartées** : résumé et glossaire joints à chaque partie (perd de l'information, un appel de plus) ; un premier appel qui propose le plan d'un document sans titres (à faire si les spécifications réelles en ont besoin).
- **Non mesuré** : qualité et coût face au découpage simple.

## 8. Amendement : deux lectures, passages situés, découpage par Docling (2026-12-26)

- **Lectures répétées** (`QA_EXTRACT_PASSES`, 2 par défaut). Décision : relire chaque partie de façon indépendante, avec la même consigne, et fusionner par programme : la première lecture l'emporte, une exigence d'une lecture suivante n'est ajoutée que si son extrait se retrouve dans la section et ne recouvre (à 50 % du plus court) l'extrait d'aucune exigence gardée. C'est la méthode documentée par LangExtract (`extraction_passes`, « first-pass wins »), rendue possible ici par les citations déjà vérifiées. Alternative écartée : la relance « qu'as-tu oublié ? » de GraphRAG (gleaning), qui affirme au modèle qu'il a oublié des éléments et le pousse à en produire. Conséquence : une exigence sans extrait retrouvé ne peut venir que de la première lecture. Une règle que deux lectures appuient sur deux phrases différentes sort deux fois : la consolidation s'applique donc aussi au passage unique dès qu'une lecture suivante a ajouté quelque chose.
- **Phrase de contexte** (`QA_CHUNK_CONTEXT`). Décision : un appel par lot de 8 passages, le document entier en préfixe mis en cache, modèle de relecture (`spec-reviewer`), sans raisonnement. Anthropic mesure 49 % d'échecs de recherche en moins avec cette méthode en recherche hybride, 67 % avec reclassement ; sa version fait un appel par passage, le lot réduit le nombre d'appels. La phrase est gardée sur S3 (`contexts.json`, par empreinte du passage sans la phrase) et dans la colonne `context` ; elle entre dans `search_text` et dans le texte vectorisé. Le `contextualize()` de Docling n'ajoute que les titres, ce que les passages portaient déjà.
- **Découpage par Docling**. Décision : `HybridChunker` de `docling-core` sur le document converti, tableaux en Markdown (`MarkdownTableSerializer`), tokens estimés à quatre caractères par un `BaseTokenizer` maison. Pourquoi pas le tokenizer par défaut : il se télécharge depuis Hugging Face, ce que le worker ne fait pas à l'exécution, et le vrai modèle d'embeddings est derrière la passerelle. Les passages sont rattachés aux sections tirées du Markdown par leurs titres. Dépendance ajoutée : `semchunk`.
- **Plafond du document joint** : 250 000 caractères (environ 60 000 tokens). Les mesures publiées (RULER, NoLiMa, « lost in the middle ») montrent une baisse de qualité bien avant la fenêtre annoncée, plus forte sur les tâches d'agrégation.
- **Mesure** : `scripts/qa_eval.py` et `eval/qa/`. Comparaison lexicale (extraits qui se recouvrent, ou énoncés partageant la moitié de leurs mots) : elle classe des réglages, elle ne juge pas une exigence.
- **Non mesuré** : tout ce qui précède avec un vrai modèle.

## 9. Amendement : PDF transcrits par un modèle, découpage structurel pour tous (2026-12-26)

- **Lecteur des PDF** (`QA_PDF_READER`, `model` par défaut). Décision : le PDF part en base64 dans un bloc `file` par `litellm.completion`, sous l'alias `spec-reader` (`LLM_MODEL_READER`, à défaut le modèle de rédaction). Pourquoi : dans les bancs de 2026 les modèles de vision devancent Docling sur les tableaux et la mise en page (ParseBench : Docling 9e sur 14), le lecteur local pèse 5,41 Go dans l'image, et un appel par la passerelle sert à l'identique derrière Bedrock et OpenRouter. Écartés : Bedrock Knowledge Bases en service géré (l'extraction a besoin des sections entières et la recherche est cloisonnée par campagne dans pgvector), Textract ou Bedrock Data Automation (propres à AWS, alors que le poste de développement passe par OpenRouter), les pages converties en images (inutile : le bloc `file` passe).
- **Lots de pages** (`QA_PDF_BATCH_PAGES`, 10). La sortie limite un appel avant l'entrée : une page dense fait de 500 à 1 000 tokens transcrits, la réponse est plafonnée par `LLM_MAX_TOKENS`. Réponse coupée (tokens de sortie au plafond) : le lot est recoupé en deux, comme l'extraction par parties le fait déjà. Lots lus de front (4), gardés sur S3 sous l'empreinte du fichier, de la consigne, du modèle et des pages.
- **Coutures entre lots**. Page précédente jointe comme contexte ; marque `<<<PAGE n>>>` avant chaque page transcrite, lue par le programme, qui écarte la page de contexte. Limite connue : un paragraphe à cheval sur deux lots reste en deux paragraphes.
- **Titres**. Les lots étant lus de front, le plan « déjà rencontré » n'existe pas. À la place : les signets du PDF donnés à tous les lots quand ils existent, et une règle de niveaux fondée sur la numérotation des titres. Écarté : une lecture séquentielle (dix fois plus lente sur un long PDF), un premier appel qui dresse le plan (un passage de plus sur tout le document ; à reconsidérer si les titres divergent sur de vrais PDF).
- **Découpage pour tous**. Décision : le Markdown de chaque document est converti ici en document Docling (titres, paragraphes, listes, tableaux, blocs de code) puis découpé par le `HybridChunker`. Écarté : le lecteur Markdown de Docling (`docling-slim[format-markdown]`), qui éclate la mise en forme en ligne (code, gras, liens) en éléments séparés, de sorte que le texte d'un passage ne reprend plus celui du document ; les passages tirés de la structure d'origine d'un document Word, pour la même raison et pour n'avoir qu'un chemin.
- **Dépendances**. `docling-slim[format-office,format-html]` et `semchunk` deviennent des dépendances de base (ni torch ni transformers). L'extra `docling` ne porte plus que le lecteur de PDF local (`WITH_DOCLING=true`).
- **Non mesuré** : la transcription par un vrai modèle (fidélité, tableaux, pages numérisées, titres), son coût, le gain du découpage structurel sur la recherche.
