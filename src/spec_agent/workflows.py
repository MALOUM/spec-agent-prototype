"""Workflows Hatchet : découpage du travail, parallélisme et reprises.

- `generate-spec` : ingest -> plan -> index -> write_sections (une tâche enfant par section)
  -> review -> assemble
- `write-section` : tâche unitaire, un agent Strands par appel, rejouable seule
- `regenerate-section` : boucle humaine, réécrit une section avec le retour du relecteur
"""

from __future__ import annotations

from datetime import timedelta

from hatchet_sdk import Context, Hatchet, NonRetryableError
from pydantic import BaseModel

from . import chat, pipeline, tracing
from .config import load_settings
from .repo import RepoError
from .storage import Storage

hatchet = Hatchet()

# Les tâches enfants sont mises en file toutes ensemble et attendent un slot libre : le délai
# d'attente par défaut de Hatchet (5 minutes) fait échouer le run sur un gros dépôt.
QUEUE_TIMEOUT = timedelta(hours=2)


class GenerateSpecInput(BaseModel):
    run_id: str
    template_key: str
    repo: str = ""
    ref: str = ""
    source_zip_key: str = ""
    language: str = ""
    # Compte qui a lancé le run : devient l'utilisateur des traces Langfuse.
    user: str = ""


class SectionInput(BaseModel):
    run_id: str
    section_id: str
    feedback: str = ""
    user: str = ""


def _section_summary(meta: dict) -> dict:
    return {
        "version": meta["version"],
        "citations": meta["checks"]["citations"],
        "tool_calls": meta["tool_calls"],
        "prompt_versions": meta.get("prompt_versions", {}),
    }


def _deps():
    settings = load_settings()
    return settings, Storage(settings)


@hatchet.task(
    name="write-section",
    input_validator=SectionInput,
    schedule_timeout=QUEUE_TIMEOUT,
    execution_timeout=timedelta(minutes=30),
    retries=2,
    backoff_factor=2.0,
)
def write_section(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    ctx.log(f"Rédaction de la section {input.section_id} (tentative {ctx.attempt_number})")
    with tracing.task(input.run_id, "rédaction", user=input.user, section_id=input.section_id):
        meta = pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)
        tracing.annotate(output=_section_summary(meta))
    ctx.log(f"Section {input.section_id} : {meta['checks']['citations']} citations, {meta['tool_calls']} appels d'outils")
    return meta


generate_spec = hatchet.workflow(name="generate-spec", input_validator=GenerateSpecInput)


@generate_spec.task(execution_timeout=timedelta(minutes=15), retries=2)
def ingest(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    storage.ensure_bucket()
    source = {"repo": input.repo, "ref": input.ref, "zip": bool(input.source_zip_key)}
    try:
        with tracing.task(input.run_id, "ingest", user=input.user, input=source, metadata={"repo": input.repo}):
            meta = pipeline.ingest(settings, storage, input.run_id, input.repo, input.ref, input.source_zip_key)
            tracing.annotate(output={"zip_key": meta["zip_key"], "commit_sha": meta.get("commit_sha", "")})
    except (RepoError, FileNotFoundError) as exc:
        # Repo introuvable ou inaccessible : rejouer ne changera rien.
        raise NonRetryableError(str(exc)) from exc
    ctx.log(f"Zip du repo disponible sur S3 : {meta['zip_key']}")
    return meta


@generate_spec.task(parents=[ingest], execution_timeout=timedelta(minutes=10), retries=1)
def plan(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with tracing.task(input.run_id, "plan", user=input.user, input={"template": input.template_key, "language": input.language}):
        data = pipeline.plan(settings, storage, input.run_id, input.template_key, input.language)
        result = {
            "section_ids": [s["id"] for s in data["sections"]],
            "file_count": data["overview"]["file_count"],
            "context_mode": data["context"]["mode"],
            "context_tokens": data["context"]["tokens"],
            "shared_context": bool(data["context"]["key"] or data["context"]["mode"] == "index")
            and settings.prompt_cache,
        }
        tracing.annotate(output=result)
    return result


@generate_spec.task(parents=[plan], execution_timeout=timedelta(minutes=30), retries=1)
def index(input: GenerateSpecInput, ctx: Context) -> dict:
    """Construit la carte du dépôt (tree-sitter, puis un rôle par fichier) si elle n'existe pas déjà."""
    settings, storage = _deps()
    with tracing.task(input.run_id, "index", user=input.user):
        result = pipeline.build_index(settings, storage, input.run_id)
        tracing.annotate(output={k: v for k, v in result.items() if isinstance(v, (bool, int, str))})
    if result["indexed"]:
        ctx.log(
            f"Index : {result['files']} fichiers, {result['symbols']} symboles, "
            f"{result['roles_described']} rôles écrits, {result['roles_reused']} repris"
        )
    return {key: result.get(key) for key in ("indexed", "reused", "files", "symbols")}


@generate_spec.task(parents=[plan, index], execution_timeout=timedelta(hours=2))
async def write_sections(input: GenerateSpecInput, ctx: Context) -> dict:
    plan_output = ctx.task_output(plan)
    section_ids = plan_output["section_ids"]

    def item(section_id: str):
        return write_section.create_bulk_run_item(
            input=SectionInput(run_id=input.run_id, section_id=section_id, user=input.user),
            additional_metadata={"run_id": input.run_id, "section_id": section_id},
        )

    done = 0
    if plan_output["shared_context"] and len(section_ids) > 1:
        # Toutes les sections partagent le même préfixe de prompt (consignes + pack du dépôt).
        # La première tourne seule pour écrire le cache, les autres le relisent en parallèle.
        await write_section.aio_run_many([item(section_ids[0])])
        section_ids = section_ids[1:]
        done = 1
    results = await write_section.aio_run_many([item(section_id) for section_id in section_ids])
    return {"sections": done + len(results)}


@generate_spec.task(parents=[write_sections], execution_timeout=timedelta(hours=1), retries=1)
def review(input: GenerateSpecInput, ctx: Context) -> dict:
    """Relecture automatique : citations, cohérence entre sections, diagrammes, puis corrections."""
    settings, storage = _deps()
    if not settings.review_enabled:
        return {"reviewed": 0}
    with tracing.task(input.run_id, "relecture", user=input.user):
        result = pipeline.review_run(settings, storage, input.run_id)
        tracing.annotate(output=result)
    ctx.log(f"Relecture : {result}")
    return result


@generate_spec.task(parents=[review], execution_timeout=timedelta(minutes=5), retries=1)
def assemble(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with tracing.task(input.run_id, "assemblage", user=input.user):
        result = pipeline.assemble(settings, storage, input.run_id)
        tracing.annotate(output=result.get("totals", {}))
    tracing.run_root(input.run_id, user=input.user, output=result.get("totals", {}))
    return result


@generate_spec.on_failure_task(execution_timeout=timedelta(minutes=1))
def close_failed_trace(input: GenerateSpecInput, ctx: Context) -> dict:
    """Un run en échec garde une trace lisible : ses étapes restent rangées sous une racine."""
    tracing.run_root(input.run_id, user=input.user, failed=True)
    return {"traced": True}


regenerate_section = hatchet.workflow(name="regenerate-section", input_validator=SectionInput)


def _regeneration(input: SectionInput, ctx: Context) -> dict:
    """Une régénération a sa propre trace, rangée dans la session du run."""
    return {
        "trace_key": f"{input.run_id}:regeneration:{ctx.workflow_run_id}",
        "trace_name": f"régénération {input.run_id} · {input.section_id}",
        "section_id": input.section_id,
    }


@regenerate_section.task(execution_timeout=timedelta(minutes=30), retries=1)
def rewrite(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with tracing.task(input.run_id, "régénération", user=input.user, input={"feedback": input.feedback}, **_regeneration(input, ctx)):
        meta = pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)
        tracing.annotate(output=_section_summary(meta))
        return meta


@regenerate_section.task(parents=[rewrite], execution_timeout=timedelta(minutes=5), retries=1)
def reassemble(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with tracing.task(input.run_id, "assemblage", user=input.user, **_regeneration(input, ctx)):
        return pipeline.assemble(settings, storage, input.run_id)


class ChatInput(BaseModel):
    run_id: str
    turn_id: str
    message: str = ""
    author: str = ""
    comments: list[dict[str, str]] = []
    user: str = ""


@hatchet.task(name="chat-turn", input_validator=ChatInput, execution_timeout=timedelta(minutes=45))
def chat_turn(input: ChatInput, ctx: Context) -> dict:
    """Un tour du chat d'affinage : l'agent orchestrateur répond et modifie la spec au besoin."""
    settings, storage = _deps()
    with tracing.task(input.run_id, "chat", user=input.user,
        trace_key=f"{input.run_id}:chat:{input.turn_id}",
        trace_name=f"chat {input.run_id}",
        input={"message": input.message, "comments": input.comments},
    ):
        reply = chat.run_turn(settings, storage, input.run_id, input.turn_id, input.message, input.author, input.comments)
        tracing.annotate(output={"status": reply["status"], "sections": [c["id"] for c in reply["changed_sections"]]})
    ctx.log(f"Chat {input.turn_id} : {reply['status']}, {len(reply['changed_sections'])} section(s) modifiée(s)")
    return {"status": reply["status"], "changed_sections": reply["changed_sections"]}


WORKFLOWS = [generate_spec, write_section, regenerate_section, chat_turn]
