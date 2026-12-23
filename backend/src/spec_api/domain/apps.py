"""Applications du portail et droits d'accès.

Un administrateur accède à tout. Un membre n'accède qu'aux applications qu'un administrateur lui a
ouvertes. Ajouter une application au portail, c'est ajouter son identifiant ici (le même que dans le
registre du frontend) et protéger ses routes avec `require_app`.
"""

from __future__ import annotations

from .errors import InvalidInputError

SPECIFICATIONS = "specifications"
PO = "po"
QA = "qa"

APP_IDS: tuple[str, ...] = (
    SPECIFICATIONS,
    PO,
    QA,
)


def normalize_apps(apps: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Liste sans doublon, dans l'ordre du catalogue. Refuse un identifiant inconnu."""
    unknown = sorted(set(apps) - set(APP_IDS))
    if unknown:
        raise InvalidInputError(f"Application inconnue : {', '.join(unknown)}.")
    return tuple(app for app in APP_IDS if app in apps)
