# Contrat : table `qa_chunks`, partagée entre l'API et le worker

- **Schéma** : créé et modifié seulement par les migrations Alembic de l'API (`0004_qa_chunks`). Colonnes dans `data-model.md`.
- **Worker** : `INSERT`, `DELETE` et `SELECT` limités à une campagne. Il ne touche à aucune autre table.
- **API** : ne lit pas les passages. Supprimer une campagne supprime ses passages par la clé étrangère.
- **Démarrage** : le worker attend que l'API ait appliqué les migrations (`depends_on` sur l'API saine). Si la table ou l'extension manque, la tâche s'arrête avec un message qui le dit, sans reprise.
- **Test** : `tests/test_api_contract.py` compare les colonnes que le worker utilise à celles du modèle SQLAlchemy de l'API.
