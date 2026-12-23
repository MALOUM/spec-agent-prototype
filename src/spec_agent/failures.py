"""Cause lisible d'un échec, écrite avec le run pour que l'application puisse l'afficher.

Hatchet garde la trace complète de l'erreur, mais l'application n'en reçoit qu'un identifiant :
la tâche qui échoue note elle-même, en une phrase, ce qui s'est passé et quoi faire.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from . import live
from .config import load_settings
from .storage import Storage, run_prefix

MAX_MESSAGE_CHARS = 600

# Nom de la classe d'exception (ou d'une de ses classes mères) -> phrase et conseil.
_KNOWN: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (
        ("EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError", "ConnectionClosedError"),
        "Le stockage S3 n'a pas répondu.",
        "Vérifiez que le service de stockage tourne, puis relancez le run.",
    ),
    (
        ("ClientError", "NoSuchKey", "NoSuchBucket"),
        "Le stockage S3 a refusé une lecture ou une écriture.",
        "Vérifiez le bucket et ses droits, puis relancez le run.",
    ),
    (
        ("RateLimitError",),
        "Le fournisseur du modèle a refusé la requête : quota ou débit dépassé.",
        "Attendez quelques minutes ou vérifiez le crédit du compte, puis relancez le run.",
    ),
    (
        ("AuthenticationError", "PermissionDeniedError"),
        "Le fournisseur du modèle a refusé la clé d'API.",
        "Vérifiez la clé du modèle dans la configuration, puis relancez le run.",
    ),
    (
        ("APIConnectionError", "Timeout", "APITimeoutError", "ServiceUnavailableError", "InternalServerError"),
        "Le modèle n'a pas répondu.",
        "Vérifiez la passerelle LiteLLM et le fournisseur du modèle, puis relancez le run.",
    ),
    (
        ("ContextWindowExceededError",),
        "Le contexte envoyé au modèle dépasse sa limite.",
        "Activez la carte du dépôt (INDEX_ENABLED) ou réduisez le dépôt analysé.",
    ),
)


def _chain(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


def explain(exc: BaseException) -> dict[str, str]:
    """Phrase lisible, conseil et message brut d'une exception (et de celles qui l'ont causée)."""
    raw = " ".join(str(exc).split())[:MAX_MESSAGE_CHARS] or type(exc).__name__
    for error in _chain(exc):
        names = {cls.__name__ for cls in type(error).__mro__}
        for known, message, hint in _KNOWN:
            if names & set(known):
                return {"message": message, "hint": hint, "detail": raw, "type": type(error).__name__}
        if "RepoError" in names or isinstance(error, FileNotFoundError):
            # Ces messages sont déjà écrits pour l'utilisateur (dépôt introuvable, archive refusée…).
            text = " ".join(str(error).split())[:MAX_MESSAGE_CHARS]
            return {"message": text, "hint": "", "detail": "", "type": type(error).__name__}
    return {"message": raw, "hint": "", "detail": "", "type": type(exc).__name__}


def error_key(run_id: str, scope: str = "") -> str:
    """`error.json` pour le run, `errors/<portée>.json` pour une régénération."""
    prefix = run_prefix(run_id)
    return f"{prefix}/errors/{scope}.json" if scope else f"{prefix}/error.json"


def record(run_id: str, step: str, exc: BaseException, *, section_id: str = "", scope: str = "") -> None:
    """Écrit la cause sur S3. Ne lève jamais : l'erreur d'origine doit rester celle de la tâche."""
    try:
        body = {
            **explain(exc),
            "step": step,
            "section_id": section_id,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    except Exception:
        return
    # Deux copies : Redis d'abord (rapide, et encore là si c'est le stockage qui est tombé), puis S3.
    live.remember_failure(run_id, body, scope)
    try:
        Storage(load_settings()).put_json(error_key(run_id, scope), body)
    except Exception:  # stockage lui-même en panne : la copie Redis et les journaux Hatchet restent
        pass


@contextmanager
def reported(run_id: str, step: str, *, section_id: str = "", scope: str = "") -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        record(run_id, step, exc, section_id=section_id, scope=scope)
        raise
