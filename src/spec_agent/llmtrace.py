"""Un appel au modèle = une génération Langfuse, émise par le worker lui-même.

Le proxy LiteLLM sait journaliser ses appels dans Langfuse, mais il n'y connaît que l'alias
(`spec-writer`) : modèle non reconnu, coût sans détail, pas de lien avec le prompt, un span en
double par appel et un utilisateur par défaut. Le worker, lui, sait tout cela : il ouvre donc la
génération autour de l'appel, sous l'observation en cours (agent, contrôle, index).

- **Modèle** : le vrai modèle derrière l'alias, ramené au nom que Langfuse reconnaît
  (`openrouter/anthropic/claude-sonnet-5.5` devient `claude-sonnet-5-5`). Langfuse calcule alors
  le coût avec son détail : entrée, sortie, lecture et écriture de cache.
- **Prompt** : le dernier prompt géré rendu avant l'appel (`prompts.render`), avec sa version.
- **Entrée** : les messages envoyés ; le bloc de contexte du dépôt, identique d'un appel à
  l'autre et très long, est abrégé.
"""

from __future__ import annotations

import contextvars
import functools
import re
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from typing import Any

import litellm
from langfuse import get_client
from strands.models.litellm import LiteLLMModel

from . import tracing

MAX_BLOCK_CHARS = 12_000
MAX_OUTPUT_CHARS = 60_000

# Dernier prompt géré rendu dans ce contexte : (nom, version). Version `None` : texte du code.
_prompt: contextvars.ContextVar[tuple[str, int | None] | None] = contextvars.ContextVar("spec_agent_prompt", default=None)


def note_prompt(name: str, version: int | None) -> None:
    _prompt.set((name, version))


def model_name(label: str) -> str:
    """Nom du modèle tel que Langfuse le reconnaît : sans fournisseur, version avec des tirets."""
    name = label.strip().split("/")[-1]
    return re.sub(r"(?<=\d)\.(?=\d)", "-", name)


def usage_details(usage: dict) -> dict[str, int]:
    """Consommation au format Langfuse, à partir des compteurs de Strands ou de LiteLLM.

    Les jetons lus ou écrits en cache sont comptés à part : ils n'ont pas le même prix.
    """
    read = int(usage.get("cacheReadInputTokens") or 0)
    write = int(usage.get("cacheWriteInputTokens") or 0)
    total_input = int(usage.get("inputTokens") or 0)
    # Selon le fournisseur, l'entrée inclut ou non les jetons de cache : on ne les compte qu'une fois.
    plain = total_input - read - write if total_input >= read + write else total_input
    details = {"input": plain, "output": int(usage.get("outputTokens") or 0)}
    if read:
        details["cache_read_input_tokens"] = read
    if write:
        details["cache_creation_input_tokens"] = write
    return details


@functools.lru_cache(maxsize=64)
def _prices(label: str) -> dict:
    """Tarifs par jeton connus de LiteLLM pour ce modèle (vide s'il ne le connaît pas)."""
    litellm.suppress_debug_info = True  # pas de bannière « Provider List » pour un modèle inconnu
    for name in (label, model_name(label)):
        try:
            info = litellm.get_model_info(name)
        except Exception:  # noqa: BLE001 - modèle inconnu de la table de prix
            continue
        if info.get("input_cost_per_token") or info.get("output_cost_per_token"):
            return dict(info)
    return {}


def cost_details(label: str, details: dict[str, int], billed: float | None = None) -> dict[str, float]:
    """Coût de l'appel, envoyé avec la génération : il ne dépend pas des tarifs connus de Langfuse.

    Le détail (entrée, sortie, lecture et écriture de cache) vient des tarifs de LiteLLM. Le total
    est le montant facturé quand le fournisseur le renvoie (OpenRouter), sinon la somme du détail.
    Sans l'un ni l'autre, rien n'est envoyé et Langfuse applique ses propres tarifs s'il en a.
    """
    prices = _prices(label)
    cost: dict[str, float] = {}
    if prices:
        input_price = float(prices.get("input_cost_per_token") or 0)
        rates = {
            "input": input_price,
            "output": float(prices.get("output_cost_per_token") or 0),
            "cache_read_input_tokens": float(prices.get("cache_read_input_token_cost") or input_price),
            "cache_creation_input_tokens": float(prices.get("cache_creation_input_token_cost") or input_price),
        }
        cost = {key: details[key] * rate for key, rate in rates.items() if details.get(key)}
        cost["total"] = sum(cost.values())
    if billed is not None:
        cost["total"] = float(billed)
    return cost


def _shorten(text: str) -> str:
    if len(text) <= MAX_BLOCK_CHARS:
        return text
    return f"{text[:MAX_BLOCK_CHARS]}\n[… {len(text) - MAX_BLOCK_CHARS} caractères de plus, non conservés dans la trace]"


def trace_input(messages: list[dict]) -> list[dict]:
    """Messages envoyés au modèle, longs blocs abrégés (le contexte du dépôt revient à chaque appel)."""
    shown = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            content = _shorten(content)
        elif isinstance(content, list):
            content = [
                {**part, "text": _shorten(part["text"])} if isinstance(part, dict) and isinstance(part.get("text"), str) else part
                for part in content
            ]
        shown.append({**message, "content": content})
    return shown


class Generation:
    def __init__(self, span: Any, label: str = "") -> None:
        self._span = span
        self._label = label

    def finish(self, output: Any, usage: dict, billed: float | None = None, **metadata: Any) -> None:
        """`billed` : montant facturé pour l'appel, quand le fournisseur le renvoie."""
        if self._span is None:
            return
        if isinstance(output, str):
            output = output[:MAX_OUTPUT_CHARS]
        details = usage_details(usage)
        self._span.update(
            output=output,
            usage_details=details,
            cost_details=cost_details(self._label, details, billed) or None,
            metadata=metadata or None,
        )


@contextmanager
def generation(
    name: str,
    label: str,
    messages: list[dict],
    parameters: dict | None = None,
    *,
    parent: tuple[str, str] | None = None,
    prompt: tuple[str, int | None] | None = None,
) -> Iterator[Generation]:
    """Ouvre la génération d'un appel au modèle.

    Sans `parent` (trace, observation), elle se range sous l'observation en cours. L'agent passe
    le sien : Strands appelle le modèle depuis ses propres spans, qui ne sont pas exportés.
    """
    if not tracing.enabled():
        yield Generation(None)
        return
    span = get_client().start_observation(
        trace_context={"trace_id": parent[0], "parent_span_id": parent[1]} if parent else None,
        name=name,
        as_type="generation",
        model=model_name(label),
        input=trace_input(messages),
        model_parameters={k: v for k, v in (parameters or {}).items() if isinstance(v, (str, int, float, bool))},
        metadata={"modele_demande": label},
    )
    prompt = prompt or _prompt.get()
    if prompt and prompt[1] is not None:
        # Mêmes attributs que le SDK quand on lui passe un prompt : la génération est liée à sa version.
        span._otel_span.set_attribute("langfuse.observation.prompt.name", prompt[0])  # noqa: SLF001
        span._otel_span.set_attribute("langfuse.observation.prompt.version", prompt[1])  # noqa: SLF001
    try:
        yield Generation(span, label)
    except BaseException as exc:
        span.update(level="ERROR", status_message=str(exc)[:500])
        raise
    finally:
        span.end()


class TracedLiteLLMModel(LiteLLMModel):
    """Modèle Strands dont chaque appel (un tour de la boucle de l'agent) devient une génération."""

    def __init__(self, *, trace_name: str = "agent", trace_label: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._trace_name = trace_name
        self._trace_label = trace_label
        # Le modèle est construit dans l'observation de l'agent : c'est elle le parent des appels.
        self._trace_parent = tracing.current_ids()
        self._trace_prompt = _prompt.get()
        self._billed: float | None = None

    def format_chunk(self, event: dict[str, Any], **kwargs: Any) -> Any:
        if event.get("chunk_type") == "metadata":
            # OpenRouter joint le montant facturé à la consommation : on le garde pour la trace.
            cost = getattr(event.get("data"), "cost", None)
            self._billed = float(cost) if isinstance(cost, (int, float)) else None
        return super().format_chunk(event, **kwargs)

    async def stream(self, messages: Any, tool_specs: Any = None, system_prompt: Any = None, **kwargs: Any) -> AsyncGenerator[Any, None]:
        if not tracing.enabled():
            async for event in super().stream(messages, tool_specs, system_prompt, **kwargs):
                yield event
            return
        request = self.format_request(
            messages, tool_specs, system_prompt, kwargs.get("tool_choice"), system_prompt_content=kwargs.get("system_prompt_content")
        )
        text: list[str] = []
        tools: list[dict] = []
        usage: dict = {}
        stop = ""
        with generation(
            self._trace_name, self._trace_label or self.get_config()["model_id"], request.get("messages", []), self.get_config().get("params"),
            parent=self._trace_parent, prompt=self._trace_prompt,
        ) as observed:
            self._billed = None
            async for event in super().stream(messages, tool_specs, system_prompt, **kwargs):
                if "contentBlockDelta" in event:
                    delta = event["contentBlockDelta"].get("delta", {})
                    if "text" in delta:
                        text.append(delta["text"])
                    elif "toolUse" in delta and tools:
                        tools[-1]["input"] += delta["toolUse"].get("input", "")
                elif "contentBlockStart" in event:
                    started = event["contentBlockStart"].get("start", {}).get("toolUse")
                    if started:
                        tools.append({"name": started.get("name", ""), "input": ""})
                elif "messageStop" in event:
                    stop = str(event["messageStop"].get("stopReason", ""))
                elif "metadata" in event:
                    usage = dict(event["metadata"].get("usage") or {})
                yield event
            output: Any = "".join(text)
            if tools:
                output = {"text": output, "tool_calls": tools}
            observed.finish(output, usage, self._billed, stop_reason=stop, tools=len(tool_specs or []))
