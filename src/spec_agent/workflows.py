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

from . import chat, failures, live, pipeline, po, qa, tracing
from .config import load_settings
from .repo import RepoError
from .storage import Storage, run_prefix

hatchet = Hatchet()

# Les tâches enfants sont mises en file toutes ensemble et attendent un slot libre : le délai
# d'attente par défaut de Hatchet (5 minutes) fait échouer le run sur un gros dépôt.
QUEUE_TIMEOUT = timedelta(hours=2)

# Une étape qui échoue est rejouée après 4 s, 16 s puis 60 s : une coupure brève du stockage ou
# du modèle (redémarrage, réseau) ne fait plus échouer tout le run.
RETRY = {"retries": 3, "backoff_factor": 4.0, "backoff_max": 60}


class GenerateSpecInput(BaseModel):
    run_id: str
    template_key: str
    repo: str = ""
    ref: str = ""
    source_zip_key: str = ""
    language: str = ""
    # Compte qui a lancé le run : devient l'utilisateur des traces Langfuse.
    user: str = ""
    # Relance d'un run échoué ou annulé : les sections déjà rédigées sont gardées.
    resume: bool = False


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
    **RETRY,
)
def write_section(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    ctx.log(f"Rédaction de la section {input.section_id} (tentative {ctx.attempt_number})")
    with (
        failures.reported(input.run_id, "write_sections", section_id=input.section_id),
        tracing.task(input.run_id, "rédaction", user=input.user, section_id=input.section_id),
    ):
        meta = pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)
        tracing.annotate(output=_section_summary(meta))
    ctx.log(f"Section {input.section_id} : {meta['checks']['citations']} citations, {meta['tool_calls']} appels d'outils")
    return meta


generate_spec = hatchet.workflow(name="generate-spec", input_validator=GenerateSpecInput)


def _resumed_source(storage: Storage, input: GenerateSpecInput) -> dict | None:
    """À la relance, le dépôt déjà archivé est repris tel quel : les sections gardées en dépendent."""
    key = f"{run_prefix(input.run_id)}/source.json"
    if not input.resume or not storage.exists(key):
        return None
    meta = storage.get_json(key)
    return meta if isinstance(meta, dict) and storage.exists(str(meta.get("zip_key") or "")) else None


@generate_spec.task(execution_timeout=timedelta(minutes=15), **RETRY)
def ingest(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    source = {"repo": input.repo, "ref": input.ref, "zip": bool(input.source_zip_key)}
    if input.resume and ctx.attempt_number <= 1:
        # L'écran oublie les fils en échec de la tentative précédente : les sections qui vont
        # repartir ne restent pas affichées « Échec » en attendant leur tour.
        live.emit("reset", run_id=input.run_id, scope=live.PREP)
    try:
        with (
            failures.reported(input.run_id, "ingest"),
            tracing.task(input.run_id, "ingest", user=input.user, input=source, metadata={"repo": input.repo}),
        ):
            storage.ensure_bucket()
            meta = _resumed_source(storage, input) or pipeline.ingest(
                settings, storage, input.run_id, input.repo, input.ref, input.source_zip_key
            )
            tracing.annotate(output={"zip_key": meta["zip_key"], "commit_sha": meta.get("commit_sha", "")})
    except (RepoError, FileNotFoundError) as exc:
        # Repo introuvable ou inaccessible : rejouer ne changera rien.
        raise NonRetryableError(str(exc)) from exc
    ctx.log(f"Zip du repo disponible sur S3 : {meta['zip_key']}")
    return meta


@generate_spec.task(parents=[ingest], execution_timeout=timedelta(minutes=10), **RETRY)
def plan(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with (
        failures.reported(input.run_id, "plan"),
        tracing.task(input.run_id, "plan", user=input.user, input={"template": input.template_key, "language": input.language}),
    ):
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


@generate_spec.task(parents=[plan], execution_timeout=timedelta(minutes=30), **RETRY)
def index(input: GenerateSpecInput, ctx: Context) -> dict:
    """Construit la carte du dépôt (tree-sitter, puis un rôle par fichier) si elle n'existe pas déjà."""
    settings, storage = _deps()
    with failures.reported(input.run_id, "index"), tracing.task(input.run_id, "index", user=input.user):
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
    kept = 0
    if input.resume:
        # Relance : seules les sections qui manquent sont rédigées.
        _, storage = _deps()
        prefix = f"{run_prefix(input.run_id)}/sections"
        missing = [sid for sid in section_ids if not storage.exists(f"{prefix}/{sid}.json")]
        kept = len(section_ids) - len(missing)
        section_ids = missing
        if kept:
            ctx.log(f"Relance : {kept} section(s) déjà rédigée(s) gardée(s), {len(missing)} à écrire")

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
    results = await write_section.aio_run_many([item(section_id) for section_id in section_ids]) if section_ids else []
    return {"sections": kept + done + len(results), "kept": kept}


@generate_spec.task(parents=[write_sections], execution_timeout=timedelta(hours=1), **RETRY)
def review(input: GenerateSpecInput, ctx: Context) -> dict:
    """Relecture automatique : citations, cohérence entre sections, diagrammes, puis corrections."""
    settings, storage = _deps()
    if not settings.review_enabled:
        return {"reviewed": 0}
    with failures.reported(input.run_id, "review"), tracing.task(input.run_id, "relecture", user=input.user):
        result = pipeline.review_run(settings, storage, input.run_id)
        tracing.annotate(output=result)
    ctx.log(f"Relecture : {result}")
    return result


@generate_spec.task(parents=[review], execution_timeout=timedelta(minutes=5), **RETRY)
def assemble(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with failures.reported(input.run_id, "assemble"), tracing.task(input.run_id, "assemblage", user=input.user):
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


@regenerate_section.task(execution_timeout=timedelta(minutes=30), **RETRY)
def rewrite(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with (
        failures.reported(input.run_id, "rewrite", section_id=input.section_id, scope=ctx.workflow_run_id),
        tracing.task(input.run_id, "régénération", user=input.user, input={"feedback": input.feedback}, **_regeneration(input, ctx)),
    ):
        meta = pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)
        tracing.annotate(output=_section_summary(meta))
        return meta


@regenerate_section.task(parents=[rewrite], execution_timeout=timedelta(minutes=5), **RETRY)
def reassemble(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    with (
        failures.reported(input.run_id, "reassemble", section_id=input.section_id, scope=ctx.workflow_run_id),
        tracing.task(input.run_id, "assemblage", user=input.user, **_regeneration(input, ctx)),
    ):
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


class BacklogInput(BaseModel):
    backlog_id: str
    language: str = ""
    user: str = ""


class BacklogRefineInput(BaseModel):
    backlog_id: str
    turn_id: str
    user: str = ""


def _po_trace(backlog_id: str, step: str, user: str, trace_key: str):
    return tracing.task(backlog_id, step, user=user, trace_key=trace_key, trace_name=f"backlog {backlog_id}")


@hatchet.task(name="po-backlog", input_validator=BacklogInput, execution_timeout=timedelta(minutes=30), **RETRY)
def po_backlog(input: BacklogInput, ctx: Context) -> dict:
    """Agent PO : epics et user stories tirés du document déposé sous `po/<backlog>/`."""
    settings, storage = _deps()
    try:
        with _po_trace(input.backlog_id, "backlog", input.user, f"po:{input.backlog_id}"):
            result = po.generate(settings, storage, input.backlog_id, input.language)
            stories = sum(len(epic["stories"]) for epic in result["epics"])
            tracing.annotate(output={"epics": len(result["epics"]), "stories": stories})
    except po.BacklogError as exc:
        # Document vide ou réponse inexploitable deux fois de suite : rejouer ne changera rien.
        po.record_failure(storage, input.backlog_id, exc)
        raise NonRetryableError(str(exc)) from exc
    except Exception as exc:
        po.record_failure(storage, input.backlog_id, exc)
        raise
    ctx.log(f"Backlog {input.backlog_id} : {len(result['epics'])} epics, {stories} stories")
    return {"epics": len(result["epics"]), "stories": stories}


@hatchet.task(name="po-refine", input_validator=BacklogRefineInput, execution_timeout=timedelta(minutes=15), **RETRY)
def po_refine(input: BacklogRefineInput, ctx: Context) -> dict:
    """Agent PO : affine un epic ou une story selon la demande déposée par l'API."""
    settings, storage = _deps()
    try:
        with _po_trace(input.backlog_id, "affinage", input.user, f"po:{input.backlog_id}:{input.turn_id}"):
            result = po.refine(settings, storage, input.backlog_id, input.turn_id)
    except po.BacklogError as exc:
        po.record_failure(storage, input.backlog_id, exc, input.turn_id)
        raise NonRetryableError(str(exc)) from exc
    except Exception as exc:
        po.record_failure(storage, input.backlog_id, exc, input.turn_id)
        raise
    ctx.log(f"Backlog {input.backlog_id} : affinage {input.turn_id} ({result['scope']})")
    return {"scope": result["scope"]}


# -- Agent QA -------------------------------------------------------------------


class QaDocument(BaseModel):
    id: str
    key: str
    filename: str
    role: str


class QaExtractInput(BaseModel):
    campaign_id: str
    documents: list[QaDocument]
    language: str = ""
    user: str = ""


class QaRefineInput(BaseModel):
    campaign_id: str
    operation_id: str
    documents: list[QaDocument]
    language: str = ""
    user: str = ""


class QaGenerateInput(BaseModel):
    campaign_id: str
    operation_id: str
    requirement_ids: list[str]
    language: str = ""
    instructions: str = ""
    user: str = ""


def _qa_guard(call):
    """Un document illisible, une exigence inconnue ou une réponse du modèle inexploitable même
    après découpage ne se réparent pas en rejouant la tâche."""
    try:
        return call()
    except (qa.DocumentError, qa.ModelOutputError, KeyError) as exc:
        raise NonRetryableError(str(exc)) from exc


@hatchet.task(name="qa-extract", input_validator=QaExtractInput, execution_timeout=timedelta(minutes=45), **RETRY)
def qa_extract(input: QaExtractInput, ctx: Context) -> dict:
    """Agent QA, étape 1 : relève les exigences de la spécification, affinées si un contexte est joint."""
    settings, storage = _deps()
    documents = [document.model_dump() for document in input.documents]
    with (
        qa.reported(input.campaign_id, "exigences"),
        tracing.task(
            input.campaign_id, "exigences", user=input.user,
            trace_key=f"{input.campaign_id}:qa-extract",
            trace_name=f"qa exigences {input.campaign_id}",
            input={"documents": [document["filename"] for document in documents]},
        ),
    ):
        storage.ensure_bucket()
        summary = _qa_guard(lambda: qa.extract_requirements(
            settings, storage, input.campaign_id, documents, input.language, attempt=int(getattr(ctx, "retry_count", 0) or 0)
        ))
        if any(document["role"] == "context" for document in documents):
            summary = _qa_guard(lambda: qa.refine_requirements(settings, storage, input.campaign_id, documents, input.language))
        tracing.annotate(output=summary)
    ctx.log(f"Exigences : {summary}")
    return summary


@hatchet.task(name="qa-refine", input_validator=QaRefineInput, execution_timeout=timedelta(minutes=45), **RETRY)
def qa_refine(input: QaRefineInput, ctx: Context) -> dict:
    """Agent QA : affine les exigences avec les documents de contexte ajoutés après coup."""
    settings, storage = _deps()
    documents = [document.model_dump() for document in input.documents]
    with (
        qa.reported(input.campaign_id, "affinage", scope=input.operation_id),
        tracing.task(
            input.campaign_id, "affinage", user=input.user,
            trace_key=f"{input.campaign_id}:qa-refine:{input.operation_id}",
            trace_name=f"qa affinage {input.campaign_id}",
            input={"documents": [document["filename"] for document in documents if document["role"] == "context"]},
        ),
    ):
        summary = _qa_guard(lambda: qa.refine_requirements(settings, storage, input.campaign_id, documents, input.language))
        tracing.annotate(output=summary)
    ctx.log(f"Affinage : {summary}")
    return summary


@hatchet.task(name="qa-generate", input_validator=QaGenerateInput, execution_timeout=timedelta(minutes=45), **RETRY)
def qa_generate(input: QaGenerateInput, ctx: Context) -> dict:
    """Agent QA, étape 2 : écrit les cas de test Gherkin des exigences choisies."""
    settings, storage = _deps()
    with (
        qa.reported(input.campaign_id, "cas de test", scope=input.operation_id),
        tracing.task(
            input.campaign_id, "cas de test", user=input.user,
            trace_key=f"{input.campaign_id}:qa-generate:{input.operation_id}",
            trace_name=f"qa cas de test {input.campaign_id}",
            input={"exigences": input.requirement_ids, "consignes": input.instructions},
        ),
    ):
        result = _qa_guard(
            lambda: qa.generate_tests(
                settings, storage, input.campaign_id, input.requirement_ids, input.language, input.instructions
            )
        )
        tracing.annotate(output=result)
    ctx.log(f"Cas de test : {result}")
    return result


WORKFLOWS = [generate_spec, write_section, regenerate_section, chat_turn, po_backlog, po_refine, qa_extract, qa_refine, qa_generate]
