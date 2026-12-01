"""Single sign-on through an OpenID Connect provider.

The flow is handled by Authlib's Starlette client - discovery, state, nonce and
PKCE are its job, not ours. Everything that configures it comes from the
environment, because a client secret is a deployment fact and not something that
belongs in a YAML file next to the channel whitelist:

| Variable | Meaning |
| --- | --- |
| `OIDC_ISSUER` | discovery base, e.g. `https://auth.example.com/application/o/timercontrol/` |
| `OIDC_CLIENT_ID` · `OIDC_CLIENT_SECRET` | the client registered at the provider |
| `OIDC_REDIRECT_URL` | must match the registration, e.g. `https://timer.example/api/auth/oidc/callback` |
| `OIDC_SCOPE` | default `openid profile email groups` |
| `OIDC_ROLE_CLAIM` | claim carrying group names, default `groups` |
| `OIDC_USERNAME_CLAIM` | default `preferred_username` |
| `OIDC_ADMIN_GROUP` · `OIDC_USER_GROUP` | defaults `rc-timercontrol-admins` · `rc-timercontrol-users` |
| `OIDC_LOCAL_LOGIN` | `true` (default) keeps the password login as a way in |
| `SESSION_SECRET` | signs the short-lived handshake cookie; generated once and stored if unset |

The provider answers one question only: is this person an administrator, a user,
or nobody here. Which of the two user roles (`user_ti`, `user_ro`) an account
carries stays a decision of this service.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from authlib.integrations.starlette_client import OAuth

ADMIN_GROUP_DEFAULT = "rc-timercontrol-admins"
USER_GROUP_DEFAULT = "rc-timercontrol-users"


class OidcError(Exception):
    """A step the provider refused, with the text shown to the operator."""


@dataclass(frozen=True)
class OidcSettings:
    enabled: bool
    issuer: str
    client_id: str
    client_secret: str
    redirect_url: str
    scope: str
    role_claim: str
    username_claim: str
    admin_group: str
    user_group: str
    local_login: bool

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> "OidcSettings":
        def value(name: str, default: str = "") -> str:
            return (environment.get(name) or default).strip()

        issuer = value("OIDC_ISSUER")
        client_id = value("OIDC_CLIENT_ID")
        redirect_url = value("OIDC_REDIRECT_URL")
        explicit = value("OIDC_ENABLED", "auto").casefold()
        enabled = (
            explicit not in {"0", "false", "no", "off"}
            if explicit != "auto"
            else bool(issuer and client_id and redirect_url)
        )
        if enabled and not (issuer and client_id and redirect_url):
            raise OidcError(
                "OIDC ist aktiviert, aber OIDC_ISSUER, OIDC_CLIENT_ID und "
                "OIDC_REDIRECT_URL sind nicht alle gesetzt"
            )
        return cls(
            enabled=enabled,
            issuer=issuer.rstrip("/"),
            client_id=client_id,
            client_secret=value("OIDC_CLIENT_SECRET"),
            redirect_url=redirect_url,
            # `groups` is Authentik's custom scope mapping for the group list;
            # without it the provider sends no role at all.
            scope=value("OIDC_SCOPE", "openid profile email groups"),
            role_claim=value("OIDC_ROLE_CLAIM", "groups"),
            username_claim=value("OIDC_USERNAME_CLAIM", "preferred_username"),
            admin_group=value("OIDC_ADMIN_GROUP", ADMIN_GROUP_DEFAULT),
            user_group=value("OIDC_USER_GROUP", USER_GROUP_DEFAULT),
            local_login=value("OIDC_LOCAL_LOGIN", "true").casefold()
            not in {"0", "false", "no", "off"},
        )

    @property
    def metadata_url(self) -> str:
        return f"{self.issuer}/.well-known/openid-configuration"


def session_secret(environment: Mapping[str, str], state_dir: Path) -> str:
    """The key that signs the handshake cookie.

    From `SESSION_SECRET` when the operator supplies one; otherwise a random key
    is created once and kept beside the other state, so a restart does not break
    a login that is in flight.
    """
    explicit = (environment.get("SESSION_SECRET") or "").strip()
    if explicit:
        return explicit
    path = Path(state_dir) / "session.key"
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except OSError:
        pass
    generated = secrets.token_urlsafe(48)
    try:
        path.write_text(generated, encoding="utf-8")
    except OSError:
        pass
    return generated


def callback_error_text(exc: Exception) -> str:
    """The text shown after a failed callback; a few exceptions say nothing useful.

    A provider without a signing certificate publishes an empty JWKS, and authlib
    then fails with `KeyError('keys')` - unreadable, and the operator needs to
    know where to look.
    """
    if isinstance(exc, KeyError) and "keys" in exc.args:
        return (
            "Der Identitätsanbieter veröffentlicht keinen Schlüsselsatz (JWKS leer). "
            "Im Provider eine Signatur-Certificate (Signing Key) auswählen."
        )
    return str(exc)


def build_oauth(settings: OidcSettings) -> OAuth:
    oauth = OAuth()
    oauth.register(
        name="oidc",
        server_metadata_url=settings.metadata_url,
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        client_kwargs={"scope": settings.scope},
    )
    return oauth


def groups_of(claims: Mapping[str, object], settings: OidcSettings) -> set[str]:
    raw = claims.get(settings.role_claim) or ()
    if isinstance(raw, str):
        parts = [part for part in raw.replace(",", " ").split() if part]
    elif isinstance(raw, (list, tuple)):
        parts = [str(part) for part in raw]
    else:
        parts = []
    return {part.casefold() for part in parts}


def provider_role(claims: Mapping[str, object], settings: OidcSettings) -> str | None:
    """`admin`, `user`, or None when the provider grants no access.

    The two user roles are not the provider's business: it says "user", and this
    service keeps whatever fine-grained role the account already carries.
    """
    groups = groups_of(claims, settings)
    if settings.admin_group.casefold() in groups:
        return "admin"
    if settings.user_group.casefold() in groups:
        return "user"
    return None
