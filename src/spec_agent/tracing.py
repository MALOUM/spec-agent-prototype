"""Tracing du worker avec le SDK Langfuse (OpenTelemetry).

- Les fonctions du code portent le décorateur `@observe` de Langfuse : agent de rédaction,
  outils, relecture, index. Chacune devient une observation imbriquée dans celle de son appelant.
- `task` ouvre l'observation racine d'une tâche Hatchet et la range dans la trace du run :
  toutes les tâches d'un même run (ingest, plan, index, sections, relecture, assemblage)
  partagent **une seule trace**, dont l'identifiant est dérivé du `run_id`.
- Les appels au modèle sont journalisés par le proxy LiteLLM, qui connaît le coût réel. Ils
  sont rattachés à l'observation en cours grâce aux identifiants rendus par `current_ids`.
- `TRACE_STRANDS_SPANS=true` ajoute les spans OpenTelemetry natifs de Strands (un par tour de
  boucle de l'agent). Ils répètent alors les outils et les appels au modèle.

Le SDK lit `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY` et `LANGFUSE_SECRET_KEY`. Sans ces variables
le tracing est coupé et tous ces appels ne font rien. Si `OTEL_EXPORTER_OTLP_ENDPOINT` est
défini, les mêmes spans sont aussi envoyés à ce collecteur OpenTelemetry.

Aucune entrée ni sortie n'est capturée automatiquement : les fonctions reçoivent la
configuration (clés) et de gros volumes de code. Chaque observation choisit ce qu'elle expose.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, TypeVar

from langfuse import Langfuse, get_client, is_langfuse_span, observe, propagate_attributes
from opentelemetry import context as otel_context
from opentelemetry.sdk.trace.id_generator import IdGenerator

from .config import Settings

__all__ = ["observe", "setup", "enabled", "task", "run_root", "annotate", "current_ids", "carry_context", "bound", "flush"]

log = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")

_enabled = False
_ready = False


def setup(settings: Settings) -> bool:
    """Initialise le client Langfuse du processus. Rend vrai si les traces sont envoyées."""
    global _enabled, _ready
    _ready = True
    configured = bool(settings.langfuse_host and settings.langfuse_public_key and settings.langfuse_secret_key)
    wanted = configured and os.environ.get("LANGFUSE_TRACING_ENABLED", "true").lower() != "false"
    if not wanted:
        # Client inerte : `@observe` reste sans effet et sans avertissement.
        Langfuse(public_key="desactive", secret_key="desactive", tracing_enabled=False)  # noqa: S106
        _enabled = False
        return False
    client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_host,
        environment=os.environ.get("LANGFUSE_TRACING_ENVIRONMENT") or None,
        # Strands émet ses propres spans OpenTelemetry (boucle de l'agent, appels au modèle,
        # outils). Ils doubleraient les outils tracés par @observe et les générations
        # journalisées par le proxy LiteLLM : par défaut seuls les spans de ce code partent.
        should_export_span=None if settings.trace_strands_spans else is_langfuse_span,
    )
    _add_otlp_exporter()
    _enabled = True
    try:
        if not client.auth_check():
            log.warning("Langfuse refuse les clés fournies : les traces ne seront pas enregistrées.")
    except Exception as exc:  # Langfuse pas encore prêt : l'export réessaiera
        log.warning("Langfuse injoignable au démarrage (%s) : les traces seront envoyées dès son retour.", exc)
    return True


def _add_otlp_exporter() -> None:
    """Double les spans vers un collecteur OpenTelemetry quelconque, s'il est configuré."""
    if not (os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")):
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))


def enabled() -> bool:
    return _enabled


def run_trace_id(key: str) -> str:
    """Identifiant de trace stable pour une clé : les tâches d'un run retombent sur la même trace."""
    return Langfuse.create_trace_id(seed=key)


def root_span_id(run_id: str) -> str:
    """Identifiant de l'observation racine d'un run : toutes ses tâches s'y rattachent."""
    return hashlib.sha256(f"{run_id}:racine".encode()).hexdigest()[:16]


def _run_started(run_id: str) -> int | None:
    """Début du run en nanosecondes, lu dans son identifiant (`AAAAMMJJ-HHMMSS-…`, UTC)."""
    try:
        started = datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    return int(started.timestamp() * 1_000_000_000)


class _FixedIds(IdGenerator):
    def __init__(self, trace_id: str, span_id: str) -> None:
        self._trace_id, self._span_id = int(trace_id, 16), int(span_id, 16)

    def generate_trace_id(self) -> int:
        return self._trace_id

    def generate_span_id(self) -> int:
        return self._span_id


_root_lock = threading.Lock()


def run_root(run_id: str, *, user: str = "", output: Any = None, failed: bool = False) -> None:
    """Émet l'observation racine du run, sous laquelle se rangent toutes ses étapes.

    Les étapes tournent dans des tâches Hatchet distinctes : aucune ne peut garder la racine
    ouverte. Son identifiant est donc dérivé du `run_id`, les étapes s'y rattachent d'avance, et
    elle est émise une seule fois, quand le run se termine (assemblage, ou tâche d'échec), avec
    la durée complète et le bilan.
    """
    if not _ready:
        from .config import load_settings

        setup(load_settings())
    if not _enabled:
        return
    try:
        tracer = get_client()._otel_tracer  # noqa: SLF001 - le SDK ne permet pas de choisir l'identifiant
        attributes: dict[str, Any] = {
            "langfuse.observation.type": "chain",
            "langfuse.trace.name": f"spec {run_id}",
            "langfuse.trace.tags": ["spec-agent"],
            "session.id": run_id,
        }
        if user:
            attributes["user.id"] = user
        if output is not None:
            attributes["langfuse.observation.output"] = json.dumps(output, ensure_ascii=False, default=str)
        if failed:
            attributes["langfuse.observation.level"] = "ERROR"
            attributes["langfuse.observation.status_message"] = "Le run a échoué."
        with _root_lock:
            previous = tracer.id_generator
            tracer.id_generator = _FixedIds(run_trace_id(run_id), root_span_id(run_id))
            try:
                span = tracer.start_span(
                    f"spec {run_id}", context=otel_context.Context(), start_time=_run_started(run_id), attributes=attributes
                )
            finally:
                tracer.id_generator = previous
        span.end()
        flush()
    except Exception as exc:  # l'observabilité ne doit jamais faire échouer une tâche
        log.warning("Racine de trace non émise : %s", exc)


@contextmanager
def task(
    run_id: str,
    step: str,
    *,
    trace_key: str = "",
    trace_name: str = "",
    section_id: str = "",
    input: Any = None,
    metadata: dict[str, str] | None = None,
    user: str = "",
) -> Iterator[None]:
    """Observation racine d'une tâche Hatchet, dans la trace et la session du run.

    `trace_key` sépare une régénération (sa propre trace) du run d'origine ; par défaut la
    trace est celle du run.
    """
    if not _ready:
        # Première tâche du processus (Hatchet peut exécuter les tâches hors du processus lanceur).
        from .config import load_settings

        setup(load_settings())
    if not _enabled:
        yield
        return
    client = get_client()
    name = step + (f" · {section_id}" if section_id else "")
    attributes = {"run_id": run_id, "etape": step}
    if section_id:
        attributes["section"] = section_id
    attributes.update(metadata or {})
    try:
        with (
            client.start_as_current_observation(
                # Les étapes du run se rangent sous sa racine ; une régénération ou un tour de chat
                # a sa propre trace, dont la tâche est la racine.
                trace_context={"trace_id": run_trace_id(trace_key or run_id)}
                if trace_key
                else {"trace_id": run_trace_id(run_id), "parent_span_id": root_span_id(run_id)},
                name=name,
                as_type="chain",
                input=input,
            ),
            propagate_attributes(
                session_id=run_id,
                user_id=user or None,
                trace_name=trace_name or f"spec {run_id}",
                tags=["spec-agent"],
                metadata=attributes,
            ),
        ):
            yield
    finally:
        flush()


def annotate(**fields: Any) -> None:
    """Complète l'observation en cours (`input`, `output`, `metadata`, `level`, `status_message`)."""
    if _enabled:
        get_client().update_current_span(**fields)


def current_ids() -> tuple[str, str] | None:
    """(trace, observation) en cours, pour y rattacher un appel journalisé par le proxy LiteLLM."""
    if not _enabled:
        return None
    client = get_client()
    trace_id = client.get_current_trace_id()
    observation_id = client.get_current_observation_id()
    if not trace_id or not observation_id:
        return None
    return trace_id, observation_id


def carry_context(func: Callable[[T], R]) -> Callable[[T], R]:
    """Transmet le contexte OpenTelemetry de l'appelant à un fil de pool (il n'en hérite pas)."""
    captured = otel_context.get_current()

    def wrapper(item: T) -> R:
        token = otel_context.attach(captured)
        try:
            return func(item)
        finally:
            otel_context.detach(token)

    return wrapper


def bound(func: Callable[..., R]) -> Callable[..., R]:
    """Rattache les appels de `func` à l'observation en cours au moment de la décoration.

    Sert aux outils de l'agent : Strands les exécute sous ses propres spans, qui ne sont pas
    exportés par défaut. Sans cela l'outil perdrait son parent dans la trace.
    """
    captured = otel_context.get_current()

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> R:
        token = otel_context.attach(captured)
        try:
            return func(*args, **kwargs)
        finally:
            otel_context.detach(token)

    return wrapper


def flush() -> None:
    if _enabled:
        try:
            get_client().flush()
        except Exception as exc:  # l'observabilité ne doit jamais faire échouer une tâche
            log.warning("Envoi des traces impossible : %s", exc)
