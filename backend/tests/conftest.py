from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine

from fakes import FakeGatewayProvider, Fakes
from spec_api.infrastructure.db.models import Base
from spec_api.infrastructure.settings import Settings
from spec_api.ioc import DatabaseProvider, SecurityProvider, UseCaseProvider
from spec_api.main import create_app

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "Mot-de-passe-admin-1"
ORIGIN = "http://testserver"


class Client(httpx.AsyncClient):
    """Client qui se comporte comme le frontend : jeton CSRF renvoyé sur chaque écriture."""

    csrf: str = ""

    async def request(self, method: str, url, **kwargs):  # type: ignore[no-untyped-def,override]
        headers = dict(kwargs.pop("headers", None) or {})
        if method.upper() not in ("GET", "HEAD", "OPTIONS"):
            headers.setdefault("Origin", ORIGIN)
            if self.csrf:
                headers.setdefault("X-CSRF-Token", self.csrf)
        return await super().request(method, url, headers=headers, **kwargs)

    async def login(self, email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD) -> httpx.Response:
        response = await self.post("/api/v1/auth/login", json={"email": email, "password": password})
        if response.status_code == 200:
            self.csrf = response.json()["csrf_token"]
        return response


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    db = tmp_path / "test.db"
    create_engine(f"sqlite:///{db}").dispose()
    engine = create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    engine.dispose()
    return Settings(
        database_url=f"sqlite+aiosqlite:///{db}",
        admin_email=ADMIN_EMAIL,
        admin_password=ADMIN_PASSWORD,
        cache_dir=tmp_path / "cache",
        max_upload_mb=1,
        login_max_attempts=3,
        log_level="WARNING",
    )


@pytest.fixture
async def app(settings: Settings, fakes: Fakes):  # type: ignore[no-untyped-def]
    application = create_app(
        settings, [DatabaseProvider(), SecurityProvider(), FakeGatewayProvider(fakes), UseCaseProvider()]
    )
    async with application.router.lifespan_context(application):
        yield application


def make_client(app) -> Client:  # type: ignore[no-untyped-def]
    return Client(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


@pytest.fixture
async def anonymous(app) -> AsyncIterator[Client]:  # type: ignore[no-untyped-def]
    async with make_client(app) as client:
        yield client


@pytest.fixture
async def client(app) -> AsyncIterator[Client]:  # type: ignore[no-untyped-def]
    async with make_client(app) as client:
        assert (await client.login()).status_code == 200
        yield client


def zip_bytes(files: dict[str, str], root: str = "repo-main/") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(root + name, content)
    return buffer.getvalue()
