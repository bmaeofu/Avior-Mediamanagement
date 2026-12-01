"""Single sign-on against a real HTTP identity provider (mocked, but on the wire)."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote

import httpx
import pytest
import uvicorn

pytestmark = pytest.mark.slow
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc import jwt
from joserfc.jwk import RSAKey

from avior_mediamanagement.app import create_app
from avior_mediamanagement.auth import ROLE_ADMIN, ROLE_RO, ROLE_TI

from tests.test_app import FakeAviorDb, FakeDvbms, empty_library, write_config

# One certificate store for every client in this module: httpx builds
# its own per client, which costs ~260 ms each on Windows.
VERIFY = ssl.create_default_context()

CLIENT_ID = "timercontrol"
CLIENT_SECRET = "geheim"
ADMIN_GROUP = "rc-timercontrol-admins"
USER_GROUP = "rc-timercontrol-users"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MockIdp:
    """Discovery, authorize, token and userinfo in one small FastAPI app."""

    def __init__(self) -> None:
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.key = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
        self.codes: dict[str, dict[str, str]] = {}
        self.claims = {"sub": "user-1", "preferred_username": "anna", "groups": [USER_GROUP]}
        app = FastAPI()

        @app.get("/.well-known/openid-configuration")
        async def discovery():
            return {
                "issuer": self.base,
                "authorization_endpoint": f"{self.base}/authorize",
                "token_endpoint": f"{self.base}/token",
                "userinfo_endpoint": f"{self.base}/userinfo",
                "jwks_uri": f"{self.base}/jwks",
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
            }

        @app.get("/jwks")
        async def jwks():
            return {"keys": [self.key.as_dict(private=False)]}

        @app.get("/authorize")
        async def authorize(request: Request):
            params = request.query_params
            code = f"code-{len(self.codes) + 1}"
            self.codes[code] = {
                "nonce": params.get("nonce", ""),
                "redirect_uri": params.get("redirect_uri", ""),
                "challenge": params.get("code_challenge", ""),
            }
            return RedirectResponse(
                f"{params['redirect_uri']}?code={code}&state={params.get('state', '')}",
                status_code=302,
            )

        @app.post("/token")
        async def token(request: Request):
            # No python-multipart in the test dependencies: the body is a form.
            body = (await request.body()).decode("utf-8")
            form = dict(part.split("=", 1) for part in body.split("&") if "=" in part)
            entry = self.codes.get(unquote(form.get("code", "")))
            if entry is None:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            claims = {
                **self.claims,
                "iss": self.base,
                "aud": CLIENT_ID,
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "nonce": entry["nonce"],
            }
            id_token = jwt.encode({"alg": "RS256", "kid": self.key.kid}, claims, self.key)
            return {
                "access_token": "access-1",
                "token_type": "Bearer",
                "expires_in": 300,
                "id_token": id_token,
            }

        @app.get("/userinfo")
        async def userinfo():
            return dict(self.claims)

        self.app = app
        self._thread: threading.Thread | None = None
        self._server: uvicorn.Server | None = None

    def start(self) -> None:
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("the mock provider did not start")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True


@pytest.fixture(scope="module")
def idp() -> Iterator[MockIdp]:
    """One provider for the whole module: starting uvicorn costs half a second."""
    provider = MockIdp()
    provider.start()
    try:
        yield provider
    finally:
        provider.stop()


class RunningApp:
    def __init__(self, app) -> None:
        self.app = app
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "RunningApp":
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        return self

    def __exit__(self, *exc) -> None:
        self._server.should_exit = True


def build_app(tmp_path: Path, idp: MockIdp, *, redirect_port: int, **extra_env: str):
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    environment = {
        "OIDC_ISSUER": idp.base,
        "OIDC_CLIENT_ID": CLIENT_ID,
        "OIDC_CLIENT_SECRET": CLIENT_SECRET,
        "OIDC_REDIRECT_URL": f"http://127.0.0.1:{redirect_port}/api/auth/oidc/callback",
        "OIDC_SCOPE": "openid profile email",
        "SESSION_SECRET": "test-session-secret",
    }
    environment.update(extra_env)
    return create_app(
        config_path,
        tmp_path / "state",
        client=FakeDvbms(),
        avior_db=FakeAviorDb(),
        library_scanner=empty_library,
        start_scheduler=False,
        environment=environment,
    )


def build_running(tmp_path: Path, idp: MockIdp, **extra_env: str) -> RunningApp:
    port = free_port()
    app = build_app(tmp_path, idp, redirect_port=port, **extra_env)
    runner = RunningApp(app)
    runner.port = port
    runner.base = f"http://127.0.0.1:{port}"
    return runner


def sign_in(runner: RunningApp) -> str | None:
    """Walk the whole flow and hand back the session cookie it produced."""
    with httpx.Client(base_url=runner.base, follow_redirects=True, timeout=20, verify=VERIFY) as client:
        client.get("/api/auth/oidc/start")
        return client.cookies.get("dvb_session")


def test_the_admin_group_gets_the_admin_role(tmp_path: Path, idp: MockIdp) -> None:
    idp.claims = {"sub": "u-admin", "preferred_username": "chef", "groups": [ADMIN_GROUP]}
    runner = build_running(tmp_path, idp)

    with runner as server:
        cookie = sign_in(server)
        with httpx.Client(base_url=server.base, timeout=20, verify=VERIFY) as client:
            client.cookies.set("dvb_session", cookie)
            me = client.get("/api/auth/me").json()
            users = client.get("/api/users")

    assert cookie, "the callback must hand out a session"
    assert me["authenticated"] is True
    assert me["username"] == "chef"
    assert me["role"] == ROLE_ADMIN
    assert users.status_code == 200


def test_the_user_group_keeps_the_fine_grained_role(tmp_path: Path, idp: MockIdp) -> None:
    idp.claims = {"sub": "u-1", "preferred_username": "anna", "groups": [USER_GROUP]}
    runner = build_running(tmp_path, idp)

    with runner as server:
        cookie = sign_in(server)
        with httpx.Client(base_url=server.base, timeout=20, verify=VERIFY) as client:
            client.cookies.set("dvb_session", cookie)
            first = client.get("/api/auth/me").json()

        # An administrator promotes the account inside the service - the provider
        # said "user" and has nothing to say about the finer level.
        store = server.app.state.users
        store.set_role("anna", ROLE_TI)

        cookie = sign_in(server)
        with httpx.Client(base_url=server.base, timeout=20, verify=VERIFY) as client:
            client.cookies.set("dvb_session", cookie)
            second = client.get("/api/auth/me").json()

    assert first["role"] == ROLE_RO
    assert second["role"] == ROLE_TI


def test_an_account_without_a_group_is_refused(tmp_path: Path, idp: MockIdp) -> None:
    idp.claims = {"sub": "u-x", "preferred_username": "fremd", "groups": ["irgendwas"]}
    runner = build_running(tmp_path, idp)

    with runner as server:
        with httpx.Client(base_url=server.base, follow_redirects=False, timeout=20) as client:
            start = client.get("/api/auth/oidc/start")
            hop = httpx.get(start.headers["location"], follow_redirects=False, timeout=20, verify=VERIFY)
            callback = client.get(hop.headers["location"])

    assert callback.status_code == 302
    assert "oidc_error=no_group" in callback.headers["location"]
    assert client.cookies.get("dvb_session") is None


def test_the_local_login_can_be_switched_off(tmp_path: Path, idp: MockIdp) -> None:
    runner = build_running(tmp_path, idp, OIDC_LOCAL_LOGIN="false")

    with runner as server:
        with httpx.Client(base_url=server.base, timeout=20, verify=VERIFY) as client:
            refused = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
            config = client.get("/api/auth/config").json()

    assert refused.status_code == 403
    assert config["oidc_enabled"] is True
    assert config["local_login"] is False


def test_an_empty_key_set_is_explained() -> None:
    """authlib says `'keys'`; the operator needs to know what to change."""
    from avior_mediamanagement.oidc import callback_error_text

    text = callback_error_text(KeyError("keys"))
    assert "JWKS" in text
    assert "Signing Key" in text
    # Everything else stays as the provider phrased it.
    assert callback_error_text(ValueError("invalid_scope")) == "invalid_scope"
