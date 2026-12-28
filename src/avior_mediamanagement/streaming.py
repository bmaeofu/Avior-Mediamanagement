"""Direct playback of indexed recordings without probing or remuxing."""

from starlette.responses import FileResponse
from starlette.types import Message, Receive, Scope, Send

from .stream_grants import Grant

MEDIA_TYPES = {".mkv": "video/x-matroska", ".mp4": "video/mp4", ".ts": "video/mp2t"}


class Playback(FileResponse):
    def __init__(self, grant: Grant, client: str) -> None:
        self.grant = grant
        self.client = client
        super().__init__(
            grant.path,
            stat_result=grant.file,
            media_type=MEDIA_TYPES[grant.path.suffix.lower()],
            headers={
                "Cache-Control": "no-store",
                "Content-Encoding": "identity",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only a successful GET starts or refreshes a session. HEAD probes and
        # rejected ranges must not carry an unused grant past the start window.
        started = False

        async def send_media(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start" and message["status"] in (200, 206):
                self.grant.begin(self.client)
                started = True
            await send(message)

        try:
            await super().__call__(scope, receive, send_media if scope["method"] == "GET" else send)
        finally:
            if started:
                self.grant.end()
