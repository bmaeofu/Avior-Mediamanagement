"""Process-local playback grants. All state transitions run on the ASGI loop."""

import asyncio
import secrets
from dataclasses import dataclass, field
from os import stat_result
from pathlib import Path
from time import monotonic

from starlette.responses import Response


@dataclass
class Grant:
    username: str
    account_created: str
    path: Path
    file: stat_result
    expires: float
    starts: int = 0
    active: bool = False
    released: asyncio.Event = field(default_factory=asyncio.Event)


class StreamGrants:
    ttl_seconds = 60
    reconnect_seconds = 5

    def __init__(self) -> None:
        self._grants: dict[str, Grant] = {}

    def issue(self, username: str, created: str, path: Path, file: stat_result) -> str:
        now = monotonic()
        for key in [key for key, grant in self._grants.items() if grant.expires <= now]:
            del self._grants[key]
        token = secrets.token_urlsafe(32)
        self._grants[token] = Grant(username, created, path, file, now + self.ttl_seconds)
        return token

    def lookup(self, token: str) -> Grant | None:
        grant = self._grants.get(token)
        if grant is not None and grant.expires <= monotonic():
            del self._grants[token]
            return None
        return grant

    def start(self, token: str, grant: Grant) -> bool:
        if self.lookup(token) is not grant or grant.active:
            return False
        grant.starts += 1
        grant.active = True
        grant.released.clear()
        if grant.starts == 1:
            grant.expires = monotonic() + self.reconnect_seconds
        return True

    def finish(self, token: str, grant: Grant, *, completed: bool) -> None:
        if completed or grant.starts >= 2 or grant.expires <= monotonic():
            self._grants.pop(token, None)
        grant.active = False
        grant.released.set()


class Playback(Response):
    """Observe the final ASGI body, not just completion of the route handler."""

    def __init__(self, store: StreamGrants, token: str, grant: Grant, stream: Response):
        super().__init__()
        self.store = store
        self.token = token
        self.grant = grant
        self.stream = stream

    async def __call__(self, scope, receive, send):
        completed = False

        async def forward(message):
            nonlocal completed
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                completed = True

        try:
            await self.stream(scope, receive, forward)
        finally:
            self.store.finish(self.token, self.grant, completed=completed)
