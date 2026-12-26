# Contrat : table `qa_chunks`, partagée entre l'API et le worker

- **Schéma** : créé et modifié seulement par les migrations Alembic de l'API (`0004_qa_chunks`). Colonnes dans `data-model.md`.
- **Worker** : `INSERT`, `DELETE` et `SELECT` limités à une campagne. Il ne touche à aucune autre table.
- **API** : ne lit pas les passages. Supprimer une campagne supprime ses passages par la clé étrangère.
- **Démarrage** : le worker attend la création de l'extension (`depends_on` sur `db-init`). Si la table ou l'extension manque encore, la tâche s'arrête avec un message qui le dit.
- **Test** : `tests/test_qa_store.py` compare les colonnes que le worker utilise (`qa_store.COLUMNS`) au texte de la migration, et joue les requêtes sur un vrai PostgreSQL avec pgvector créé à partir de ce même texte.
