"""Fil d'activité en direct d'un run : ce que l'agent écrit et fait, au moment où il le fait.

Le worker pousse de petits événements JSON dans un flux Redis par run (`XADD`). L'API les relit
(`XREAD`) et les sert au navigateur, qui affiche le texte de chaque section pendant qu'il
s'écrit et les actions de l'agent (fichier lu, recherche, contrôle, correction).

Événements (`kind`) :
- `scope_start` / `scope_end` : début et fin d'un fil (une section, la préparation, la relecture) ;
- `text` : fragment de texte écrit par le modèle ;
- `tool_start` / `tool_end` : appel d'un outil de lecture du dépôt ;
- `status` : étape intermédiaire décrite en une phrase ;
- `reset` : run relancé, l'écran oublie les fils en échec ou interrompus de la tentative précédente.

`scope` range l'événement : identifiant de la section pendant sa rédaction, `prep` avant,
`review` pendant la relecture. Ce module ne doit jamais faire échouer une tâche : sans Redis
(`EVENTS_REDIS_URL` vide) ou en cas de panne, les appels ne font rien.
"""

from __future__ import annotations

import contextvars
import functools
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from . import runctx

log = logging.getLogger(__name__)

R = TypeVar("R")

STREAM_MAX_EVENTS = 20_000
STREAM_TTL_S = 7 * 24 * 3600
TEXT_FLUSH_CHARS = 160
TEXT_FLUSH_S = 0.25
INPUT_MAX_CHARS = 300

PREP = "prep"
REVIEW = "review"
_REVIEW_STEPS = {"relecture", "correction"}
_SECTION_STEPS = {"rédaction", "régénération"}

_client: Any = None
_client_url: str | None = None
_lock = threading.Lock()
_warned = False


def stream_key(run_id: str) -> str:
    return f"spec-agent:run:{run_id}:events"


def failure_key(run_id: str, scope: str = "") -> str:
    return f"spec-agent:run:{run_id}:error:{scope}" if scope else f"spec-agent:run:{run_id}:error"


def remember_failure(run_id: str, body: dict, scope: str = "") -> None:
    """Copie de la cause d'un échec : elle reste lisible quand c'est le stockage S3 qui est en panne."""
    try:
        client = _redis()
        if client is not None:
            client.set(failure_key(run_id, scope), json.dumps(body, ensure_ascii=False), ex=STREAM_TTL_S)
    except Exception:  # jamais d'erreur ici : la tâche échoue déjà pour une autre raison
        pass


def configure(url: str, client: Any = None) -> None:
    """Fixe le Redis utilisé (ou un client déjà construit, pour les tests). URL vide : fil coupé."""
    global _client, _client_url, _warned
    with _lock:
        _client_url = url
        _client = client
        _warned = False


def _redis() -> Any:
    global _client, _client_url
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:
            return _client
        if _client_url is None:
            from .config import load_settings

            _client_url = load_settings().events_redis_url
        if not _client_url:
            return None
        import redis

        _client = redis.Redis.from_url(
            _client_url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True
        )
        return _client


_scope: contextvars.ContextVar[str] = contextvars.ContextVar("spec_agent_scope", default="")


@contextmanager
def scope(name: str) -> Iterator[None]:
    """Range les événements de la tâche dans un fil nommé (un tour de chat, par exemple).

    Un agent rédacteur lancé à l'intérieur garde le fil de sa section.
    """
    token = _scope.set(name)
    try:
        yield
    finally:
        _scope.reset(token)


def scope_of(context: runctx.RunContext) -> str:
    if context.step in _SECTION_STEPS and context.section_id:
        return context.section_id
    if _scope.get():
        return _scope.get()
    if context.step in _REVIEW_STEPS:
        return REVIEW
    return PREP


def emit(kind: str, *, run_id: str = "", scope: str = "", **fields: Any) -> None:
    """Publie un événement dans le fil du run en cours (celui du contexte, sauf `run_id` explicite)."""
    global _warned
    context = runctx.current()
    run_id = run_id or context.run_id
    if not run_id:
        return
    try:
        client = _redis()
        if client is None:
            return
        event = {"kind": kind, "scope": scope or scope_of(context), "ts": round(time.time(), 3)}
        if context.section_id and "section" not in fields:
            event["section"] = context.section_id
        if context.step:
            event["step"] = context.step
        event.update({key: value for key, value in fields.items() if value is not None})
        key = stream_key(run_id)
        pipe = client.pipeline()
        pipe.xadd(key, {"e": json.dumps(event, ensure_ascii=False)}, maxlen=STREAM_MAX_EVENTS, approximate=True)
        pipe.expire(key, STREAM_TTL_S)
        pipe.execute()
    except Exception as exc:  # noqa: BLE001 - le suivi en direct est un confort : jamais d'échec de tâche
        if not _warned:
            _warned = True
            log.warning("Fil d'activité indisponible (%s) : le run continue sans suivi en direct.", exc)


def status(message: str, **fields: Any) -> None:
    emit("status", message=message, **fields)


class TextStream:
    """Regroupe les fragments du modèle : un événement toutes les ~250 ms plutôt qu'un par token.

    S'utilise comme `callback_handler` d'un agent Strands.
    """

    def __init__(self) -> None:
        self._buffer: list[str] = []
        self._size = 0
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def __call__(self, **event: Any) -> None:
        data = event.get("data")
        if isinstance(data, str) and data:
            self.write(data)

    def write(self, text: str) -> None:
        with self._lock:
            self._buffer.append(text)
            self._size += len(text)
            due = self._size >= TEXT_FLUSH_CHARS or time.monotonic() - self._last >= TEXT_FLUSH_S
        if due:
            self.flush()

    def flush(self) -> None:
        with self._lock:
            text, self._buffer, self._size = "".join(self._buffer), [], 0
            self._last = time.monotonic()
        if text:
            emit("text", text=text)


_text_stream: contextvars.ContextVar[TextStream | None] = contextvars.ContextVar("spec_agent_text", default=None)


def text_stream() -> TextStream:
    """Ouvre le flux de texte de la tâche en cours ; les outils le vident avant de s'annoncer."""
    stream = TextStream()
    _text_stream.set(stream)
    return stream


def _short(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= INPUT_MAX_CHARS else value[:INPUT_MAX_CHARS] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_short(item) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key): _short(item) for key, item in list(value.items())[:20]}
    return str(value)[:INPUT_MAX_CHARS]


def tool_events(func: Callable[..., R]) -> Callable[..., R]:
    """Annonce l'appel d'un outil et son issue. Le contenu lu n'est pas publié, seulement sa taille."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> R:
        stream = _text_stream.get()
        if stream is not None:
            stream.flush()  # le texte déjà écrit doit apparaître avant l'action
        call_id = f"{time.time_ns():x}"
        emit("tool_start", id=call_id, name=func.__name__, input=_short(kwargs))
        started = time.monotonic()
        try:
            result = func(*args, **kwargs)
        except Exception as exc:
            emit("tool_end", id=call_id, ok=False, summary=str(exc)[:200])
            raise
        text = result if isinstance(result, str) else ""
        failed = text.startswith("Erreur")
        emit(
            "tool_end",
            id=call_id,
            ok=not failed,
            summary=text[:200] if failed else f"{text.count(chr(10)) + 1 if text else 0} lignes",
            ms=round((time.monotonic() - started) * 1000),
        )
        return result

    return wrapper
