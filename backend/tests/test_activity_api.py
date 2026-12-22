"""Fil d'activité en direct d'un run (Server-Sent Events)."""

from __future__ import annotations

import json

import fakeredis
import pytest

from conftest import Client, make_client
from fakes import Fakes
from spec_api.infrastructure.activity import RedisActivityFeed, stream_key
from test_runs_api import create_run


def parse_sse(body: str) -> list[dict]:  # type: ignore[type-arg]
    events = []
    for block in body.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":")
        )
        if "data" in fields:
            events.append(
                {"id": fields.get("id"), "event": fields.get("event"), "data": json.loads(fields["data"])}
            )
    return events


async def test_history_then_end(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    fakes.activity.push(run["id"], kind="scope_start", scope="architecture", title="Architecture")
    fakes.activity.push(run["id"], kind="text", scope="architecture", text="Le service écoute…")
    fakes.activity.push(run["id"], kind="tool_start", scope="architecture", name="read_file", id="a")

    response = await client.get(f"/api/v1/runs/{run['id']}/activity", params={"follow": "false"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-accel-buffering"] == "no"
    events = parse_sse(response.text)
    assert [e["data"].get("kind") for e in events[:-1]] == ["scope_start", "text", "tool_start"]
    assert events[1]["data"]["text"] == "Le service écoute…"
    assert events[-1]["event"] == "end"


async def test_resume_after_last_event(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    first = fakes.activity.push(run["id"], kind="text", scope="s", text="un")
    fakes.activity.push(run["id"], kind="text", scope="s", text="deux")
    url = f"/api/v1/runs/{run['id']}/activity"

    by_query = parse_sse((await client.get(url, params={"follow": "false", "after": first})).text)
    assert [e["data"].get("text") for e in by_query[:-1]] == ["deux"]
    # Reconnexion automatique du navigateur : il renvoie l'identifiant du dernier événement reçu.
    by_header = await client.get(url, params={"follow": "false"}, headers={"Last-Event-ID": first})
    assert [e["data"].get("text") for e in parse_sse(by_header.text)[:-1]] == ["deux"]


async def test_bad_cursor_unknown_run_and_anonymous(app, client: Client, fakes: Fakes) -> None:  # type: ignore[no-untyped-def]
    run = await create_run(client)
    url = f"/api/v1/runs/{run['id']}/activity"
    assert (await client.get(url, params={"after": "0; DROP"})).status_code == 422
    assert (await client.get("/api/v1/runs/20260101-000000-abcdef/activity")).status_code == 404
    async with make_client(app) as anonymous:
        assert (await anonymous.get(url, params={"follow": "false"})).status_code == 401


async def test_deleting_a_run_drops_its_feed(client: Client, fakes: Fakes) -> None:
    run = await create_run(client)
    fakes.activity.push(run["id"], kind="text", scope="s", text="un")
    assert (await client.post(f"/api/v1/runs/{run['id']}/cancel")).status_code == 200
    assert (await client.delete(f"/api/v1/runs/{run['id']}")).status_code == 204
    assert fakes.activity.deleted == [run["id"]]


# -- adaptateur Redis ---------------------------------------------------------------


@pytest.fixture
async def redis_feed():  # type: ignore[no-untyped-def]
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    yield RedisActivityFeed("", client), client
    await client.aclose()


async def test_redis_feed_reads_what_the_worker_writes(redis_feed) -> None:  # type: ignore[no-untyped-def]
    feed, client = redis_feed
    # Même forme que `spec_agent.live.emit` : un champ `e` contenant le JSON de l'événement.
    await client.xadd(stream_key("run-1"), {"e": json.dumps({"kind": "text", "text": "é"})})
    await client.xadd(stream_key("run-1"), {"e": "pas du json"})
    await client.xadd(stream_key("run-1"), {"e": json.dumps({"kind": "status", "message": "ok"})})

    events = await feed.read("run-1", "0", block_ms=0, limit=10)
    assert [e.data["kind"] for e in events] == ["text", "status"]
    assert await feed.read("run-1", events[-1].id, block_ms=0, limit=10) == []
    assert await feed.read("autre-run", "0", block_ms=0, limit=10) == []

    await feed.delete("run-1")
    assert await feed.read("run-1", "0", block_ms=0, limit=10) == []


async def test_disabled_feed_is_silent() -> None:
    feed = RedisActivityFeed("")
    assert feed.enabled is False
    assert await feed.read("run-1", "0", block_ms=0, limit=10) == []
    await feed.delete("run-1")
    await feed.close()


def test_stream_key_matches_the_worker() -> None:
    assert stream_key("run-1") == "spec-agent:run:run-1:events"
