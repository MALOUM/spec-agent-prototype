# Vérifier la fonctionnalité de bout en bout

Prérequis : Docker. Aucune clé avec le profil `mock`.

```bash
docker compose --profile mock up -d --build
python scripts/smoke.py http://localhost:8080 admin@example.com '<mot de passe>'
```

Le parcours doit afficher, pour l'Agent QA :

1. **Un seul passage** : campagne sur le document court, `extraction_mode = single_pass`, un seul appel d'extraction.
2. **Par parties, document entier joint** : un document de plus de 40 000 caractères, `extraction_mode = in_context`, une règle répétée dans deux chapitres donne une seule exigence à deux sources. Avec un vrai modèle, regarder dans Langfuse les jetons lus en cache à partir du deuxième appel.
3. **PDF** : campagne sur un petit PDF contenant un tableau, `readers` indique `model` (transcrit par le modèle de lecture) et `chunkers` indique `docling`, une exigence cite une ligne du tableau. Avec `QA_PDF_READER=docling` et une image construite avec `WITH_DOCLING=true`, `readers` indique `docling`.
4. **pgvector** : `chunks > 0`, `search_mode = hybride` ; après suppression de la campagne, plus aucune ligne :

```bash
docker compose exec postgres psql -U specagent -d specagent -c "select campaign_id, count(*), count(embedding) from qa_chunks group by 1"
```

Avec un vrai modèle (sur le Mac) : la spécification de 88 000 caractères du 23 décembre, puis un PDF numérisé d'une page pour l'OCR. Regarder dans Langfuse le nombre d'appels « extraction des exigences » et « consolidation des exigences ».

Tests : `pytest -q` à la racine (worker), `cd backend && pytest -q` (API), `cd frontend && npm test`.
