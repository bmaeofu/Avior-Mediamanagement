from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Callable, Mapping, Sequence

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .avior import AviorMongoError, AviorMongoRepository

from .config import AppConfig, ConfigError, load_config
from .domain import Channel, EpgEvent, TimerOptions, TimerRecord
from .dvbms import DvbmsClient, DvbmsError
from .epg_store import EpgStore
from .library import LibraryIndex, normalize_title, scan_library
from .planner import DesiredTimerSet, plan_movie_timers
from .reconcile import ReconcileReport, reconcile_timers
from .registry import ManagedTimer, TimerRegistry, timer_signature
from .rules import Classifier, OpenAICompatibleClassifier, classify_event


LibraryScanner = Callable[..., LibraryIndex]


class ConfigUpdate(BaseModel):
    yaml: str


class TimerApplication:
    def __init__(
        self,
        config_path: str | Path,
        state_dir: str | Path,
        *,
        client: DvbmsClient | None = None,
        avior_db: AviorMongoRepository | None = None,
        library_scanner: LibraryScanner = scan_library,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.environment = dict(os.environ if environment is None else environment)
        self.config = load_config(self.config_path, self.environment)
        self._injected_client = client is not None
        self.client = client or self._make_client(self.config)
        self._injected_avior_db = avior_db is not None
        self.avior_db = avior_db or self._make_avior_db(self.config)
        self.avior_go_status = "not-configured" if not self.config.avior_go.mongo_url else "checking"
        self.library_scanner = library_scanner
        self.registry = TimerRegistry(self.state_dir / "timer-registry.sqlite")
        self.epg_store = EpgStore(self.state_dir / "epg.sqlite")
        self.epg_refreshed_at: datetime | None = self.epg_store.last_refresh()
        self.epg_event_count: int = self.epg_store.count()
        self.llm: Classifier | None = self._make_llm(self.config)
        self._lock = asyncio.Lock()
        self.last_run_at: datetime | None = None
        self.last_status = "not-run"
        self.last_error: str | None = None
        self.last_report = ReconcileReport()
        self.last_decisions = []
        self.last_scan_errors: tuple[str, ...] = ()
        self.last_scanned_roots: tuple[str, ...] = ()
        self.last_root_counts: dict[str, int] = {}
        self.last_library_count: int = 0
        self.last_library_scanned_at: datetime | None = None
        # Wall-clock seconds per reconciliation stage, so a slow run points at the
        # stage that took the time instead of requiring a profiler.
        self.last_phase_timings: dict[str, float] = {}
        self.phase: str = "idle"
        self.phase_detail: str = ""
        self._stopping = False
        self._admin_client: DvbmsClient | None = None
        self._rebuild_client = False
        self._rebuild_llm = False
        self._closed = False

    @staticmethod
    def _make_client(config: AppConfig) -> DvbmsClient:
        password = config.server.password.get_secret_value() if config.server.password else None
        return DvbmsClient(
            config.server.base_url,
            username=config.server.username,
            password=password,
        )

    @staticmethod
    def _make_avior_db(config: AppConfig) -> AviorMongoRepository | None:
        if not config.avior_go.mongo_url:
            return None
        return AviorMongoRepository(
            config.avior_go.mongo_url,
            database=config.avior_go.database,
            timeout_seconds=config.avior_go.timeout_seconds,
        )

    def _make_llm(self, config: AppConfig) -> Classifier | None:
        llm = config.llm
        if not llm.enabled or not llm.base_url or not llm.model:
            return None
        return OpenAICompatibleClassifier(
            base_url=llm.base_url,
            model=llm.model,
            api_key=self.environment.get("LLM_API_KEY"),
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.llm is not None and hasattr(self.llm, "close"):
            await self.llm.close()
        # The worker client belongs to the reconcile thread's loop, which is
        # closed by now; aclose() there would fail. Only the admin client lives
        # on this loop.
        if self._admin_client is not None:
            await self._admin_client.close()
        if self.avior_db is not None:
            self.avior_db.close()

    async def update_config(self, content: str) -> AppConfig:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".yaml", prefix=".timer-config-",
                dir=self.config_path.parent, delete=False,
            ) as handle:
                handle.write(content)
                temporary_path = Path(handle.name)
            new_config = load_config(temporary_path, self.environment)
            os.replace(temporary_path, self.config_path)
        except (OSError, ConfigError) as exc:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            raise ConfigError(str(exc)) from exc

        # The DVBMS client and the LLM belong to the reconcile thread's event
        # loop. Closing them here would raise "bound to a different event loop",
        # so the config is stored and the worker rebuilds its own objects on the
        # next cycle, where the correct loop is running.
        if new_config.server != self.config.server:
            self._rebuild_client = True
        self.avior_go_status = "not-configured" if not new_config.avior_go.mongo_url else "checking"
        if new_config.avior_go != self.config.avior_go:
            if self.avior_db is not None:
                self.avior_db.close()
            self.avior_db = self._make_avior_db(new_config)
        self.config = new_config
        self._rebuild_llm = True
        return new_config

    async def reconcile_once(self) -> dict[str, object]:
        async with self._lock:
            self.last_run_at = datetime.now(ZoneInfo(self.config.timer.timezone))
            self.last_status = "running"
            self.last_error = None
            self.last_scan_errors = ()
            self.last_scanned_roots = ()
            self.last_decisions = []
            self.last_report = ReconcileReport()
            self.avior_go_status = "not-configured" if not self.config.avior_go.mongo_url else "checking"
            try:
                config = load_config(self.config_path, self.environment)
                if self._rebuild_client or self._rebuild_llm:
                    if self._rebuild_client and not self._injected_client:
                        await self.client.close()
                        self.client = self._make_client(self.config)
                    if self._rebuild_llm:
                        if self.llm is not None and hasattr(self.llm, "close"):
                            await self.llm.close()
                        self.llm = self._make_llm(self.config)
                    self._rebuild_client = False
                    self._rebuild_llm = False
                if config != self.config:
                    previous_config = self.config
                    self.config = config
                    if not self._injected_client and config.server != previous_config.server:
                        await self.client.close()
                        self.client = self._make_client(config)
                    if not self._injected_avior_db and config.avior_go != previous_config.avior_go:
                        if self.avior_db is not None:
                            self.avior_db.close()
                        self.avior_db = self._make_avior_db(config)
                    if self.llm is not None and hasattr(self.llm, "close"):
                        await self.llm.close()
                    self.llm = self._make_llm(config)
                if not config.channels:
                    self.last_status = "configuration-required"
                    self.last_error = "Configure at least one allowed HD channel before automatic scheduling."
                    return self.status()
                if not config.film_rules:
                    self.last_status = "configuration-required"
                    self.last_error = "Configure at least one film rule before automatic scheduling."
                    return self.status()
                if not config.avior_go.mongo_url:
                    self.avior_go_status = "not-configured"
                    self.last_status = "configuration-required"
                    self.last_error = "Configure the Avior MongoDB URL to load name_exclude/sub_exclude collections."
                    return self.status()
                if self.avior_db is None:
                    raise AviorMongoError("Avior MongoDB repository is unavailable")
                try:
                    name_excludes, subtitle_excludes = self.avior_db.get_filename_exclusions()
                except AviorMongoError:
                    self.avior_go_status = "error"
                    raise
                self.avior_go_status = "connected"

                timings: dict[str, float] = {}
                self._set_phase("channels", "reading channel list")

                started = time.perf_counter()
                live_channels = await self.client.get_channels("HD")
                channel_by_id = {channel.channel_id: channel for channel in live_channels}
                missing = [channel.channel_id for channel in config.channels if channel.channel_id not in channel_by_id]
                if missing:
                    raise DvbmsError(f"configured HD channels are unavailable: {', '.join(missing)}")
                channel_ids = {channel.channel_id for channel in config.channels}
                channels = [channel_by_id[channel.channel_id] for channel in config.channels]

                timings["channels"] = time.perf_counter() - started

                self._set_phase("epg", "selecting from stored snapshot")
                started = time.perf_counter()
                now = datetime.now(ZoneInfo(config.timer.timezone)).replace(tzinfo=None)
                interval = config.epg.refresh_interval_seconds
                stale = (
                    self.epg_refreshed_at is None
                    or (now - self.epg_refreshed_at).total_seconds() >= interval
                )
                if stale:
                    fetched_events: list[EpgEvent] = []
                    for channel in channels:
                        fetched_events.extend(await self.client.get_epg(channel))
                    self.epg_store.replace(fetched_events, now)
                    self.epg_refreshed_at = now
                    self.epg_event_count = len(fetched_events)
                stored = self.epg_store.events(now)
                if not stored:
                    raise DvbmsError(
                        "EPG store is empty and no refresh produced events"
                    )
                epg_events = [e for e in stored if e.channel_id in channel_ids]
                timings["epg"] = time.perf_counter() - started

                self._set_phase("scan", f"{len(config.media.search_paths)} roots")
                started = time.perf_counter()
                roots = [Path(path) for path in config.media.search_paths]
                library = self.library_scanner(roots)
                timings["scan"] = time.perf_counter() - started
                self.last_scan_errors = library.scan_errors
                self.last_scanned_roots = tuple(Path(root).as_posix() for root in library.scanned_roots)
                self.last_root_counts = {
                    Path(root).as_posix(): count for root, count in library.root_counts.items()
                }
                self.last_library_count = len(library.movies)
                self.last_library_scanned_at = library.scanned_at
                if library.scan_errors:
                    raise RuntimeError("library scan incomplete: " + "; ".join(library.scan_errors))

                self._set_phase("classify", f"{len(epg_events)} events")
                started = time.perf_counter()
                decisions = []
                for event in epg_events:
                    decisions.append(
                        await classify_event(
                            event,
                            config.film_rules,
                            self.llm,
                            config.llm.minimum_confidence or 0.0,
                            config.series.episode_patterns,
                        )
                    )
                timings["classify"] = time.perf_counter() - started
                self.last_decisions = decisions

                self._set_phase("timers", "reading timer list")
                started = time.perf_counter()
                timers = await self.client.get_timers()
                timings["timers"] = time.perf_counter() - started
                managed_ids = self.registry.managed_timer_ids_for(timers)

                self._set_phase("plan", f"{len(decisions)} decisions")
                started = time.perf_counter()
                desired = plan_movie_timers(
                    decisions,
                    library,
                    timers,
                    channels,
                    config.timer,
                    config.quality,
                    datetime.now(ZoneInfo(config.timer.timezone)).replace(tzinfo=None),
                    managed_timer_ids=managed_ids,
                    name_excludes=name_excludes,
                    subtitle_excludes=subtitle_excludes,
                )
                timings["plan"] = time.perf_counter() - started
                self.last_phase_timings = timings

                intent_by_event = {
                    id(intent.event): intent
                    for intent in desired.intents
                    if intent.event is not None
                }
                self.last_decisions = [
                    {
                        "event": decision.event,
                        "movie_key": decision.movie_key,
                        "action": decision.action,
                        "reason": decision.reason,
                        "confidence": decision.confidence,
                        "origin": decision.origin,
                        "timer_action": (
                            intent_by_event[id(decision.event)].action
                            if id(decision.event) in intent_by_event
                            else "not-applicable" if decision.action == "exclude" else "unresolved"
                        ),
                        "timer_reason": (
                            intent_by_event[id(decision.event)].reason
                            if id(decision.event) in intent_by_event
                            else "excluded by film rules" if decision.action == "exclude" else decision.reason
                        ),
                    }
                    for decision in decisions
                ]
                timer_options = TimerOptions(
                    pre_minutes=config.timer.pre_minutes,
                    post_minutes=config.timer.post_minutes,
                    folder=config.timer.recording_folder,
                    recording_format=config.timer.recording_format,
                    priority=config.timer.priority,
                    after_process=config.timer.after_process,
                )
                self.last_report = await reconcile_timers(
                    self.client, self.registry, desired, timer_options
                )
                self.last_status = "ok"
                self._set_phase("idle")
            except Exception as exc:
                self.last_status = "error"
                self.last_error = str(exc)
                self._set_phase("idle")
            return self.status()

    def run_scheduler(self) -> None:
        """Run every cycle on a private event loop in this thread.

        The HTTP handlers live on uvicorn's loop. Reconciling there meant every
        request waited for the current phase to finish, which is why /api/status
        never answered during the ~30 s cycle. Running the work here keeps the
        handlers responsive; they only read the fields this thread writes.
        """
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while not self._stopping:
                try:
                    loop.run_until_complete(self.reconcile_once())
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the scheduler must survive
                    self.last_status = "error"
                    self.last_error = f"{type(exc).__name__}: {exc}"
                if self._stopping:
                    break
                loop.run_until_complete(
                    asyncio.sleep(self.config.timer.reconciliation_interval_seconds)
                )
        finally:
            # The client belongs to this loop; close it here, before the loop goes.
            try:
                loop.run_until_complete(self.client.close())
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass
            loop.close()

    def admin_client(self) -> DvbmsClient:
        """Client for the HTTP handlers, created on uvicorn's loop.

        httpx.AsyncClient binds its connection pool to the loop that first used
        it. The reconcile runs on its own loop in a worker thread, so the
        handlers must not touch that client. They get a separate one here,
        created lazily because only a running loop can build it.
        """
        if self._admin_client is None:
            # An injected client (tests, or a caller that owns the loop) is
            # shared deliberately; never build a second one behind its back.
            self._admin_client = self.client if self._injected_client else self._make_client(self.config)
        return self._admin_client

    def stop(self) -> None:
        self._stopping = True

    def _set_phase(self, phase: str, detail: str = "") -> None:
        """Record what the cycle is doing right now.

        Written from the reconcile thread, read by the HTTP handlers on the
        uvicorn loop. Plain attribute assignment, so no lock is needed for a
        reader that only needs a plausible value.
        """
        self.phase = phase
        self.phase_detail = detail

    def status(self) -> dict[str, object]:
        return {
            "status": self.last_status,
            "avior_go_status": self.avior_go_status,
            "last_run_at": self.last_run_at,
            "last_error": self.last_error,
            "scan_errors": self.last_scan_errors,
            "scanned_roots": self.last_scanned_roots,
            "root_counts": self.last_root_counts,
            "library_movies": self.last_library_count,
            "library_scanned_at": self.last_library_scanned_at,
            "epg_refreshed_at": self.epg_refreshed_at,
            "epg_stored_events": self.epg_event_count,
            "phase": self.phase,
            "phase_detail": self.phase_detail,
            "phase_timings": self.last_phase_timings,
            "epg_events_seen": len(self.last_decisions),
            "timers_added": self.last_report.added,
            "timers_edited": self.last_report.edited,
            "timers_deleted": self.last_report.deleted,
            "timers_skipped": self.last_report.skipped,
            "reconciliation_conflicts": self.last_report.conflicts,
        }

    def public_config(self) -> dict[str, object]:
        data = self.config.model_dump(mode="json")
        server = data.get("server", {})
        if isinstance(server, dict):
            server.pop("password", None)
            server["authenticated"] = bool(self.config.server.username and self.config.server.password)
        return data

    def movie_key_for_timer(
        self, timer: TimerRecord, owners: Sequence[ManagedTimer]
    ) -> str | None:
        owned_matches = [
            owner for owner in owners
            if (owner.timer_guid and owner.timer_guid == timer.guid)
            or (owner.timer_id and owner.timer_id == timer.timer_id)
            or owner.timer_signature == timer_signature(timer)
        ]
        if len(owned_matches) == 1:
            return owned_matches[0].movie_key
        if owned_matches:
            return None

        title_key = normalize_title(timer.title)
        matching_movie_keys: set[str] = set()
        for decision in self.last_decisions:
            if not isinstance(decision, dict):
                continue
            event = decision.get("event")
            movie_key = decision.get("movie_key")
            if not isinstance(event, EpgEvent) or not isinstance(movie_key, str):
                continue
            identity_matches = timer.channel_id == event.channel_id and (
                bool(timer.event_id and timer.event_id == event.event_id)
                or bool(timer.pdc and timer.pdc == event.pdc)
            )
            event_title = normalize_title(event.title)
            schedule_matches = bool(
                event.channel_id == timer.channel_id
                and title_key
                and event_title
                and (title_key == event_title or title_key.startswith(event_title))
                and event.start.date() == timer.start.date()
                and abs((event.start - timer.start).total_seconds()) <= 3 * 60 * 60
            )
            if identity_matches or schedule_matches:
                matching_movie_keys.add(movie_key)
        return next(iter(matching_movie_keys)) if len(matching_movie_keys) == 1 else None


def create_app(
    config_path: str | Path = "/config/config.yaml",
    state_dir: str | Path = "/state",
    *,
    client: DvbmsClient | None = None,
    avior_db: AviorMongoRepository | None = None,
    library_scanner: LibraryScanner = scan_library,
    environment: Mapping[str, str] | None = None,
    start_scheduler: bool = True,
) -> FastAPI:
    service = TimerApplication(
        config_path,
        state_dir,
        client=client,
        avior_db=avior_db,
        library_scanner=library_scanner,
        environment=environment,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        scheduler: threading.Thread | None = None
        if start_scheduler:
            scheduler = threading.Thread(
                target=service.run_scheduler, name="reconcile", daemon=True
            )
            scheduler.start()
        try:
            yield
        finally:
            service.stop()
            if scheduler is not None:
                scheduler.join(timeout=10)
            await service.close()

    app = FastAPI(title="DVBViewer Timer", lifespan=lifespan)
    app.state.timer_service = service

    @app.get("/api/status")
    async def get_status():
        return service.status()

    @app.get("/api/channels")
    async def get_channels():
        try:
            channels = await service.admin_client().get_channels("HD")
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        allowed = {channel.channel_id for channel in service.config.channels}
        return [{"channel": channel, "allowed": channel.channel_id in allowed} for channel in channels]

    @app.get("/api/decisions")
    async def get_decisions():
        return jsonable_encoder(service.last_decisions)

    @app.get("/api/timers")
    async def get_timers():
        try:
            timers = await service.admin_client().get_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        owners = service.registry.load_managed_timers()
        managed_ids = service.registry.managed_timer_ids_for(timers)
        now = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)

        def timer_view(timer: TimerRecord) -> dict[str, object]:
            value = jsonable_encoder(timer)
            value["movie_key"] = service.movie_key_for_timer(timer, owners)
            value["open"] = timer.recording or timer.start > now
            return value

        return {
            "managed": [timer_view(timer) for timer in timers if timer.timer_id in managed_ids],
            "external": [timer_view(timer) for timer in timers if timer.timer_id not in managed_ids],
        }

    @app.get("/api/history")
    async def get_history():
        return service.registry.load_recent_operations()

    @app.get("/api/config")
    async def get_config():
        return service.public_config()

    @app.put("/api/config")
    async def put_config(update: ConfigUpdate):
        try:
            await service.update_config(update.yaml)
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return await service.reconcile_once()

    @app.post("/api/reconcile")
    async def post_reconcile():
        return await service.reconcile_once()

    static_dir = Path(__file__).parent / "static"
    index_file = static_dir / "index.html"
    if static_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    async def get_index():
        if index_file.is_file():
            return FileResponse(index_file)
        return JSONResponse({"message": "Frontend is not built yet", "status": service.last_status})

    return app
