"""Process-local playback grants. All state transitions run on the ASGI loop."""

import secrets
from dataclasses import dataclass
from os import stat_result
from pathlib import Path
from time import monotonic


@dataclass
class Grant:
    username: str
    account_created: str
    path: Path
    file: stat_result
    expires: float
    idle_until: float
    idle_seconds: int
    client: str | None = None
    active: int = 0

    def expired(self, now: float) -> bool:
        return now >= self.expires or (not self.active and now >= self.idle_until)

    def begin(self, client: str) -> None:
        if self.client is None:
            self.client = client
        self.active += 1

    def end(self) -> None:
        self.active -= 1
        if not self.active:
            self.idle_until = monotonic() + self.idle_seconds if self.idle_seconds else self.expires


class StreamGrants:
    ttl_seconds = 60

    def __init__(self) -> None:
        self._grants: dict[str, Grant] = {}

    def issue(
        self, username: str, created: str, path: Path, file: stat_result, *, max_hours: int, idle_minutes: int
    ) -> str:
        now = monotonic()
        for key in [key for key, grant in self._grants.items() if grant.expired(now)]:
            del self._grants[key]
        token = secrets.token_urlsafe(32)
        self._grants[token] = Grant(
            username, created, path, file, expires=now + max_hours * 3600,
            idle_until=now + self.ttl_seconds, idle_seconds=idle_minutes * 60,
        )
        return token

    def lookup(self, token: str, client: str) -> Grant | None:
        grant = self._grants.get(token)
        if grant is None:
            return None
        if grant.expired(monotonic()):
            del self._grants[token]
            return None
        if grant.client is not None and grant.client != client:
            return None
        return grant
