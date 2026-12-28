"""Accounts, sessions and the role a request has.

Three roles: `admin` changes everything and is the only one that creates and edits
accounts, `user_ti` may also plan timers, `user_ro` watches. A password is stored
as PBKDF2-SHA256 with a per-user salt; a session token is random and only its
SHA-256 goes into the database, so a copied state directory does not hand out
logins.

A new account starts with a password the administrator set, and the first login
must replace it. Only this module reads or verifies passwords.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Sequence

ROLE_ADMIN = "admin"
ROLE_TI = "user_ti"
ROLE_RO = "user_ro"
ROLES = (ROLE_ADMIN, ROLE_TI, ROLE_RO)

SESSION_COOKIE = "dvb_session"
SESSION_DAYS = 7
PASSWORD_ITERATIONS = 200_000
# The iteration count is a cost per hash, so a test run pays it for every account
# it creates. A deployment never sets this; the default is the production value.
PASSWORD_ITERATIONS_ENV = "AVIOR_PASSWORD_ITERATIONS"
MINIMUM_PASSWORD_LENGTH = 8

# The account a fresh state directory starts with. The password is the well-known
# one on purpose: the operator must be able to sign in without reading a log, and
# the first sign-in must replace it before anything else is possible.
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"

_DEFAULT_PLAY_WINDOW = ("19:00", "22:30")
_PLAY_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_USER_COLUMNS = (
    "username, role, must_change_password, created_at, source, password_changed_at,"
    " subject, email, groups, play_window_start, play_window_end, play_mode"
)


def _play_window(start: str, end: str) -> tuple[str, str]:
    """Repair individual legacy bounds, then reject an empty or inverted window."""
    if not _PLAY_TIME.fullmatch(start or ""):
        start = _DEFAULT_PLAY_WINDOW[0]
    if not _PLAY_TIME.fullmatch(end or ""):
        end = _DEFAULT_PLAY_WINDOW[1]
    return (start, end) if start < end else _DEFAULT_PLAY_WINDOW


def within_play_window(now: time, start: str, end: str) -> bool:
    """Check a service-local wall time against the daily [start, end) window."""
    start, end = _play_window(start, end)
    return start <= f"{now.hour:02}:{now.minute:02}" < end


class AuthError(Exception):
    """A request the account rules refuse, with the text the caller shows."""


@dataclass(frozen=True)
class User:
    username: str
    role: str
    must_change_password: bool
    created_at: str = ""
    # "local" for a password account, "oidc" for one provisioned by the identity provider.
    source: str = "local"
    password_changed_at: str = ""
    # Filled by the provider on every sign-in; empty for a local account.
    subject: str = ""
    email: str = ""
    groups: tuple[str, ...] = ()
    # Daily window in which this account may start a Media Library film.
    play_window_start: str = _DEFAULT_PLAY_WINDOW[0]
    play_window_end: str = _DEFAULT_PLAY_WINDOW[1]
    play_mode: str = "smb"

    def identity(self) -> str:
        """Stable key for services behind this app: the provider subject, else the account."""
        return self.subject or f"local:{self.username}"


def _iterations() -> int:
    """Rounds for one hash: the constant, or the test hook when that is set."""
    override = os.environ.get(PASSWORD_ITERATIONS_ENV)
    if not override:
        return PASSWORD_ITERATIONS
    try:
        value = int(override)
    except ValueError:
        return PASSWORD_ITERATIONS
    return value if value > 0 else PASSWORD_ITERATIONS


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _iterations())
    return f"{salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _iterations())
    return hmac.compare_digest(candidate.hex(), digest_hex)


def _stored_groups(raw: object) -> tuple[str, ...]:
    """The provider's groups as stored, tolerant of rows written before them."""
    if not raw:
        return ()
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(entry) for entry in parsed)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _validate_username(username: str) -> str:
    name = username.strip()
    if not 3 <= len(name) <= 32:
        raise AuthError("Der Benutzername muss 3 bis 32 Zeichen lang sein.")
    if not all(character.isalnum() or character in "._-" for character in name):
        raise AuthError("Der Benutzername darf nur Buchstaben, Ziffern, Punkt, Strich und Unterstrich enthalten.")
    return name


def _validate_password(password: str) -> str:
    if len(password) < MINIMUM_PASSWORD_LENGTH:
        raise AuthError(f"Das Passwort muss mindestens {MINIMUM_PASSWORD_LENGTH} Zeichen haben.")
    return password


def password_problems(
    password: str,
    *,
    min_length: int,
    require_letter: bool,
    require_digit: bool,
    require_symbol: bool,
    allowed_symbols: str,
) -> list[str]:
    """What the password still lacks, as sentences the form can show one by one."""
    problems: list[str] = []
    if len(password) < min_length:
        problems.append(f"mindestens {min_length} Zeichen")
    if require_letter and not any(character.isalpha() for character in password):
        problems.append("mindestens ein Buchstabe")
    if require_digit and not any(character.isdigit() for character in password):
        problems.append("mindestens eine Ziffer")
    if require_symbol:
        allowed = set(allowed_symbols)
        if not any(character in allowed for character in password):
            problems.append("mindestens eines der Zeichen " + " ".join(allowed_symbols))
    return problems


def password_expired(changed_at: str, max_age_days: int) -> bool:
    """True when the password is older than the policy allows. 0 never expires."""
    if max_age_days <= 0 or not changed_at:
        return False
    try:
        changed = datetime.fromisoformat(changed_at)
    except ValueError:
        return False
    if changed.tzinfo is None:
        changed = changed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - changed >= timedelta(days=max_age_days)


class UserStore:
    """Accounts and their sessions in one SQLite file beside the other state."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password TEXT NOT NULL,
                    role TEXT NOT NULL,
                    must_change_password INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    play_window_start TEXT NOT NULL DEFAULT '19:00',
                    play_window_end TEXT NOT NULL DEFAULT '22:30',
                    play_mode TEXT NOT NULL DEFAULT 'smb'
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(users)").fetchall()
            }
            # Databases from before single sign-on have neither column.
            if "source" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN source TEXT NOT NULL DEFAULT 'local'"
                )
            if "subject" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN subject TEXT")
            # The provider's address and groups: what the film database needs to
            # recognise a person, and what the admin group decides there.
            if "email" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN email TEXT")
            if "groups" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN groups TEXT")
            if "password_changed_at" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN password_changed_at TEXT")
                # Accounts from before the expiry rule start their clock now, so
                # nobody is locked out by a date nobody could have known.
                connection.execute(
                    "UPDATE users SET password_changed_at = ? WHERE password_changed_at IS NULL",
                    (datetime.now(timezone.utc).isoformat(),),
                )
            if "play_window_start" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN play_window_start TEXT NOT NULL DEFAULT '19:00'"
                )
            if "play_window_end" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN play_window_end TEXT NOT NULL DEFAULT '22:30'"
                )
            if "play_mode" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN play_mode TEXT NOT NULL DEFAULT 'smb'"
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    # --- accounts -----------------------------------------------------------

    def create(
        self,
        username: str,
        password: str,
        role: str,
        *,
        must_change_password: bool = True,
        enforce_minimum: bool = True,
    ) -> User:
        name = _validate_username(username)
        if enforce_minimum:
            _validate_password(password)
        if role not in ROLES:
            raise AuthError(f"Unbekannte Rolle: {role}")
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO users (username, password, role, must_change_password,"
                    " created_at, password_changed_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        name,
                        _hash_password(password),
                        role,
                        1 if must_change_password else 0,
                        created_at,
                        created_at,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise AuthError(f"Den Benutzer {name} gibt es schon.") from exc
        return User(name, role, must_change_password, created_at)

    def get(self, username: str) -> User | None:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        return self._user(row) if row else None

    def list(self) -> list[User]:
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT {_USER_COLUMNS} FROM users ORDER BY username"
            ).fetchall()
        return [self._user(row) for row in rows]

    def set_play_mode(self, username: str, mode: str) -> User:
        if mode not in ("smb", "http"):
            raise AuthError("Unbekannter Wiedergabemodus.")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE users SET play_mode = ? WHERE username = ?", (mode, username)
            )
            if cursor.rowcount == 0:
                raise AuthError(f"Den Benutzer {username} gibt es nicht.")
        user = self.get(username)
        assert user is not None
        return user

    def set_play_window(self, username: str, start: str, end: str) -> User:
        """Set the daily Media Library play window (HH:MM, start before end)."""
        if not _PLAY_TIME.fullmatch(start or "") or not _PLAY_TIME.fullmatch(end or ""):
            raise AuthError("Die Zeit muss im Format HH:MM vorliegen.")
        if not start < end:
            raise AuthError("Der Start des Zeitfensters muss vor dem Ende liegen.")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE users SET play_window_start = ?, play_window_end = ?"
                " WHERE username = ?",
                (start, end, username),
            )
            if cursor.rowcount == 0:
                raise AuthError(f"Den Benutzer {username} gibt es nicht.")
        user = self.get(username)
        assert user is not None
        return user

    def apply_provider_role(
        self,
        username: str,
        granted: str,
        subject: str,
        *,
        email: str = "",
        groups: Sequence[str] = (),
    ) -> User:
        """The account an OIDC provider vouches for, created or updated.

        `granted` is what the provider decided: "admin" or "user". The two user
        roles stay with this service - a provider that says "user" leaves an
        account that an administrator promoted to `user_ti` untouched, and only
        changes the role of an account that is an administrator here.
        """
        name = _validate_username(username)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT source, role FROM users WHERE username = ?", (name,)
            ).fetchone()
            if row is not None and row["source"] != "oidc":
                raise AuthError(
                    f"Der Benutzername {name} gehört einem lokalen Konto. "
                    "Bitte im Identitätsanbieter einen anderen Namen verwenden."
                )
            if granted == "admin":
                role = ROLE_ADMIN
            elif row is not None and row["role"] in (ROLE_TI, ROLE_RO):
                role = row["role"]
            else:
                role = ROLE_RO
            stored_groups = json.dumps(sorted(groups)) if groups else None
            if row is None:
                connection.execute(
                    "INSERT INTO users (username, password, role, must_change_password,"
                    " created_at, source, subject, email, groups)"
                    " VALUES (?, ?, ?, 0, ?, 'oidc', ?, ?, ?)",
                    (
                        name,
                        _hash_password(secrets.token_urlsafe(32)),
                        role,
                        datetime.now(timezone.utc).isoformat(),
                        subject,
                        email or None,
                        stored_groups,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE users SET role = ?, subject = ?, email = ?, groups = ?"
                    " WHERE username = ?",
                    (role, subject, email or None, stored_groups, name),
                )
        user = self.get(name)
        if user is None:
            raise AuthError(f"Unbekannter Benutzer: {name}")
        return user

    def count_admins(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM users WHERE role = ?", (ROLE_ADMIN,)
            ).fetchone()
        return int(row["count"])

    def verify(self, username: str, password: str) -> User | None:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT password, {_USER_COLUMNS} FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if row is None or not _verify_password(password, row["password"]):
            return None
        return self._user(row)

    def set_password(
        self,
        username: str,
        password: str,
        *,
        must_change_password: bool,
        enforce_minimum: bool = True,
    ) -> User:
        if enforce_minimum:
            _validate_password(password)
        existing = self.get(username.strip())
        if existing is not None and existing.source == "oidc":
            raise AuthError(
                "Dieses Konto wird über den Identitätsanbieter verwaltet; "
                "ein lokales Passwort ist nicht vorgesehen."
            )
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE users SET password = ?, must_change_password = ?,"
                " password_changed_at = ? WHERE username = ?",
                (
                    _hash_password(password),
                    1 if must_change_password else 0,
                    datetime.now(timezone.utc).isoformat(),
                    username.strip(),
                ),
            )
        if cursor.rowcount == 0:
            raise AuthError(f"Unbekannter Benutzer: {username}")
        self.drop_sessions(username)
        user = self.get(username.strip())
        if user is None:
            raise AuthError(f"Unbekannter Benutzer: {username}")
        return user

    def set_role(self, username: str, role: str) -> User:
        """Change the fine-grained role; the provider only says admin or user."""
        if role not in ROLES:
            raise AuthError(f"Unbekannte Rolle: {role}")
        name = username.strip()
        user = self.get(name)
        if user is None:
            raise AuthError(f"Unbekannter Benutzer: {name}")
        if user.role == ROLE_ADMIN and role != ROLE_ADMIN and self.count_admins() <= 1:
            raise AuthError("Der letzte Administrator kann nicht herabgestuft werden.")
        with self._connect() as connection:
            connection.execute("UPDATE users SET role = ? WHERE username = ?", (role, name))
        updated = self.get(name)
        if updated is None:
            raise AuthError(f"Unbekannter Benutzer: {name}")
        return updated

    def delete(self, username: str) -> None:
        name = username.strip()
        user = self.get(name)
        if user is None:
            raise AuthError(f"Unbekannter Benutzer: {name}")
        if user.role == ROLE_ADMIN and self.count_admins() <= 1:
            raise AuthError("Der letzte Administrator kann nicht gelöscht werden.")
        with self._connect() as connection:
            connection.execute("DELETE FROM users WHERE username = ?", (name,))
        self.drop_sessions(name)

    def ensure_admin(self, password: str | None = None) -> tuple[User | None, str]:
        """The first administrator, created once.

        Returns the account and what happened: "created", "reset" or "" when
        nothing had to be done. `ADMIN_PASSWORD` overrides the default; without it
        the account starts as admin/admin and has to replace it at the first
        sign-in.

        An account that was never used is reset to that password, so a forgotten
        initial password can be recovered without touching the state directory. An
        account already in use is never overwritten by an environment variable.
        """
        if not self.list():
            # The default password is short on purpose and exempt from the
            # minimum: the account is unusable until the first sign-in replaces
            # it, and a startup that refuses to create the only account would lock
            # the operator out of their own service.
            user = self.create(
                DEFAULT_ADMIN_USERNAME,
                password or DEFAULT_ADMIN_PASSWORD,
                ROLE_ADMIN,
                must_change_password=True,
                enforce_minimum=False,
            )
            return (user, "created")
        current = self.get(DEFAULT_ADMIN_USERNAME)
        if (
            password
            and current is not None
            and current.role == ROLE_ADMIN
            and current.must_change_password
        ):
            self.set_password(
                current.username,
                password,
                must_change_password=True,
                enforce_minimum=False,
            )
            return (self.get(current.username), "reset")
        return (None, "")

    @staticmethod
    def _user(row: sqlite3.Row) -> User:
        keys = set(row.keys())
        start, end = _play_window(
            row["play_window_start"] if "play_window_start" in keys else "",
            row["play_window_end"] if "play_window_end" in keys else "",
        )
        return User(
            username=row["username"],
            role=row["role"],
            must_change_password=bool(row["must_change_password"]),
            created_at=row["created_at"],
            source=row["source"] if "source" in keys else "local",
            password_changed_at=(
                row["password_changed_at"] if "password_changed_at" in keys else ""
            ) or "",
            subject=(row["subject"] if "subject" in keys else "") or "",
            email=(row["email"] if "email" in keys else "") or "",
            groups=_stored_groups(row["groups"] if "groups" in keys else None),
            play_window_start=start,
            play_window_end=end,
            play_mode="http" if "play_mode" in keys and row["play_mode"] == "http" else "smb",
        )

    # --- sessions -----------------------------------------------------------

    def open_session(self, user: User) -> str:
        return self.open_session_for(user.username)

    def open_session_for(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO sessions (token, username, expires_at) VALUES (?, ?, ?)",
                (_token_digest(token), username, expires.isoformat()),
            )
        return token

    def session_user(
        self,
        token: str | None,
        *,
        extra_users: dict[str, User] | None = None,
    ) -> User | None:
        if not token:
            return None
        digest = _token_digest(token)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT username, expires_at FROM sessions WHERE token = ?", (digest,)
            ).fetchone()
            if row is None:
                return None
            if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
                connection.execute("DELETE FROM sessions WHERE token = ?", (digest,))
                return None
        name = row["username"]
        if extra_users and name in extra_users:
            return extra_users[name]
        return self.get(name)

    def drop_session(self, token: str | None) -> None:
        if not token:
            return
        with self._connect() as connection:
            connection.execute("DELETE FROM sessions WHERE token = ?", (_token_digest(token),))

    def drop_sessions(self, username: str) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM sessions WHERE username = ?", (username,))
