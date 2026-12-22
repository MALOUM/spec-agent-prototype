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

from . import pipeline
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


class SectionInput(BaseModel):
    run_id: str
    section_id: str
    feedback: str = ""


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
    meta = pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)
    ctx.log(f"Section {input.section_id} : {meta['checks']['citations']} citations, {meta['tool_calls']} appels d'outils")
    return meta


generate_spec = hatchet.workflow(name="generate-spec", input_validator=GenerateSpecInput)


@generate_spec.task(execution_timeout=timedelta(minutes=15), retries=2)
def ingest(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    storage.ensure_bucket()
    try:
        meta = pipeline.ingest(settings, storage, input.run_id, input.repo, input.ref, input.source_zip_key)
    except (RepoError, FileNotFoundError) as exc:
        # Repo introuvable ou inaccessible : rejouer ne changera rien.
        raise NonRetryableError(str(exc)) from exc
    ctx.log(f"Zip du repo disponible sur S3 : {meta['zip_key']}")
    return meta


@generate_spec.task(parents=[ingest], execution_timeout=timedelta(minutes=10), retries=1)
def plan(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    data = pipeline.plan(settings, storage, input.run_id, input.template_key, input.language)
    return {
        "section_ids": [s["id"] for s in data["sections"]],
        "file_count": data["overview"]["file_count"],
        "context_mode": data["context"]["mode"],
        "context_tokens": data["context"]["tokens"],
        "shared_context": bool(data["context"]["key"] or data["context"]["mode"] == "index")
        and settings.prompt_cache,
    }


@generate_spec.task(parents=[plan], execution_timeout=timedelta(minutes=30), retries=1)
def index(input: GenerateSpecInput, ctx: Context) -> dict:
    """Construit la carte du dépôt (tree-sitter, puis un rôle par fichier) si elle n'existe pas déjà."""
    settings, storage = _deps()
    result = pipeline.build_index(settings, storage, input.run_id)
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
            input=SectionInput(run_id=input.run_id, section_id=section_id),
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
    result = pipeline.review_run(settings, storage, input.run_id)
    ctx.log(f"Relecture : {result}")
    return result


@generate_spec.task(parents=[review], execution_timeout=timedelta(minutes=5), retries=1)
def assemble(input: GenerateSpecInput, ctx: Context) -> dict:
    settings, storage = _deps()
    return pipeline.assemble(settings, storage, input.run_id)


regenerate_section = hatchet.workflow(name="regenerate-section", input_validator=SectionInput)


@regenerate_section.task(execution_timeout=timedelta(minutes=30), retries=1)
def rewrite(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    return pipeline.write_section(settings, storage, input.run_id, input.section_id, input.feedback)


@regenerate_section.task(parents=[rewrite], execution_timeout=timedelta(minutes=5), retries=1)
def reassemble(input: SectionInput, ctx: Context) -> dict:
    settings, storage = _deps()
    return pipeline.assemble(settings, storage, input.run_id)


WORKFLOWS = [generate_spec, write_section, regenerate_section]
