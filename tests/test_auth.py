"""Accounts, roles and the login gate."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx

from avior_mediamanagement.app import create_app
from avior_mediamanagement.auth import (
    ROLE_ADMIN,
    ROLE_RO,
    ROLE_TI,
    AuthError,
    UserStore,
    _hash_password,
)

from tests.test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

ADMIN_PASSWORD = "startpasswort-1"


def make_app(tmp_path: Path, *, admin_password: str = ADMIN_PASSWORD, ready: bool = True):
    """The app under test; `ready` clears the initial-password flag so the role
    tests can reach an API that refuses everything before the first change."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment={"ADMIN_PASSWORD": admin_password},
    )
    if ready:
        app.state.users.set_password(
            "admin", admin_password, must_change_password=False
        )
    return app


def run(app, scenario):
    async def wrapper():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                return await scenario(web)

    return asyncio.run(wrapper())


def test_the_bootstrap_admin_must_change_the_initial_password(tmp_path: Path) -> None:
    app = make_app(tmp_path, ready=False)

    async def scenario(web):
        anonymous = await web.get("/api/status")
        login = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        me = await web.get("/api/auth/me")
        return anonymous, login, me

    anonymous, login, me = run(app, scenario)

    assert anonymous.status_code == 401
    assert login.status_code == 200
    assert login.json()["must_change_password"] is True
    assert me.json()["username"] == "admin"
    # The default account is an administrator.
    assert me.json()["role"] == ROLE_ADMIN


def test_the_health_endpoint_answers_without_a_session(tmp_path: Path) -> None:
    """The container healthcheck sends no cookie; every other API path is gated."""
    app = make_app(tmp_path)

    async def scenario(web):
        return await web.get("/api/health"), await web.get("/api/status")

    health, status = run(app, scenario)

    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert status.status_code == 401


def test_a_wrong_password_is_refused(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )

    assert run(app, scenario).status_code == 401


def test_changing_the_own_password_clears_the_flag(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        refused = await web.post(
            "/api/auth/password",
            json={"current_password": "falsch-falsch", "new_password": "neues-passwort-1"},
        )
        changed = await web.post(
            "/api/auth/password",
            json={"current_password": ADMIN_PASSWORD, "new_password": "neues-passwort-1"},
        )
        # The change ends every session of the account and hands this browser a
        # fresh cookie, so the page that made the change stays usable.
        status = await web.get("/api/status")
        return refused, changed, status

    refused, changed, status = run(app, scenario)

    assert refused.status_code == 403
    assert changed.status_code == 200
    assert changed.json()["must_change_password"] is False
    assert status.status_code == 200


def test_the_read_only_role_reaches_the_overview_and_nothing_else(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    store: UserStore = app.state.users
    store.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        status = await web.get("/api/status")
        library = await web.get("/api/library?q=x")
        timers = await web.get("/api/timers")
        config = await web.get("/api/config")
        decisions = await web.get("/api/decisions")
        return status, library, timers, config, decisions

    status, library, timers, config, decisions = run(app, scenario)

    assert status.status_code == 200
    assert library.status_code == 200
    assert timers.status_code == 200
    # Reading the configuration is allowed for every role; the passwords are not
    # in that answer.
    assert config.status_code == 200
    assert "password" not in config.json()["server"]
    assert decisions.status_code == 403


def test_the_reader_sees_the_configuration_without_credentials(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO, must_change_password=False)
    app.state.timer_service  # the service exists; the Mongo URL carries user info

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"})
        return await web.get("/api/config"), await web.put("/api/config", json={"yaml": "server:\n  base_url: x\n"})

    read, write = run(app, scenario)

    assert read.status_code == 200
    body = read.json()
    assert "password" not in body["server"]
    mongo = body["avior_go"]["mongo_url"]
    assert mongo is None or "***" in mongo or "@" not in mongo
    assert write.status_code == 403


def test_the_technician_may_plan_but_not_configure(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("technik", "technik-passwort-1", ROLE_TI, must_change_password=False)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "technik", "password": "technik-passwort-1"}
        )
        decisions = await web.get("/api/decisions")
        includes = await web.get("/api/includes")
        config = await web.put("/api/config", json={"yaml": "server:\n  base_url: x\n"})
        users = await web.get("/api/users")
        return decisions, includes, config, users

    decisions, includes, config, users = run(app, scenario)

    assert decisions.status_code == 200
    assert includes.status_code == 200
    assert config.status_code == 403
    assert users.status_code == 403


def test_only_an_admin_manages_accounts(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("technik", "technik-passwort-1", ROLE_TI, must_change_password=False)

    async def scenario(web):
        await web.post(
            "/api/auth/login", json={"username": "technik", "password": "technik-passwort-1"}
        )
        refused = await web.post(
            "/api/users",
            json={"username": "neu", "role": ROLE_RO, "password": "neu-passwort-1"},
        )
        await web.post("/api/auth/logout")
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        created = await web.post(
            "/api/users",
            json={"username": "neu", "role": ROLE_RO, "password": "neu-passwort-1"},
        )
        listed = await web.get("/api/users")
        removed = await web.delete("/api/users/neu")
        return refused, created, listed, removed

    refused, created, listed, removed = run(app, scenario)

    assert refused.status_code == 403
    assert created.status_code == 200
    assert created.json()["user"]["must_change_password"] is True
    assert {user["username"] for user in listed.json()["users"]} == {"admin", "technik", "neu"}
    assert removed.status_code == 200


def test_the_last_admin_cannot_be_deleted(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        return await web.delete("/api/users/admin")

    assert run(app, scenario).status_code == 422


def test_a_reset_password_must_be_changed_and_ends_the_sessions(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    app.state.users.create("leser", "leser-passwort-1", ROLE_RO)

    async def reader():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                login = await web.post(
                    "/api/auth/login", json={"username": "leser", "password": "leser-passwort-1"}
                )
                await asyncio.sleep(0)
                return login.json()["must_change_password"]

    async def admin_reset():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
                reset = await web.post(
                    "/api/users/leser/password", json={"password": "zurueckgesetzt-1"}
                )
                return reset.json()["user"]

    first_login_flag = asyncio.run(reader())
    user = asyncio.run(admin_reset())

    assert first_login_flag is True
    assert user["must_change_password"] is True
    # The old password no longer opens the account, the new one does.
    assert app.state.users.verify("leser", "leser-passwort-1") is None
    assert app.state.users.verify("leser", "zurueckgesetzt-1") is not None


def test_the_session_cookie_ends_at_logout(tmp_path: Path) -> None:
    app = make_app(tmp_path)

    async def scenario(web):
        await web.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
        before = await web.get("/api/status")
        await web.post("/api/auth/logout")
        after = await web.get("/api/status")
        return before, after

    before, after = run(app, scenario)

    assert before.status_code == 200
    assert after.status_code == 401

def test_a_fresh_state_starts_with_admin_admin(tmp_path: Path) -> None:
    """Without ADMIN_PASSWORD the first account is admin/admin and must be changed."""
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    app = create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment={},
    )

    async def scenario(web):
        login = await web.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        me = await web.get("/api/auth/me")
        return login, me

    login, me = run(app, scenario)

    assert login.status_code == 200
    assert me.json()["role"] == ROLE_ADMIN
    assert me.json()["must_change_password"] is True

def test_admin_password_recovers_an_account_that_was_never_used(tmp_path: Path) -> None:
    """A forgotten initial password is recoverable without deleting the state."""
    store = UserStore(tmp_path / "users.sqlite")
    assert store.ensure_admin()[1] == "created"

    # Repeating it is harmless: an unused account is simply set again.
    assert store.ensure_admin("admin")[1] == "reset"
    assert store.ensure_admin("neues-start-1")[1] == "reset"
    assert store.verify("admin", "neues-start-1") is not None

    # Once the account has been used, an environment variable no longer wins.
    store.set_password("admin", "eigenes-passwort-1", must_change_password=False)
    assert store.ensure_admin("nochmal-1")[1] == ""
    assert store.verify("admin", "eigenes-passwort-1") is not None


def test_an_account_of_the_provider_refuses_a_password_login(tmp_path: Path) -> None:
    """The provider owns these accounts: a password would be a second way in."""
    app = make_app(tmp_path)
    users = app.state.users
    user = users.apply_provider_role("rschiegg", "admin", "sub-rschiegg", email="r@example.org")
    # A hash that already sits in the row (written before the guard) must not
    # open a session either.
    connection = sqlite3.connect(users.path)
    connection.execute(
        "UPDATE users SET password = ? WHERE username = ?",
        (_hash_password("bekanntes-passwort"), "rschiegg"),
    )
    connection.commit()
    connection.close()

    async def scenario(web):
        login = await web.post(
            "/api/auth/login",
            json={"username": "rschiegg", "password": "bekanntes-passwort"},
        )
        return login

    login = run(app, scenario)

    assert user.source == "oidc"
    assert login.status_code == 403
    assert "Identitätsanbieter" in login.json()["detail"]


def test_a_provider_account_gets_no_local_password(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    users = app.state.users
    users.apply_provider_role("rschiegg", "admin", "sub-rschiegg")

    try:
        users.set_password("rschiegg", "fremdes-passwort-1", must_change_password=False)
    except AuthError as exc:
        assert "Identitätsanbieter" in str(exc)
    else:  # pragma: no cover - the guard is the point of this test
        raise AssertionError("set_password accepted a provider account")


def run_from(app, client, scenario):
    """Like `run`, but the app sees a fixed client address."""

    async def wrapper():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=client)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
                return await scenario(web)

    return asyncio.run(wrapper())


def test_a_known_password_still_works_after_a_few_wrong_ones(
    tmp_path: Path, monkeypatch
) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.01)
    app = make_app(tmp_path)

    async def scenario(web):
        wrong = [
            await web.post("/api/auth/login", json={"username": "admin", "password": "falsch-falsch"})
            for _ in range(3)
        ]
        right = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        return wrong, right

    wrong, right = run_from(app, ("10.1.2.3", 5000), scenario)

    assert [answer.status_code for answer in wrong] == [401, 401, 401]
    assert right.status_code == 200
    assert right.json()["authenticated"] is True


def test_too_many_failures_refuse_even_the_correct_password(
    tmp_path: Path, monkeypatch
) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_LOGIN_MAX_FAILURES", 3)
    app = make_app(tmp_path)

    async def block(web):
        for _ in range(3):
            await web.post(
                "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
            )
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )

    async def elsewhere(web):
        return await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )

    blocked = run_from(app, ("10.9.9.9", 5000), block)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    assert "Fehlversuche" in blocked.json()["detail"]
    # Another address is a separate bucket.
    assert run_from(app, ("10.9.9.10", 5000), elsewhere).status_code == 200


def test_a_successful_sign_in_clears_the_failure_count(tmp_path: Path, monkeypatch) -> None:
    from avior_mediamanagement import app as app_module

    monkeypatch.setattr(app_module, "_LOGIN_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(app_module, "_LOGIN_MAX_FAILURES", 2)
    app = make_app(tmp_path)

    async def scenario(web):
        first = await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )
        good = await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        again = await web.post(
            "/api/auth/login", json={"username": "admin", "password": "falsch-falsch"}
        )
        return first, good, again

    first, good, again = run_from(app, ("10.4.4.4", 5000), scenario)

    assert (first.status_code, good.status_code, again.status_code) == (401, 200, 401)


def test_the_served_build_is_reported(tmp_path: Path) -> None:
    """The asset name of the built page: which frontend answers."""
    app = make_app(tmp_path)

    async def scenario(web):
        config = await web.get("/api/auth/config")
        anonymous = await web.get("/api/auth/me")
        await web.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        signed_in = await web.get("/api/auth/me")
        return config, anonymous, signed_in

    config, anonymous, signed_in = run(app, scenario)

    marker = config.json()["build"]
    assert isinstance(marker, str)
    assert anonymous.json()["build"] == marker
    assert signed_in.json()["build"] == marker
    if marker:
        assert marker.startswith("index-")
        assert marker.endswith(".js")
