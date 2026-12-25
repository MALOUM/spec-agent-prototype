# Contrat : API de l'Agent QA (`/api/v1/qa`)

Aucune route nouvelle, aucune route retirée.

- `PUT /uploads/document` : accepte en plus `.pptx`, `.html`, `.htm`. Refus inchangé pour les autres formats (422).
- `GET /campaigns/{id}` et liste : `summary` porte en plus `extraction_mode` (`single_pass` ou `map_reduce`), `extraction_groups`, `merged`, `extraction_fallback`, `ocr_documents`, `readers` ; `passages` compte les passages en base.
- `GET /campaigns/{id}/requirements` : chaque exigence peut porter `sources` (liste) et `merged_from`.
- `DELETE /campaigns/{id}` : supprime aussi les passages en base.

Workflows Hatchet : mêmes noms et mêmes entrées (`qa-extract`, `qa-refine`, `qa-generate`).

Prompt ajouté dans Langfuse : `qa-consolidate-requirements`. Réponse attendue :

```json
{"fusions": [{"garder": 3, "fusionner": [3, 17]}]}
```

Les numéros sont ceux des candidates envoyées. Une candidate absente de toute fusion est gardée telle quelle. Le modèle ne réécrit rien : l'exigence gardée conserve son énoncé, ce qui exclut toute invention.
