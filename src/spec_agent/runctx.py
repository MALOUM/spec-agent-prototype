"""Contexte d'exécution d'une tâche : à quel run et à quelle étape appartient un appel au modèle.

Il sert à deux choses : étiqueter les appels pour l'observabilité (Langfuse, via le proxy LiteLLM)
et figer les prompts d'un run. Il est porté par une variable de contexte, que `carry` transmet
aux fils d'exécution des pools.
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class RunContext:
    run_id: str = ""
    step: str = ""
    section_id: str = ""
    repo: str = ""
    trace_id: str = ""
    # Prompts figés pour le run : nom -> {"text": ..., "version": ...}. Vide : version courante.
    prompts: dict = field(default_factory=dict)


_current: contextvars.ContextVar[RunContext] = contextvars.ContextVar("spec_agent_run", default=RunContext())


def current() -> RunContext:
    return _current.get()


@contextmanager
def bind(
    run_id: str, step: str, section_id: str = "", repo: str = "", prompts: dict | None = None
) -> Iterator[RunContext]:
    """Ouvre le contexte d'une tâche. Tous ses appels au modèle partagent une même trace."""
    suffix = f"-{section_id}" if section_id else ""
    context = RunContext(
        run_id=run_id,
        step=step,
        section_id=section_id,
        repo=repo,
        trace_id=f"{run_id}-{step}{suffix}-{uuid.uuid4().hex[:8]}",
        prompts=prompts or {},
    )
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


@contextmanager
def sub_step(step: str, section_id: str = "") -> Iterator[RunContext]:
    """Même run, autre étape ou autre section : une trace distincte (correction d'une section, etc.)."""
    parent = current()
    suffix = f"-{section_id}" if section_id else ""
    context = replace(
        parent,
        step=step,
        section_id=section_id,
        trace_id=f"{parent.run_id}-{step}{suffix}-{uuid.uuid4().hex[:8]}" if parent.run_id else "",
    )
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def carry(func: Callable[[T], R]) -> Callable[[T], R]:
    """Rend `func` utilisable dans un pool de fils : elle y retrouve le contexte de l'appelant,
    y compris l'observation de tracing en cours."""
    from . import tracing

    context = current()

    def wrapper(item: T) -> R:
        token = _current.set(context)
        try:
            return func(item)
        finally:
            _current.reset(token)

    return tracing.carry_context(wrapper)


def llm_headers() -> dict:
    """En-tête W3C `traceparent` : le proxy LiteLLM journalise l'appel sous l'observation en cours.

    C'est le seul rattachement que Langfuse 4 honore pour un appel envoyé par OpenTelemetry.
    """
    from . import tracing

    ids = tracing.current_ids() if current().run_id else None
    return {"traceparent": f"00-{ids[0]}-{ids[1]}-01"} if ids else {}


def llm_metadata(generation: str) -> dict:
    """Champs lus par le proxy LiteLLM pour ranger l'appel dans Langfuse.

    Session = le run ; trace = la tâche (une section, la relecture, l'index) ; génération = l'appel.
    """
    context = current()
    if not context.run_id:
        return {}
    name = context.step + (f" · {context.section_id}" if context.section_id else "")
    versions = {
        prompt_name: item.get("version")
        for prompt_name, item in context.prompts.items()
        if item.get("version") is not None
    }
    from . import tracing

    ids = tracing.current_ids()
    if ids:
        # Tracing actif dans le code : l'appel devient une génération sous l'observation en
        # cours, dans la trace du run. Le rattachement passe par l'en-tête `traceparent`
        # (voir `llm_headers`) ; le proxy ne touche pas aux champs de la trace.
        return {
            "session_id": context.run_id,
            "generation_name": generation,
            "tags": ["spec-agent", context.step],
        }
    return {
        "session_id": context.run_id,
        "trace_id": context.trace_id,
        "trace_name": name,
        "generation_name": generation,
        "tags": ["spec-agent", context.step],
        "trace_metadata": {
            "run_id": context.run_id,
            "repo": context.repo,
            "section": context.section_id,
            "prompt_versions": versions,
        },
    }
