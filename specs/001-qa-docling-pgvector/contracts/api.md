# Contrat : API de l'Agent QA (`/api/v1/qa`)

Aucune route nouvelle, aucune route retirée.

- `PUT /uploads/document` : accepte en plus `.pptx`, `.html`, `.htm`. Refus inchangé pour les autres formats (422).
- `GET /campaigns/{id}` et liste : `summary` porte en plus `extraction_mode` (`single_pass`, `in_context` ou `map_reduce`), `extraction_groups`, `recovered` (exigences retrouvées par une lecture suivante), `merged`, `extraction_fallback`, `ocr_documents`, `readers`, `chunkers` ; `passages` compte les passages en base et `situated` ceux qui portent une phrase de contexte.
- `GET /campaigns/{id}/requirements` : chaque exigence peut porter `sources` (liste) et `merged_from`.
- `DELETE /campaigns/{id}` : supprime aussi les passages en base.

Workflows Hatchet : mêmes noms et mêmes entrées (`qa-extract`, `qa-refine`, `qa-generate`).

Prompts ajoutés dans Langfuse : `qa-extract-in-context` (même réponse que `qa-extract-requirements`) et `qa-consolidate-requirements`. Réponse attendue :

```json
{"fusions": [{"garder": 3, "fusionner": [3, 17]}]}
```

Les numéros sont ceux des candidates envoyées. Une candidate absente de toute fusion est gardée telle quelle. Le modèle ne réécrit rien : l'exigence gardée conserve son énoncé, ce qui exclut toute invention.
