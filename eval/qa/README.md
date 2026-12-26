# Jeu de référence de l'Agent QA

Ce dossier sert à mesurer l'extraction des exigences, et à comparer deux réglages sur les mêmes
documents (nombre de lectures, taille des parties, seuils, modèle).

## Un cas

Un dossier par cas, avec deux fichiers :

- `spec.md` (ou `.docx`, `.pdf`, `.txt`, `.html`, `.pptx`) : la spécification, telle qu'on la charge
  dans l'application ;
- `attendu.json` : les exigences qu'un relecteur a relevées dans ce document.

```json
{
  "exigences": [
    {
      "enonce": "Après 5 échecs en 15 minutes, le compte est bloqué pendant 15 minutes.",
      "extrait": "Après 5 échecs en 15 minutes, le compte est bloqué pendant 15 minutes"
    }
  ]
}
```

`enonce` est obligatoire. `extrait` est la phrase du document qui fonde l'exigence, copiée telle
quelle : il rend la comparaison plus sûre quand l'agent formule l'exigence avec d'autres mots.

`exemple/` montre la forme attendue. Ce n'est pas une mesure : la qualité se juge sur de vraies
spécifications, relues par quelqu'un qui connaît le métier.

## Mesurer

Sur une pile démarrée avec un vrai modèle :

```bash
python scripts/qa_eval.py run eval/qa http://localhost:8080 admin@example.com '<mot de passe>' --out rapport.json
```

Chaque cas est chargé dans une campagne, ses exigences sont extraites puis comparées à la
référence. Le script affiche le rappel, la précision, les exigences manquées et celles relevées
en plus. `--keep` garde les campagnes pour les relire à l'écran, `--min-recall 0.9` fait échouer
la commande sous 90 % de rappel.

Pour comparer deux réglages, lancer la mesure, changer le réglage dans `.env` (par exemple
`QA_EXTRACT_PASSES=1`), redémarrer le worker et relancer la mesure.

## Lire le résultat

La comparaison se fait sur les mots : deux exigences correspondent si leurs extraits se
recouvrent ou si leurs énoncés partagent la moitié de leurs mots. Elle classe des réglages, elle
ne juge pas une exigence. Une exigence « en plus » peut être juste et manquer à la référence :
dans ce cas, l'ajouter à `attendu.json`.
