import asyncio
import json
import re
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import PlainTextResponse, StreamingResponse

from spec_api.application.auth import AuthContext
from spec_api.application.ports import ActivityFeed
from spec_api.application.runs import RunUseCases
from spec_api.domain.apps import SPECIFICATIONS
from spec_api.domain.errors import InvalidInputError
from spec_api.domain.runs import PassageComment
from spec_api.infrastructure.observability import CHAT_TURNS, REGENERATIONS, RUNS_CREATED
from spec_api.infrastructure.settings import Settings
from spec_api.presentation.access import app_access
from spec_api.presentation.schemas import (
    ChatIn,
    ChatOut,
    RegenerateIn,
    RegenerationOut,
    RunCreateIn,
    RunDetailOut,
    RunListOut,
    RunOut,
    SectionOut,
    SectionVersionOut,
    SourceExcerptOut,
    TraceSummaryOut,
    UploadOut,
)

router = APIRouter(tags=["runs"], route_class=DishkaRoute, dependencies=[Depends(app_access(SPECIFICATIONS))])

_FILENAME = re.compile(r"[^\w.\- ]+")
_CURSOR = re.compile(r"^\d{1,20}(-\d{1,20})?$")
ACTIVITY_PING_S = 15
ACTIVITY_MAX_S = 600
ACTIVITY_BATCH = 500


@router.put("/uploads/repo-zip", status_code=201)
async def upload_repo_zip(
    request: Request,
    filename: Annotated[str, Query(max_length=200)],
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
    settings: FromDishka[Settings],
) -> UploadOut:
    """Dépose le zip d'un dépôt. Le corps de la requête est le fichier lui-même, lu en flux."""
    limit = settings.max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise InvalidInputError(f"Archive trop volumineuse (plus de {settings.max_upload_mb} Mo).")
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    size = 0
    with tempfile.NamedTemporaryFile(dir=settings.cache_dir, suffix=".zip") as buffer:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise InvalidInputError(f"Archive trop volumineuse (plus de {settings.max_upload_mb} Mo).")
            buffer.write(chunk)
        buffer.flush()
        if size == 0:
            raise InvalidInputError("Fichier vide.")
        clean = _FILENAME.sub("_", Path(filename).name).strip() or "depot.zip"
        upload = await runs.store_upload(context.user, Path(buffer.name), clean, size)
    return UploadOut.of(upload)


@router.get("/runs")
async def list_runs(
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RunListOut:
    items, total = await runs.page(limit=limit, offset=offset)
    authors = await runs.author_names()
    return RunListOut(items=[RunOut.of(run, authors) for run in items], total=total)


@router.post("/runs", status_code=201)
async def create_run(
    body: RunCreateIn, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> RunOut:
    run = await runs.create(
        context.user,
        repo=body.repo,
        ref=body.ref,
        zip_key=body.zip_key,
        template_id=body.template_id,
        language=body.language,
    )
    RUNS_CREATED.labels(run.source_kind.value).inc()
    return RunOut.of(run, {context.user.id: context.user.display_name})


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> RunDetailOut:
    detail = await runs.get(run_id)
    return RunDetailOut.of(detail, await runs.author_names())


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]) -> RunOut:
    run = await runs.cancel(context.user, run_id)
    return RunOut.of(run, await runs.author_names())


@router.post("/runs/{run_id}/retry")
async def retry_run(run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]) -> RunOut:
    run = await runs.retry(context.user, run_id)
    return RunOut.of(run, await runs.author_names())


@router.delete("/runs/{run_id}", status_code=204)
async def delete_run(run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]) -> None:
    await runs.delete(context.user, run_id)


@router.get("/runs/{run_id}/spec", response_class=PlainTextResponse)
async def get_spec(
    run_id: str,
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
    download: bool = False,
) -> PlainTextResponse:
    run, text = await runs.spec(run_id)
    headers = {}
    if download:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", run.repo).strip("-") or "spec"
        headers["Content-Disposition"] = f'attachment; filename="spec-{name}-{run.id}.md"'
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8", headers=headers)


@router.get("/runs/{run_id}/report")
async def get_report(
    run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> dict[str, Any]:
    return await runs.report(run_id)


@router.get("/runs/{run_id}/sections")
async def get_sections(
    run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> list[SectionOut]:
    return [SectionOut.of(view) for view in await runs.sections(run_id)]


@router.get("/runs/{run_id}/sections/{section_id}/history")
async def get_section_history(
    run_id: str, section_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> list[SectionVersionOut]:
    return [SectionVersionOut.of(item) for item in await runs.section_history(run_id, section_id)]


@router.post("/runs/{run_id}/sections/{section_id}/regenerate", status_code=202)
async def regenerate_section(
    run_id: str,
    section_id: str,
    body: RegenerateIn,
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
) -> RegenerationOut:
    regeneration = await runs.regenerate(context.user, run_id, section_id, body.feedback)
    REGENERATIONS.inc()
    return RegenerationOut.of(regeneration, {context.user.id: context.user.display_name})


@router.get("/runs/{run_id}/chat")
async def get_chat(run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]) -> ChatOut:
    """Conversation avec l'agent orchestrateur ; le tour en cours se suit dans le fil d'activité."""
    return ChatOut.of(await runs.chat(run_id))


@router.post("/runs/{run_id}/chat", status_code=202)
async def post_chat(
    run_id: str, body: ChatIn, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> ChatOut:
    comments = [
        PassageComment(
            section_id=c.section_id, quote=c.quote, comment=c.comment, prefix=c.prefix, suffix=c.suffix
        )
        for c in body.comments
    ]
    view = await runs.chat_send(context.user, run_id, body.message, comments)
    CHAT_TURNS.inc()
    return ChatOut.of(view)


@router.get("/runs/{run_id}/source")
async def get_source(
    run_id: str,
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
    path: Annotated[str, Query(min_length=1, max_length=500)],
    start: Annotated[int, Query(ge=1, le=10_000_000)] = 1,
    end: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
) -> SourceExcerptOut:
    return SourceExcerptOut.of(await runs.source_excerpt(run_id, path, start, end))


@router.get("/runs/{run_id}/traces")
async def get_traces(
    run_id: str, context: FromDishka[AuthContext], runs: FromDishka[RunUseCases]
) -> TraceSummaryOut:
    return TraceSummaryOut.of(await runs.traces(run_id))


async def _activity_stream(
    request: Request, feed: ActivityFeed, run_id: str, cursor: str, follow: bool
) -> AsyncIterator[str]:
    """Événements du run au format Server-Sent Events.

    En suivi, la connexion reste ouverte (un commentaire toutes les 15 s la maintient) et se
    ferme d'elle-même au bout de dix minutes : le navigateur se reconnecte seul et reprend après
    le dernier événement reçu (`Last-Event-ID`). Sans suivi, l'historique est rendu puis `end`.
    """
    deadline = time.monotonic() + ACTIVITY_MAX_S
    yield "retry: 2000\n\n"
    while time.monotonic() < deadline:
        if await request.is_disconnected():
            return
        events = await feed.read(
            run_id, cursor, block_ms=ACTIVITY_PING_S * 1000 if follow else 0, limit=ACTIVITY_BATCH
        )
        for event in events:
            cursor = event.id
            yield f"id: {event.id}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"
        if follow:
            if not events:
                yield ": ping\n\n"
        elif len(events) < ACTIVITY_BATCH:
            yield "event: end\ndata: {}\n\n"
            return
        await asyncio.sleep(0)


@router.get("/runs/{run_id}/activity")
async def get_activity(
    run_id: str,
    request: Request,
    context: FromDishka[AuthContext],
    runs: FromDishka[RunUseCases],
    after: Annotated[str, Query(max_length=41)] = "0",
    follow: bool = True,
    last_event_id: Annotated[str | None, Header(max_length=41)] = None,
) -> StreamingResponse:
    """Fil d'activité en direct : texte en cours d'écriture et actions de l'agent."""
    cursor = last_event_id or after
    if not _CURSOR.match(cursor):
        raise InvalidInputError("Curseur d'activité invalide.")
    feed = await runs.activity_feed(run_id)
    return StreamingResponse(
        _activity_stream(request, feed, run_id, cursor, follow),
        media_type="text/event-stream",
        # X-Accel-Buffering : nginx transmet chaque événement sans le mettre en tampon.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
