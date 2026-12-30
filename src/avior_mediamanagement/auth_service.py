"""Authentication, authorization, rate limiting, OIDC, and account routes.

Keeps access control, login throttling, admin-token handling, password policy
checks, and user-management endpoints in one place so `app.py` stays focused on
the media and timer APIs.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Mapping
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from .auth import (
    ROLE_ADMIN,
    ROLE_RO,
    ROLE_TI,
    SESSION_COOKIE,
    AuthError,
    User,
    UserStore,
    password_expired,
    password_problems,
)
from .config import ConfigError, PasswordPolicy
from .oidc import (
    OidcSettings,
    build_oauth,
    callback_error_text,
    groups_of,
    provider_role,
    session_secret,
)

# Guessing a password costs time and then locks the client out for a window.
# Keyed by the direct peer address: forwarded headers are client-controlled.
LOGIN_WINDOW_SECONDS = 300
LOGIN_FREE_FAILURES = 3
LOGIN_DELAY_SECONDS = 1.5
LOGIN_MAX_FAILURES = 10
LOGIN_TRACKED_CLIENTS = 10_000

# Which endpoint a role may call, by path prefix and HTTP method. Admin is
# omitted on purpose because it may call everything. Anything unlisted is
# refused, so new endpoints stay admin-only until explicitly opened.
ACCESS: dict[str, dict[str, frozenset[str]]] = {
    ROLE_RO: {
        "/api/status": frozenset({"GET"}),
        # Configuration is readable for every role; editing requires an admin.
        "/api/config": frozenset({"GET"}),
        "/api/channels": frozenset({"GET"}),
        # Search and play recordings; changes to the library stay closed.
        "/api/library": frozenset({"GET"}),
        "/api/library/stream-token": frozenset({"POST"}),
        # Marks belong to the account that set them, so every role writes its own.
        "/api/library/marks": frozenset({"GET", "POST"}),
        "/api/timers": frozenset({"GET"}),
        "/api/log": frozenset({"GET"}),
        "/api/chat": frozenset({"POST"}),
        "/api/chat/page": frozenset({"POST"}),
        "/api/ai/search": frozenset({"POST"}),
        "/api/ai/assist": frozenset({"POST"}),
        "/api/chats": frozenset({"GET", "DELETE"}),
        "/api/play-helper.cmd": frozenset({"GET"}),
        "/api/mediathek": frozenset({"GET"}),
        "/api/mediathek/channels": frozenset({"GET"}),
        "/api/mediathek/topics": frozenset({"GET"}),
    },
    ROLE_TI: {
        "/api/status": frozenset({"GET"}),
        "/api/config": frozenset({"GET"}),
        "/api/channels": frozenset({"GET"}),
        "/api/library": frozenset({"GET"}),
        "/api/library/stream-token": frozenset({"POST"}),
        "/api/library/metadata-progress": frozenset({"GET"}),
        # Marks belong to the account that set them, so planners write their own.
        "/api/library/marks": frozenset({"GET", "POST"}),
        "/api/timers": frozenset({"GET", "POST", "DELETE"}),
        "/api/log": frozenset({"GET"}),
        "/api/chat": frozenset({"POST"}),
        "/api/chat/page": frozenset({"POST"}),
        "/api/ai/search": frozenset({"POST"}),
        "/api/ai/assist": frozenset({"POST"}),
        "/api/chats": frozenset({"GET", "DELETE"}),
        "/api/play-helper.cmd": frozenset({"GET"}),
        "/api/mediathek": frozenset({"GET"}),
        "/api/mediathek/channels": frozenset({"GET"}),
        "/api/mediathek/topics": frozenset({"GET"}),
        "/api/decisions": frozenset({"GET"}),
        "/api/includes": frozenset({"GET", "POST", "DELETE"}),
        "/api/exclusions": frozenset({"GET", "POST", "DELETE"}),
        "/api/plan-summary": frozenset({"GET"}),
        "/api/planned": frozenset({"GET"}),
        "/api/series-episodes": frozenset({"GET"}),
        "/api/lookup": frozenset({"GET"}),
        "/api/replan": frozenset({"POST"}),
    },
}

_PUBLIC_AUTH_PATHS = frozenset(
    {
        "/api/auth/token-login",
        "/api/auth/me",
        "/api/auth/config",
        "/api/auth/password",
        "/api/auth/logout",
        "/api/health",
    }
)

_SELF_AUTH_PATHS = frozenset(
    {
        "/api/auth/me",
        "/api/auth/logout",
        "/api/auth/password",
        "/api/auth/config",
    }
)


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenLoginRequest(BaseModel):
    token: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


class RoleUpdate(BaseModel):
    role: str


class PlayModeUpdate(BaseModel):
    play_mode: str


class PlayWindowUpdate(BaseModel):
    play_window_start: str
    play_window_end: str


class UserCreate(BaseModel):
    username: str
    role: str
    password: str


class PasswordReset(BaseModel):
    password: str


class PasswordPolicyUpdate(BaseModel):
    min_length: int
    require_letter: bool
    require_digit: bool
    require_symbol: bool
    allowed_symbols: str
    max_age_days: int


def _resolve_float(value: float | Callable[[], float]) -> float:
    return float(value() if callable(value) else value)


def _resolve_int(value: int | Callable[[], int]) -> int:
    return int(value() if callable(value) else value)


class LoginThrottle:
    """Per-client rate limiter for password and admin-token sign-in attempts.

    After `free_failures` misses, callers wait `delay_seconds` before receiving
    an error. Once `max_failures` is reached within `window_seconds`, further
    attempts receive HTTP 429 until the window expires.
    """

    def __init__(
        self,
        *,
        window_seconds: float | Callable[[], float] = LOGIN_WINDOW_SECONDS,
        free_failures: int | Callable[[], int] = LOGIN_FREE_FAILURES,
        delay_seconds: float | Callable[[], float] = LOGIN_DELAY_SECONDS,
        max_failures: int | Callable[[], int] = LOGIN_MAX_FAILURES,
        tracked_clients: int | Callable[[], int] = LOGIN_TRACKED_CLIENTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_seconds = window_seconds
        self._free_failures = free_failures
        self._delay_seconds = delay_seconds
        self._max_failures = max_failures
        self._tracked_clients = tracked_clients
        self._clock = clock
        # One bucket per client address: (monotonic expiry, failure count).
        self._failures: dict[str, tuple[float, int]] = {}

    @staticmethod
    def client_key(request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def _prune_expired(self, now: float) -> None:
        for key, (expires_at, _failures) in list(self._failures.items()):
            if now >= expires_at:
                del self._failures[key]

    def _trim_excess(self) -> None:
        limit = max(0, _resolve_int(self._tracked_clients))
        if len(self._failures) > limit:
            # Drop the oldest entries so a stream of addresses cannot grow the map unbounded.
            excess = len(self._failures) - limit
            for key in list(self._failures.keys())[:excess]:
                del self._failures[key]

    def prune(self, now: float | None = None) -> None:
        current = self._clock() if now is None else now
        self._prune_expired(current)
        self._trim_excess()

    def check(self, client: str) -> int | None:
        """Return Retry-After seconds if `client` is locked out, else None."""
        now = self._clock()
        self.prune(now)
        expires_at, failures = self._failures.get(client, (now, 0))
        if failures >= _resolve_int(self._max_failures):
            return max(1, int(expires_at - now))
        return None

    def record_failure(self, client: str) -> float:
        """Record one failed attempt and return the delay in seconds to wait."""
        now = self._clock()
        self._prune_expired(now)
        _expires_at, failures = self._failures.get(client, (now, 0))
        updated = failures + 1
        self._failures[client] = (now + _resolve_float(self._window_seconds), updated)
        self._trim_excess()
        if updated > _resolve_int(self._free_failures):
            return _resolve_float(self._delay_seconds)
        return 0.0

    def clear(self, client: str) -> None:
        """Reset failure tracking for `client` after a successful sign-in."""
        self._failures.pop(client, None)

    @staticmethod
    def blocked_response(wait: int) -> JSONResponse:
        return JSONResponse(
            {
                "detail": "Zu viele Fehlversuche; bitte später erneut versuchen",
                "retry_after": wait,
            },
            status_code=429,
            headers={"Retry-After": str(wait)},
        )


def format_auth_block(policy: PasswordPolicyUpdate) -> str:
    """Format the `auth:` YAML block so the rest of config.yaml keeps its comments."""
    lines = [
        "auth:",
        "  # Edited in the Accounts tab; the only place that writes these values.",
        "  password:",
        f"    min_length: {policy.min_length}",
        f"    require_letter: {str(policy.require_letter).lower()}",
        f"    require_digit: {str(policy.require_digit).lower()}",
        f"    require_symbol: {str(policy.require_symbol).lower()}",
        f"    allowed_symbols: {json.dumps(policy.allowed_symbols)}",
        f"    max_age_days: {policy.max_age_days}",
        "",
    ]
    return "\n".join(lines)


def replace_auth_section(content: str, block: str) -> str:
    """Replace or append the top-level `auth:` section in `config.yaml`."""
    lines = content.splitlines()
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip() == "auth:" and not line.startswith(" ")
        ),
        None,
    )
    if start is None:
        return content.rstrip("\n") + "\n\n" + block
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line and not line.startswith((" ", "\t", "#")):
            end = index
            break
    before = lines[:start]
    after = lines[end:]
    trailing = "\n" if content.endswith("\n") else ""
    return "\n".join(before + block.rstrip("\n").splitlines() + [""] + after) + trailing


class AuthService:
    """Cohesive authentication, authorization, OIDC, and password-policy service."""

    def __init__(
        self,
        *,
        users: UserStore,
        oidc_settings: OidcSettings,
        admin_token: str = "",
        require_auth: bool = True,
        throttle: LoginThrottle | None = None,
        password_policy_getter: Callable[[], PasswordPolicy] | None = None,
        play_timezone_getter: Callable[[], str] | None = None,
        deploy_marker: Callable[[], str] | None = None,
        deploy_full_marker: Callable[[], str] | None = None,
        deploy_source_marker: Callable[[], str] | None = None,
        library_marker: Callable[[], str] | None = None,
    ) -> None:
        self.users = users
        self.oidc_settings = oidc_settings
        self.oauth = build_oauth(oidc_settings) if oidc_settings.enabled else None
        self.admin_token = admin_token.strip()
        self.token_admin_user: User | None = (
            User(
                username="admin-token",
                role=ROLE_ADMIN,
                must_change_password=False,
                source="token",
                subject="token:admin",
            )
            if self.admin_token
            else None
        )
        # Bind token sessions to the SHA-256 prefix of ADMIN_TOKEN so rotating
        # or clearing the variable invalidates existing token sessions immediately.
        self.token_session_key = (
            f"__admin_token__:{hashlib.sha256(self.admin_token.encode('utf-8')).hexdigest()[:16]}"
            if self.admin_token
            else ""
        )
        self._extra_session_users: dict[str, User] | None = (
            {self.token_session_key: self.token_admin_user}
            if self.token_admin_user is not None and self.token_session_key
            else None
        )
        self.throttle = throttle or LoginThrottle()
        self.require_auth = require_auth
        self._password_policy_getter = password_policy_getter or PasswordPolicy
        self._play_timezone_getter = play_timezone_getter or (lambda: "Europe/Berlin")
        self._deploy_marker = deploy_marker or (lambda: "")
        self._deploy_full_marker = deploy_full_marker or self._deploy_marker
        self._deploy_source_marker = deploy_source_marker or (lambda: "")
        self._library_marker = library_marker or (lambda: "")

    def bootstrap_admin(self, environment: Mapping[str, str]) -> None:
        """Create or recover the initial admin account and log the outcome."""
        override = environment.get("ADMIN_PASSWORD")
        first_admin, action = self.users.ensure_admin(override)
        if action == "created" and first_admin is not None:
            # Printed plainly so the operator can sign in on first boot; the first
            # sign-in must replace it, and ADMIN_PASSWORD overrides the default.
            source = "ADMIN_PASSWORD" if override else "Standard"
            print(
                f"[auth] Erstes Konto {first_admin.username!r} angelegt "
                f"({source}), Startpasswort: {override or 'admin'}",
                flush=True,
            )
        elif action == "reset" and first_admin is not None:
            # Never-used account: the operator set ADMIN_PASSWORD to recover access.
            print(
                f"[auth] Startpasswort von {first_admin.username!r} aus ADMIN_PASSWORD gesetzt "
                "(das Konto wurde nie benutzt)",
                flush=True,
            )

    def install_oidc_session_middleware(
        self,
        app: FastAPI,
        environment: Mapping[str, str],
        state_dir: Path,
    ) -> None:
        """Install Starlette's SessionMiddleware for Authlib's OIDC handshake."""
        if not self.oidc_settings.enabled:
            return
        # Imported lazily so a deployment without single sign-on starts even when
        # `itsdangerous` is absent.
        try:
            from starlette.middleware.sessions import SessionMiddleware
        except ModuleNotFoundError as exc:  # pragma: no cover - deployment guard
            raise RuntimeError(
                "Single Sign-on braucht das Paket 'itsdangerous' "
                "(pip install itsdangerous)"
            ) from exc
        # Authlib stores state and nonce here while the browser is at the provider.
        app.add_middleware(
            SessionMiddleware,
            secret_key=session_secret(environment, state_dir),
            session_cookie="dvb_oidc",
            max_age=600,
            same_site="lax",
            https_only=False,
        )

    def current_user(self, request: Request) -> User | None:
        """Resolve the signed-in user from a Bearer admin token or session cookie."""
        if self.admin_token and self.token_admin_user is not None:
            auth_header = request.headers.get("authorization", "")
            scheme, _, credential = auth_header.partition(" ")
            if (
                scheme.casefold() == "bearer"
                and credential
                and hmac.compare_digest(credential.strip(), self.admin_token)
            ):
                return self.token_admin_user
        cookie = request.cookies.get(SESSION_COOKIE)
        return self.users.session_user(cookie, extra_users=self._extra_session_users)

    def is_allowed(self, role: str, method: str, path: str) -> bool:
        """Return whether `role` may call `method` on `path`."""
        if role == ROLE_ADMIN:
            return True
        if path in _SELF_AUTH_PATHS:
            return True
        for prefix, methods in ACCESS.get(role, {}).items():
            if method not in methods:
                continue
            if path == prefix or (prefix != "/api/chat" and path.startswith(prefix + "/")):
                return True
        return False

    def is_password_expired(self, user: User) -> bool:
        """True when a local account's password exceeds the configured max age."""
        if user.source != "local":
            return False
        policy = self._password_policy_getter()
        return password_expired(user.password_changed_at, policy.max_age_days)

    async def enforce_access(self, request: Request, call_next):
        """HTTP middleware enforcing authentication, role rules, and password expiry."""
        if not self.require_auth:
            return await call_next(request)
        if request.method in {"GET", "HEAD"} and re.fullmatch(
            r"/api/library/stream/[A-Za-z0-9_-]{43}/[^/\\]+", request.scope["path"]
        ):
            return await call_next(request)
        path = request.url.path.rstrip("/") or "/"
        if (
            path.startswith("/api/auth/login")
            or path.startswith("/api/auth/oidc/")
            or path in _PUBLIC_AUTH_PATHS
        ):
            return await call_next(request)
        if not path.startswith("/api/"):
            # Static assets, the SPA shell, and the play helper stay open so the
            # login screen can load before anybody is signed in.
            return await call_next(request)
        user = self.current_user(request)
        if user is None:
            return JSONResponse({"detail": "Anmeldung erforderlich"}, status_code=401)
        if not self.is_allowed(user.role, request.method, path):
            return JSONResponse({"detail": "Kein Zugriff für diese Rolle"}, status_code=403)
        # An expired or initial password blocks every API call except changing it.
        if user.source == "local" and (
            user.must_change_password or self.is_password_expired(user)
        ):
            return JSONResponse(
                {
                    "detail": (
                        "Das Passwort ist abgelaufen oder noch das Startpasswort; "
                        "bitte zuerst ändern"
                    )
                },
                status_code=403,
            )
        return await call_next(request)

    def set_session_cookie(self, response: Response, token: str) -> None:
        # Plain HTTP on the LAN: setting `secure=True` would stop browsers from
        # sending the cookie back.
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="lax",
            path="/",
            max_age=7 * 24 * 3600,
        )

    def movie_db_user_headers(self, user: User) -> dict[str, str]:
        """Identity headers forwarded to the film database container."""
        # This service decides who administers the stack; a local administrator
        # therefore receives the configured admin group here.
        groups = list(user.groups)
        if self.oidc_settings.admin_group and user.role == ROLE_ADMIN:
            existing = {entry.casefold() for entry in groups}
            if self.oidc_settings.admin_group.casefold() not in existing:
                groups.append(self.oidc_settings.admin_group)
        return {
            "x-user-id": user.identity(),
            "x-user-name": user.username,
            "x-user-email": user.email,
            "x-user-groups": ",".join(groups),
            # The client hides the controls whose writes the proxy refuses.
            "x-user-read-only": "1" if user.role == ROLE_RO else "0",
        }

    def password_policy(self) -> dict[str, object]:
        policy = self._password_policy_getter()
        return {
            "min_length": policy.min_length,
            "require_letter": policy.require_letter,
            "require_digit": policy.require_digit,
            "require_symbol": policy.require_symbol,
            "allowed_symbols": policy.allowed_symbols,
            "max_age_days": policy.max_age_days,
        }

    def check_password(self, password: str) -> None:
        policy = self._password_policy_getter()
        problems = password_problems(
            password,
            min_length=policy.min_length,
            require_letter=policy.require_letter,
            require_digit=policy.require_digit,
            require_symbol=policy.require_symbol,
            allowed_symbols=policy.allowed_symbols,
        )
        if problems:
            raise HTTPException(
                status_code=422,
                detail="Das Passwort braucht " + ", ".join(problems) + ".",
            )

    def user_payload(self, user: User) -> dict[str, object]:
        policy = self._password_policy_getter()
        expires_in_days: int | None
        if policy.max_age_days <= 0 or not user.password_changed_at:
            expires_in_days = None
        else:
            changed = datetime.fromisoformat(user.password_changed_at)
            if changed.tzinfo is None:
                changed = changed.replace(tzinfo=timezone.utc)
            elapsed_days = int((datetime.now(timezone.utc) - changed).total_seconds() // 86400)
            expires_in_days = max(0, policy.max_age_days - elapsed_days)
        return {
            "username": user.username,
            "role": user.role,
            "source": user.source,
            "must_change_password": user.must_change_password or self.is_password_expired(user),
            "password_changed_at": user.password_changed_at or None,
            "password_expires_in_days": expires_in_days,
            "play_mode": user.play_mode if self.require_auth else "smb",
            "play_timezone": self._play_timezone_getter(),
            "play_window_start": user.play_window_start,
            "play_window_end": user.play_window_end,
        }

    def session_payload(self, user: User | None) -> dict[str, object]:
        payload: dict[str, object] = {"authenticated": user is not None, **self.build_auth_marker()}
        if user is not None:
            payload.update(self.user_payload(user))
        return payload

    def build_auth_marker(self) -> dict[str, str]:
        return {
            "deploy": self._deploy_marker(),
            "deploy_full": self._deploy_full_marker(),
            "deploy_source": self._deploy_source_marker(),
            "library": self._library_marker(),
        }


def create_auth_router(
    auth: AuthService,
    *,
    config_path: Path,
    config_revision: Callable[[Path], str],
    update_config: Callable[[str], Awaitable[None]],
) -> APIRouter:
    """Register all auth, OIDC, password-policy, and user-management routes."""
    router = APIRouter()

    @router.post("/api/auth/login")
    async def post_login(payload: LoginRequest, http_request: Request):
        if not auth.oidc_settings.local_login:
            raise HTTPException(
                status_code=403,
                detail="Die Anmeldung mit Passwort ist abgeschaltet; bitte über den Identitätsanbieter anmelden",
            )
        client = auth.throttle.client_key(http_request)
        wait = auth.throttle.check(client)
        if wait is not None:
            return auth.throttle.blocked_response(wait)
        user = auth.users.verify(payload.username, payload.password)
        if user is None or user.source == "oidc":
            delay = auth.throttle.record_failure(client)
            if delay > 0:
                await asyncio.sleep(delay)
            if user is None:
                raise HTTPException(
                    status_code=401, detail="Benutzername oder Passwort ist falsch"
                )
            # The identity provider provisions this account; a local password would
            # bypass its lockout, policies, and MFA.
            raise HTTPException(
                status_code=403,
                detail="Dieses Konto wird über den Identitätsanbieter verwaltet",
            )
        auth.throttle.clear(client)
        token = auth.users.open_session(user)
        answer = JSONResponse(auth.session_payload(user))
        auth.set_session_cookie(answer, token)
        return answer

    @router.post("/api/auth/token-login")
    async def post_token_login(payload: TokenLoginRequest, http_request: Request):
        if not auth.admin_token or auth.token_admin_user is None:
            raise HTTPException(
                status_code=403,
                detail="Die Anmeldung mit Admin-Token ist nicht aktiviert",
            )
        client = auth.throttle.client_key(http_request)
        wait = auth.throttle.check(client)
        if wait is not None:
            return auth.throttle.blocked_response(wait)
        candidate = payload.token.strip()
        if not candidate or not hmac.compare_digest(candidate, auth.admin_token):
            delay = auth.throttle.record_failure(client)
            if delay > 0:
                await asyncio.sleep(delay)
            raise HTTPException(status_code=401, detail="Admin-Token ist ungültig")
        auth.throttle.clear(client)
        session_token = auth.users.open_session_for(auth.token_session_key)
        answer = JSONResponse(auth.session_payload(auth.token_admin_user))
        auth.set_session_cookie(answer, session_token)
        return answer

    @router.post("/api/auth/logout")
    async def post_logout(request: Request):
        auth.users.drop_session(request.cookies.get(SESSION_COOKIE))
        answer = JSONResponse({"authenticated": False})
        answer.delete_cookie(SESSION_COOKIE, path="/")
        return answer

    @router.get("/api/auth/me")
    async def get_me(request: Request):
        return auth.session_payload(auth.current_user(request))

    @router.post("/api/auth/password")
    async def post_password(payload: PasswordChange, http_request: Request):
        user = auth.current_user(http_request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if user.source == "oidc":
            raise HTTPException(
                status_code=403,
                detail="Dieses Konto wird über den Identitätsanbieter verwaltet",
            )
        if user.source == "token":
            raise HTTPException(
                status_code=403,
                detail="Eine Anmeldung mit Admin-Token hat kein lokales Passwort",
            )
        # Re-checking the current password keeps a borrowed browser from taking over the account.
        if auth.users.verify(user.username, payload.current_password) is None:
            raise HTTPException(status_code=403, detail="Das aktuelle Passwort ist falsch")
        auth.check_password(payload.new_password)
        try:
            updated = auth.users.set_password(
                user.username, payload.new_password, must_change_password=False
            )
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Changing a password drops all sessions for the account; hand this browser a
        # fresh cookie so the page stays signed in.
        answer = JSONResponse(auth.session_payload(updated))
        auth.set_session_cookie(answer, auth.users.open_session(updated))
        return answer

    @router.get("/api/auth/config")
    async def get_auth_config():
        """Public capabilities shown on the login screen."""
        return {
            "local_login": auth.oidc_settings.local_login,
            "token_login": bool(auth.admin_token),
            "oidc_enabled": auth.oidc_settings.enabled,
            "oidc_login_url": "/api/auth/oidc/start",
            "password": auth.password_policy(),
            **auth.build_auth_marker(),
        }

    @router.get("/api/auth/oidc/start")
    async def get_oidc_start(request: Request):
        if auth.oauth is None:
            raise HTTPException(status_code=404, detail="Single Sign-on ist nicht aktiviert")
        try:
            return await auth.oauth.oidc.authorize_redirect(
                request, auth.oidc_settings.redirect_url
            )
        except Exception as exc:  # noqa: BLE001 - provider errors vary in shape
            raise HTTPException(
                status_code=502,
                detail=f"Der Identitätsanbieter ist nicht erreichbar: {exc}",
            ) from exc

    @router.get("/api/auth/oidc/callback")
    async def get_oidc_callback(request: Request):
        """Complete the OIDC handshake, sync the user record, and start a session."""
        if auth.oauth is None:
            return RedirectResponse("/?oidc_error=disabled", status_code=302)
        try:
            token = await auth.oauth.oidc.authorize_access_token(request)
        except Exception as exc:  # noqa: BLE001 - authlib raises its own family
            return RedirectResponse(
                f"/?oidc_error={quote(callback_error_text(exc))}", status_code=302
            )
        claims = dict(token.get("userinfo") or {})
        if not claims:
            try:
                claims = dict(await auth.oauth.oidc.userinfo(token=token))
            except Exception as exc:  # noqa: BLE001
                return RedirectResponse(
                    f"/?oidc_error={quote(callback_error_text(exc))}", status_code=302
                )
        subject = str(claims.get("sub") or "")
        if not subject:
            return RedirectResponse("/?oidc_error=no_subject", status_code=302)
        granted = provider_role(claims, auth.oidc_settings)
        if granted is None:
            return RedirectResponse("/?oidc_error=no_group", status_code=302)
        username = str(
            claims.get(auth.oidc_settings.username_claim) or claims.get("email") or subject
        )
        try:
            user = auth.users.apply_provider_role(
                username,
                granted,
                subject,
                email=str(claims.get("email") or ""),
                groups=sorted(groups_of(claims, auth.oidc_settings)),
            )
        except AuthError as exc:
            return RedirectResponse(f"/?oidc_error={quote(str(exc))}", status_code=302)
        answer = RedirectResponse("/", status_code=302)
        auth.set_session_cookie(answer, auth.users.open_session(user))
        return answer

    @router.get("/api/password-policy")
    async def get_password_policy(response: Response):
        response.headers["X-Config-Revision"] = config_revision(config_path)
        return auth.password_policy()

    @router.put("/api/password-policy")
    async def put_password_policy(policy: PasswordPolicyUpdate):
        if policy.min_length < 8 or policy.min_length > 128:
            raise HTTPException(
                status_code=422, detail="Die Mindestlänge liegt zwischen 8 und 128"
            )
        if policy.max_age_days < 0 or policy.max_age_days > 3650:
            raise HTTPException(
                status_code=422, detail="Der Zeitraum liegt zwischen 0 und 3650 Tagen"
            )
        if policy.require_symbol and not policy.allowed_symbols.strip():
            raise HTTPException(
                status_code=422,
                detail="Ohne erlaubte Zeichen kann kein Sonderzeichen verlangt werden",
            )
        try:
            content = config_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"Konfiguration nicht lesbar: {exc}"
            ) from exc
        updated = replace_auth_section(content, format_auth_block(policy))
        try:
            await update_config(updated)
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return auth.password_policy() | {"revision": config_revision(config_path)}

    @router.get("/api/users")
    async def get_users():
        return {
            "users": [
                auth.user_payload(user) | {"created_at": user.created_at}
                for user in auth.users.list()
            ]
        }

    @router.post("/api/users")
    async def post_user(payload: UserCreate):
        auth.check_password(payload.password)
        try:
            created = auth.users.create(payload.username, payload.password, payload.role)
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"user": auth.user_payload(created) | {"created_at": created.created_at}}

    @router.delete("/api/users/{username}")
    async def delete_user(username: str):
        try:
            auth.users.delete(username)
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"removed": username}

    @router.post("/api/users/{username}/role")
    async def post_user_role(username: str, payload: RoleUpdate):
        try:
            updated = auth.users.set_role(username, payload.role)
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"user": auth.user_payload(updated) | {"created_at": updated.created_at}}

    @router.post("/api/users/{username}/play-mode")
    async def post_user_play_mode(username: str, payload: PlayModeUpdate):
        if not auth.require_auth:
            raise HTTPException(status_code=403, detail="Anmeldung erforderlich")
        try:
            updated = auth.users.set_play_mode(username, payload.play_mode)
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"user": auth.user_payload(updated) | {"created_at": updated.created_at}}

    @router.post("/api/users/{username}/play-window")
    async def post_user_play_window(username: str, payload: PlayWindowUpdate):
        try:
            updated = auth.users.set_play_window(
                username, payload.play_window_start, payload.play_window_end
            )
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"user": auth.user_payload(updated) | {"created_at": updated.created_at}}

    @router.post("/api/users/{username}/password")
    async def post_user_password(username: str, payload: PasswordReset):
        auth.check_password(payload.password)
        try:
            updated = auth.users.set_password(
                username, payload.password, must_change_password=True
            )
        except AuthError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"user": auth.user_payload(updated) | {"created_at": updated.created_at}}

    return router
