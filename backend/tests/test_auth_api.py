from __future__ import annotations

from conftest import ADMIN_EMAIL, ADMIN_PASSWORD, ORIGIN, Client, make_client


async def test_login_sets_hardened_cookie_and_returns_csrf(anonymous: Client) -> None:
    response = await anonymous.login()
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == ADMIN_EMAIL and body["user"]["role"] == "admin"
    assert len(body["csrf_token"]) >= 32
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert "password" not in response.text and "hash" not in response.text

    me = await anonymous.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["csrf_token"] == body["csrf_token"]
    assert me.headers["cache-control"] == "no-store"
    assert me.headers["x-content-type-options"] == "nosniff"
    assert me.headers["x-request-id"]


async def test_wrong_credentials_are_indistinguishable(anonymous: Client) -> None:
    wrong_password = await anonymous.login(password="mauvais-mot-de-passe")
    unknown_user = await anonymous.login(email="inconnu@example.com")
    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


async def test_login_is_rate_limited(anonymous: Client) -> None:
    for _ in range(3):
        assert (await anonymous.login(password="mauvais-mot-de-passe")).status_code == 401
    blocked = await anonymous.login()
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


async def test_endpoints_require_a_session(anonymous: Client) -> None:
    for path in ("/api/v1/auth/me", "/api/v1/runs", "/api/v1/templates", "/api/v1/prompts", "/api/v1/users"):
        response = await anonymous.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "unauthenticated"


async def test_writes_require_csrf_token(client: Client) -> None:
    payload = {"name": "T", "content": "## A\n"}
    missing = await client.post("/api/v1/templates", json=payload, headers={"X-CSRF-Token": ""})
    wrong = await client.post("/api/v1/templates", json=payload, headers={"X-CSRF-Token": "x" * 43})
    assert missing.status_code == wrong.status_code == 403
    assert missing.json()["error"]["code"] == "csrf"
    assert (await client.post("/api/v1/templates", json=payload)).status_code == 201


async def test_cross_site_writes_are_refused(client: Client) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"


async def test_logout_revokes_the_session(client: Client) -> None:
    assert (await client.post("/api/v1/auth/logout")).status_code == 204
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_stolen_cookie_is_useless_after_logout(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    token = client.cookies.get("spec_session")
    await client.post("/api/v1/auth/logout")
    async with make_client(app) as thief:
        thief.cookies.set("spec_session", token, domain="testserver")
        assert (await thief.get("/api/v1/auth/me")).status_code == 401


async def test_password_change_closes_other_sessions(app, client: Client) -> None:  # type: ignore[no-untyped-def]
    async with make_client(app) as other:
        assert (await other.login()).status_code == 200
        new_password = "Nouveau-mot-de-passe-2"
        weak = await client.post(
            "/api/v1/auth/password", json={"current_password": ADMIN_PASSWORD, "new_password": "court"}
        )
        assert weak.status_code == 422
        wrong = await client.post(
            "/api/v1/auth/password", json={"current_password": "faux", "new_password": new_password}
        )
        assert wrong.status_code == 422
        changed = await client.post(
            "/api/v1/auth/password", json={"current_password": ADMIN_PASSWORD, "new_password": new_password}
        )
        assert changed.status_code == 204
        assert (await client.get("/api/v1/auth/me")).status_code == 200
        assert (await other.get("/api/v1/auth/me")).status_code == 401
        assert (await other.login(password=new_password)).status_code == 200


async def test_unknown_fields_and_bad_json_are_rejected(anonymous: Client) -> None:
    response = await anonymous.post(
        "/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "role": "admin"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert ADMIN_PASSWORD not in response.text


async def test_docs_are_hidden_by_default(anonymous: Client) -> None:
    assert (await anonymous.get("/api/docs")).status_code == 404
    assert (await anonymous.get("/api/openapi.json")).status_code == 404
    assert (await anonymous.get("/healthz", headers={"Origin": ORIGIN})).json() == {"status": "ok"}
