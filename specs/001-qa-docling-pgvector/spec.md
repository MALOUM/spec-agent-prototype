# Feature Specification: Agent QA, ingestion Docling, passages dans pgvector, extraction selon la taille

**Feature Branch**: `claude/project-thread-mt4vxs`
**Created**: 2026-12-25
**Status**: Validée par Fares le 2026-12-25, avec la lecture des documents numérisés (OCR) ajoutée au périmètre
**Input**: User description: "Je veux utiliser docling et pgvector sur QA. Ingest met les chunk et pour l'extraction c'est soit single pass si inférieur à un seuil sinon map reduce"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Extraire les exigences d'un document court en un seul passage (Priority: P1)

Un testeur charge une spécification courte. L'agent lit le document entier d'un coup et en relève toutes les exigences : il voit l'ensemble, donc il ne produit pas de doublons entre sections et comprend les renvois d'un chapitre à l'autre.

**Why this priority**: c'est le cas le plus fréquent et celui où la qualité progresse le plus (une seule lecture, pas de découpage arbitraire). C'est aussi le plus rapide et le moins cher.

**Independent Test**: charger un document sous le seuil, lancer l'extraction, constater dans le suivi qu'un seul appel d'extraction a eu lieu et que chaque exigence garde sa section d'origine et sa citation.

**Acceptance Scenarios**:

1. **Given** une spécification dont la taille est sous le seuil, **When** la campagne est créée, **Then** les exigences sont extraites en un seul passage et le suivi indique « un seul passage ».
2. **Given** une extraction en un seul passage, **When** elle se termine, **Then** chaque exigence porte sa section d'origine et un extrait exact retrouvé dans le document.
3. **Given** un document sous le seuil mais dont la réponse du modèle arrive coupée, **When** l'extraction s'en aperçoit, **Then** elle bascule seule sur le mode découpé, sans échec ni relance manuelle.

---

### User Story 2 - Extraire les exigences d'un document long par découpage puis consolidation (Priority: P1)

Un testeur charge une spécification longue. L'agent lit chaque partie séparément (étape « map »), puis consolide le tout (étape « reduce ») : il fusionne les exigences répétées d'une partie à l'autre, garde la formulation la plus complète et numérote le résultat dans l'ordre du document.

**Why this priority**: sans ce mode, un document long ne passe pas (réponse coupée) ou donne des doublons. Les deux modes ensemble couvrent toutes les tailles de document.

**Independent Test**: charger un document au-dessus du seuil, constater dans le suivi les lectures par partie puis la consolidation, et vérifier qu'une règle écrite dans deux chapitres ne donne qu'une exigence, qui cite ses deux sources.

**Acceptance Scenarios**:

1. **Given** une spécification au-dessus du seuil, **When** la campagne est créée, **Then** le document est lu par parties en parallèle, puis une consolidation produit la liste finale, et le suivi affiche les deux étapes.
2. **Given** une même règle énoncée dans deux parties, **When** la consolidation passe, **Then** une seule exigence reste, avec la formulation la plus complète et les deux sections d'origine.
3. **Given** une tâche interrompue au milieu des lectures, **When** elle est rejouée, **Then** les parties déjà lues ne sont pas relues.
4. **Given** une consolidation qui échoue ou renvoie une réponse inexploitable, **When** l'extraction s'en aperçoit, **Then** elle garde les exigences des lectures par partie, dédoublonnées par programme, et le signale dans le suivi.

---

### User Story 3 - Lire fidèlement les documents chargés, tableaux compris (Priority: P2)

Un testeur charge un PDF ou un document Word avec des titres, des tableaux et des listes. L'agent en garde la structure : les titres deviennent des sections, les tableaux restent des tableaux lisibles, l'ordre de lecture est respecté. Les règles écrites dans un tableau (seuils, droits par rôle) deviennent des exigences.

**Why this priority**: aujourd'hui un PDF est lu comme du texte brut, les tableaux sont perdus, et avec eux des règles entières. La qualité de tout le reste dépend de cette lecture.

**Independent Test**: charger un PDF contenant un tableau de règles, vérifier que le texte lu contient le tableau et qu'au moins une exigence en cite une ligne.

**Acceptance Scenarios**:

1. **Given** un PDF avec des titres et un tableau, **When** il est chargé, **Then** les sections suivent les titres du document et le tableau est conservé dans le texte lu.
2. **Given** un document Word, PowerPoint, HTML, Markdown ou texte, **When** il est chargé, **Then** il est accepté et lu avec sa structure.
3. **Given** un document que le lecteur avancé ne parvient pas à lire, **When** l'ingestion échoue sur ce lecteur, **Then** la lecture simple actuelle prend le relais et le suivi le signale ; si elle échoue aussi, la campagne s'arrête avec une cause lisible.

---

### User Story 4 - Chercher dans les passages enregistrés en base (Priority: P2)

À l'ingestion, chaque document (spécification et documents de contexte) est découpé en passages, enregistrés en base avec leur vecteur, leur chemin de titres et leur document d'origine. L'affinage des exigences et l'écriture des cas de test cherchent dans ces passages. Ajouter un document de contexte ajoute ses passages sans recalculer les autres ; supprimer une campagne supprime les siens.

**Why this priority**: c'est la demande explicite (passages dans la base vectorielle). Elle remplace l'index en fichiers, relu en entier à chaque recherche, par une recherche faite par la base, qui tient sur de gros documents.

**Independent Test**: créer une campagne, vérifier que ses passages sont en base ; générer des cas de test et vérifier que les passages cités viennent de cette recherche ; supprimer la campagne et vérifier qu'il n'en reste aucun.

**Acceptance Scenarios**:

1. **Given** une campagne créée, **When** l'ingestion se termine, **Then** tous les passages de ses documents sont enregistrés, et le résumé de la campagne en donne le nombre et le mode de recherche.
2. **Given** un document de contexte ajouté plus tard, **When** l'affinage démarre, **Then** seuls les passages du nouveau document sont calculés.
3. **Given** un modèle d'embeddings absent ou en panne, **When** l'ingestion a lieu, **Then** les passages sont enregistrés sans vecteur, la recherche reste lexicale, et l'écran l'indique.
4. **Given** une campagne supprimée, **When** la suppression est confirmée, **Then** ses passages ne sont plus en base.
5. **Given** deux campagnes, **When** l'une cherche des passages, **Then** elle ne reçoit jamais ceux de l'autre.

---

### Edge Cases

- Document exactement au seuil : traité en un seul passage (le seuil est inclus).
- Document sans aucun titre : découpé par blocs de taille fixe, comme aujourd'hui.
- PDF numérisé (images sans texte) : le texte est lu par reconnaissance de caractères. Si rien de lisible n'en sort, la campagne s'arrête avec le message « document sans texte lisible ».
- Page numérisée de travers ou de mauvaise qualité : le texte reconnu peut contenir des erreurs ; l'exigence garde sa citation telle qu'elle a été lue, et l'écran indique que le document a été lu par reconnaissance de caractères.
- Très gros document (plusieurs centaines de pages) : la lecture avancée peut prendre plusieurs minutes ; le suivi affiche l'avancement et la tâche ne dépasse pas son délai.
- Campagnes créées avant cette évolution : elles restent consultables ; leur index est reconstruit en base à la première opération qui en a besoin.
- Plus de 400 exigences après consolidation : la liste est limitée à 400, comme aujourd'hui, et le suivi le dit.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: L'ingestion MUST lire les documents chargés avec un lecteur qui conserve la structure : titres, listes, tableaux, ordre de lecture.
- **FR-002**: L'ingestion MUST accepter au moins PDF, Word (.docx), PowerPoint (.pptx), HTML, Markdown et texte.
- **FR-003**: Si la lecture avancée échoue, l'ingestion MUST essayer la lecture simple actuelle et le signaler ; si les deux échouent, la campagne MUST s'arrêter avec une cause lisible, sans relance automatique.
- **FR-004**: L'ingestion MUST découper chaque document en passages qui suivent sa structure, chacun avec son chemin de titres, sa section, son document, son rôle (spécification ou contexte) et sa position.
- **FR-005**: L'ingestion MUST enregistrer les passages en base, avec leur vecteur quand un modèle d'embeddings est configuré, et sans vecteur sinon.
- **FR-006**: La recherche de passages MUST se faire en base, limitée à la campagne, et rester hybride (sens et mots) avec reformulation, fusion des classements et reclassement, comme aujourd'hui.
- **FR-007**: L'ajout d'un document MUST ne calculer que ses propres passages ; la suppression d'une campagne MUST supprimer tous les siens.
- **FR-008**: L'extraction MUST mesurer la taille de la spécification et choisir : un seul passage si elle est inférieure ou égale au seuil, découpage puis consolidation sinon.
- **FR-009**: Le seuil MUST être réglable sans toucher au code. Valeur proposée : 20 000 caractères (environ 8 pages denses).
- **FR-010**: En un seul passage, l'agent MUST recevoir le document entier et rendre toutes les exigences avec section d'origine et citation exacte.
- **FR-011**: En mode découpé, l'agent MUST lire les parties en parallèle, puis une consolidation MUST fusionner les exigences répétées, garder toutes leurs sources et numéroter dans l'ordre du document.
- **FR-012**: La consolidation MUST NOT inventer d'exigence ni modifier une citation : elle ne fait que fusionner, choisir une formulation et ordonner. Un contrôle par programme MUST vérifier que chaque exigence finale vient d'au moins une exigence lue.
- **FR-013**: Si la réponse d'un seul passage arrive coupée, l'extraction MUST basculer sur le mode découpé. Si la consolidation échoue, l'extraction MUST garder le résultat des lectures, dédoublonné par programme.
- **FR-014**: Le suivi en direct et le résumé de la campagne MUST indiquer le mode d'extraction utilisé, le nombre de passages enregistrés et le mode de recherche.
- **FR-015**: Les parties déjà lues MUST être gardées quand la tâche est rejouée.
- **FR-016**: Le parcours complet MUST continuer de fonctionner sans aucune clé, avec le faux modèle.
- **FR-017**: L'ingestion MUST lire par reconnaissance de caractères les pages ou zones sans couche de texte (PDF numérisés, images dans un document), en français et en anglais par défaut, langues réglables. La reconnaissance MUST pouvoir être coupée par un réglage.
- **FR-018**: Le résumé de la campagne MUST indiquer, par document, s'il a été lu par reconnaissance de caractères.

### Key Entities

- **Document** : fichier chargé dans une campagne, avec son rôle (spécification ou contexte), son texte structuré et ses sections.
- **Passage** : morceau d'un document, rattaché à une campagne, un document et une section ; porte son texte, son chemin de titres, sa position et, s'il existe, son vecteur.
- **Exigence** : ce que l'agent relève ; porte une ou plusieurs sources (section et citation). Après consolidation, une exigence fusionnée garde les sources de toutes celles qu'elle remplace.
- **Mode d'extraction** : « un seul passage » ou « découpage puis consolidation », enregistré avec la campagne.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Un document sous le seuil donne ses exigences avec un seul appel d'extraction au modèle.
- **SC-002**: La spécification de 88 000 caractères qui échouait le 23 décembre donne ses exigences sans échec ni relance, avec moins de 5 % de doublons relevés à la relecture.
- **SC-003**: Sur un PDF de test contenant un tableau de règles, au moins une exigence cite une ligne du tableau (aucune aujourd'hui).
- **SC-004**: Ajouter un document de contexte ne recalcule aucun passage déjà enregistré.
- **SC-005**: Après suppression d'une campagne, il reste zéro passage de cette campagne en base.
- **SC-006**: La recherche de passages pour une exigence répond en moins de 2 secondes sur une campagne de 5 000 passages, hors appels au modèle.
- **SC-007**: Le parcours complet de la CI reste vert, sans clé de modèle.
- **SC-008**: Un PDF numérisé de test (une page de règles, sans couche de texte) donne au moins une exigence dont la citation se retrouve dans le texte reconnu.

## Assumptions

- **Outils imposés par la demande** : Docling pour la lecture des documents, pgvector pour les passages. Le reste (découpage, tables, index) relève du plan.
- « Ingest met les chunk » est lu ainsi : l'ingestion découpe les documents et enregistre les passages dans pgvector, pour la spécification comme pour les documents de contexte.
- « Single pass » : un seul appel au modèle avec le document entier. « Map reduce » : une lecture par partie (map), puis une consolidation par le modèle (reduce). La consolidation est donc un appel au modèle, pas seulement un dédoublonnage par programme.
- Le seuil se compare à la taille du texte de la spécification seule, pas des documents de contexte. 20 000 caractères est proposé parce qu'une section dense donne environ une exigence pour 160 caractères : au-delà, la réponse d'un seul passage risque de dépasser la limite de sortie du modèle.
- Les passages sont enregistrés dans le Postgres de la pile, dans la base de l'application, avec l'extension pgvector. Le worker y écrit, ce qui est nouveau : jusqu'ici seul l'API utilisait cette base.
- Sans modèle d'embeddings configuré, la recherche lexicale se fait aussi en base.
- La reconnaissance de caractères est dans le périmètre (choix de Fares du 2026-12-25). Elle ne s'applique qu'aux zones sans couche de texte, alourdit l'image du worker et ralentit la lecture des documents numérisés.
- Les schémas et illustrations ne sont pas interprétés : seul le texte qu'ils contiennent est lu.
- L'écran change peu : formats acceptés au dépôt, mode d'extraction et nombre de passages affichés. La génération des cas de test et l'envoi vers Xray ne changent pas.
- Docling alourdit l'image du worker (modèles d'analyse de mise en page) et rend l'ingestion d'un gros PDF plus lente que la lecture actuelle.

## Amendement du 2026-12-25 : le document entier à chaque appel

Après relecture critique de l'approche, Fares a demandé d'implémenter la meilleure approche (« implémente la meilleure approche que tu jugeras nécessaire »). Ce qui change :

- **FR-009 amendée** : le seuil du passage unique passe à 40 000 caractères par défaut. C'est la longueur de la réponse qui limite un appel unique ; une réponse coupée fait basculer sur la lecture par parties.
- **FR-019** : au-dessus du seuil et jusqu'à une taille réglable (400 000 caractères par défaut), chaque partie MUST être lue avec le document entier fourni au modèle, pour que les définitions, renvois et exceptions donnés ailleurs soient compris. Le document entier MUST être envoyé comme préfixe identique d'un appel à l'autre, pour être lu depuis le cache de prompt.
- **FR-020** : au-delà de cette taille, chaque partie MUST recevoir au moins le plan du document.
- **FR-021** : une partie d'une taille notable qui ne donne aucune exigence MUST être relue une fois (contrôle de complétude).
- **FR-022** : la recherche par les mots MUST tenir compte de la rareté des termes dans la campagne.
- **SC-009** : sur une spécification au-dessus du seuil, tous les appels d'extraction reçoivent le même document entier, et le premier est lancé seul avant les autres.

Non mesuré : le gain de qualité face au découpage simple et le coût réel avec cache, à comparer sur la spécification de 88 000 caractères.

## Amendement du 2026-12-26 : deux lectures, passages situés, découpage par Docling

Après une recherche sur le web, sur GitHub et dans la documentation des bibliothèques (Context7), Fares a demandé de tout implémenter (« Implémente tout proprement en respectant les patterns »). Ce qui change :

- **FR-019 amendée** : la taille jusqu'à laquelle le document entier est joint à chaque partie passe à 250 000 caractères par défaut. La qualité de lecture d'un modèle baisse avant que son contexte soit plein.
- **FR-021 remplacée** : chaque lecture (document entier en un passage, ou partie) MUST être faite un nombre réglable de fois, deux par défaut, de façon indépendante. La première lecture fait foi. D'une lecture suivante, le système MUST n'ajouter que les exigences dont l'extrait cité se retrouve dans le texte, à un endroit qu'aucune exigence déjà gardée ne cite. L'échec d'une lecture suivante MUST laisser le résultat acquis. Avec une seule lecture, le contrôle de complétude de l'ancienne FR-021 s'applique.
- **FR-023** : l'écran MUST dire combien d'exigences ont été retrouvées par une lecture suivante.
- **FR-024** : à l'ingestion, chaque passage MUST recevoir une phrase qui le situe dans son document, écrite par le modèle avec le document entier sous les yeux, et indexée avec lui (mots et vecteur). Cette phrase MUST NOT être présentée ensuite comme texte du document. Elle MUST n'être demandée qu'une fois par passage. Un passage sans phrase (réponse inexploitable, document trop long) MUST rester indexé par ses titres. Le réglage MUST pouvoir être coupé.
- **FR-025** : un document lu par Docling MUST être découpé en passages par le découpeur de Docling, qui suit la structure reconnue du document ; un tableau coupé MUST garder son en-tête. Si ce découpage échoue, le découpage du Markdown MUST prendre le relais.
- **FR-026** : le dépôt MUST fournir de quoi mesurer l'extraction contre un jeu de référence (spécifications et exigences attendues) : rappel, précision, exigences manquées et relevées en plus.
- **SC-010** : sur le parcours de la pile, la seconde lecture d'une longue spécification retrouve au moins une exigence, tous les passages d'un document court portent une phrase de contexte, et le PDF est découpé par Docling.

Sources de ces choix : LangExtract (lectures indépendantes fusionnées par position dans le texte), l'article GraphRAG (une relecture retrouve des éléments, davantage sur de petits morceaux), « Contextual Retrieval » d'Anthropic (phrase de contexte par passage), la documentation de Docling (`HybridChunker`) et de pgvector (recherche exacte filtrée, fusion par rangs).

Non mesuré avec un vrai modèle : le gain de rappel de la seconde lecture, celui des phrases de contexte sur la recherche, et leur coût. Le jeu de référence est à constituer avec de vraies spécifications.

## Amendement du 2026-12-26 (2) : PDF transcrits par un modèle, découpage structurel pour tous

Fares a demandé si Docling avait vraiment un intérêt, puis l'état de l'art et le meilleur pipeline d'ingestion. Il a rappelé que l'intérêt est de bien découper le document, précisé qu'il passe par OpenRouter sur son Mac et par AWS (Bedrock) en entreprise, toujours par LiteLLM, demandé ce qui se passe quand le PDF est trop gros, puis validé (« Ok fais le nécessaire et prends en compte tout ça »). Ce qui change :

- **FR-008 à FR-010 amendées** (lecture des PDF) : un PDF MUST être transcrit en Markdown par un modèle, appelé par la passerelle sous un alias propre, de sorte que le même code serve derrière Bedrock, Anthropic et OpenRouter. Le lecteur local de Docling (et sa reconnaissance de caractères) devient une option, désactivée par défaut, pour les PDF qui ne doivent pas quitter le worker.
- **FR-027** : un PDF MUST être lu par lots de pages. Un lot dont la réponse est coupée MUST être recoupé et relu, jusqu'à la page seule ; une page seule coupée MUST être signalée.
- **FR-028** : chaque lot transcrit MUST être gardé avec le document, pour qu'une tâche rejouée ne redemande que les lots qui manquent.
- **FR-029** : chaque lot MUST recevoir la page qui le précède, à titre de contexte, et le programme MUST écarter cette page si elle a été transcrite. Tous les lots MUST recevoir le plan du document quand le PDF en porte un, et la même règle de niveaux de titres.
- **FR-030** : si le modèle ne peut pas lire le PDF, la lecture simple MUST prendre le relais et le suivi MUST le dire. Un PDF au-delà du nombre de pages réglé MUST être refusé avant tout appel.
- **FR-025 remplacée** : tous les documents, quel que soit leur format et leur lecteur, MUST être découpés en passages d'après leur structure (titres, paragraphes, listes, tableaux, blocs de code) par le découpeur de Docling, sans modèle. Le texte d'un passage MUST reprendre celui du document tel quel. Un tableau coupé MUST garder son en-tête. Si ce découpage n'est pas disponible, le découpage simple du Markdown MUST prendre le relais.
- **FR-031** : l'image du worker MUST, par défaut, n'embarquer ni torch ni modèles.
- **SC-011** : sur le parcours de la pile, le PDF est lu par le modèle de lecture et tous les documents sont découpés par Docling ; l'image du worker par défaut pèse nettement moins que les 5,41 Go mesurés avec le lecteur local.

Sources de ces choix : ParseBench et le banc de tableaux de Horn et Keuper (2026 : les modèles de vision lisent mieux les PDF que Docling), la documentation d'Amazon Bedrock Knowledge Bases (lecture par « foundation model parser »), celles de LiteLLM et d'OpenRouter (PDF en base64 dans un bloc `file`), l'étude arXiv 2603.06976 (le découpage qui suit le contenu bat la taille fixe), la documentation de Docling (`docling-core`, `HybridChunker`).

Vérifié : LiteLLM transmet le bloc `file` sans le modifier vers un fournisseur OpenRouter (requête capturée par un faux serveur). Non vérifié avec un vrai modèle : la fidélité de la transcription, les tableaux, les pages numérisées, la concordance des titres d'un lot à l'autre, le coût.
