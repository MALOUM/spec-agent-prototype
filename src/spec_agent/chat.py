"""Chat d'affinage : un agent orchestrateur discute avec le relecteur et fait évoluer la spec.

L'orchestrateur ne reçoit pas le dépôt dans son contexte : il cherche (grep, lecture de fichiers)
avec les mêmes outils que le rédacteur, lit la spécification, puis la modifie, soit par un
remplacement ciblé, soit en confiant la réécriture d'une section à l'agent rédacteur.

La conversation est conservée sur S3 (`runs/<id>/chat/history.json`) ; le texte et les actions
du tour en cours partent dans le fil d'activité du run, sous le fil `chat:<tour>`.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from strands import Agent, tool

from . import agent as agent_mod
from . import live, pipeline, prompts, runctx, tracing
from .config import Settings
from .repo import RepoExplorer
from .storage import Storage, run_prefix
from .tracing import observe

STEP = "chat"
# Tours précédents rejoués à l'agent, et taille maximale d'une réponse passée.
HISTORY_TURNS = 12
HISTORY_CHARS = 6000
READ_MAX_CHARS = 60_000
MAX_SECTION_CHANGES = 8

CONTEXT = """Dépôt analysé : {repo} (commit {commit}), {file_count} fichiers.
Arborescence de premier niveau :
```
{tree}
```

Sections de la spécification (identifiant, titre, version actuelle) :
{outline}"""


def history_key(run_id: str) -> str:
    return f"{run_prefix(run_id)}/chat/history.json"


def scope_name(turn_id: str) -> str:
    return f"chat:{turn_id}"


def load_history(storage: Storage, run_id: str) -> list[dict]:
    key = history_key(run_id)
    if not storage.exists(key):
        return []
    return list(storage.get_json(key).get("messages", []))


def _save(storage: Storage, run_id: str, messages: list[dict]) -> None:
    storage.put_json(history_key(run_id), {"run_id": run_id, "messages": messages})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def replay(messages: list[dict]) -> list[dict]:
    """Tours terminés, au format attendu par Strands : alternance stricte relecteur / agent."""
    answers = {m["turn_id"]: m for m in messages if m["role"] == "assistant" and m.get("text", "").strip()}
    pairs = [(m, answers[m["turn_id"]]) for m in messages if m["role"] == "user" and m["turn_id"] in answers]
    replayed: list[dict] = []
    for question, answer in pairs[-HISTORY_TURNS:]:
        text = answer["text"][:HISTORY_CHARS]
        changed = answer.get("changed_sections") or []
        if changed:
            text += "\n\n(Sections modifiées lors de ce tour : " + ", ".join(c["id"] for c in changed) + ")"
        asked = request_text(question.get("text", ""), question.get("comments") or [], {})
        replayed.append({"role": "user", "content": [{"text": asked}]})
        replayed.append({"role": "assistant", "content": [{"text": text}]})
    return replayed


class SpecTools:
    """Outils de lecture et de modification de la spécification d'un run."""

    def __init__(self, settings: Settings, storage: Storage, run_id: str, plan_data: dict, request: str) -> None:
        self._settings = settings
        self._storage = storage
        self._run_id = run_id
        self._sections = {s["id"]: s for s in plan_data["sections"]}
        self._request = request
        self.changed: dict[str, dict] = {}

    def _key(self, section_id: str) -> str:
        return f"{run_prefix(self._run_id)}/sections/{section_id}.md"

    def _known(self, section_id: str) -> str | None:
        section_id = str(section_id).strip()
        if section_id in self._sections:
            return None
        return f"Erreur : section inconnue « {section_id} ». Identifiants valides : {', '.join(self._sections)}."

    def _record(self, section_id: str, meta: dict, how: str) -> str:
        self.changed[section_id] = {
            "id": section_id,
            "title": self._sections[section_id]["title"],
            "version": meta["version"],
            "how": how,
        }
        checks = meta["checks"]
        invalid = len(checks["invalid_citations"])
        return (
            f"Section « {self._sections[section_id]['title']} » enregistrée en version {meta['version']} : "
            f"{checks['citations']} citations" + (f", dont {invalid} invalides : {checks['invalid_citations']}" if invalid else "")
            + (f", Mermaid : {checks['mermaid_issues']}" if checks.get("mermaid_issues") else "")
            + "."
        )

    def _budget(self, section_id: str) -> str | None:
        if section_id not in self.changed and len(self.changed) >= MAX_SECTION_CHANGES:
            return f"Erreur : {MAX_SECTION_CHANGES} sections déjà modifiées dans ce tour. Résume et propose la suite."
        return None

    def build(self) -> list:
        @tool
        @tracing.bound
        @live.tool_events
        @observe(as_type="tool", capture_output=False)
        def read_sections(section_ids: list[str]) -> str:
            """Renvoie le texte Markdown actuel de sections de la spécification.

            Args:
                section_ids: Identifiants des sections à lire (liste vide : toutes les sections).
            """
            wanted = [str(s).strip() for s in section_ids] or list(self._sections)
            parts, size = [], 0
            for section_id in wanted:
                error = self._known(section_id)
                if error:
                    parts.append(error)
                    continue
                body = self._storage.get_text(self._key(section_id))
                if size + len(body) > READ_MAX_CHARS:
                    parts.append(f'<section id="{section_id}">(non renvoyée : trop de texte, relis-la seule)</section>')
                    continue
                size += len(body)
                title = self._sections[section_id]["title"]
                parts.append(f'<section id="{section_id}" titre="{title}">\n{body}\n</section>')
            return "\n\n".join(parts)

        @tool
        @tracing.bound
        @live.tool_events
        @observe(as_type="tool", capture_output=False)
        def search_spec(pattern: str) -> str:
            """Cherche une expression régulière (insensible à la casse) dans toutes les sections de la spécification.

            Args:
                pattern: Expression régulière Python.
            """
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                return f"Erreur : expression invalide ({exc})."
            hits: list[str] = []
            for section_id in self._sections:
                for number, line in enumerate(self._storage.get_text(self._key(section_id)).splitlines(), 1):
                    if regex.search(line):
                        hits.append(f"{section_id}:{number}: {line.strip()[:240]}")
                        if len(hits) >= 80:
                            return "\n".join(hits) + "\n(résultats tronqués à 80 lignes)"
            return "\n".join(hits) or "Aucune occurrence dans la spécification."

        @tool
        @tracing.bound
        @live.tool_events
        @observe(as_type="tool", capture_output=False)
        def edit_section(section_id: str, old_text: str, new_text: str) -> str:
            """Remplace un passage précis d'une section par un autre (correction ponctuelle).

            Args:
                section_id: Identifiant de la section.
                old_text: Passage actuel, recopié à l'identique, présent une seule fois dans la section.
                new_text: Texte qui le remplace.
            """
            section_id = str(section_id).strip()
            error = self._known(section_id) or self._budget(section_id)
            if error:
                return error
            try:
                meta = pipeline.patch_section(
                    self._settings, self._storage, self._run_id, section_id, old_text, new_text, note=self._request
                )
            except (KeyError, ValueError) as exc:
                return f"Erreur : {exc}"
            return self._record(section_id, meta, "edit")

        @tool
        @tracing.bound
        @live.tool_events
        @observe(as_type="tool", capture_output=False)
        def rewrite_section(section_id: str, instructions: str) -> str:
            """Fait réécrire une section entière par l'agent rédacteur, qui repart de la version actuelle.

            Args:
                section_id: Identifiant de la section.
                instructions: Consignes précises pour le rédacteur : ce qu'il faut ajouter, corriger ou
                    restructurer, et les fichiers ou lignes du dépôt à consulter.
            """
            section_id = str(section_id).strip()
            error = self._known(section_id) or self._budget(section_id)
            if error:
                return error
            if not str(instructions).strip():
                return "Erreur : des consignes sont nécessaires."
            try:
                meta = pipeline.write_section(self._settings, self._storage, self._run_id, section_id, str(instructions))
            except Exception as exc:  # noqa: BLE001 - l'échec est rendu à l'orchestrateur, qui l'explique
                return f"Erreur : la réécriture a échoué ({str(exc)[:300]})."
            return self._record(section_id, meta, "rewrite")

        return [read_sections, search_spec, edit_section, rewrite_section]


def _actions(messages: list[dict]) -> list[dict]:
    """Appels d'outils du tour, relus dans la conversation de l'agent (pour l'historique affiché)."""
    results: dict[str, bool] = {}
    for message in messages:
        for block in message.get("content", []):
            result = block.get("toolResult")
            if result:
                text = "".join(part.get("text", "") for part in result.get("content", []) if isinstance(part, dict))
                results[result.get("toolUseId", "")] = result.get("status") != "error" and not text.startswith("Erreur")
    actions: list[dict] = []
    for message in messages:
        for block in message.get("content", []):
            use = block.get("toolUse")
            if use:
                actions.append(
                    {
                        "name": use.get("name", ""),
                        "input": live._short(use.get("input") or {}),
                        "ok": results.get(use.get("toolUseId", ""), True),
                    }
                )
    return actions


def _outline(storage: Storage, run_id: str, plan_data: dict) -> str:
    lines = []
    for section in plan_data["sections"]:
        meta_key = f"{run_prefix(run_id)}/sections/{section['id']}.json"
        version = storage.get_json(meta_key).get("version", 1) if storage.exists(meta_key) else 0
        lines.append(f"- `{section['id']}` : {section['title']} (v{version})" if version else f"- `{section['id']}` : {section['title']} (non rédigée)")
    return "\n".join(lines)


@observe(name="agent orchestrateur", as_type="agent", capture_input=False, capture_output=False)
def answer(
    settings: Settings,
    storage: Storage,
    explorer: RepoExplorer,
    *,
    run_id: str,
    plan_data: dict,
    message: str,
    previous: list[dict],
) -> tuple[str, list[dict], list[dict], dict]:
    """Un tour de conversation : texte de la réponse, actions, sections modifiées, consommation."""
    source = plan_data["source"]
    overview = plan_data["overview"]
    spec_tools = SpecTools(settings, storage, run_id, plan_data, message)
    stream = live.text_stream()
    system_prompt: Any = [
        {"text": prompts.render(prompts.CHAT_ORCHESTRATOR, language=plan_data["language"])},
        {
            "text": CONTEXT.format(
                repo=source["repo"],
                commit=source.get("commit_sha", "")[:12] or "inconnu",
                file_count=overview.get("file_count", "?"),
                tree=overview.get("tree", ""),
                outline=_outline(storage, run_id, plan_data),
            )
        },
    ]
    history = replay(previous)
    replayed = len(history)  # Strands complète cette liste en place : on note où commence le tour
    agent = Agent(
        model=agent_mod.build_model(settings, "chat"),
        tools=agent_mod.build_tools(explorer) + spec_tools.build(),
        system_prompt=system_prompt,
        messages=history,
        callback_handler=stream,
    )
    tracing.annotate(input={"message": message}, metadata={"previous_turns": str(replayed // 2)})
    try:
        text, _ = agent_mod.run_with_continuation(agent, message)
    finally:
        stream.flush()
    usage, tool_calls = agent_mod.agent_usage(agent)
    changed = list(spec_tools.changed.values())
    tracing.annotate(output=text, metadata={"tool_calls": str(tool_calls), "sections_modifiees": str(len(changed))})
    return text.strip(), _actions(agent.messages[replayed:]), changed, usage


def request_text(message: str, comments: list[dict], titles: dict[str, str]) -> str:
    """Ce que l'agent reçoit : le message, puis chaque passage surligné avec son commentaire.

    Le passage vient du texte affiché, pas du Markdown : l'agent doit le retrouver dans la section
    (le contexte avant et après lève l'ambiguïté quand le passage revient plusieurs fois).
    """
    if not comments:
        return message
    parts = [message] if message else []
    parts.append(
        "Le relecteur a surligné des passages de la spécification et les a commentés. Pour chacun : "
        "lis la section avec `read_sections`, retrouve le passage (il est copié depuis le rendu, la mise en forme "
        "Markdown peut différer), vérifie dans le code si besoin, puis corrige avec `edit_section` en ne touchant "
        "qu'à ce passage et à ce que le commentaire demande. Ne réécris la section entière que si le commentaire "
        "le réclame."
    )
    for number, item in enumerate(comments, 1):
        section_id = item.get("section_id", "")
        lines = [f"<commentaire n=\"{number}\" section=\"{section_id}\" titre=\"{titles.get(section_id, section_id)}\">"]
        if item.get("prefix"):
            lines.append(f"<avant>{item['prefix']}</avant>")
        lines.append(f"<passage>{item.get('quote', '')}</passage>")
        if item.get("suffix"):
            lines.append(f"<apres>{item['suffix']}</apres>")
        lines.append(f"<demande>{item.get('comment', '')}</demande>")
        lines.append("</commentaire>")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def run_turn(
    settings: Settings,
    storage: Storage,
    run_id: str,
    turn_id: str,
    message: str,
    author: str = "",
    comments: list[dict] | None = None,
) -> dict:
    """Exécute un tour de chat et l'ajoute à l'historique. Rejouer un tour déjà répondu ne refait rien."""
    messages = load_history(storage, run_id)
    done = next((m for m in messages if m["role"] == "assistant" and m["turn_id"] == turn_id), None)
    if done:
        return done
    if not any(m["role"] == "user" and m["turn_id"] == turn_id for m in messages):
        messages.append({"id": f"{turn_id}-u", "turn_id": turn_id, "role": "user", "text": message, "author": author, "at": _now()})
        if comments:
            messages[-1]["comments"] = comments
        _save(storage, run_id, messages)
    previous = [m for m in messages if m["turn_id"] != turn_id]

    plan_data = storage.get_json(f"{run_prefix(run_id)}/plan.json")
    source = plan_data["source"]
    request = request_text(message, comments or [], {s["id"]: s["title"] for s in plan_data.get("sections", [])})
    explorer = pipeline.local_repo(settings, storage, run_id, source["zip_key"])
    pinned = prompts.store(settings).resolve_all()
    reply: dict = {"id": f"{turn_id}-a", "turn_id": turn_id, "role": "assistant", "model": settings.llm_model_label}
    with runctx.bind(run_id, STEP, "", source["repo"], pinned), live.scope(scope_name(turn_id)):
        live.emit("scope_start", title="Agent orchestrateur", turn=turn_id)
        try:
            text, actions, changed, usage = answer(
                settings, storage, explorer, run_id=run_id, plan_data=plan_data, message=request, previous=previous
            )
            if changed:
                live.status("Assemblage de la spécification…", state="running", key="assemble")
                pipeline.assemble(settings, storage, run_id)
                live.status("Spécification mise à jour", state="done", key="assemble")
            reply.update({"text": text, "actions": actions, "changed_sections": changed, "usage": usage, "status": "done"})
        except Exception as exc:  # noqa: BLE001 - l'échec est consigné dans la conversation
            reply.update({"text": "", "actions": [], "changed_sections": [], "status": "failed", "error": str(exc)[:500]})
        reply["at"] = _now()
        messages.append(reply)
        _save(storage, run_id, messages)
        live.emit(
            "scope_end",
            ok=reply["status"] == "done",
            message=reply.get("error"),
            turn=turn_id,
            changed=[c["id"] for c in reply["changed_sections"]],
        )
    return reply
