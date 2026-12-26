# Constitution du Portail IA (spec-agent-prototype)

## Principes

### I. Chaque application du portail est autonome
Le portail héberge des applications distinctes (générateur de spécifications, Agent QA, Agent PO).
Chacune a son dossier frontend (`frontend/src/apps/<id>`), ses routes d'API gardées par
`app_access("<id>")`, ses workflows et ses prompts. Une évolution d'une application ne change pas le
comportement des autres. Le code partagé (connexion Jira, suivi en direct, client d'API) n'évolue que
par ajout.

### II. L'API ne charge pas le code du worker
L'API (FastAPI, quatre couches, injection par Dishka) déclenche les workflows Hatchet par leur nom et
lit les résultats dans le stockage. Le worker (Strands, LiteLLM) ne dépend pas de l'API. Le contrat
entre les deux (noms des workflows, forme des entrées) est vérifié par un test.

### III. Rien n'est affirmé sans source
Ce que l'agent produit cite d'où il vient : section et extrait exact pour une exigence, passages
utilisés pour un cas de test. Ce que le document ne tranche pas sort en hypothèse, jamais en fait.
Un contrôle par programme vérifie ce qui peut l'être (extrait retrouvé, Gherkin valide, points
couverts).

### IV. Les échecs se voient et ne se rejouent pas à l'identique
Une cause d'échec est écrite et affichée à l'écran. Une erreur qui se reproduirait à l'identique
n'est pas rejouée. Ce qui a réussi avant un échec est gardé. Une dépendance facultative absente
dégrade le service avec un message, elle ne l'arrête pas.

### V. Vérifié avant d'être annoncé
Chaque changement vient avec ses tests (worker, API, écrans) et passe le parcours complet de la CI
sur la pile Docker avec le faux modèle. Ce qui n'a pas été vérifié contre un vrai service (modèle,
Jira, Xray) est écrit comme tel dans la PR et le README.

## Contraintes techniques

- Tous les appels aux modèles passent par la passerelle LiteLLM, par alias ; les clés des
  fournisseurs ne sont connues que d'elle. Les prompts sont versionnés dans Langfuse avec un repli
  dans le code, et chaque appel est tracé.
- Tout démarre par `docker compose up` ; le profil `mock` fonctionne sans aucune clé.
- Les réglages passent par des variables d'environnement documentées dans `.env.example` et le README.
- Interface, messages d'erreur, commentaires et documentation en français.
- Sécurité : session en cookie HttpOnly et jeton CSRF, accès par application, documents chargés
  traités comme des données (jamais comme des instructions).

## Méthode de travail

- Une fonctionnalité suit Spec Kit : spécification, plan, tâches, implémentation. La spécification
  est validée par Fares avant le plan, le plan avant l'implémentation.
- Une branche et une pull request par fonctionnalité, ouverte en brouillon ; CI verte avant fusion.
- Les migrations Alembic sont linéaires et réversibles.

## Gouvernance

Cette constitution prime sur les habitudes. Elle se modifie par pull request, avec la raison du
changement. Une dérogation dans un plan est écrite et justifiée dans ce plan.

**Version** : 1.0.0 | **Ratifiée** : 2026-12-25 | **Dernière modification** : 2026-12-25
