from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import subprocess
import re
import threading
import tempfile
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import time
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time as time_of_day, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Callable, Iterable, Mapping, Sequence, cast, get_type_hints

import httpx
import yaml
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Distinct days a title has to appear on before the overview treats it as a
# series (not a film). Measured against the live EPG: two days also catch
# one-off films that simply air twice, three separate the magazines cleanly.
# The planner uses the same threshold to keep magazines out of the refresh pass.

# Guessing a password costs time and then the door closes for a while. The key is
# the direct peer of the request: a forwarded header would be client-controlled,
# and behind the reverse proxy one bucket for all outside clients is acceptable -
# they are not supposed to use the password login anyway.
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_FREE_FAILURES = 3
_LOGIN_DELAY_SECONDS = 1.5
_LOGIN_MAX_FAILURES = 10
_LOGIN_TRACKED_CLIENTS = 10_000

# The header and the login card name the deployed build and the library scan
# behind the rows. Both come with the session, so a cached page cannot show a
# stale marker: the deploy id is the code the container runs.
_DEPLOY_LENGTH = 10
_LIBRARY_STAMP = re.compile(r'"scanned_at":\s*"([^"]+)"')
_LIBRARY_VERSION = re.compile(r'"version":\s*"([^"]+)"')
# The version of the movie library package the container installed
# (movie_nfo_lib). It is the "Shared Library version" the header names.
try:
    from movie_metadata import __version__ as _MOVIE_LIBRARY_VERSION
except Exception:  # noqa: BLE001 - the marker must not break the session
    _MOVIE_LIBRARY_VERSION = ""
from movie_metadata.metadata import extract_txt_metadata
from movie_metadata.llm_provider import ConfiguredEndpoint
_CONTENT_HASH: str | None = None
# The image writes the commit it was built from here; the checkout does too.
_DEPLOY_FILES = (
    Path("/app/.deploy-sha"),
    Path(__file__).resolve().parents[2] / ".deploy-sha",
)
# The library release the image was built with (v1.0.81), written from the pin.
_LIBRARY_FILES = (
    Path("/app/.deploy-lib"),
    Path(__file__).resolve().parents[2] / ".deploy-lib",
)
MEDIA_TV_ROOT = Path("/media/tv")


def _package_hash() -> str:
    """SHA-256 over the deployed package, its sources and the built page.

    The image passes its git commit as ``AVIOR_DEPLOY_SHA``. Without it this
    hash is the reliable answer: it changes whenever the code the container runs
    changes, and it cannot go stale like an environment value.
    """
    global _CONTENT_HASH
    if _CONTENT_HASH is None:
        digest = hashlib.sha256()
        root = Path(__file__).resolve().parent
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
        _CONTENT_HASH = digest.hexdigest()[:_DEPLOY_LENGTH]
    return _CONTENT_HASH


_GIT_COMMIT: str | None = None


def _git_commit() -> str | None:
    """The commit of the source tree the container actually runs.

    Read from the image's own `.git`, not from a build argument: a stack that
    builds from a stale checkout then shows the old hash instead of pretending
    to be the pushed commit. Cached for the process lifetime.
    """
    global _GIT_COMMIT
    if _GIT_COMMIT is None:
        root = Path(__file__).resolve().parents[2]
        try:
            result = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            _GIT_COMMIT = result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            _GIT_COMMIT = ""
    return _GIT_COMMIT or None


def _deploy_file() -> str:
    for candidate in _DEPLOY_FILES:
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def deploy_info(environment: Mapping[str, str] | None = None) -> dict[str, object]:
    """What the container really runs, and whether the stack env disagrees."""
    source = os.environ if environment is None else environment
    git = _git_commit()
    from_file = _deploy_file()
    stated = (source.get("AVIOR_DEPLOY_SHA") or "").strip()
    full = git or from_file or stated or _package_hash()
    origin = (
        "git" if git else "file" if from_file else "env" if stated else "content"
    )
    mismatch = bool(
        git
        and stated
        and not (git.startswith(stated) or stated.startswith(git))
    )
    return {
        "deploy": full[:_DEPLOY_LENGTH],
        "deploy_full": full,
        "deploy_source": origin,
        "deploy_env": stated or None,
        "deploy_mismatch": mismatch,
        "deploy_content": _package_hash(),
    }


def deploy_full_hash(environment: Mapping[str, str] | None = None) -> str:
    """The deployed commit of the tree the container runs, untruncated."""
    return str(deploy_info(environment)["deploy_full"])


def deploy_hash(environment: Mapping[str, str] | None = None) -> str:
    """The deployed code's id, shortened for the header: commit or package hash."""
    return str(deploy_info(environment)["deploy"])


def library_version(index_file: Path) -> str:
    """The Shared Library version: the installed movie library package.

    `movie_nfo_lib` carries its own version (e.g. "1.0.80"); it is the library
    that parses the sidecars. Without one, the index's content hash answers,
    and an index written before that field falls back to its scan time - the
    header is never empty for lack of a version.
    """
    # The build's pin first: the library's own __version__ was seen to lag its
    # release tag by two versions, so the tag is the honest identifier.
    for candidate in _LIBRARY_FILES:
        try:
            pinned = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if pinned:
            return pinned
    stated = str(_MOVIE_LIBRARY_VERSION or "").strip()
    if stated:
        return stated
    try:
        with index_file.open("r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return ""
    match = _LIBRARY_VERSION.search(head)
    if match is not None:
        return match.group(1)
    stamp = _LIBRARY_STAMP.search(head)
    if stamp is None:
        return ""
    try:
        return datetime.fromisoformat(stamp.group(1)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""

_LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
_LOG_DATEFORMAT = "%Y-%m-%d %H:%M:%S"

# Hop-by-hop headers and the ones this proxy answers itself. `content-encoding`
# belongs here: httpx hands back the decoded body, so forwarding the header would
# make the browser decompress plain bytes. `x-user-*` is rebuilt from the session,
# never taken from the client.
_MOVIE_DB_DROP_HEADERS = frozenset(
    {
        "host",
        "cookie",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
        "content-encoding",
        "set-cookie",
    }
)

# The pattern assistant is used in bursts while a rule is edited, so the model
# stays resident for that session without reloading on every click. Ollama
# forwards keep_alive on its OpenAI-compatible endpoint; other providers ignore
# the unknown field. The value is application-specific, not server-specific:
# the scheduler must not pin the model between reconciliations.
_SUGGEST_TEMPERATURE = 0.2
_SUGGEST_KEEP_ALIVE = "15m"


def configure_logging() -> None:
    """Give the container log a timestamp on every line.

    Uvicorn's default format has none, so a failure that happened overnight
    could not be placed in time. Uvicorn configures its loggers before it
    imports this module, so replacing the formatters here sticks.
    """
    formatter = logging.Formatter(_LOG_FORMAT, _LOG_DATEFORMAT)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", ""):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)


configure_logging()


from .avior import AviorMongoError, AviorMongoRepository, DuplicatePolicy
from .avior_filename import build_avior_output_name

from . import genres as genres_module
from . import zen_models
from .content_genres import (
    CANONICAL_GENRES,
    genre_options,
    stored_from_values,
    values_from_stored,
)
from .library_genres import grounded_genres
from .chat_history import ChatHistory
from .config import (
    AppConfig,
    ConfigError,
    FilmRuleConfig,
    RecordingPoolConfig,
    ShortPoolConfig,
    load_config,
)
from .domain import Channel, Decision, EpgEvent, TimerOptions, TimerRecord
from .log_metadata import LogFacts
from .dvbms import DvbmsClient, DvbmsError
from .epg_store import EpgStore
from .library import (
    LibraryIndex,
    MovieFile,
    build_index,
    log_facts_for,
    log_recorded_at,
    nfo_details,
    nfo_year_runtime,
    nfo_ratings,
    sidecar_fields,
    movie_year,
    read_sidecar,
    read_text_file,
    sidecar_kinds,
    sidecar_recorded_at,
    sidecar_year,
    library_from_payload,
    library_payload,
    log_facts,
    normalize_title,
    scan_library,
    configure_sidecar_cache,
    sidecar_cache_warmed,
)
from .library_metadata import LibraryMetadataIndex
from . import series_catalog as series_catalog_module
from .series_catalog import SeriesEpisodeCatalog, SeriesRatingCatalog
from .sidecar_cache import SidecarCache, sidecar_cache_enabled
from .library_metadata_worker import LibraryMetadataWorker
from . import chat as chat_module
from .maintenance import (
    MoveOutcome,
    PoolPolicy,
    PoolScan,
    ShortScan,
    ShortTolerance,
    move_to_archive,
    scan_pool as scan_pool_folder,
    video_file,
    scan_short,
)
from . import dataquery
from . import procedures as procedures_module
from .pending import PendingCache
from .planner import (
    RECURRENCE_DAYS,
    epg_audio_layout,
    quality_tier_index,
    _event_key,
    _existing_copies_status,
    plan_movie_timers,
)
from .reconcile import (
    ReconcileReport,
    TimerOwnerIndex,
    _delete_owned_timer,
    commit_intents,
    delete_finished_timers,
    reconcile_timers,
)
from .applog import ApplicationLog
from .mediathek import (
    MediathekError,
    attach_imdb_ratings,
    fetch_mediathek_options,
    imdb_title_candidates,
    search_mediathek,
)
from . import mediathek_taxonomy as mediathek_taxonomy
from .auth import ROLE_ADMIN, ROLE_RO, ROLE_TI, User, UserStore, within_play_window
from .stream_grants import Playback, StreamGrants
from .streaming import StreamManager
from .auth_service import (
    ACCESS as ACCESS,
    AuthService,
    LoginThrottle,
    create_auth_router,
)
from .oidc import OidcSettings
from .marks import mark_candidates, nfo_tmdb_id
from .scrape_rescrape import add_rating_recording, mark_nfo_ok, rescrape_recording
from movie_metadata.moves import list_directories, move_recordings, save_last_move, undo_last_move
from .media_marks import (
    SETTABLE_STATUSES,
    STATUSES as MOVIE_STATUSES,
    MediaMarks,
)
from .works import Works, work_entries
from .probe import MediaFacts, ProbeCache, audio_layout, probe_media
from .registry import ManagedTimer, TimerRegistry, timer_signature
from .runs import RunHistory
from .rules import (
    Classifier,
    OpenAICompatibleClassifier,
    canonical_movie_key,
    classify_event,
    description_has_prose,
    MOVIE_INCLUDE_PREFIX,
    SERIES_INCLUDE_PREFIX,
    episode_marker,
    event_info_line_and_year,
    include_key,
    series_key,
    series_label,
    part_of_total,
)


LibraryScanner = Callable[..., LibraryIndex]

PLAY_HELPER = r"""@echo off
rem Installs the dvbplay:// and dvbplayweb:// schemes for the current user - no admin rights needed.
rem The service emits dvbplay://<host>/<path>; the handler turns that into a UNC
rem path and hands the file to the program Windows associates with it.
rem dvbplayweb://play?url=<stream>&sub=<subtitle> opens a web stream in MPC-HC,
rem downloading the subtitle first so it can be passed with /sub.
set "dir=%LOCALAPPDATA%\dvbplay"
mkdir "%dir%" 2>nul
rem A handler installed by movie-db is proven on this machine: do not replace it,
rem both understand dvbplay://host/path.
if exist "%dir%\dvbplay.ps1" goto web
> "%dir%\dvbplay.ps1" echo param([Parameter(Mandatory = $true)][string]$Url)
>> "%dir%\dvbplay.ps1" echo $rest = ($Url -replace '^dvbplay://', '').TrimEnd('/', '\')
>> "%dir%\dvbplay.ps1" echo $rest = [System.Uri]::UnescapeDataString($rest)
>> "%dir%\dvbplay.ps1" echo if ($rest -match '^\\\\') { $path = $rest } else { $path = '\\' + ($rest -replace '/', '\') }
>> "%dir%\dvbplay.ps1" echo Start-Process -FilePath $path
:web
> "%dir%\dvbplayweb.ps1" echo param([Parameter(Mandatory = $true)][string]$Url)
>> "%dir%\dvbplayweb.ps1" echo $log = Join-Path $env:LOCALAPPDATA 'dvbplay\dvbplayweb.log'
>> "%dir%\dvbplayweb.ps1" echo function Write-Log($text) { Add-Content -Path $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $text) -Encoding utf8 }
>> "%dir%\dvbplayweb.ps1" echo try {
>> "%dir%\dvbplayweb.ps1" echo $query = $Url.Substring($Url.IndexOf('?') + 1)
>> "%dir%\dvbplayweb.ps1" echo $pairs = @{}
>> "%dir%\dvbplayweb.ps1" echo $amp = [char]38
>> "%dir%\dvbplayweb.ps1" echo foreach ($part in $query.Split($amp)) {
>> "%dir%\dvbplayweb.ps1" echo $eq = $part.IndexOf('=')
>> "%dir%\dvbplayweb.ps1" echo if ($eq -gt 0) { $k = $part.Substring(0, $eq); $v = $part.Substring($eq + 1); $pairs[[System.Uri]::UnescapeDataString($k)] = [System.Uri]::UnescapeDataString($v) }
>> "%dir%\dvbplayweb.ps1" echo }
>> "%dir%\dvbplayweb.ps1" echo $video = $pairs['url']
>> "%dir%\dvbplayweb.ps1" echo $sub = $pairs['sub']
>> "%dir%\dvbplayweb.ps1" echo Write-Log 'Webstream angefordert'
>> "%dir%\dvbplayweb.ps1" echo $player = $null
>> "%dir%\dvbplayweb.ps1" echo foreach ($candidate in @('C:\Program Files\MPC-HC\mpc-hc64.exe', 'C:\Program Files\MPC-HC64\mpc-hc64.exe', 'C:\Program Files\MPC-HC\mpc-hc.exe', 'C:\Program Files (x86)\MPC-HC\mpc-hc.exe')) {
>> "%dir%\dvbplayweb.ps1" echo if (Test-Path -LiteralPath $candidate) { $player = $candidate; break }
>> "%dir%\dvbplayweb.ps1" echo }
>> "%dir%\dvbplayweb.ps1" echo if (-not $player) { Write-Log 'FEHLER: MPC-HC nicht gefunden'; exit 1 }
>> "%dir%\dvbplayweb.ps1" echo $playerArgs = @()
>> "%dir%\dvbplayweb.ps1" echo if ($sub) {
>> "%dir%\dvbplayweb.ps1" echo try {
>> "%dir%\dvbplayweb.ps1" echo $ext = [System.IO.Path]::GetExtension(([System.Uri]$sub).AbsolutePath)
>> "%dir%\dvbplayweb.ps1" echo if (-not $ext) { $ext = '.srt' }
>> "%dir%\dvbplayweb.ps1" echo $dir = Join-Path $env:TEMP 'dvbplayweb'
>> "%dir%\dvbplayweb.ps1" echo $null = New-Item -ItemType Directory -Path $dir -Force
>> "%dir%\dvbplayweb.ps1" echo $subFile = Join-Path $dir ('sub' + $ext)
>> "%dir%\dvbplayweb.ps1" echo Invoke-WebRequest -UseBasicParsing -Uri $sub -OutFile $subFile
>> "%dir%\dvbplayweb.ps1" echo if ($ext -eq '.vtt') { $raw = Get-Content -LiteralPath $subFile -Encoding utf8; $out = @(); $n = 0; foreach ($line in $raw) { if ($line -match '^WEBVTT') { continue }; if ($line -match '^(\d{2}:\d{2}:\d{2}\.\d{3})\s+--^>\s+(\d{2}:\d{2}:\d{2}\.\d{3})') { $n++; $out += $n; $out += ($matches[1].Replace('.', ',') + ' --^> ' + $matches[2].Replace('.', ',')); continue }; if ($n -eq 0 -or $line -match '^\d+$') { continue }; $out += $line }; $subFile = Join-Path $dir 'sub.srt'; $out ^| Set-Content -LiteralPath $subFile -Encoding utf8 }
>> "%dir%\dvbplayweb.ps1" echo function ToSrt($v) { $v = $v.Trim().TrimEnd('s'); $p = $v.Split(':'); $h = 0; $m = 0; $s = 0.0; if ($p.Count -eq 3) { $h = [int]$p[0]; $m = [int]$p[1]; $s = [double]::Parse($p[2], [Globalization.CultureInfo]::InvariantCulture) } elseif ($p.Count -eq 2) { $m = [int]$p[0]; $s = [double]::Parse($p[1], [Globalization.CultureInfo]::InvariantCulture) } else { $s = [double]::Parse($p[0], [Globalization.CultureInfo]::InvariantCulture) }; $total = [int][math]::Round((($h * 3600) + ($m * 60) + $s) * 1000); if ($total -ge 36000000) { $total -= 36000000 }; $h = [int][math]::Floor($total / 3600000); $r = $total - $h * 3600000; $m = [int][math]::Floor($r / 60000); $r2 = $r - $m * 60000; $si = [int][math]::Floor($r2 / 1000); $ms = $r2 - $si * 1000; return ('{0:D2}:{1:D2}:{2:D2},{3:D3}' -f $h, $m, $si, $ms) }
>> "%dir%\dvbplayweb.ps1" echo function GetPText($node) { $t = ''; foreach ($c in $node.ChildNodes) { if ($c.LocalName -eq 'br') { $t += "`n" } elseif ($c.HasChildNodes) { $t += GetPText $c } else { $t += $c.InnerText } }; return $t }
>> "%dir%\dvbplayweb.ps1" echo try { $head = Get-Content -LiteralPath $subFile -TotalCount 5 -Encoding utf8; $isXml = ($head -match '^\s*^<') -or $ext -eq '.ttml' -or $ext -eq '.xml'; if ($isXml) { $xml = New-Object Xml.XmlDocument; $xml.Load($subFile); $nsm = New-Object Xml.XmlNamespaceManager($xml.NameTable); $nsm.AddNamespace('tt', 'http://www.w3.org/ns/ttml'); $ps = $xml.SelectNodes('//tt:p', $nsm); $out = @(); $n = 0; foreach ($pnode in $ps) { $txt = (GetPText $pnode).Replace('^<br/^>', "`n").Replace('^<br^>', "`n").Trim(); if (-not $txt) { continue }; $n++; $out += $n; $out += ((ToSrt $pnode.GetAttribute('begin')) + ' --^> ' + (ToSrt $pnode.GetAttribute('end'))); $out += $txt; $out += '' }; if ($n -gt 0) { $subFile = Join-Path $dir 'sub.srt'; $out ^| Set-Content -LiteralPath $subFile -Encoding utf8; Write-Log ('TTML umgewandelt, Cues=' + $n) } } } catch { Write-Log ('TTMLFEHLER: ' + $_.Exception.Message) }
>> "%dir%\dvbplayweb.ps1" echo $playerArgs += '/sub'
>> "%dir%\dvbplayweb.ps1" echo $playerArgs += $subFile
>> "%dir%\dvbplayweb.ps1" echo Write-Log ('SUBFILE=' + $subFile)
>> "%dir%\dvbplayweb.ps1" echo } catch { Write-Log 'Untertitel nicht verfügbar' }
>> "%dir%\dvbplayweb.ps1" echo }
>> "%dir%\dvbplayweb.ps1" echo $playerArgs += $video
>> "%dir%\dvbplayweb.ps1" echo Start-Process -FilePath $player -ArgumentList $playerArgs
>> "%dir%\dvbplayweb.ps1" echo Write-Log 'MPC-HC gestartet'
>> "%dir%\dvbplayweb.ps1" echo } catch { Write-Log 'Webstream konnte nicht gestartet werden'; exit 3 }
:register
reg add "HKCU\Software\Classes\dvbplay" /ve /d "URL:dvbplay Protocol" /f >nul
reg add "HKCU\Software\Classes\dvbplay" /v "URL Protocol" /d "" /f >nul
reg add "HKCU\Software\Classes\dvbplay\shell\open\command" /ve /d "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"%dir%\dvbplay.ps1\" \"%%1\"" /f >nul
reg add "HKCU\Software\Classes\dvbplayweb" /ve /d "URL:dvbplayweb Protocol" /f >nul
reg add "HKCU\Software\Classes\dvbplayweb" /v "URL Protocol" /d "" /f >nul
reg add "HKCU\Software\Classes\dvbplayweb\shell\open\command" /ve /d "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"%dir%\dvbplayweb.ps1\" \"%%1\"" /f >nul
echo Fertig: dvbplay:// und dvbplayweb:// sind registriert.
pause
"""

# The glossary a chat client can load directly without keeping a local copy.
LLM_CONTEXT = Path(__file__).parent / "llm_context.md"
LogFactsReader = Callable[[MovieFile], LogFacts | None]

# Distinct days a title has to appear on before the overview treats it as a
# series (not a film). The planner uses the same threshold to keep
# magazines out of the refresh pass.
_SERIES_RECURRENCE_DAYS = RECURRENCE_DAYS


def _iso_date(value: str | None) -> date | None:
    """A date query parameter, or None when it is absent or unreadable."""
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def seconds_until(now: datetime, moment: time_of_day) -> float:
    """Seconds from now to the next occurrence of a wall-clock time."""
    target = datetime.combine(now.date(), moment)
    if target <= now:
        target += timedelta(days=1)
    # A cycle that starts a few milliseconds early would repeat the same plan.
    return max(1.0, (target - now).total_seconds())


class ChatMessage(BaseModel):
    role: str
    content: str
    tool_calls: list[dict[str, object]] = []
    served_by: dict[str, object] = {}
    took_seconds: float = 0.0


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    # Continue an archived conversation. Absent starts a new one, whose id comes
    # back in the response and is sent along with every later turn.
    chat_id: str | None = None


class StreamTokenRequest(BaseModel):
    path: str


class LibraryRescanRequest(BaseModel):
    roots: list[str] | None = None


class ScrapeDiscrepancyActionRequest(BaseModel):
    paths: list[str]
    confirm: bool = False


class ScrapeAddRatingRequest(BaseModel):
    paths: list[str]
    low_score_threshold: float = Field(gt=0)

class LibraryMoveRequest(BaseModel):
    sources: list[str]
    target_directory: str
    series: bool = False
    series_name: str | None = None

class PoolMoveRequest(BaseModel):
    kind: str = "duplicate"
    source: str
    stems: list[str]
    # "archive" is the recycle bin; "move" is the configured working folder.
    target: str = "archive"


class LibraryMarkEditRequest(BaseModel):
    """Rating, watch status and note of one recording, keyed by its file."""

    path: str
    rating: int | None = None
    status: str | None = None
    note: str | None = None
    # The calendar day of the status decision; omitted means "today".
    status_at: str | None = None


class SeriesRatingRequest(BaseModel):
    """Fetch (once) and cache the IMDb rating of one selected series."""

    key: str
    name: str
    # Manually entered title to search under instead of the series name, or a
    # tt id from a suggestion; both still cache under the series' own key.
    query_name: str | None = None
    imdb_id: str | None = None


class SeriesGuideRefreshRequest(BaseModel):
    """Force-fetch the cached episode guide of one series."""

    name: str


class LibraryMarkScopeRequest(BaseModel):
    """Rating and watch status for every episode of a series or one season."""

    scope: str
    series: str
    season: int | None = None
    rating: int | None = None
    status: str | None = None
    # The calendar day of the status decision for every episode; omitted
    # means the store stamps today (same rule as the single-work editor).
    status_at: str | None = None


class MovieRatingRequest(BaseModel):
    sterne: int


class MovieStatusRequest(BaseModel):
    status: str
    status_at: str | None = None


class MovieNoteRequest(BaseModel):
    text: str


class MarkRequest(BaseModel):
    # The recording the operator clicked; the service derives the work from it.
    path: str
    # None keeps the stored value, so one column can be toggled alone.
    watched: bool | None = None
    wanted: bool | None = None


class ConfigUpdate(BaseModel):
    yaml: str
    # The revision the editor loaded. A save whose base is stale is refused.
    revision: str | None = None


_COMPILE_CALL = re.compile(r"""re\.(?:compile|match|search|fullmatch)\(\s*[rR]?(['"])(.+?)\1""")


def _pattern_candidates(text: str) -> list[str]:
    """The plausible patterns in a model answer.

    A model may answer with the pattern alone, wrapped in backticks, quoted, as
    a Python literal (r'...') or as a whole call (re.compile(r'...')). All four
    carry the same pattern; the wrapper is noise.
    """
    candidates: list[str] = []
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        call = _COMPILE_CALL.search(candidate)
        if call is not None:
            candidates.append(call.group(2))
            continue
        candidate = candidate.removeprefix("regex:").removeprefix("Regex:").strip()
        candidate = candidate.strip("`").strip()
        if len(candidate) >= 3 and candidate[0] in "rR" and candidate[1] in "'\"" and candidate[-1] == candidate[1]:
            candidate = candidate[2:-1]
        elif len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "'\"":
            candidate = candidate[1:-1]
        candidate = candidate.strip()
        if candidate:
            candidates.append(candidate)
    return candidates


def _file_size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _config_revision(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    return f"{stat.st_mtime_ns}-{stat.st_size}"


def _etag_for(payload: bytes) -> str:
    """Strong quoted ETag derived from pre-serialized UTF-8 JSON bytes."""
    return f'"{hashlib.sha256(payload).hexdigest()[:32]}"'


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Whether an If-None-Match header matches the current ETag."""
    if not if_none_match:
        return False
    for raw in if_none_match.split(","):
        token = raw.strip()
        if not token:
            continue
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == etag:
            return True
    return False


class DeleteExternalRequest(BaseModel):
    timer_ids: list[str]


class RulesPreviewRequest(BaseModel):
    rules: list[dict]


class RegexSuggestRequest(BaseModel):
    description: str
    pattern: str = ""
    examples: list[dict] = []


class ExclusionRequest(BaseModel):
    # Either a live timer, or a name the operator types - a magazine like
    # "NaturNah" does not have a single timer to start from.
    timer_id: str | None = None
    label: str | None = None


class IncludeItem(BaseModel):
    key: str
    label: str = ""


class IncludeRequest(BaseModel):
    items: list[IncludeItem]


@dataclass(frozen=True)
class TimerLookup:
    """Titles and registry owners pre-indexed for movie_key_for_timer."""

    by_identity: dict[tuple[str, str], str]
    by_pdc: dict[tuple[str, str], str]
    by_title: dict[tuple[str, str], list[tuple[str, "EpgEvent"]]]
    event_by_identity: dict[tuple[str, str], "EpgEvent"]
    event_by_pdc: dict[tuple[str, str], "EpgEvent"]
    owners_by_guid: dict[str, list["ManagedTimer"]]
    owners_by_id: dict[str, list["ManagedTimer"]]
    owners_by_signature: dict[str, list["ManagedTimer"]]


_LIBRARY_EPISODE_MARKER = re.compile(r"\(\s*\d{1,6}(?:[_\s/]\d{1,6})?\s*\)")


def _library_series_keys(
    library: LibraryIndex, patterns: Sequence[object]
) -> tuple[set[str], set[str]]:
    """Series names with at least one episode already in the library.

    Two shapes occur. A marked file includes the counter in its name
    ("Morden im Norden (3) - ..."), so the text before it is the series. An
    unmarked one relies on its folder ("Tracks East/"), which only counts as a
    series when the folder contains more than one episode (a film folder contains a
    single recording and must not turn a title into a series).
    """
    from_episodes: set[str] = set()
    # A folder only names a series when its files actually carry that name:
    # "Tracks East - Die", "Tracks East - Jetzt erst recht". A flat folder of
    # unrelated films ("FilmeHD") never does.
    named_in_folder: dict[Path, int] = {}
    for movie in library.movies:
        folder = normalize_title(movie.path.parent.name)
        if folder and normalize_title(movie.path.stem).startswith(folder):
            named_in_folder[movie.path.parent] = named_in_folder.get(movie.path.parent, 0) + 1
        stem = movie.path.stem
        match = _LIBRARY_EPISODE_MARKER.search(stem)
        if match is None:
            continue
        # "Alles gelogen (2024).mkv" includes a release year, not an episode
        # counter. Treating it as one turned every film into a series.
        inner = match.group(0).strip("() ").strip()
        if inner.isdigit() and 1900 <= int(inner) <= 2100:
            continue
        prefix = normalize_title(stem[: match.start()])
        if len(prefix) >= 8:
            from_episodes.add(prefix)

    from_folders = {
        normalize_title(folder.name)
        for folder, count in named_in_folder.items()
        if count >= 2 and len(normalize_title(folder.name)) >= 4
    }
    return from_episodes, from_folders


def chat_endpoints(config: AppConfig) -> list[dict[str, object]]:
    """Configured chat endpoints: primary first, fallback candidates after it."""
    chat_config = config.llm.chat
    endpoints: list[dict[str, object]] = []
    primary = chat_config.primary() if chat_config is not None else None
    if primary is not None:
        endpoints.append(
            {
                "base_url": primary.base_url,
                "model": primary.model,
                "api": primary.api,
                "api_key": primary.api_key,
                "num_ctx": primary.num_ctx,
                "reasoning": primary.reasoning,
                "timeout_seconds": primary.timeout_seconds,
                "slow_timeout_seconds": primary.slow_timeout_seconds,
            }
        )
    elif config.llm.base_url and config.llm.model:
        endpoints.append(
            {"base_url": config.llm.base_url, "model": config.llm.model, "api": "openai"}
        )
    if chat_config is not None and chat_config.fallback is not None:
        fallback = chat_config.fallback
        template = {
            "base_url": fallback.base_url,
            "api": fallback.api,
            "api_key": fallback.api_key,
            "num_ctx": fallback.num_ctx,
            "reasoning": fallback.reasoning,
            "timeout_seconds": fallback.timeout_seconds,
            "slow_timeout_seconds": fallback.slow_timeout_seconds,
            "allow_queries": fallback.allow_queries,
        }
        if fallback.api == "openai":
            free = zen_models.fetch_free_models(fallback.base_url, fallback.api_key)
            candidates = zen_models.fallback_candidates(
                fallback.base_url, fallback.model, free
            )
            # `auto` with an unreachable catalog has no candidate: the primary
            # still answers. An explicit model keeps its one endpoint.
            for model in candidates:
                endpoints.append({**template, "model": model})
        else:
            endpoints.append({**template, "model": fallback.model})
    elif config.llm.fallback_base_url and config.llm.fallback_model:
        endpoints.append(
            {
                "base_url": config.llm.fallback_base_url,
                "model": config.llm.fallback_model,
                "api": "openai",
            }
        )
    return endpoints


def decision_endpoints(config: AppConfig) -> list[dict[str, object]]:
    """Configured decision endpoints; falls back to the chat endpoints."""
    decision = config.llm.decision
    if decision is None or (decision.primary() is None and decision.fallback is None):
        return chat_endpoints(config)
    endpoints: list[dict[str, object]] = []
    primary = decision.primary()
    if primary is not None:
        endpoints.append(
            {
                "base_url": primary.base_url,
                "model": primary.model,
                "api": primary.api,
                "api_key": primary.api_key,
                "num_ctx": primary.num_ctx,
                "reasoning": primary.reasoning,
                "timeout_seconds": primary.timeout_seconds,
                "slow_timeout_seconds": primary.slow_timeout_seconds,
                "rpm_limit": primary.rpm_limit,
                "tpm_limit": primary.tpm_limit,
                "rpd_limit": primary.rpd_limit,
            }
        )
    if decision.fallback is not None:
        fallback = decision.fallback
        endpoints.append(
            {
                "base_url": fallback.base_url,
                "model": fallback.model,
                "api": fallback.api,
                "api_key": fallback.api_key,
                "num_ctx": fallback.num_ctx,
                "reasoning": fallback.reasoning,
                "timeout_seconds": fallback.timeout_seconds,
                "slow_timeout_seconds": fallback.slow_timeout_seconds,
                "rpm_limit": fallback.rpm_limit,
                "tpm_limit": fallback.tpm_limit,
                "rpd_limit": fallback.rpd_limit,
            }
        )
    return endpoints


def _apply_library_series(
    decisions: Sequence[Decision],
    patterns: Sequence[object],
    library: LibraryIndex,
) -> list[Decision]:
    """Record missing episodes of a series already in the library.

    The operator keeps these series by hand; a rule that does not mention them
    must not stop the next episode. A recorded episode still goes through the
    normal name match, so one that is already in the library stays a skip.
    """
    from_episodes, from_folders = _library_series_keys(library, patterns)
    if not from_episodes and not from_folders:
        return list(decisions)

    # Only titles with an episode marker take part. A title without one cannot
    # be told apart from a daily magazine that simply has a folder of its own:
    # "Hamburg Journal" and "Landesschau" match the same signal as a documentary
    # series, and the snapshot contains 773 such airings. Those series are recorded
    # with the Include button instead, which covers every airing of that title.
    matched: set[str] = set()
    for decision in decisions:
        if decision.action != "unresolved":
            continue
        title = decision.event.title
        if episode_marker(title, patterns) is None:
            continue
        key = series_key(title, patterns)
        if len(key) < 8:
            continue
        if key in from_folders or any(recorded.endswith(key) for recorded in from_episodes):
            matched.add(title)

    if not matched:
        return list(decisions)

    result: list[Decision] = []
    for decision in decisions:
        if decision.action != "unresolved" or decision.event.title not in matched:
            result.append(decision)
            continue
        result.append(
            replace(
                decision,
                action="include",
                reason="series is already in the library; this episode is missing",
                confidence=None,
                origin="library",
            )
        )
    return result


def _apply_series_inclusion(
    decisions: Sequence[Decision],
    patterns: Sequence[object],
) -> list[Decision]:
    """Record the other parts of a multi-part broadcast once one part is included.

    The EPG advertises two parts of the same documentary with two different
    descriptions; the keyword rules look at that prose, so part 1 matched and
    part 2 stayed unresolved although no operator would want half of it.

    Only "(1/2)" style markers take part. Grouping by a plain episode counter
    would turn one matched episode of a daily series into every airing of the
    next three weeks - five hundred airings on this installation - and each
    episode has its own movie identity, so the per-movie cap would not stop it.

    An explicit exclusion is left alone and an operator exclusion still wins,
    because that pass runs after this one.
    """
    included: dict[tuple[str, int], str] = {}
    for decision in decisions:
        if decision.action != "include":
            continue
        part = part_of_total(decision.event.title, patterns)
        if part is None:
            continue
        included.setdefault(part, decision.event.title)

    if not included:
        return list(decisions)

    result: list[Decision] = []
    for decision in decisions:
        if decision.action != "unresolved":
            result.append(decision)
            continue
        part = part_of_total(decision.event.title, patterns)
        if part is None:
            result.append(decision)
            continue
        trigger = included.get(part)
        if trigger is None:
            result.append(decision)
            continue
        result.append(
            replace(
                decision,
                action="include",
                reason=f"same multi-part broadcast as {trigger!r}, which a rule included",
                confidence=None,
                origin="series",
            )
        )
    return result


_EXCLUSION_SEPARATORS = (" -", " - ", ":", " (", "(", "-", "/", ", ")


def _extends_label(folded_title: str, label: str) -> bool:
    """Whether the title is the excluded label plus a separator and more text.

    "rbb24 Reportage: Häusliche Gewalt" and "NaturNah: Die Robbenwächter" are
    issues of a magazine the operator excluded once. The separator is required
    so that "Unser Land in den 60ern" is not swallowed by "Unser Land".
    """
    label_folded = label.casefold().strip()
    if not label_folded or not folded_title.startswith(label_folded):
        return False
    rest = folded_title[len(label_folded) :]
    return rest == "" or rest.startswith(_EXCLUSION_SEPARATORS)


def _apply_series_exclusion(
    decision: Decision,
    excluded: Mapping[str, str],
    patterns: Sequence[object],
) -> Decision:
    """Override a rule decision when the operator excluded that series.

    The exclusion is applied after the rules, so nothing can bring the series
    back: an include is downgraded, and an unresolved broadcast is blocked too.
    A decision a rule already excluded keeps its own reason.
    """
    if decision.action == "exclude":
        return decision
    title = decision.event.title
    matched = series_key(title, patterns) in excluded
    if not matched:
        folded = title.casefold()
        matched = any(_extends_label(folded, label) for label in excluded.values())
    if not matched:
        return decision
    return replace(
        decision,
        action="exclude",
        reason="name excluded by operator",
        confidence=None,
        origin="operator",
    )


def _apply_movie_include(
    decision: Decision, included: set[str], patterns: Sequence[object]
) -> Decision:
    """Record an operator-selected broadcast even when no rule wanted it.

    Runs after the exclusions, so a deliberate exclusion still wins. A series
    inclusion matches every episode; a one-off matches only its own identity.
    """
    if decision.action == "include" or decision.origin == "operator":
        return decision
    candidates = {
        f"{SERIES_INCLUDE_PREFIX}{series_key(decision.event.title, patterns)}",
    }
    if decision.movie_key:
        candidates.add(f"{MOVIE_INCLUDE_PREFIX}{decision.movie_key}")
    if not candidates & included:
        return decision
    return replace(
        decision,
        action="include",
        reason="selected by operator",
        confidence=None,
        origin="operator",
    )


class TimerApplication:
    def __init__(
        self,
        config_path: str | Path,
        state_dir: str | Path,
        *,
        client: DvbmsClient | None = None,
        avior_db: AviorMongoRepository | None = None,
        library_scanner: LibraryScanner = scan_library,
        log_reader: LogFactsReader | None = None,
        media_probe: Callable[[Path], MediaFacts | None] | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.environment = dict(os.environ if environment is None else environment)
        self.config = load_config(self.config_path, self.environment)
        genres_module.configure(
            self.config.media.genre_rules, self.config.media.genre_keywords
        )
        self._injected_client = client is not None
        self.client = client or self._make_client(self.config)
        self._injected_avior_db = avior_db is not None
        self.avior_db = avior_db or self._make_avior_db(self.config)
        self.avior_go_status = "not-configured" if not self.config.avior_go.mongo_url else "checking"
        # Avior-Go's duplicate rules, replaced on every cycle. The defaults match
        # Avior-Go's own when the collections are absent.
        self.duplicate_policy = DuplicatePolicy()
        self.library_scanner = library_scanner
        self.log_reader = log_reader
        self.registry = TimerRegistry(self.state_dir / "timer-registry.sqlite")
        # One row per account and work stores every field a person can set:
        # seen, wanted, own rating, watch status and note. Legacy stores are
        # migrated into this table once.
        self.media_marks = MediaMarks(
            self.state_dir / "media-marks.sqlite",
            timezone=self.config.timer.timezone,
        )
        self.media_marks.import_legacy(
            self.state_dir / "library-marks.sqlite",
            self.state_dir / "movie-user-data.sqlite",
        )
        # Which file belongs to which film: a copy of the film database's list,
        # pulled from it so the library rows can carry a film's identity.
        self.works = Works(self.state_dir / "works.sqlite")
        # Quality is a property of the file: the comparison probes the recording
        # and the library copy without reading a sidecar.
        self.media_probe = ProbeCache(media_probe or probe_media)
        self._mark_keys: dict[str, list[str]] = {}
        self._mark_keys_revision: int | None = None
        self.run_history = RunHistory(self.state_dir / "runs.sqlite")
        self.log = ApplicationLog(self.state_dir)
        self.chat_history = ChatHistory(self.state_dir / "chats.sqlite")
        # A restart ends a cycle that was still running; the row would stay
        # "running" forever and hide that nothing happened.
        self.run_history.close_running()
        # The overview reloads every thirty seconds and DVBMS sends 4.4 MB per
        # read. Without a short cache the browser alone kept the Media Server
        # busy enough that its own timer list requests timed out.
        self._timer_cache: tuple[float, list[TimerRecord]] | None = None
        self._timer_cache_seconds = 10.0
        self._timers_dirty = False
        self._timers_revision = 0
        self._timers_response_cache: tuple[int, dict[str, object], bytes, str] | None = None
        # The decisions payload is the largest answer the service gives: sixteen
        # thousand rows. It changes only when a cycle ends or a list changes, so
        # it is built once per revision, avoiding per-request rebuilds.
        self._decisions_revision = 0
        self._decisions_cache: tuple[int, bytes, str] | None = None

        self.epg_store = EpgStore(self.state_dir / "epg.sqlite")
        self.epg_refreshed_at: datetime | None = self.epg_store.last_refresh()
        self.epg_event_count: int = self.epg_store.count()
        self.llm: Classifier | None = self._make_llm(self.config)
        self._lock = asyncio.Lock()
        # The outcome of the last cycle survives a restart, so the overview
        # shows when it ran and how it ended so it does not start at "not-run".
        # A state directory without that record has never reconciled, and the
        # scheduler starts right away because the timer state is unknown.
        self.run_state_path = self.state_dir / "last-run.json"
        self.last_run_at: datetime | None = None
        self.last_status = "not-run"
        self.last_error: str | None = None
        self.last_error_detail: str | None = None
        self.unavailable_channels: list[str] = []
        self.last_report = ReconcileReport()
        self._load_run_state()
        # The last cycle's decisions survive a restart: a container update no
        # longer leaves the overview and the candidate list empty until the
        # first scheduled cycle.
        self.decisions_path = self.state_dir / "decisions.json"
        self.last_decisions = self._load_decisions()
        # The scan walks 67,000 files; until the next cycle runs, every answer
        # about the library would be "nothing there". The index is written after
        # each scan and rebuilt here, so a restart keeps answering.
        self.library_path = self.state_dir / "library-index.json"
        # What DVBMS told us last time. A restart answers from these files; the
        # next cycle is what asks DVBMS again.
        self.timers_path = self.state_dir / "timers.json"
        self.channels_path = self.state_dir / "channels.json"
        self.directories_path = self.state_dir / "library-dirs.json"
        # Which names each directory contained last time, keyed by its mtime. An
        # unchanged directory is not listed again, which is what the scan spends
        # its time on.
        self.directory_cache: dict[str, dict[str, object]] = self._load_directories()
        # Pool files are offered in the search but never in `last_library`.
        self.pending_cache = PendingCache()
        # Facts of a recording's log, per path. Reading them costs a stat plus a
        # read per row, and the page reloads on each filter change. The media
        # mount is a user-share layer (shfs/FUSE), so even a local stat is a
        # round trip - the answer is remembered until the next scan replaces the
        # index. A log rewritten in between is read again one cycle later.
        self._log_facts: dict[str, object | None] = {}
        self._library_scan_lock = asyncio.Lock()
        self.last_library: LibraryIndex | None = self._load_library()
        self.library_metadata = LibraryMetadataIndex(
            self.state_dir / "library-metadata.sqlite"
        )
        # Running numbers from the broadcaster are not season/episode pairs.
        # The guide is fetched once per series on first view, then read here.
        self.series_catalog = SeriesEpisodeCatalog(
            self.state_dir / "library-metadata.sqlite"
        )
        # Series IMDb ratings are fetched only for a selected series, never
        # for the whole catalog; the endpoint just reads this cache.
        self.series_ratings = SeriesRatingCatalog(
            self.state_dir / "library-metadata.sqlite"
        )
        self.genre_prefill: dict[str, object] = {
            "running": False,
            "total": 0,
            "done": 0,
            "found": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }

        self.series_rating_prefill: dict[str, object] = {
            "phase": None,
            "running": False,
            "total": 0,
            "done": 0,
            "found": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        self.series_guide_prefill: dict[str, object] = {
            "running": False,
            "total": 0,
            "done": 0,
            "found": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        self.scrape_rescrape_job: dict[str, object] = {
            "running": False,
            "total": 0,
            "done": 0,
            "ok": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
            "results": [],
        }
        self.scrape_add_rating_job: dict[str, object] = {
            "running": False,
            "total": 0,
            "done": 0,
            "ok": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
            "results": [],
        }
        self.scrape_recommendation_job: dict[str, object] = {
            "running": False,
            "total": 0,
            "done": 0,
            "found": 0,
            "failed": 0,
            "current": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        self.sidecar_cache = (
            SidecarCache(self.state_dir / "library-metadata.sqlite")
            if sidecar_cache_enabled()
            else None
        )
        configure_sidecar_cache(self.sidecar_cache)
        self.library_metadata_worker = LibraryMetadataWorker(
            self.library_metadata,
            resolution_pattern=self.config.media.log_quality.resolution_pattern,
            audio_window_seconds=self.config.media.log_quality.audio_start_window_seconds,
            probe=self.media_probe,
            probe_allowed=self.probe_window_allows,
        )
        if self.last_library is not None:
            self.library_metadata_worker.restore_library(self.last_library)
        # The genre count walks every recording once; it is kept beside the index
        # it describes so it is not recounted for every search.
        self._genres_known: tuple[LibraryIndex, int] | None = None
        # The series catalog base walks every recording; cache it per library
        # object, metadata row revision and configured episode patterns.
        self._series_catalog_cache: procedures_module.SeriesCatalogBase | None = None
        self._series_catalog_cache_library: LibraryIndex | None = None
        self._series_catalog_cache_revision = -1
        self._series_catalog_cache_patterns: tuple[tuple[str, str], ...] = ()
        # The restored index contains what the last scan saw. Starting from empty
        # counters made a complete library look like it covered no root at all.
        restored = self.last_library
        self.last_scan_errors: tuple[str, ...] = restored.scan_errors if restored else ()
        self.last_scanned_roots: tuple[str, ...] = restored.scanned_roots if restored else ()
        self.last_root_counts: dict[str, int] = dict(restored.root_counts) if restored else {}
        self.last_root_bytes: dict[str, int] = dict(restored.root_bytes) if restored else {}
        # The exclusion lists that shape a name, filled by the next cycle.
        self._filename_exclusions: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())
        self._log_includes: tuple[str, ...] = ()
        self._log_excludes: tuple[str, ...] = ()
        self.last_library_count: int = len(self.last_library.movies) if self.last_library else 0
        self.last_library_scanned_at: datetime | None = (
            self.last_library.scanned_at if self.last_library else None
        )
        # Wall-clock seconds per reconciliation stage, so a slow run points at the
        # stage that took the time without requiring a profiler.
        self.last_phase_timings: dict[str, float] = {}
        # Timers whose registry row pointed at a dead id and was re-pointed at
        # the live one during the last cycle.
        self.timers_reclaimed: int = 0
        # What the current cycle is doing. Written before each stage so a run
        # that looks stuck says where it is, never a bare "running".
        self.phase: str = "idle"
        self.phase_detail: str = ""
        self.phase_since: datetime | None = None
        self._closed = False
        self.stream_manager = StreamManager()
        self.stream_grants = StreamGrants()

    def bump_decisions(self) -> None:
        """Invalidate the cached decision list after anything that changes it."""
        self._decisions_revision += 1
        self._decisions_cache = None

    def bump_timers(self) -> None:
        """Invalidate the rendered timer response cache."""
        self._timers_revision += 1
        self._timers_response_cache = None

    def probe_window_allows(self) -> bool:
        """Whether ffprobe may open a video now.

        Disabled means the previous behaviour: any view or manual rescan may
        probe missing fields. Enabled confines that video access to the
        configured local window; outside it the row stays pending and is
        picked up by the next full cycle or by the next view inside the
        window. Equal start and end mean the whole day is allowed.
        """
        window = self.config.metadata.probe_window
        if not window.enabled:
            return True
        start, end = window.start, window.end
        if start is None or end is None:  # validator rejects this for YAML
            return True
        now = datetime.now(ZoneInfo(self.config.timer.timezone)).replace(tzinfo=None).time()
        if start == end:
            return True
        if start < end:
            return start <= now < end
        return now >= start or now < end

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
        await self.stream_manager.close()
        await self.library_metadata_worker.stop()
        if self.llm is not None and hasattr(self.llm, "close"):
            await self.llm.close()
        if hasattr(self.client, "close"):
            await self.client.close()
        if self.avior_db is not None:
            self.avior_db.close()
        self.media_marks.close()
        self.works.close()
        if self.sidecar_cache is not None:
            self.sidecar_cache.close()
            configure_sidecar_cache(None)

    async def sync_works(self) -> int:
        """Pull the film database's file list; the table is a copy of it.

        The film database tracks which file belongs to which film; this service
        only keeps a copy of that list, so a library row can carry the film's
        identity without reading its `.nfo`.
        """
        # No host, no sync: the film database is a second container, and an
        # unset variable means this deployment has none. Defaulting to a
        # container name turned every start into a slow DNS timeout.
        base = self.environment.get("MOVIE_DB_URL")
        if not base:
            return 0
        try:
            async with httpx.AsyncClient(base_url=base, timeout=30.0, trust_env=False) as client:
                answer = await client.get(
                    "/api/collection/works",
                    # This service is the one caller that is allowed to ask.
                    headers={"x-user-id": "service"},
                )
                answer.raise_for_status()
                works = answer.json()["works"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            self.log.record(
                "warning",
                "service",
                "Filmdatenbank nicht erreichbar",
                key="works-sync",
                detail=str(exc),
            )
            return -1
        rows = work_entries(works, kodi_roots=self.config.media.kodi_path_roots)
        replaced = self.works.replace(rows)
        # A replaced works list can move a path to another film; the cached
        # mark keys name the film, so they are built again from the new list.
        self._mark_keys.clear()
        return replaced

    async def update_config(self, content: str) -> AppConfig:
        # The LLM block is environment configuration and must never be written
        # into the policy document (neither by the GUI nor by an API client).
        try:
            parsed_content = yaml.safe_load(content)
        except yaml.YAMLError:
            parsed_content = None
        if isinstance(parsed_content, dict) and "llm" in parsed_content:
            parsed_content.pop("llm", None)
            content = yaml.safe_dump(
                parsed_content, allow_unicode=True, sort_keys=False
            )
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
            # NamedTemporaryFile creates 0600. Replacing the configuration with
            # it locked the operator out of the file over SMB, because the share
            # maps Windows to another account. Keep the mode the file had, and
            # use a group-readable default for the first write.
            try:
                mode = stat.S_IMODE(self.config_path.stat().st_mode)
            except OSError:
                mode = 0o664
            os.chmod(temporary_path, mode)
            os.replace(temporary_path, self.config_path)
        except (OSError, ConfigError) as exc:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            raise ConfigError(str(exc)) from exc

        if not self._injected_client and new_config.server != self.config.server:
            await self.client.close()
            self.client = self._make_client(new_config)
        if not self._injected_avior_db and new_config.avior_go != self.config.avior_go:
            if self.avior_db is not None:
                self.avior_db.close()
            self.avior_db = self._make_avior_db(new_config)
        self.avior_go_status = "not-configured" if not new_config.avior_go.mongo_url else "checking"
        if self.llm is not None and hasattr(self.llm, "close"):
            await self.llm.close()
        mongo_changed = new_config.avior_go.mongo_url != self.config.avior_go.mongo_url
        self.config = new_config
        genres_module.configure(
            new_config.media.genre_rules, new_config.media.genre_keywords
        )
        self.llm = self._make_llm(new_config)
        if mongo_changed:
            # A new address deserves an answer before the next cycle.
            self.avior_go_status = "checking"
            asyncio.create_task(self.check_avior_connection())
        self.bump_decisions()
        self.bump_timers()
        return new_config

    async def reconcile_once(
        self,
        trigger: str = "schedule",
        *,
        refresh_epg: bool = True,
        scan_library: bool = True,
        commit: bool = True,
    ) -> dict[str, object]:
        async with self._lock:
            return await self._reconcile_locked(
                trigger,
                refresh_epg=refresh_epg,
                scan_library=scan_library,
                commit=commit,
            )

    async def _reconcile_locked(
        self,
        trigger: str = "schedule",
        *,
        refresh_epg: bool = True,
        scan_library: bool = True,
        commit: bool = True,
    ) -> dict[str, object]:
        """Run one reconciliation. Caller must acquire self._lock first.

        A rule change touches neither the EPG snapshot nor the library, so both
        can be skipped: the stored snapshot and the cached index answer the same
        question, and only classify, plan and commit have to run again.
        """
        run_id = uuid.uuid4().hex
        run_started = datetime.now(timezone.utc).isoformat()
        self.run_history.start(run_id, trigger)
        self.last_run_at = datetime.now(ZoneInfo(self.config.timer.timezone))
        self.last_status = "running"
        self.last_error = None
        self.last_error_detail = None
        self.last_scan_errors = ()
        self.last_scanned_roots = ()
        self.last_decisions = []
        self.last_report = ReconcileReport()
        self.avior_go_status = "not-configured" if not self.config.avior_go.mongo_url else "checking"
        # Avior-Go's duplicate rules, replaced on every cycle. The defaults match
        # Avior-Go's own when the collections are absent.
        self.duplicate_policy = DuplicatePolicy()
        try:
            config = load_config(self.config_path, self.environment)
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
            try:
                self.refresh_avior_rules()
            except AviorMongoError:
                self.avior_go_status = "error"
                raise
            self.avior_go_status = "connected"
            name_excludes, subtitle_excludes = self._filename_exclusions
            log_includes = self._log_includes
            log_excludes = self._log_excludes

            timings: dict[str, float] = {}

            self._phase("channels", "reading channel list")
            started = time.perf_counter()
            # Read every group (including "AC3" for configured SD feeds).
            live_channels = await self.client.get_channels()
            try:
                self._write_json(
                    self.channels_path, [_record_payload(channel) for channel in live_channels]
                )
            except OSError:
                pass
            channel_by_id = {channel.channel_id: channel for channel in live_channels}
            # A channel can be re-scanned and receive a new ID; report and skip
            # missing channels so the remaining channels still reconcile.
            missing = [
                configured
                for configured in config.channels
                if configured.channel_id not in channel_by_id
            ]
            self.unavailable_channels = [
                f"{configured.name} ({configured.channel_id})" for configured in missing
            ]
            channel_ids = {
                configured.channel_id
                for configured in config.channels
                if configured.channel_id in channel_by_id
            }
            channels = [channel_by_id[cid] for cid in channel_ids]
            if not channels:
                raise DvbmsError(
                    "no configured HD channel is available: "
                    + ", ".join(self.unavailable_channels)
                )

            timings["channels"] = time.perf_counter() - started

            self._phase("epg", "stored snapshot")
            started = time.perf_counter()
            now = datetime.now(ZoneInfo(config.timer.timezone)).replace(tzinfo=None)
            interval = config.epg.refresh_interval_seconds
            # A scheduled cycle is the only one of the day, so it triggers the
            # EPG refresh: reconciling against yesterday's snapshot would plan
            # timers for broadcasts that already changed.
            stale = refresh_epg and (
                config.timer.schedule_at is not None
                or self.epg_refreshed_at is None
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
                    if refresh_epg
                    else "the EPG store is empty; run a full cycle first"
                )
            epg_events = [e for e in stored if e.channel_id in channel_ids]
            if config.epg.title_filter:
                title_filter = re.compile(config.epg.title_filter, re.IGNORECASE)
                epg_events = [e for e in epg_events if title_filter.search(e.title)]
            timings["epg"] = time.perf_counter() - started

            self._phase("scan", f"{len(config.media.search_paths)} roots")
            started = time.perf_counter()
            roots = [Path(path) for path in config.media.search_paths]
            if scan_library:
                # A worker thread, because the walk is blocking I/O over the share:
                # run in the event loop it froze every endpoint for its duration,
                # and /api/status - the healthcheck - stopped answering. The health
                # check then declared the container dead while it was busy working.
                library = await asyncio.to_thread(
                    self.library_scanner,
                    roots,
                    series_prefixes=config.media.series_prefixes,
                    series_banners=config.media.series_banners,
                    directory_cache=self.directory_cache,
                )
            else:
                # A rule change does not touch the library: the index from the
                # last cycle (or from the state file) answers the same question.
                library = self.last_library
                if library is None:
                    raise RuntimeError(
                        "no library index yet; run a full cycle before a replan"
                    )
            timings["scan"] = time.perf_counter() - started
            self.last_scan_errors = library.scan_errors
            self.last_scanned_roots = tuple(Path(root).as_posix() for root in library.scanned_roots)
            self.last_root_counts = {
                Path(root).as_posix(): count for root, count in library.root_counts.items()
            }
            self.last_root_bytes = {
                Path(root).as_posix(): size for root, size in library.root_bytes.items()
            }
            if scan_library:
                self._log_facts.clear()
                self.last_library = library
                self.last_library_count = len(library.movies)
                self.last_library_scanned_at = library.scanned_at
                # Written once per cycle: 17 MB, and it is what makes the library
                # answerable immediately after a restart.
                await self._save_library(library)
                await asyncio.to_thread(
                    self._write_json, self.directories_path, self.directory_cache
                )
                self.library_metadata_worker.set_library(library)
            if library.scan_errors:
                raise RuntimeError("library scan incomplete: " + "; ".join(library.scan_errors))

            self._phase("classify", f"{len(epg_events)} events")
            started = time.perf_counter()
            # DVBMS sends the description for some slots and only the technical
            # tag line for others, so the same documentary was included on one
            # date and unresolved on another. The first real description of a
            # movie stands in for the slots that carry none.
            description_by_movie: dict[str, str] = {}
            for event in epg_events:
                if not description_has_prose(event.description):
                    continue
                movie = canonical_movie_key(event)
                if movie:
                    description_by_movie.setdefault(movie, event.description)
            decisions = []
            for position, event in enumerate(epg_events):
                fallback = (
                    None
                    if description_has_prose(event.description)
                    else description_by_movie.get(canonical_movie_key(event) or "")
                )
                # 18k events take half a minute of pure CPU. Yielding every 200
                # keeps the status endpoint - and with it the healthcheck - alive.
                if position and position % 200 == 0:
                    await asyncio.sleep(0)
                decisions.append(
                    await classify_event(
                        event,
                        config.film_rules,
                        self.llm,
                        config.llm.minimum_confidence or 0.0,
                        config.series.episode_patterns,
                        fallback_description=fallback,
                    )
                )
            if config.series.record_missing_episodes:
                decisions = _apply_library_series(decisions, config.series.episode_patterns, library)
            decisions = _apply_series_inclusion(decisions, config.series.episode_patterns)
            excluded_series = dict(self.registry.load_series_exclusions())
            # Names from the configuration apply as well; they are not written
            # into the registry, so an operator delete cannot be undone by them.
            for name in config.series.exclude:
                configured_key = series_key(name, config.series.episode_patterns)
                if configured_key:
                    excluded_series.setdefault(
                        configured_key, series_label(name, config.series.episode_patterns)
                    )
            included_movies = self.registry.movie_include_keys()
            patterns = config.series.episode_patterns
            if excluded_series:
                decisions = [
                    _apply_series_exclusion(decision, excluded_series, patterns)
                    for decision in decisions
                ]
            if included_movies:
                decisions = [
                    _apply_movie_include(decision, included_movies, patterns)
                    for decision in decisions
                ]
            timings["classify"] = time.perf_counter() - started
            self.last_decisions = decisions

            self._phase("timers", "reading timer list")
            started = time.perf_counter()
            timers = await self.client.get_timers()
            try:
                self._write_json(self.timers_path, [_record_payload(timer) for timer in timers])
            except OSError:
                pass
            timings["timers"] = time.perf_counter() - started
            # Repair first: a timer claimed by several rows cannot be planned
            # reliably, and the duplicates would survive every later cycle.
            pruned = self.registry.prune_duplicate_owners(timers)
            if pruned:
                logging.getLogger(__name__).info(
                    "dropped %d registry rows that duplicated another timer", pruned
                )
            # Then follow a timer whose identity drifted: the row still names the
            # broadcast, the stored id no longer exists. Without this the timer
            # looks foreign and the plan schedules a second one for it.
            ownership_conflicts: list[str] = []
            reclaimed = self.registry.reclaim_ownership(timers, ownership_conflicts)
            self.timers_reclaimed = len(reclaimed)
            if reclaimed:
                logging.getLogger(__name__).info(
                    "reclaimed %d timer(s) whose stored id had drifted: %s",
                    len(reclaimed),
                    ", ".join(f"{old_id or 'none'}->{new_id}" for _key, old_id, new_id in reclaimed[:10]),
                )
            if ownership_conflicts:
                logging.getLogger(__name__).warning(
                    "%d ambiguous timer assignment(s) left untouched: %s",
                    len(ownership_conflicts),
                    "; ".join(ownership_conflicts[:10]),
                )
            managed_ids = self.registry.managed_timer_ids_for(timers)

            self._phase("plan", f"{len(decisions)} decisions")
            started = time.perf_counter()
            desired = await asyncio.to_thread(
                plan_movie_timers,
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
                episode_patterns=config.series.episode_patterns,
                log_quality=config.media.log_quality,
                log_include=log_includes,
                log_exclude=log_excludes,
                channel_resolutions={
                    channel.channel_id: channel.resolution
                    for channel in config.channels
                },
                log_reader=self.log_reader,
                duplicate_policy=self.duplicate_policy,
                refresh_known_recordings=config.media.refresh_known_recordings,
                quality_tier_pattern=config.media.quality_tier_pattern,
            )
            timings["plan"] = time.perf_counter() - started

            intent_by_event = {
                id(intent.event): intent
                for intent in desired.intents
                if intent.event is not None
            }
            self.last_decisions = [
                {
                    "event": decision.event,
                    "movie_key": decision.movie_key,
                    # The name Avior-Go writes for this airing, which is what the
                    # plan groups by: one episode of a series, the bare title for
                    # a film whose Info line the exclusions remove.
                    "file_name": _generated_file_name(
                        decision.event, name_excludes, subtitle_excludes
                    ),
                    "action": decision.action,
                    "reason": decision.reason,
                    "confidence": decision.confidence,
                    "origin": decision.origin,
                    # The include list marks the decision origin; the overview
                    # shows it so an operator sees which broadcasts are planned
                    # regardless of the rules.
                    "included": decision.origin == "operator",
                    "timer_action": (
                        intent_by_event[id(decision.event)].action
                        if id(decision.event) in intent_by_event
                        else "not-applicable" if decision.action == "exclude" else "unresolved"
                    ),
                    "timer_reason": (
                        intent_by_event[id(decision.event)].reason
                        if id(decision.event) in intent_by_event
                        else (
                            "excluded by film rules"
                            if decision.action == "exclude"
                            else "the plan did not reach this airing"
                        )
                    ),
                    # The copy the plan compared against; the row opens its text
                    # files so the operator can check what will be replaced.
                    "copy_path": (
                        intent_by_event[id(decision.event)].copy_path
                        if id(decision.event) in intent_by_event
                        else None
                    ),
                }
                for decision in decisions
            ]
            await self._save_decisions()
            timer_options = TimerOptions(
                pre_minutes=config.timer.pre_minutes,
                post_minutes=config.timer.post_minutes,
                folder=config.timer.recording_folder,
                recording_format=config.timer.recording_format,
                priority=config.timer.priority,
                after_process=config.timer.after_process,
                all_audio_tracks=config.timer.all_audio_tracks,
            )
            channel_options = _channel_timer_options(config, timer_options)
            intent_count = len(commit_intents(desired))
            # Cleanup still has work when nothing is added or kept: an
            # excluded series leaves a managed timer that must be removed.
            has_managed = bool(self.registry.load_managed_timers())
            if not commit:
                # Dry run: the plan is the answer, nothing is written. Used to
                # see what a rule change would do before applying it.
                self._phase("commit", "dry run")
                started = time.perf_counter()
                self.last_report = await reconcile_timers(
                    self.client,
                    self.registry,
                    desired,
                    timer_options,
                    channel_options,
                    dry_run=True,
                    freeze_window_minutes=config.timer.freeze_window_minutes,
                    protected_until=self.airing_stops(),
                )
            elif intent_count or has_managed:
                self._phase("commit", f"{intent_count} intents")
                started = time.perf_counter()
                self.last_report = await reconcile_timers(
                    self.client,
                    self.registry,
                    desired,
                    timer_options,
                    channel_options,
                    parallel_deletes=config.timer.parallel_deletes,
                    freeze_window_minutes=config.timer.freeze_window_minutes,
                    protected_until=self.airing_stops(),
                )
            else:
                # No action to take, so the timer list is not read at all.
                # Without this guard an idle cycle still paid for the full
                # timer pull and reported it as a commit in progress.
                self._phase("commit", "nothing to reconcile")
                started = time.perf_counter()
                self.last_report = ReconcileReport()
            self.last_report.conflicts.extend(ownership_conflicts)
            timings["commit"] = time.perf_counter() - started
            self.last_phase_timings = timings
            self.last_status = "ok"
            if self.last_report.frozen:
                # The window explains a plan that changed less than its rules
                # asked for; the operator sees the count here, not a suspicion.
                self.log.record(
                    "info",
                    "timers",
                    f"{self.last_report.frozen} Timer stehen kurz vor dem Start und wurden nicht angefasst",
                    key="frozen-timers",
                    detail="Das Zeitfenster schützt laufende und unmittelbar bevorstehende Aufnahmen.",
                )
        except Exception as exc:
            self.last_status = "error"
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.log.record(
                "error",
                "cycle",
                f"Der Abgleich ist gescheitert: {type(exc).__name__}: {exc}",
                key=str(type(exc).__name__),
                detail=str(exc),
                link="/?goto=history",
            )
            # The traceback is what makes a failure actionable; the message
            # alone often names only the outermost frame.
            self.last_error_detail = traceback.format_exc()
        finally:
            self.forget_timers()
            self.bump_decisions()
            self._phase("idle", "")
            await self._save_run_state()
            await self._finish_run(run_id, run_started)
        return self.status()

    async def _finish_run(self, run_id: str, started_at: str) -> None:
        """Record the cycle with the timer operations it performed."""
        operations = [
            {
                "operation_id": operation.operation_id,
                "event_key": operation.event_key,
                "movie_key": operation.movie_key,
                "action": operation.action,
                "status": operation.status,
                "error": operation.error,
                "updated_at": operation.updated_at,
            }
            for operation in self.registry.load_recent_operations(200)
            if operation.updated_at >= started_at
        ]
        await asyncio.to_thread(
            self.run_history.finish,
            run_id,
            status=self.last_status,
            error=self.last_error,
            error_detail=self.last_error_detail,
            added=self.last_report.added,
            edited=self.last_report.edited,
            deleted=self.last_report.deleted,
            skipped=self.last_report.skipped,
            sections=dict(self.last_phase_timings),
            conflicts=list(self.last_report.conflicts),
            epg_events=self.epg_event_count,
            library_movies=self.last_library_count,
            managed_timers=len(self.registry.load_managed_timers()),
            operations=operations,
        )

    async def purge_timers_without_reason(self) -> dict[str, int]:
        """Delete managed timers whose journal entry kept no reason.

        They predate the journal field, so nothing explains why they exist. The
        removal goes through the same journaled delete path as a normal cycle,
        and the immediate reconciliation recreates every airing that is still
        wanted, this time with its reason. The whole run acquires the cycle lock,
        so it cannot interleave with a reconciliation that is committing.
        """
        async with self._lock:
            timers = await self.client.get_timers()
            timer_index = TimerOwnerIndex(timers)
            managed_ids = self.registry.managed_timer_ids_for(timers)
            payloads = self.registry.load_operation_payloads()
            deleted = 0
            failed = 0
            candidates = 0
            for owner in self.registry.load_managed_timers():
                payload = payloads.get(owner.event_key) or {}
                if payload.get("reason"):
                    continue
                # The same lookup the delete itself uses: a row whose stored id
                # went stale still finds its timer through the signature, which
                # is how the overview counts it as managed in the first place.
                live = timer_index.find(owner)
                if live is None or live.timer_id not in managed_ids:
                    continue
                if live.recording:
                    continue
                candidates += 1
                if await _delete_owned_timer(
                    self.client,
                    self.registry,
                    owner,
                    payloads,
                    self.config.timer.freeze_window_minutes,
                    self.airing_stops(),
                ):
                    deleted += 1
                else:
                    failed += 1
            # The caller acknowledges the deletion; the recreation is a normal
            # cycle and does not have to keep the request waiting for minutes.
            return {
                "candidates": candidates,
                "deleted": deleted,
                "failed": failed,
            }

    async def run_scheduler(self) -> None:
        """Reconcile on the configured clock, never on process start.

        With a recorded run, the first cycle waits one interval like every later
        one so deploys and container restarts do not reconcile DVBMS unasked.
        Without one (a fresh state directory), the timer state is unknown, so
        it reconciles at once.
        """
        delay = 0.0 if self.last_run_at is None else self.next_run_delay()
        while True:
            await asyncio.sleep(delay)
            await self.reconcile_once()
            delay = self.next_run_delay()

    async def run_finished_timer_cleanup(self) -> None:
        """Drop the service's own timers as soon as their window closes.

        The plan itself runs once a day, so without this a timer that ended at
        noon stayed in DVBViewer until the evening cycle - a timer that hangs.
        It acquires the cycle lock, so it never deletes while a plan is committed.
        """
        interval = max(60, self.config.timer.reconciliation_interval_seconds)
        while True:
            await asyncio.sleep(interval)
            try:
                async with self._lock:
                    now = datetime.now(
                        ZoneInfo(self.config.timer.timezone)
                    ).replace(tzinfo=None)
                    removed = await delete_finished_timers(
                        self.client,
                        self.registry,
                        now,
                        self.config.timer.parallel_deletes,
                        freeze_window_minutes=self.config.timer.freeze_window_minutes,
                        protected_until=self.airing_stops(),
                    )
                if removed:
                    self.log.record(
                        "info",
                        "timers",
                        f"{removed} abgelaufene Timer entfernt",
                        key="finished-timers",
                    )
            except (DvbmsError, OSError) as exc:
                self.log.record(
                    "warning",
                    "timers",
                    f"Abgelaufene Timer ließen sich nicht entfernen: {exc}",
                    key="finished-timers-error",
                )

    def next_run_delay(self) -> float:
        """Seconds until the next automatic cycle.

        With ``timer.schedule_at`` the cycle runs once a day at that time.
        Otherwise the plan only changes when the EPG snapshot changes, so a
        cycle waits for the next EPG refresh to avoid repeating an identical
        plan on a fixed timer. ``timer.reconciliation_interval_seconds`` is the
        floor and the retry delay: a failed cycle must not wait a full EPG
        interval.
        """
        retry = float(self.config.timer.reconciliation_interval_seconds)
        if self.last_status == "error":
            return retry
        scheduled = self._scheduled_delay()
        if scheduled is not None:
            return scheduled
        if self.epg_refreshed_at is None:
            return retry
        due = self.epg_refreshed_at + timedelta(
            seconds=self.config.epg.refresh_interval_seconds
        )
        now = datetime.now(ZoneInfo(self.config.timer.timezone)).replace(tzinfo=None)
        return max(retry, (due - now).total_seconds())

    def _scheduled_delay(self) -> float | None:
        """Seconds until the configured daily time, None when none is set."""
        moment = self.config.timer.schedule_at
        if moment is None:
            return None
        now = datetime.now(ZoneInfo(self.config.timer.timezone)).replace(tzinfo=None)
        return seconds_until(now, moment)

    def _phase(self, phase: str, detail: str = "") -> None:
        """Record the current stage and when it started."""
        if phase != self.phase:
            self.phase_since = datetime.now(timezone.utc)
        self.phase = phase
        self.phase_detail = detail

    def cycle_estimate(self) -> dict[str, object]:
        """How long a reconcile takes, from the last one it measured.

        A chat client needs this before it offers to run a cycle: "that takes
        about three minutes" is the difference between a question and a trap.
        """
        seconds = sum(float(value) for value in self.last_phase_timings.values())
        if seconds < 1:
            # A fixture cycle is instantaneous; a real one is not. Reporting
            # "about 0 seconds" would make the estimate useless.
            return {"seconds": None, "label": "unknown", "based_on": "no cycle measured yet"}
        minutes = seconds / 60
        if seconds < 90:
            label = f"about {round(seconds)} seconds"
        elif minutes < 10:
            label = f"about {round(minutes)} minutes"
        else:
            label = f"about {round(minutes)} minutes"
        return {
            "seconds": round(seconds, 1),
            "label": label,
            "based_on": "the last cycle's measured phases",
        }

    def freshness(self) -> dict[str, object]:
        """Whether the data behind the procedures is current, and how long a refresh takes.

        The procedures answer from the snapshot the last cycle built. When that
        snapshot is missing or older than its schedule, the answer would reflect
        stale data, so the client is notified explicitly.
        """
        now_local = datetime.now(ZoneInfo(self.config.timer.timezone)).replace(tzinfo=None)
        now_utc = datetime.now(timezone.utc)
        reasons: list[str] = []

        def age(moment: datetime | None) -> float | None:
            """Seconds since a timestamp; naive ones are local, aware ones UTC."""
            if moment is None:
                return None
            if moment.tzinfo is None:
                return (now_local - moment).total_seconds()
            return (now_utc - moment).total_seconds()

        epg_age = age(self.epg_refreshed_at)
        library_age = age(self.last_library_scanned_at)
        cycle_age = age(self.last_run_at)

        if epg_age is None:
            reasons.append("the EPG snapshot has not been read yet")
        elif epg_age > self.config.epg.refresh_interval_seconds:
            reasons.append(
                f"the EPG snapshot is {epg_age / 3600:.1f} hours old and a refresh is due"
            )
        if library_age is None:
            reasons.append("the library has not been scanned yet")
        elif library_age > 48 * 3600:
            reasons.append(
                f"the library index is {library_age / 86400:.1f} days old"
            )
        if cycle_age is not None and epg_age is not None and cycle_age > epg_age + 3600:
            reasons.append("the classification is older than the EPG snapshot")

        return {
            "stale": bool(reasons),
            "reasons": reasons,
            "classified_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "epg_refreshed_at": self.epg_refreshed_at.isoformat() if self.epg_refreshed_at else None,
            "library_scanned_at": (
                self.last_library_scanned_at.isoformat() if self.last_library_scanned_at else None
            ),
            "reconcile_estimate": self.cycle_estimate(),
        }

    def status(self) -> dict[str, object]:
        return {
            "freshness": self.freshness(),
            "cycle_estimate": self.cycle_estimate(),
            "status": self.last_status,
            "avior_go_status": self.avior_go_status,
            "timers_reclaimed": self.timers_reclaimed,
            "last_run_at": self.last_run_at,
            "last_error": self.last_error,
            "last_error_detail": self.last_error_detail,
            "unavailable_channels": self.unavailable_channels,
            "scan_errors": self.last_scan_errors,
            "scanned_roots": self.last_scanned_roots,
            "root_counts": self.last_root_counts,
            "root_bytes": self.last_root_bytes,
            "library_movies": self.last_library_count,
            "library_scanned_at": self.last_library_scanned_at,
            "epg_refreshed_at": self.epg_refreshed_at,
            "epg_stored_events": self.epg_event_count,
            "phase": self.phase,
            "phase_since": self.phase_since,
            "phase_detail": self.phase_detail,
            "phase_timings": self.last_phase_timings,
            "epg_events_seen": len(self.last_decisions),
            "timers_added": self.last_report.added,
            "timers_edited": self.last_report.edited,
            "timers_deleted": self.last_report.deleted,
            # Timers the freeze window left alone, so the overview explains
            # a plan that changed less than its rules asked for.
            "timers_frozen": self.last_report.frozen,
            "timers_skipped": self.last_report.skipped,
            "reconciliation_conflicts": self.last_report.conflicts,
            "reconciliation_sections": self.last_report.sections,
            # The overview names the server it talks to. That is a fact about the
            # deployment, not a configuration only an administrator may read - and
            # the card sat on "URL not configured" for every other role.
            "server_url": self.config.server.base_url,
            "timezone": self.config.timer.timezone,
        }

    def refresh_avior_rules(self) -> None:
        """Read Avior-Go's name lists and duplicate rules from its database.

        Every cycle calls this before it plans, and the start-time check calls
        it too: the pool lists an operator opens before the first cycle judge
        with the same rules as the cycle, not with the code defaults.
        """
        if self.avior_db is None:
            raise AviorMongoError("Avior MongoDB repository is unavailable")
        name_excludes, subtitle_excludes = self.avior_db.get_filename_exclusions()
        self._filename_exclusions = (tuple(name_excludes), tuple(subtitle_excludes))
        self._log_includes = tuple(self.avior_db.get_log_includes())
        self._log_excludes = tuple(self.avior_db.get_log_excludes())
        # Which names count as the same work, and what Avior-Go does with a new
        # recording that duplicates an existing copy.
        self.duplicate_policy = self.avior_db.get_duplicate_policy()

    async def check_avior_connection(self) -> str:
        """One look at the Avior database, without running a cycle.

        The status chip is set during a cycle, and the plan may be a day away - so
        a restart showed "checking" until then, whatever the database did. This
        asks once, in the background, right after the start.
        """
        if not self.config.avior_go.mongo_url:
            self.avior_go_status = "not-configured"
            return self.avior_go_status
        if self.avior_db is None:
            self.avior_go_status = "error"
            return self.avior_go_status
        try:
            await asyncio.to_thread(self.refresh_avior_rules)
        except AviorMongoError:
            self.avior_go_status = "error"
        else:
            self.avior_go_status = "connected"
        return self.avior_go_status

    def public_config(self) -> dict[str, object]:
        """The configuration as every role may read it: no credentials.

        The DVBMS password, the user info of the Mongo URL and the complete LLM
        block are deployment environment, never part of the policy document.
        """
        data = self.config.model_dump(mode="json")
        data.pop("llm", None)
        server = data.get("server", {})
        if isinstance(server, dict):
            server.pop("password", None)
            server["authenticated"] = bool(self.config.server.username and self.config.server.password)
        avior = data.get("avior_go", {})
        if isinstance(avior, dict):
            mongo = avior.get("mongo_url")
            if isinstance(mongo, str) and "@" in mongo:
                scheme, _, rest = mongo.partition("://")
                host = rest.rsplit("@", 1)[-1]
                avior["mongo_url"] = f"{scheme}://***@{host}"
        return data

    def _default_log_reader(self) -> Callable[[MovieFile], LogFacts | None]:
        """The reader the planner builds when none was injected."""
        quality = self.config.media.log_quality
        terms = tuple(self._log_includes)
        excludes = tuple(self._log_excludes)

        def read(movie: MovieFile) -> LogFacts | None:
            return log_facts(
                movie,
                resolution_pattern=quality.resolution_pattern,
                audio_window_seconds=quality.audio_start_window_seconds,
                include_terms=terms,
                exclude_terms=excludes,
            )

        return read

    def filename_exclusions(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Name and Info-line exclusions the last cycle used."""
        return self._filename_exclusions

    def _load_run_state(self) -> None:
        try:
            raw = json.loads(self.run_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        run_at = raw.get("last_run_at")
        if isinstance(run_at, str):
            try:
                self.last_run_at = datetime.fromisoformat(run_at)
            except ValueError:
                self.last_run_at = None
        status = raw.get("status")
        if isinstance(status, str) and status:
            self.last_status = status
        error = raw.get("last_error")
        if isinstance(error, str):
            self.last_error = error
        report = raw.get("report")
        if isinstance(report, dict):
            self.last_report = ReconcileReport(
                added=int(report.get("added") or 0),
                edited=int(report.get("edited") or 0),
                deleted=int(report.get("deleted") or 0),
                skipped=int(report.get("skipped") or 0),
            )

    async def _save_run_state(self) -> None:
        payload = {
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "status": self.last_status,
            "last_error": self.last_error,
            "report": {
                "added": self.last_report.added,
                "edited": self.last_report.edited,
                "deleted": self.last_report.deleted,
                "skipped": self.last_report.skipped,
            },
        }
        await asyncio.to_thread(self._write_json, self.run_state_path, payload)

    @staticmethod
    def _write_json(path: Path, payload: object) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    async def known_genres(self, library: LibraryIndex | None) -> int | None:
        """Recordings the genre source can classify, counted once per index."""
        if library is None:
            return None
        cached = self._genres_known
        if cached is not None and cached[0] is library:
            return cached[1]
        count = await asyncio.to_thread(
            procedures_module.count_known_genres, library.movies
        )
        self._genres_known = (library, count)
        return count

    def _load_library(self) -> LibraryIndex | None:
        try:
            raw = json.loads(self.library_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return library_from_payload(raw)

    def _load_records(self, path: Path, kind):
        """Rows written by `_record_payload`, rebuilt as the given dataclass.

        JSON does not have datetimes: the fields the type declares as `datetime` are
        parsed back, or the caller compares a string with a datetime and fails.
        """
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, list):
            return None
        hints = get_type_hints(kind)
        rows = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            data = dict(row)
            for name, hint in hints.items():
                value = data.get(name)
                if hint is datetime and isinstance(value, str) and value:
                    try:
                        data[name] = datetime.fromisoformat(value)
                    except ValueError:
                        return None
            try:
                rows.append(kind(**data))
            except TypeError:
                return None
        return rows

    def _load_directories(self) -> dict[str, dict[str, object]]:
        try:
            raw = json.loads(self.directories_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    async def _save_library(self, library: LibraryIndex) -> None:
        payload = library_payload(library)
        await asyncio.to_thread(self._write_json, self.library_path, payload)

    def _load_decisions(self) -> list[dict[str, object]]:
        try:
            raw = json.loads(self.decisions_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        decisions: list[dict[str, object]] = []
        for entry in raw if isinstance(raw, list) else ():
            if not isinstance(entry, dict):
                continue
            event = _event_from_json(entry.get("event"))
            if event is None:
                continue
            stored = dict(entry)
            stored["event"] = event
            decisions.append(stored)
        return decisions

    async def _save_decisions(self) -> None:
        payload = jsonable_encoder(self.last_decisions)
        await asyncio.to_thread(self._write_decisions, payload)

    def _write_decisions(self, payload: object) -> None:
        temporary = self.decisions_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.decisions_path)

    async def cached_timers(self, refresh: bool = False) -> Sequence[TimerRecord]:
        """The DVBMS timer list, from memory, from the last cycle, or from DVBMS.

        A restart must not read the list again: the cycle writes every change, so
        the stored copy is what the service last knew. A caller that changed a
        timer itself asks for a fresh read through `forget_timers`.
        """
        now = time.monotonic()
        if not refresh and self._timer_cache is not None:
            cached_at, timers = self._timer_cache
            if now - cached_at < self._timer_cache_seconds:
                return timers

        if not refresh and not self._timers_dirty:
            stored = self._load_records(self.timers_path, TimerRecord)
            if stored is not None:
                self._timer_cache = (now, stored)
                return stored
        timers = list(await self.client.get_timers())
        self._timer_cache = (now, timers)
        self._timers_dirty = False
        self.bump_timers()
        try:
            self._write_json(self.timers_path, [_record_payload(timer) for timer in timers])
        except OSError:
            pass
        return timers

    def forget_timers(self) -> None:
        """Drop the cached list after anything changed it.

        The stored copy is stale then too: the next read asks DVBMS directly, avoiding
        answering with what the file still says.
        """
        self._timer_cache = None
        self._timers_dirty = True
        self.bump_timers()

    def event_for_timer(
        self, timer: TimerRecord, lookup: "TimerLookup"
    ) -> EpgEvent | None:
        """The EPG airing a live timer belongs to, if the snapshot still has it."""
        for table, value in ((lookup.event_by_identity, timer.event_id), (lookup.event_by_pdc, timer.pdc)):
            if value:
                found = table.get((timer.channel_id, value))
                if found is not None:
                    return found
        title_key = normalize_title(timer.title)
        if not title_key:
            return None
        for end in range(1, len(title_key) + 1):
            for _movie_key, event in lookup.by_title.get((timer.channel_id, title_key[:end]), ()):
                if abs((event.start - timer.start).total_seconds()) <= 3 * 60 * 60:
                    return event
        return None

    def redundant_external_timers(
        self,
        timers: Sequence[TimerRecord],
        library: LibraryIndex,
        managed_ids: set[str],
        lookup: "TimerLookup",
        name_excludes: Sequence[str],
        subtitle_excludes: Sequence[str],
    ) -> list[tuple[TimerRecord, str]]:
        """Foreign timers whose recording already exists in acceptable quality.

        Nothing here is deleted: the caller decides. A timer counts only when
        the snapshot still includes its airing, the library has that recording
        and the copy passes the same quality policy the planner applies.
        """
        resolutions = {
            channel.channel_id: channel.resolution for channel in self.config.channels
        }
        read_log = self.log_reader or self._default_log_reader()
        # Built once: the same tier lookup the planner uses, so a copy stored as
        # "Film (720p, STEREO)" counts as the recording too.
        quality_tiers = quality_tier_index(
            library.movies, self.config.media.quality_tier_pattern
        )
        # A foreign timer can duplicate a broadcast this service already
        # records: a saved search from before the whitelist, or the same
        # programme on a second channel of the same broadcaster. Two timers for
        # one recording cost the same space twice.
        # DVBMS timers carry local wall-clock times, so "now" must be the same
        # wall clock. datetime.now() would be the container's zone (UTC), which
        # is an hour or two off and hides timers that are about to start.
        now = datetime.now(ZoneInfo(self.config.timer.timezone)).replace(tzinfo=None)
        managed_open = [
            timer
            for timer in timers
            if timer.timer_id in managed_ids and (timer.recording or timer.start > now)
        ]
        redundant: list[tuple[TimerRecord, str]] = []
        for timer in timers:
            if timer.timer_id in managed_ids or timer.recording:
                continue
            twin = next(
                (
                    candidate
                    for candidate in managed_open
                    # Same programme at the same time: SR Fernsehen and SWR BW
                    # air the same film together. A different title at the same
                    # time is a different recording and must stay.
                    if _same_programme(candidate.title, timer.title)
                    and abs((candidate.start - timer.start).total_seconds()) <= 30 * 60
                ),
                None,
            )
            if twin is not None:
                redundant.append(
                    (timer, f"a managed timer records the same broadcast ({twin.channel_id})")
                )
                continue
            event = self.event_for_timer(timer, lookup)
            if event is None:
                continue
            name = _generated_file_name(event, name_excludes, subtitle_excludes)
            key = normalize_title(name)
            movies = list(library.by_name_key.get(key, ()))
            known = {str(movie.path) for movie in movies}
            movies.extend(
                movie for movie in quality_tiers.get(key, ()) if str(movie.path) not in known
            )
            if not movies:
                continue
            force, accepted, reason, _best, _keys = _existing_copies_status(
                movies, [event], resolutions, read_log, self.config.quality, self.duplicate_policy
            )
            # The planner re-records when the copy fails the policy; a timer for
            # such a film is exactly what it wants, so it is not redundant.
            if accepted and not force:
                redundant.append((timer, reason))
        return redundant

    def build_timer_lookup(self, owners: Sequence[ManagedTimer] = ()) -> "TimerLookup":
        """Precompute what movie_key_for_timer needs, once per request.

        /api/timers asks about every timer DVBMS knows. Rescanning the decision
        list per timer cost 105 million startswith() calls on the live install,
        so the candidates are indexed by channel and normalised title instead.
        The registry owners are indexed the same way: comparing every owner
        against every timer cost 4.6 million registry comparisons on 4400 live
        timers, which alone kept the endpoint around two minutes.
        """
        by_identity: dict[tuple[str, str], str] = {}
        by_pdc: dict[tuple[str, str], str] = {}
        event_by_identity: dict[tuple[str, str], EpgEvent] = {}
        event_by_pdc: dict[tuple[str, str], EpgEvent] = {}
        # (channel, title_key) -> events with that exact normalised title.
        by_title: dict[tuple[str, str], list[tuple[str, "EpgEvent"]]] = {}
        for decision in self.last_decisions:
            # Same two shapes as /api/decisions: a cycle publishes the classified
            # Decision objects before it plans, and skipping them left every
            # timer without a movie identity for the length of the plan.
            view = _decision_view(decision)
            event = view.get("event")
            movie_key = view.get("movie_key")
            if not isinstance(event, EpgEvent) or not isinstance(movie_key, str):
                continue
            if event.event_id:
                by_identity[(event.channel_id, event.event_id)] = movie_key
                event_by_identity[(event.channel_id, event.event_id)] = event
            if event.pdc:
                by_pdc[(event.channel_id, event.pdc)] = movie_key
                event_by_pdc[(event.channel_id, event.pdc)] = event
            title_key = normalize_title(event.title)
            if title_key:
                by_title.setdefault((event.channel_id, title_key), []).append((movie_key, event))
        owners_by_guid: dict[str, list[ManagedTimer]] = {}
        owners_by_id: dict[str, list[ManagedTimer]] = {}
        owners_by_signature: dict[str, list[ManagedTimer]] = {}
        for owner in owners:
            if owner.timer_guid:
                owners_by_guid.setdefault(owner.timer_guid, []).append(owner)
            if owner.timer_id:
                owners_by_id.setdefault(owner.timer_id, []).append(owner)
            owners_by_signature.setdefault(owner.timer_signature, []).append(owner)
        return TimerLookup(
            by_identity,
            by_pdc,
            by_title,
            event_by_identity,
            event_by_pdc,
            owners_by_guid,
            owners_by_id,
            owners_by_signature,
        )

    def _pool_policy(self) -> PoolPolicy:
        """The name rules every housekeeping task shares with the planner."""
        name_excludes, subtitle_excludes = self._filename_exclusions
        return PoolPolicy(
            strip_patterns=self.duplicate_policy.strip_patterns,
            name_excludes=tuple(name_excludes),
            subtitle_excludes=tuple(subtitle_excludes),
            episode_patterns=tuple(self.config.series.episode_patterns),
            quality_tier_pattern=self.config.media.quality_tier_pattern,
            series_prefixes=tuple(self.config.media.series_prefixes),
            series_banners=tuple(self.config.media.series_banners),
            audio_window_seconds=self.config.media.log_quality.audio_start_window_seconds,
        )

    def pending_movies(self) -> tuple:
        """Pool recordings the library has not scanned yet, named for a search."""
        folders = self.config.media.pending_paths
        if not folders:
            return ()
        return self.pending_cache.movies(folders, self._pool_policy())

    async def rescan_library(self, roots: Sequence[str] | None = None) -> dict[str, object]:
        """Rescan the media roots and replace the index the search reads.

        A full walk costs ~12 s on the share, so one scan at a time; a second
        request while it runs waits so no second scan starts.
        """
        async with self._library_scan_lock:
            wanted = list(roots or self.config.media.search_paths)
            started = time.perf_counter()
            # A rescan is a run of its own: the history answers "when was the
            # index rebuilt, from which roots, and how long did it take".
            run_id = uuid.uuid4().hex
            self.run_history.start(run_id, "library-scan")
            try:
                index = await asyncio.to_thread(
                    self.library_scanner,
                    [Path(root) for root in wanted],
                    series_prefixes=self.config.media.series_prefixes,
                    series_banners=self.config.media.series_banners,
                    directory_cache=self.directory_cache,
                )
            except Exception as exc:
                await asyncio.to_thread(
                    self.run_history.finish,
                    run_id,
                    status="error",
                    error=str(exc),
                    error_detail=None,
                    added=0,
                    edited=0,
                    deleted=0,
                    skipped=0,
                    sections={"scan": round(time.perf_counter() - started, 1)},
                    conflicts=[],
                    epg_events=None,
                    library_movies=None,
                    managed_timers=None,
                    operations=[],
                )
                raise
            # A rescan of named roots refreshes those folders; everything else
            # stays. Without this, the quick "transcoded folders" rescan replaced
            # the whole index with what it found there.
            if self.last_library is not None:
                index = _merge_library(self.last_library, index, [Path(root) for root in wanted])
            self._log_facts.clear()
            self.last_library = index
            self.last_library_scanned_at = index.scanned_at
            self.last_library_count = len(index.movies)
            self.last_scan_errors = index.scan_errors
            self.last_scanned_roots = index.scanned_roots
            self.last_root_counts = index.root_counts
            self.last_root_bytes = index.root_bytes
            for message in index.scan_errors:
                self.log.record(
                    "error",
                    "library",
                    f"Beim Scan war eine Wurzel nicht lesbar: {message}",
                    key=message,
                    link="/?goto=library",
                )
            uncovered = [
                root
                for root in self.config.media.search_paths
                if root not in index.scanned_roots
            ]
            if uncovered:
                self.log.record(
                    "warning",
                    "library",
                    "Der Index deckt nicht alle Wurzeln ab: " + ", ".join(uncovered),
                    key="|".join(uncovered),
                    detail=(
                        "Eine Suche findet nur, was gescannt wurde. "
                        "Ein vollständiger Scan holt die fehlenden Ordner nach."
                    ),
                    link="/?goto=library",
                )
            await self._save_library(index)
            self.library_metadata_worker.set_library(index)
            self.pending_cache.invalidate()
            self.bump_timers()
            self.bump_decisions()
            await asyncio.to_thread(
                self.run_history.finish,
                run_id,
                status="ok",
                error=None,
                error_detail=None,
                added=0,
                edited=0,
                deleted=0,
                skipped=0,
                sections={"scan": round(time.perf_counter() - started, 1)},
                conflicts=[],
                epg_events=None,
                library_movies=len(index.movies),
                managed_timers=None,
                operations=[],
            )
            return {
                "roots": wanted,
                "movies": len(index.movies),
                "errors": list(index.scan_errors),
                "seconds": round(time.perf_counter() - started, 1),
                "scanned_at": index.scanned_at.isoformat() if index.scanned_at else None,
            }

    def pool_recording(self, path: str) -> Path | None:
        """A recording in a configured housekeeping or pending folder.

        Sidecar reads are limited to configured roots. Pending paths contribute
        only `.ts` recordings; their `.txt` and `.log` siblings are read on demand.
        """
        if not path:
            return None
        candidate = Path(path)
        for pool in (
            *self.config.maintenance.recording_pools,
            *self.config.maintenance.short_pools,
        ):
            for folder in (pool.source, pool.archive_path):
                if not folder:
                    continue
                try:
                    candidate.resolve().relative_to(Path(folder).resolve())
                except (OSError, ValueError):
                    continue
                return candidate if candidate.is_file() else None

        if candidate.suffix.casefold() != ".ts":
            return None
        for folder in self.config.media.pending_paths:
            try:
                candidate.resolve().relative_to(Path(folder).resolve())
            except (OSError, ValueError):
                continue
            return candidate if candidate.is_file() else None
        return None

    def known_recording(self, path: str) -> Path | None:
        """The index entry for a path, so a sidecar read cannot leave the library.

        Only a recording the last scan found has sidecars worth reading; anything
        else is refused and not read from disk.
        """
        library = self.last_library
        if library is None or not path:
            return None
        movie = library.by_path.get(path)
        return movie.path if movie else None

    def path_exists(self, path: str) -> bool:
        """Does this path name a recording in the index?

        The chat's claim check uses it: a path from an earlier turn is still a
        real file, and only a path nothing knows is an invention. The index
        carries a path map, so the check is one lookup per claim.
        """
        library = self.last_library
        if library is None:
            return False
        return path in library.by_path

    def _expire_mark_keys(self) -> None:
        """Drop the cached keys when the metadata worker published new rows.

        The worker enriches rows in the background (a TMDB id appears only
        after it ran), so a cache built before that publication would keep
        answering with name keys only.
        """
        revision = self.library_metadata_worker.rows_revision
        if revision != self._mark_keys_revision:
            self._mark_keys.clear()
            self._mark_keys_revision = revision

    def _build_mark_keys(
        self, path: str, row: Mapping[str, object] | None, works_tmdb: int | None
    ) -> list[str]:
        """Every key one recording answers to, from its metadata row alone.

        `row` is the library-metadata row for the path (None when none
        matches), `works_tmdb` the film database's TMDB id for it. The film
        database's copy of the file list answers before any sidecar is read:
        a recording whose `.nfo` is missing still gets the id of the film it
        belongs to.
        """
        sidecar_title: str | None = None
        sidecar_series: str | None = None
        info_line: str | None = None
        tmdb_id: str | None = None
        tmdb_known = False
        sidecar_known = False
        if row is not None:
            # The metadata index already holds what the sidecars said, so
            # the page never wakes the media array to re-read them.
            sidecar_title = str(row.get("txt_title") or "") or None
            sidecar_series = str(row.get("txt_series") or "") or None
            sidecar_known = bool(row.get("txt_scanned"))
            info_line = str(row.get("info_line") or "") or None
            tmdb_known = bool(row.get("tmdb_scanned"))
            tmdb_id = str(row.get("tmdb_id") or "") or None
        candidates = mark_candidates(
            Path(path),
            (
                *self.duplicate_policy.strip_patterns,
                *self.config.media.series_prefixes,
                *self.config.media.series_banners,
            ),
            sidecar_title=sidecar_title,
            sidecar_series=sidecar_series,
            info_line=info_line,
            tmdb_id=tmdb_id,
            tmdb_known=tmdb_known,
            sidecar_known=sidecar_known,
        )
        if works_tmdb is not None:
            key = f"tmdb:{works_tmdb}"
            candidates = [key, *(entry for entry in candidates if entry != key)]
        return candidates

    def mark_keys(self, path: str) -> list[str]:
        """Every key one recording answers to, best first, cached per path."""
        self._expire_mark_keys()
        if path not in self._mark_keys:
            try:
                row = self.library_metadata.get(path, Path(path).stat().st_mtime)
            except OSError:
                row = None
            self._mark_keys[path] = self._build_mark_keys(
                path, row, self.works.tmdb_for(path)
            )
        return self._mark_keys[path]

    def mark_keys_many(
        self, items: Sequence[tuple[str, float | None]]
    ) -> list[list[str]]:
        """Mark keys for many recordings: one metadata query for all of them.

        Each item pairs a path with the file mtime the library index holds;
        a path without one is answered from its name alone rather than waking
        the media array for a stat. One path that cannot be answered gets an
        empty list, as `mark_keys` failures do, so a single bad recording
        never fails the whole batch.
        """
        self._expire_mark_keys()
        results: list[list[str] | None] = [
            self._mark_keys.get(path) for path, _modified in items
        ]
        uncached = [
            (index, path, modified)
            for index, ((path, modified), cached) in enumerate(zip(items, results))
            if cached is None
        ]
        if uncached:
            rows = self.library_metadata.get_many(
                [
                    (path, modified)
                    for _index, path, modified in uncached
                    if modified is not None
                ]
            )
            works_by_path = self.works.path_ratings()
            for index, path, modified in uncached:
                entry = works_by_path.get(path)
                works_tmdb = int(entry["tmdb_id"]) if entry is not None else None
                try:
                    keys = self._build_mark_keys(
                        path, rows.get(path) if modified is not None else None, works_tmdb
                    )
                except Exception:  # noqa: BLE001 - one bad path answers to no key
                    keys = []
                self._mark_keys[path] = keys
                results[index] = keys
        return cast("list[list[str]]", results)

    def imdb_ratings_by_title(self) -> dict[str, tuple[float, int | None]]:
        """IMDb rating/votes by duplicate key, from the enriched index rows.

        Built from the metadata worker's rows (already cached in the DB),
        so Mediathek results gain ratings without touching the media array.
        """
        now = time.monotonic()
        cached = getattr(self, "_imdb_title_map", None)
        if cached is not None and cached[0] > now:
            return cached[1]
        ratings: dict[str, tuple[float, int | None]] = {}
        for path, row in self.library_metadata_worker.rows.items():
            rating = row.get("imdb_rating")
            if rating is None:
                continue
            votes = row.get("imdb_votes")
            value = (float(rating), int(votes) if votes else None)
            names = [Path(path).stem]
            if row.get("txt_title"):
                names.append(str(row["txt_title"]))
            for name in names:
                for candidate in imdb_title_candidates(name):
                    ratings.setdefault(candidate, value)
        self._imdb_title_map = (now + 300.0, ratings)
        return ratings

    def log_facts(self, recording: Path):
        """The log facts of one recording, read once per library generation."""
        key = str(recording)
        if key in self._log_facts:
            return self._log_facts[key]
        quality = self.config.media.log_quality
        facts = log_facts_for(
            recording,
            resolution_pattern=quality.resolution_pattern,
            audio_window_seconds=quality.audio_start_window_seconds,
        )
        self._log_facts[key] = facts
        return facts

    def _fill_missing_quality_from_probe(
        self, row: dict[str, object], path: Path
    ) -> None:
        """Fill missing year, length and quality; probe the file at most once."""
        sidecar_found_year, _info, txt_duration = sidecar_fields(path)
        nfo_year, nfo_runtime = nfo_year_runtime(path)
        if nfo_year:
            row["year"] = nfo_year
        elif not row.get("year") and sidecar_found_year:
            row["year"] = sidecar_found_year
        if nfo_runtime:
            row["duration_minutes"] = nfo_runtime
        elif not row.get("duration_minutes") and txt_duration:
            row["duration_minutes"] = txt_duration
        if row.get("resolution") and row.get("audio") and row.get("duration_minutes"):
            return
        try:
            indexed = self.library_metadata.get(
                path.as_posix(), path.stat().st_mtime
            )
        except OSError:
            indexed = None
        if indexed is not None:
            # The metadata cache already holds values parsed from the sidecars
            # for this exact file version. Use them before ffprobe: a view of a
            # series with only file names in the index used to open every .mkv
            # on the array although the answer was in SQLite.
            filled = False
            for field in ("year", "duration_minutes", "resolution", "audio"):
                if not row.get(field) and indexed.get(field) not in (None, "", 0):
                    row[field] = indexed[field]
                    filled = True
            if filled and row.get("resolution") and row.get("audio") and row.get(
                "duration_minutes"
            ):
                return
            if indexed.get("probe_scanned"):
                # ffprobe already quoted this file version and found nothing
                # more; do not wake the media array to ask again.
                return
        if not self.probe_window_allows():
            # A manual view outside the maintenance window must not wake the
            # array; the row stays pending for the next cycle or allowed view.
            return
        media = self.media_probe(path)
        if media is None:
            return
        if not row.get("resolution") and media.width and media.height:
            row["resolution"] = f"{media.width}x{media.height}"
        if not row.get("audio"):
            layout = audio_layout(media.audio_channels)
            if layout:
                row["audio"] = layout
        if not row.get("duration_minutes") and media.duration_seconds:
            probed_minutes = round(media.duration_seconds / 60)
            if probed_minutes >= 1:
                row["duration_minutes"] = probed_minutes

    def _apply_cached_display_fields(
        self, row: dict[str, object], path: str
    ) -> None:
        """Fill display fields from the metadata cache, not from the array."""
        # The worker's rows were parsed from sidecars and are keyed by path and
        # video mtime. Series and pool rows have no log fields, so without this
        # they look incomplete and `with_quality` reopens the sidecars and even
        # ffprobes the video on every view. Reusing cached values keeps those
        # reads from waking an idle disk.
        with self.library_metadata_worker.lock:
            cached = self.library_metadata_worker.rows.get(path)
            if cached is None:
                return
            cached = dict(cached)
        for field in ("year", "duration_minutes", "resolution", "audio"):
            if not row.get(field) and cached.get(field) not in (None, "", 0):
                row[field] = cached[field]
        recorded = cached.get("recorded_at")
        if isinstance(recorded, str) and recorded:
            current = row.get("recorded_at")
            if not current or (
                isinstance(current, str) and len(current) == 10 and len(recorded) > 10
            ):
                row["recorded_at"] = recorded
        if "errors" not in row and cached.get("errors") is not None:
            row["errors"] = cached["errors"]
        if str(row.get("log_status") or "").casefold() in {"", "unknown"} and cached.get(
            "log_status"
        ):
            row["log_status"] = cached["log_status"]

    def with_quality(
        self,
        result: dict[str, object],
        marks_user: str | None = None,
        *,
        read_metadata: bool = True,
    ) -> dict[str, object]:
        """Fill resolution, length and log state of the rows a client asked for.

        The index is deliberately name-only: reading 66,000 sidecars on the share
        would dominate the scan. A view asks about at most a few hundred files,
        and the log read is cached per file version, so the facts cost one read
        per recording - not one per page reload.

        Three fields come from the same read: the resolution line, the recorded
        length and the state of the log. They were all empty before, which made a
        library of thousands of recordings look like an index of names.
        """
        # The rows on screen, so their rating and status can be read at once.
        page_rows: list[tuple[dict[str, object], str]] = []
        for key in ("library", "recordings", "pending"):
            rows = result.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                path_value = row.get("path")
                if not isinstance(path_value, str) or not path_value:
                    continue
                page_rows.append((row, path_value))
        # A mark belongs to the work, not the file: the tier suffix is
        # dropped and Avior's strip patterns apply, so every copy of the
        # same film or episode answers to the same key. The keys of the whole
        # page are built in one metadata query; no per-video file access.
        candidate_lists = self.mark_keys_many(
            [
                (
                    path_value,
                    row.get("modified") if isinstance(row.get("modified"), (int, float)) else None,
                )
                for row, path_value in page_rows
            ]
        )
        target_rows = [
            (row, path_value, candidates)
            for (row, path_value), candidates in zip(page_rows, candidate_lists)
        ]

        if marks_user and target_rows:
            resolved_keys = self.media_marks.resolve_many(
                marks_user, [candidates for _row, _path, candidates in target_rows]
            )
        else:
            resolved_keys = [
                candidates[0] if candidates else ""
                for _row, _path, candidates in target_rows
            ]

        marked: list[dict[str, object]] = []
        for (row, path_value, _candidates), mark_key in zip(target_rows, resolved_keys):
            row["mark_key"] = mark_key
            marked.append(row)
            if not read_metadata:
                continue
            self._apply_cached_display_fields(row, path_value)
            # Upgrade old indexed date-only values when the .txt now supplies a clock time.
            indexed_recorded_at = row.get("recorded_at")
            if isinstance(indexed_recorded_at, str) and len(indexed_recorded_at) == 10:
                recorded_at = sidecar_recorded_at(Path(path_value)) or log_recorded_at(
                    Path(path_value)
                )
                if recorded_at:
                    row["recorded_at"] = recorded_at
            needs = (
                not row.get("resolution")
                or not row.get("duration_minutes")
                or not row.get("year")
                or not row.get("recorded_at")
                or "errors" not in row
                or not row.get("audio")
                or str(row.get("log_status") or "").casefold() in {"", "unknown"}
            )
            if not needs:
                continue
            facts = self.log_facts(Path(path_value))
            if facts is None:
                # No log beside this recording: say so directly (never "unknown"),
                # which reads like "not read yet". The sidecar is a separate
                # file and may still carry the year.
                row["log_status"] = "missing"
                row["errors"] = None
                row["audio"] = None
                if not row.get("year"):
                    year = sidecar_year(Path(path_value))
                    if year:
                        row["year"] = year
                if not row.get("recorded_at"):
                    recorded_at = sidecar_recorded_at(
                        Path(path_value)
                    ) or log_recorded_at(Path(path_value))
                    if recorded_at:
                        row["recorded_at"] = recorded_at
                self._fill_missing_quality_from_probe(row, Path(path_value))
                continue
            if facts.width and facts.height and not row.get("resolution"):
                row["resolution"] = f"{facts.width}x{facts.height}"
            # A log that never got beyond its first seconds states no useful
            # length; "0 min" would be a claim, not a measurement.
            if (
                facts.duration_seconds
                and facts.duration_seconds >= 60
                and not row.get("duration_minutes")
            ):
                row["duration_minutes"] = round(facts.duration_seconds / 60)
            # Two states, because that is what a library can have: a log in
            # the current named-field format, or an old one. Whether the
            # trailer is there says nothing about the recording - avior-go's
            # encoding notes follow it in every complete log.
            row["log_status"] = "current" if facts.current_format else "outdated"
            # What the planner also looks at: a log with errors is why a
            # recording is repeated, so the number belongs next to its state.
            row["errors"] = facts.errors
            # The planner compares the audio layout; the column shows the same
            # answer: 5.1 or 2.0, and nothing when the log does not say.
            row["audio"] = (
                None
                if facts.multichannel is None
                else ("5.1" if facts.multichannel else "2.0")
            )
            self._fill_missing_quality_from_probe(row, Path(path_value))
            if not row.get("year"):
                year = sidecar_year(Path(path_value))
                if year:
                    row["year"] = year
            if not row.get("recorded_at"):
                # The sidecar states it; the old recordings have no sidecar and
                # carry the day in the log's first line instead.
                recorded_at = sidecar_recorded_at(Path(path_value)) or log_recorded_at(
                    Path(path_value)
                )
                if recorded_at:
                    row["recorded_at"] = recorded_at
        if marks_user and marked:
            # Rating and status belong to the work: read them for exactly these
            # rows, not for the thousands of works the account has marked.
            summary = self.media_marks.summaries(
                marks_user,
                [str(row.get("mark_key")) for row in marked if row.get("mark_key")],
            )
            for row in marked:
                entry = summary.get(str(row.get("mark_key") or "")) or {}
                row["rating"] = entry.get("rating")
                row["status"] = entry.get("status")
                row["status_at"] = entry.get("status_at")
                # "New" is a fact of the collection, not of the account: a work
                # recorded within the window and without a stated status is new,
                # and it stops being new on its own.
                if row.get("status") is None and _is_new(
                    row, self.config.media.new_window_days
                ):
                    row["status"] = "neu"
        return result

    def _pool_scan(self, pool: RecordingPoolConfig) -> PoolScan:
        """Scan one pool folder with the name rules the planner uses."""
        # A list edited in Avior's database after the last cycle must not judge
        # this page with the names of the old list: the operator adds a term,
        # renames the copy, and the page would still predict the old name.
        if self.avior_db is not None and self.config.avior_go.mongo_url:
            try:
                self.refresh_avior_rules()
            except AviorMongoError:
                # Keep the last known lists; a pool page must still render.
                self.avior_go_status = "error"
        name_excludes, subtitle_excludes = self._filename_exclusions
        return scan_pool_folder(
            Path(pool.source),
            Path(pool.archive_path),
            self.last_library,
            # The same rules the planner matches an airing with, so the pool and
            # the plan agree on which library name a recording answers to.
            PoolPolicy(
                strip_patterns=self.duplicate_policy.strip_patterns,
                name_excludes=tuple(name_excludes),
                subtitle_excludes=tuple(subtitle_excludes),
                episode_patterns=tuple(self.config.series.episode_patterns),
                quality_tier_pattern=self.config.media.quality_tier_pattern,
                series_prefixes=tuple(self.config.media.series_prefixes),
                series_banners=tuple(self.config.media.series_banners),
                resolution_pattern=self.config.media.log_quality.resolution_pattern,
            ),
            self.config.quality,
            probe=self.media_probe,
            log_facts=self.library_log_facts,
        )

    def library_log_facts(self, path: Path) -> LogFacts | None:
        """The sidecar facts of a library copy - the log, never the stream.

        A library file is a re-encode: its own audio can name a layout the
        broadcast never had (2026-11: an AV1/Opus 5.1 conversion of an
        "AC3 Audio Stereo" recording). The log is the audio evidence.
        """
        quality = self.config.media.log_quality
        return log_facts_for(
            path,
            resolution_pattern=quality.resolution_pattern,
            audio_window_seconds=quality.audio_start_window_seconds,
        )

    def pool_scan(self, source: str) -> PoolScan | None:
        """Scan one configured pool against the index the last cycle built."""
        pool = self.config.maintenance.pool(source)
        if pool is None or not pool.configured or self.last_library is None:
            return None
        return self._pool_scan(pool)

    def pool_report(self, scan: PoolScan) -> dict[str, object]:
        def row(match: object) -> dict[str, object]:
            recording = match.recording
            video = video_file(recording.files)
            return {
                "stem": recording.stem,
                "title": recording.title,
                "channel": recording.channel,
                "recorded_at": recording.recorded_at.isoformat(),
                "size": recording.size,
                "files": [entry.name for entry in recording.files],
                "duration": recording.duration,
                "name": match.name,
                "year": match.year,
                "audio": recording.audio,
                # The recording's own log errors: the same number the planner
                # reads, and the reason a pool file lands in a folder named
                # after them.
                "errors": recording.errors,
                # The slot from the `.txt` against the runtime in the `.log`,
                # with the tolerated shortfall for that length.
                "planned_seconds": match.recording.planned_seconds,
                "recorded_seconds": match.recording.recorded_seconds,
                "shortfall_seconds": (
                    match.recording.planned_seconds - match.recording.recorded_seconds
                    if match.recording.planned_seconds
                    and match.recording.recorded_seconds is not None
                    else None
                ),
                "tolerance_minutes": match.recording.tolerance_minutes,
                # The recording as it lies in the pool, for the play link.
                "path": video.as_posix() if video is not None else None,
                # The library copy's verdict. The group follows the name match,
                # never the verdict.
                "verdict": match.verdict,
                "library_path": match.library_path.as_posix(),
                "library_size": match.library_size,
                # A name match is only as good as what it points at: the operator
                # must see whether the library copy is the same film at all.
                "library_duration_minutes": (
                    round(match.library_duration_seconds / 60)
                    if match.library_duration_seconds
                    else None
                ),
                "library_resolution": (
                    f"{match.library_width}x{match.library_height}"
                    if match.library_width and match.library_height
                    else None
                ),
            }

        def unmatched_row(recording: object) -> dict[str, object]:
            """A pool recording with no match in the current library index."""
            video = video_file(recording.files)
            return {
                "stem": recording.stem,
                "title": recording.title,
                "name": recording.title,
                "year": recording.year,
                "audio": recording.audio,
                "errors": recording.errors,
                "planned_seconds": recording.planned_seconds,
                "recorded_seconds": recording.recorded_seconds,
                "shortfall_seconds": (
                    recording.planned_seconds - recording.recorded_seconds
                    if recording.planned_seconds
                    and recording.recorded_seconds is not None
                    else None
                ),
                "tolerance_minutes": recording.tolerance_minutes,
                "channel": recording.channel,
                "recorded_at": recording.recorded_at.isoformat(),
                "size": recording.size,
                "duration": recording.duration,
                "files": [entry.name for entry in recording.files],
                "path": video.as_posix() if video is not None else None,
                "library_path": None,
                "library_size": None,
                "library_duration_minutes": None,
                "library_resolution": None,
                "verdict": None,
            }

        return self.with_play_links(
            {
                "duplicates": [row(match) for match in scan.duplicates],
                "unique": [unmatched_row(recording) for recording in scan.unique],
                "errors": list(scan.errors),
            }
        )

    def short_scan(self, pool: ShortPoolConfig) -> ShortScan:
        """Compare what a pool recorded with the slot its sidecar planned."""
        rules = tuple(
            ShortTolerance(minutes=entry.minutes, below_minutes=entry.below_minutes)
            for entry in pool.tolerance
        )
        return scan_short(
            Path(pool.source),
            Path(pool.archive_path),
            rules,
            self._pool_policy(),
            self.last_library,
            self.config.quality,
            probe=self.media_probe,
            log_facts=self.library_log_facts,
        )

    def short_report(self, scan: ShortScan) -> dict[str, object]:
        def row(entry: object) -> dict[str, object]:
            video = entry.video_path
            return {
                "stem": entry.stem,
                "title": entry.title,
                "name": entry.name,
                "year": entry.year,
                # Audio layout of the new recording, read from its own log.
                "audio": entry.audio,
                # The recording's own log errors, next to the copy's count.
                "errors": entry.errors,
                "channel": entry.channel,
                "recorded_at": entry.recorded_at.isoformat(),
                "size": entry.size,
                "files": [item.name for item in entry.files],
                # The recording as it lies in the pool. Forward slashes keep the
                # string comparable with the configured path_map on every host.
                "path": video.as_posix() if video is not None else None,
                "planned_seconds": entry.planned_seconds,
                "recorded_seconds": entry.recorded_seconds,
                "shortfall_seconds": entry.shortfall_seconds,
                "tolerance_minutes": entry.tolerance_minutes,
                # The library copy's verdict, from the files alone. No copy, no
                # comparison.
                "verdict": getattr(entry, "comparison", None),
            }

        def library_facts(entry: object) -> dict[str, object]:
            match = scan.library_match_for(entry.name)
            if match is None:
                return {}
            copy_facts = self.library_log_facts(match.path)
            return {
                # The copy's own defect count: the same number Avior-Go reads
                # from its log, so the operator can compare both files.
                "library_errors": copy_facts.errors if copy_facts is not None else None,
                "library_path": match.path.as_posix(),
                "library_size": _file_size(match.path),
                "library_duration_minutes": (
                    round(match.duration_seconds / 60) if match.duration_seconds else None
                ),
                "library_resolution": (
                    f"{match.width}x{match.height}" if match.width and match.height else None
                ),
            }

        return self.with_play_links(
            {
                "too_short": [
                    {**row(entry), **library_facts(entry)} for entry in scan.too_short
                ],
                # A short pool is still a pool: what the library already has is
                # offered for the recycle bin, exactly like in the duplicate task.
                "duplicates": [
                    {**row(entry), **library_facts(entry)}
                    for entry in scan.duplicates
                ],
                "unique": [
                    {**row(entry), **library_facts(entry)} for entry in scan.unique
                ],
                "skipped": [{"stem": stem, "reason": reason} for stem, reason in scan.skipped],
                "errors": list(scan.errors),
            }
        )

    @staticmethod
    def _move_destination(target: str, configured: str) -> Path | None:
        """The folder a move goes to; None means the pool's archive."""
        if target != "move":
            return None
        if not configured:
            raise ConfigError("no move target configured for this task")
        return Path(configured)

    def move_short_recordings(
        self, source: str, stems: Sequence[str], target: str = "archive"
    ) -> dict[str, object]:
        """Move recordings that ran too short into their pool's archive."""
        pool = self.config.maintenance.short_pool(source)
        if pool is None or not pool.configured:
            raise ConfigError(f"no maintenance.short_pools entry for {source}")
        scan = self.short_scan(pool)
        outcome: MoveOutcome = move_to_archive(scan, stems, self._move_destination(target, pool.move_target))
        return {
            "moved": [
                {
                    "stem": item.stem,
                    "files": list(item.files),
                    "bytes": item.bytes,
                    "target": str(item.target),
                }
                for item in outcome.moved
            ],
            "skipped": [{"stem": stem, "reason": reason} for stem, reason in outcome.skipped],
            "errors": [{"stem": stem, "error": error} for stem, error in outcome.errors],
            "freed": outcome.freed,
        }

    def move_pool_recordings(
        self, source: str, stems: Sequence[str], target: str = "archive"
    ) -> dict[str, object]:
        """Move confirmed duplicates of one pool into its archive or target."""
        pool = self.config.maintenance.pool(source)
        if pool is None or not pool.configured:
            raise ConfigError(f"no maintenance.recording_pools entry for {source}")
        if self.last_library is None:
            raise ConfigError("the library index has not been built yet")
        # A fresh scan, not the one the browser saw: a file that became unique
        # since then must not move.
        scan = self._pool_scan(pool)
        outcome: MoveOutcome = move_to_archive(
            scan, stems, self._move_destination(target, pool.move_target)
        )
        return {
            "moved": [
                {
                    "stem": item.stem,
                    "files": list(item.files),
                    "bytes": item.bytes,
                    "target": str(item.target),
                }
                for item in outcome.moved
            ],
            "skipped": [{"stem": stem, "reason": reason} for stem, reason in outcome.skipped],
            "errors": [{"stem": stem, "error": error} for stem, error in outcome.errors],
            "freed": outcome.freed,
        }

    def with_play_links(self, result: dict[str, object]) -> dict[str, object]:
        """Add a `play` link to every row that names a recording.

        The link is built here, not by the model: a path it invents would point
        nowhere, and the container path has to be translated for the client first.
        """
        if not self.config.playback.targets:
            return result
        # Every list a pool report can name. "unique" was missing, so those rows
        # had no play link at all.
        for key in (
            "library",
            "existing",
            "new",
            "timers",
            "recordings",
            "too_short",
            "duplicates",
            "unique",
            # The chat's query procedure returns flat rows; without this the
            # answer could name recordings but not offer a play button.
            "rows",
            # The series episodes' recorded-date order, so "the newest
            # recordings" are playable like the rest.
            "newest_recorded",
        ):
            rows = result.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                path = row.get("existing") or row.get("path")
                if isinstance(path, str):
                    links = self.config.playback.urls_for(path)
                    if links:
                        row["play"] = links
                # The library copy beside a pool recording is playable too: seeing
                # what the library has decides whether discarding is right.
                library = row.get("library_path")
                if isinstance(library, str):
                    links = self.config.playback.urls_for(library)
                    if links:
                        row["library_play"] = links
        return result

    def airing_stops(self) -> dict[str, datetime]:
        """End of every airing the last plan saw, by event key.

        The third witness for the delete guard: a recording is never removed
        while the broadcast the plan knows is still running, even when the media
        server reports a shorter slot or no recording flag.
        """
        stops: dict[str, datetime] = {}
        for entry in self.last_decisions:
            if not isinstance(entry, dict):
                continue
            event = entry.get("event")
            if isinstance(event, EpgEvent):
                stops[_event_key(event)] = event.stop
        return stops

    def series_catalog_base(self) -> procedures_module.SeriesCatalogBase | None:
        """The filter-independent series catalog, reused until its inputs change."""
        library = self.last_library
        if library is None:
            return None
        worker = self.library_metadata_worker
        patterns = self.config.series.episode_patterns
        pattern_key = tuple((entry.name, entry.pattern) for entry in patterns)
        with worker.lock:
            revision = worker.rows_revision
            if (
                self._series_catalog_cache is not None
                and self._series_catalog_cache_library is library
                and self._series_catalog_cache_revision == revision
                and self._series_catalog_cache_patterns == pattern_key
            ):
                return self._series_catalog_cache
            base = procedures_module.series_catalog_base(
                library.movies, patterns, worker.rows
            )
            self._series_catalog_cache = base
            self._series_catalog_cache_library = library
            self._series_catalog_cache_revision = revision
            self._series_catalog_cache_patterns = pattern_key
            return base

    def series_genres(self) -> dict[str, str]:
        """Genre per recorded series, rebuilt when the library changes."""
        library = self.last_library
        if library is None:
            return {}
        if getattr(self, "_series_genre_cache", None) and self._series_genre_for is library:
            return self._series_genre_cache
        computed = procedures_module.series_genres(library.movies)
        self._series_genre_cache = computed
        self._series_genre_for = library
        return computed

    def movie_key_for_timer(
        self,
        timer: TimerRecord,
        owners: Sequence[ManagedTimer],
        lookup: "TimerLookup | None" = None,
    ) -> str | None:
        lookup = lookup or self.build_timer_lookup(owners)
        found_owners: dict[int, ManagedTimer] = {}
        for candidate in (
            lookup.owners_by_guid.get(timer.guid or "", ()),
            lookup.owners_by_id.get(timer.timer_id or "", ()),
            lookup.owners_by_signature.get(timer_signature(timer), ()),
        ):
            for owner in candidate:
                found_owners[id(owner)] = owner
        owned_matches = list(found_owners.values())
        if len(owned_matches) == 1:
            return owned_matches[0].movie_key
        if owned_matches:
            return None

        matching_movie_keys: set[str] = set()

        for table, value in ((lookup.by_identity, timer.event_id), (lookup.by_pdc, timer.pdc)):
            if value:
                found = table.get((timer.channel_id, value))
                if found is not None:
                    matching_movie_keys.add(found)

        title_key = normalize_title(timer.title)
        if title_key:
            # A channel title is a candidate when it is a prefix of this timer
            # title. Walking the prefixes of the timer title finds exactly those
            # in O(len(title)) lookups, without scanning every title on the channel.
            for end in range(1, len(title_key) + 1):
                candidate = title_key[:end]
                for movie_key, event in lookup.by_title.get((timer.channel_id, candidate), ()):
                    if abs((event.start - timer.start).total_seconds()) > 3 * 60 * 60:
                        continue
                    matching_movie_keys.add(movie_key)

        return next(iter(matching_movie_keys)) if len(matching_movie_keys) == 1 else None


def _same_programme(left: str, right: str) -> bool:
    """One programme under two names, e.g. with and without its Info line.

    A foreign timer may carry the full programme name where a managed one
    contains the title alone. The length floor keeps "Tatort" from matching
    "Tatortreiniger".
    """
    first, second = normalize_title(left), normalize_title(right)
    if not first or not second:
        return False
    if first == second:
        return True
    shorter, longer = (first, second) if len(first) <= len(second) else (second, first)
    return len(shorter) >= 8 and longer.startswith(shorter)


def _channel_timer_options(
    config: AppConfig, base: TimerOptions
) -> dict[str, TimerOptions]:
    """Timer settings a channel entry overrides; a radio channel records audio only."""
    options: dict[str, TimerOptions] = {}
    for channel in config.channels:
        overrides: dict[str, object] = {}
        if channel.pre_minutes is not None:
            overrides["pre_minutes"] = channel.pre_minutes
        if channel.post_minutes is not None:
            overrides["post_minutes"] = channel.post_minutes
        if channel.epg_timing is not None:
            overrides["epg_timing"] = channel.epg_timing
        if channel.recording_format is not None:
            overrides["recording_format"] = channel.recording_format
        elif channel.radio:
            overrides["recording_format"] = 0
        if channel.radio:
            # A transcoder has nothing to do with an audio-only recording.
            overrides["after_process"] = None
        if overrides:
            options[channel.channel_id] = replace(base, **overrides)
    return options


def _recurring_titles(entries: Iterable[tuple[str, datetime]]) -> set[str]:
    """Normalised titles that appear on enough distinct days to be a series."""
    days: dict[str, set[object]] = {}
    for title, start in entries:
        key = normalize_title(title)
        if key:
            days.setdefault(key, set()).add(start.date())
    return {
        key for key, seen in days.items() if len(seen) >= _SERIES_RECURRENCE_DAYS
    }


def _recorded_epoch(row: Mapping[str, object]) -> float | None:
    """When the recording was made, else when its file was written."""
    value = row.get("recorded_at")
    if isinstance(value, str) and value:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            moment = None
        if moment is not None:
            return moment.timestamp()
    modified = row.get("modified")
    if isinstance(modified, (int, float)):
        return float(modified)
    return None


def _is_new(row: Mapping[str, object], window_days: int, now: float | None = None) -> bool:
    """Whether an unstated row counts as new.

    The recording date decides, not the file mtime a re-encode moved: the row
    shows the sidecar's date in "Recorded", and a May recording must not read as
    new after an October transcode. mtime is only the fallback for a recording
    without a stated date.
    """
    if window_days <= 0:
        return False
    moment = _recorded_epoch(row)
    if moment is None:
        return False
    return moment >= (time.time() if now is None else now) - window_days * 86400


def _generated_file_name_from_parts(
    title: str,
    subtitle: str,
    name_excludes: Sequence[str],
    subtitle_excludes: Sequence[str],
) -> str:
    """The recorded name when no EPG event is left to ask."""
    return build_avior_output_name(
        title,
        subtitle,
        name_excludes=name_excludes,
        subtitle_excludes=subtitle_excludes,
    )


def _generated_file_name(
    event: EpgEvent,
    name_excludes: Sequence[str],
    subtitle_excludes: Sequence[str],
) -> str:
    """The file name Avior-Go writes for this airing, without extension."""
    info_line, _year = event_info_line_and_year(event)
    return build_avior_output_name(
        event.title,
        info_line or "",
        name_excludes=name_excludes,
        subtitle_excludes=subtitle_excludes,
    )


def _event_from_json(value: object) -> EpgEvent | None:
    """Rebuild a stored event so the views work on it after a restart."""
    if not isinstance(value, dict):
        return None
    try:
        start = datetime.fromisoformat(str(value["start"]))
        stop = datetime.fromisoformat(str(value["stop"]))
    except (KeyError, TypeError, ValueError):
        return None
    tags = value.get("technical_tags") or ()
    return EpgEvent(
        channel_id=str(value.get("channel_id", "")),
        epg_id=str(value.get("epg_id", "")),
        event_id=value.get("event_id"),
        pdc=value.get("pdc"),
        start=start,
        stop=stop,
        title=str(value.get("title", "")),
        subtitle=str(value.get("subtitle", "")),
        description=str(value.get("description", "")),
        content_code=value.get("content_code"),
        technical_tags=tuple(tags) if isinstance(tags, (list, tuple)) else (),
        channel_name=str(value.get("channel_name", "")),
    )


def _merge_library(previous: LibraryIndex, fresh: LibraryIndex, roots: Sequence[Path]) -> LibraryIndex:
    """The fresh scan of `roots`, plus every recording the scan did not cover.

    A root the scan could not read keeps what the index knew about it: a share
    that is briefly gone must not empty the library it belongs to.
    """
    requested = [Path(root) for root in roots]
    # root_counts is keyed by the platform path; the recordings are compared as
    # POSIX paths, so both sides are normalised here.
    readable = [root for root in requested if str(root) in fresh.root_counts]
    prefixes = tuple(root.as_posix().rstrip("/") + "/" for root in readable)
    if not prefixes:
        return previous
    outside = tuple(
        movie
        for movie in previous.movies
        if not movie.path.as_posix().startswith(prefixes)
    )
    # Coverage follows the merged index, not only the fresh scan: a root this
    # scan did not re-cover keeps the previous scan's verdict, because its
    # recordings stay in the index via `outside`. Without this, a quick
    # transcoded-only rescan made /media/tv look unscanned although every
    # recording was still indexed and the fresh scan had no errors.
    covered = [
        root
        for root in previous.scanned_roots
        if root not in fresh.scanned_roots and str(Path(root)) not in fresh.root_counts
    ]
    covered.extend(root for root in fresh.scanned_roots if root not in covered)
    return build_index(
        outside + fresh.movies,
        scan_errors=fresh.scan_errors,
        scanned_roots=tuple(covered),
        root_counts={**previous.root_counts, **fresh.root_counts},
        root_bytes={**previous.root_bytes, **fresh.root_bytes},
        scanned_at=fresh.scanned_at,
    )


def _apply_library_view_filters(
    result: dict[str, object],
    *,
    genre: str | None,
    from_date: str | None,
    to_date: str | None,
    min_minutes: int | None,
    max_minutes: int | None,
    resolution: str | None = None,
    audio: str | None = None,
    limit: int,
    offset: int,
) -> dict[str, object]:
    """Filter the enriched rows by what only the log beside a recording knows.

    The rows arrive with their airing date, length and genre filled; a row without
    a value cannot satisfy a question about it and drops out, the rule the client
    applied while it filtered the loaded page itself.
    """
    genre_needle = (genre or "").strip().casefold()
    resolution_needle = (resolution or "").strip().casefold()
    audio_needle = (audio or "").strip().casefold()
    rows = [row for row in result.get("recordings", []) if isinstance(row, dict)]
    kept: list[dict[str, object]] = []
    for row in rows:
        if genre_needle:
            row_genre = str(row.get("genre") or "").casefold()
            if genre_needle not in row_genre:
                continue
        if resolution_needle:
            if str(row.get("resolution") or "").casefold() != resolution_needle:
                continue
        if audio_needle:
            if str(row.get("audio") or "").casefold() != audio_needle:
                continue
        if from_date or to_date:
            day = str(row.get("recorded_at") or "")[:10]
            if not day:
                continue
            if from_date and day < from_date:
                continue
            if to_date and day > to_date:
                continue
        if min_minutes is not None or max_minutes is not None:
            minutes = row.get("duration_minutes")
            if minutes is None:
                continue
            if min_minutes is not None and int(minutes) < min_minutes:
                continue
            if max_minutes is not None and int(minutes) > max_minutes:
                continue
        kept.append(row)
    bounded = max(1, min(limit, 500))
    start = max(0, offset)
    result["recordings"] = kept[start : start + bounded]
    result["total"] = len(kept)
    result["returned"] = len(result["recordings"])
    if result.get("truncated") or len(rows) >= 500:
        # The window contained 500 candidates; a broader question than that is answered
        # from the first 500 and the caller says so.
        result["hint"] = (
            "Die Liste nennt die Jahre, die der Index kennt. Aufgenommen-Datum, "
            "Länge, Auflösung und Audio stammen aus dem Log; deshalb prüft der Dienst dafür höchstens 500 "
            "Treffer. Grenze die Suche ein, um mehr zu sehen."
        )
    return result


def _record_payload(record: object) -> dict[str, object]:
    """A dataclass as JSON: datetimes as ISO strings, tuples as lists."""
    import dataclasses

    row: dict[str, object] = {}
    for field in dataclasses.fields(record):
        value = getattr(record, field.name)
        row[field.name] = value.isoformat() if isinstance(value, datetime) else value
    return row


def _decision_link(event: EpgEvent) -> str:
    """A link that opens the decision row this entry is about."""
    from urllib.parse import urlencode

    query = urlencode(
        {
            "goto": "decision",
            "channel": event.channel_id,
            "event": event.event_id or "",
            "pdc": event.pdc or "",
            "title": event.title,
        }
    )
    return f"/?{query}"


def _decision_view(entry: object) -> dict[str, object]:
    """Encode one decision for the GUI.

    A cycle publishes the classified decisions before it plans, so the overview
    still has data when the plan phase fails. Those entries are Decision objects,
    not the dict view, and reading them as a mapping turned every later request
    into a 500.
    """
    if isinstance(entry, dict):
        return entry
    decision = entry  # Decision
    return {
        "event": decision.event,
        "movie_key": decision.movie_key,
        "action": decision.action,
        "reason": decision.reason,
        "confidence": decision.confidence,
        "origin": decision.origin,
        "timer_action": "unresolved",
        "timer_reason": "the plan did not run in this cycle",
    }


_PREFILL_GENRE_ROOTS = frozenset({"serienhd", "krimihd"})


def _genre_root_segment(path: str) -> str:
    parts = [part.casefold() for part in re.split(r"[\\/]+", str(path)) if part]
    if "tv" in parts:
        index = parts.index("tv")
        return parts[index + 1] if index + 1 < len(parts) else ""
    return ""


def _recommend_films_entries(
    movies: Iterable[MovieFile], works_by_path: Mapping[str, Mapping[str, object]]
) -> list[dict[str, object]]:
    """The chat's film rows: identity and rating from one works scan.

    `works_by_path` is the Works.path_ratings() map, so the caller reads the
    works table once for every movie instead of twice per movie.
    """
    return [
        {
            "title": movie.aliases[0] if movie.aliases else movie.path.stem,
            "year": movie.year,
            "path": movie.path.as_posix(),
            "tmdb_id": (works_by_path.get(movie.path.as_posix()) or {}).get("tmdb_id"),
            "imdb_rating": (works_by_path.get(movie.path.as_posix()) or {}).get(
                "imdb_rating"
            ),
        }
        for movie in movies
    ]


_FILM_DB_TEXT_FILTERS = (
    "q",
    "text",
    "genre",
    "land",
    "regisseur",
    "schauspieler",
    "jahr",
    "tmdb_min",
    "tmdb_max",
    "imdb_min",
    "imdb_max",
    "rating_min",
    "status",
    "medientyp",
    "runtime_min",
    "runtime_max",
    "fehlt",
    "sort",
)
_FILM_DB_SORTS = frozenset(
    {
        "zuletzt_hinzugefuegt",
        "titel",
        "jahr",
        "bewertung",
        "tmdb_bewertung",
        "imdb_bewertung",
        "laufzeit_aufsteigend",
        "laufzeit_absteigend",
    }
)


def _film_db_query_params(arguments: Mapping[str, object]) -> list[tuple[str, str]]:
    """Map the film-database tool arguments to its collection query parameters."""
    params: list[tuple[str, str]] = []
    for key in _FILM_DB_TEXT_FILTERS:
        value = arguments.get(key)
        if value is None:
            continue
        if (
            key in {"jahr", "rating_min", "runtime_min", "runtime_max",
                    "tmdb_min", "tmdb_max", "imdb_min", "imdb_max"}
            and isinstance(value, float)
            and value.is_integer()
        ):
            text = str(int(value))
        else:
            text = str(value).strip()
        if not text:
            continue
        params.append((key, text))
    return params


def _film_db_rows(
    raw_rows: Sequence[object],
    marks: Mapping[int, Mapping[str, object]],
) -> list[dict[str, object]]:
    """Compact film-database rows for the chat, with the account's marks."""
    rows: list[dict[str, object]] = []
    for raw in raw_rows:
        if not isinstance(raw, Mapping):
            continue
        tmdb_id = raw.get("tmdb_id")
        mark = marks.get(tmdb_id) if isinstance(tmdb_id, int) else None
        cast: list[str] = []
        raw_cast = raw.get("cast")
        if isinstance(raw_cast, Sequence):
            for member in raw_cast:
                if isinstance(member, Mapping) and member.get("name"):
                    cast.append(str(member["name"]))
        rows.append(
            {
                "tmdb_id": tmdb_id,
                "title": raw.get("titel"),
                "year": raw.get("jahr"),
                "media_type": raw.get("medientyp"),
                "genres": raw.get("genres") or [],
                "countries": raw.get("land") or [],
                "directors": raw.get("regisseure") or [],
                "cast": cast[:12],
                "runtime_minutes": raw.get("laufzeit_minuten"),
                "tmdb_rating": raw.get("tmdb_bewertung"),
                "imdb_rating": raw.get("imdb_bewertung"),
                "my_rating": (mark or {}).get("rating"),
                "my_status": (mark or {}).get("status"),
            }
        )
    return rows


def _pending_content_genres(
    matches: Mapping[str, object],
    metadata_rows: Mapping[str, Mapping[str, object]],
) -> list[str]:
    """Use the real genres of the first matching library copy, if it has any."""
    for path in sorted(matches):
        row = metadata_rows.get(path)
        if row is None:
            continue
        values = values_from_stored(row.get("content_genres"))
        if values:
            return values
    return []


def _prefill_rating_candidates(base) -> list[tuple[str, str]]:
    """Series worth a bulk IMDb rating: at least 4 episodes, located only
    under the SerienHD/KrimiHD genre roots (never DokHD/MusikHD span)."""
    candidates: list[tuple[str, str]] = []
    for row in base.rows:
        if int(row.get("episodes") or 0) < 4:
            continue
        records = base.members.get(str(row["key"]), ())
        roots = {
            root
            for record in records
            if (root := _genre_root_segment(record.path))
        }
        if roots and roots <= _PREFILL_GENRE_ROOTS:
            candidates.append((str(row["key"]), str(row["name"])))
    return candidates


async def _llm_chat_content(
    endpoints: list[dict[str, object]], messages: list[dict[str, object]]
) -> str:
    """First successful chat reply over the configured endpoints, else ""."""
    async with httpx.AsyncClient(timeout=60.0) as http:
        for endpoint in endpoints:
            base = str(endpoint.get("base_url") or "").rstrip("/")
            model = str(endpoint.get("model") or "")
            if not base or not model:
                continue
            budget = float(endpoint.get("timeout_seconds") or 20.0)
            try:
                if endpoint.get("api") == "ollama":
                    if base.endswith("/v1"):
                        base = base[: -len("/v1")]
                    payload: dict[str, object] = {
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "options": {"temperature": 0},
                    }
                    if endpoint.get("reasoning") == "none":
                        payload["think"] = False
                    response = await http.post(
                        base + "/api/chat", json=payload, timeout=budget
                    )
                    content = (
                        str(response.json().get("message", {}).get("content") or "")
                        if response.status_code < 400
                        else ""
                    )
                else:
                    if base.count("/") <= 2:
                        base += "/v1"
                    response = await http.post(
                        base + "/chat/completions",
                        json={"model": model, "messages": messages, "temperature": 0},
                        headers=chat_module._headers(endpoint),
                        timeout=budget,
                    )
                    content = (
                        str(response.json()["choices"][0]["message"].get("content") or "")
                        if response.status_code < 400
                        else ""
                    )
            except Exception:  # noqa: BLE001 - next endpoint may still answer
                continue
            if content.strip():
                return content
    return ""


def _parse_llm_genres(text: str, count: int) -> dict[int, list[str]]:
    """Missing keys need fallback; only an explicit unknown yields an empty list."""
    fenced = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, re.DOTALL)
    try:
        payload = json.loads(fenced.group(1) if fenced else text)
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    result: dict[int, list[str]] = {}

    def add(index: object, genres: object) -> None:
        if type(index) is not int or not 1 <= index <= count or index in result:
            return
        if not isinstance(genres, list):
            return
        values = [value for value in genres if value in CANONICAL_GENRES]
        if values or genres == ["unknown"]:
            result[index] = values

    results = payload.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                add(item.get("index"), item.get("genres"))
    else:
        for index in range(1, count + 1):
            item = payload.get(str(index))
            if isinstance(item, dict):
                add(index, item.get("genres"))
    return result


async def _llm_suggested_titles_batch(
    endpoints: list[dict[str, object]], names: list[str]
) -> dict[str, list[str]]:
    """Original/alternate IMDb titles for many series in one chat reply."""
    if not endpoints or not names:
        return {}
    numbered = "\n".join(f"{index}. {name}" for index, name in enumerate(names, start=1))
    content = await _llm_chat_content(
        endpoints,
        [
            {"role": "system", "content": "Antworte ausschließlich mit JSON."},
            {
                "role": "user",
                "content": (
                    "Die Mediathek kennt diese Serien unter deutschen Namen:\n"
                    f"{numbered}\n"
                    "Nenne pro Serie bis zu 4 Titel, unter denen sie bei IMDb "
                    "gelistet sein kann: Originaltitel, englischer Titel und "
                    "deutsche Alternativtitel. Nur Titel, bei denen du einigermaßen "
                    "sicher bist; im Zweifel leere Liste. Antworte ausschließlich mit "
                    '{"results": [{"index": 1, "titles": ["...", "..."]}]}'
                ),
            },
        ],
    )
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match is None:
        return {}
    try:
        results = json.loads(match.group(0)).get("results")
    except (ValueError, AttributeError):
        return {}
    by_name: dict[str, list[str]] = {}
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            titles = item.get("titles")
            if not isinstance(index, int) or not 1 <= index <= len(names) or not isinstance(titles, list):
                continue
            cleaned = [
                str(title).strip()[:120]
                for title in titles
                if isinstance(title, str) and str(title).strip()
            ][:4]
            if cleaned:
                by_name[names[index - 1]] = cleaned
    return by_name


DEFAULT_GENRE_PROMPT = (
    "Ordne jeden Eintrag maximal drei Genres aus dieser Liste zu: {genres}. "
    "Eine Krimi-Sammlung ist ein Ablageort, kein Genre: ein Krimi kann auch Drama oder Thriller sein. "
    "Nur Genres, die aus den gelieferten Angaben (Titel, Episoden, EPG, Beschreibung, Land, Jahr, Laufzeit, NFO) "
    "sicher folgen; im Zweifel 'unknown'. Antworte ausschließlich mit JSON der Form "
    '{"1": {"genres": ["Krimi", "Drama"]}, "2": {"genres": ["unknown"]}}.\n{items}'
)


GENRE_PROMPT_REVISION = 5
_GENRE_QUESTIONS_REVISION = 1


def genre_prompt_version(template: str) -> int:
    """Stable cache version for a prompt template; changing it invalidates old verdicts."""
    material = f"v{GENRE_PROMPT_REVISION}\n{template}".encode("utf-8")
    return int(hashlib.sha256(material).hexdigest()[:8], 16)


def _genre_sidecar_context(path: str) -> dict[str, object]:
    try:
        meta = extract_txt_metadata(str(Path(path).with_suffix("")))
    except Exception:  # noqa: BLE001 - a missing sidecar must not stop the job
        return {}
    if not meta:
        return {}
    return {
        "title": str(meta.get("title") or "").strip(),
        "year": meta.get("year"),
        "description": " ".join(str(meta.get("description") or "").split()),
        "duration": meta.get("duration"),
        "countries": meta.get("countries") or [],
        "genre": str(meta.get("genre") or "").strip(),
        "bracketed": str(meta.get("bracketed_text_from_infoline") or "").strip(),
        "info_line": str(meta.get("info_line") or "").strip(),
        "description_meta_line": str(meta.get("description_meta_line") or "").strip(),
    }


def _genre_nfo_context(path: str) -> dict[str, object]:
    """NFO metadata via the sidecar cache; the plot is read/cached but not prompted."""
    nfo_path = Path(path).with_suffix(".nfo")
    try:
        text = read_text_file(nfo_path)
    except OSError:
        return {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    return {
        "title": (root.findtext("title") or "").strip(),
        "year": (root.findtext("year") or "").strip(),
        "plot": " ".join((root.findtext("plot") or "").split()),
        "genres": [
            (genre.text or "").strip()
            for genre in root.findall("genre")
            if (genre.text or "").strip()
        ],
    }


def _genre_context_parts(
    path: str,
    row: Mapping[str, object],
) -> list[str]:
    sidecar = _genre_sidecar_context(path)
    nfo = _genre_nfo_context(path)
    parts: list[str] = []

    def add(key: str, value: object) -> None:
        if value is None:
            return
        text = str(value).strip()
        if text:
            parts.append(f"{key}: {text}")

    title = str(sidecar.get("title") or row.get("txt_title") or "").strip()
    if title:
        add("Titel", title)
    info = str(row.get("info_line") or sidecar.get("info_line") or "").strip()
    if info:
        add("Info", info[:200])
    add("Genre (Info)", sidecar.get("genre"))
    countries = sidecar.get("countries") or []
    if isinstance(countries, (list, tuple)):
        add("Land", ", ".join(str(item) for item in countries if str(item).strip()))
    else:
        add("Land", countries)
    add("Jahr", sidecar.get("year") or row.get("year"))
    if sidecar.get("duration"):
        add("Laufzeit", f"{sidecar.get('duration')} min")
    add("Originaltitel", sidecar.get("bracketed"))
    add("Beschreibungs-Meta", sidecar.get("description_meta_line"))
    description = str(sidecar.get("description") or "").strip()
    if description:
        add("Beschreibung", description)
    if nfo:
        nfo_title = str(nfo.get("title") or "").strip()
        nfo_year = str(nfo.get("year") or "").strip()
        if nfo_title or nfo_year:
            add("NFO", f"{nfo_title} ({nfo_year})" if nfo_year else nfo_title)
        nfo_genres = nfo.get("genres") or []
        if nfo_genres:
            add("NFO-Genres", ", ".join(str(item) for item in nfo_genres))
    return parts


def _genre_prompt(template: str | None, numbered: str) -> str:
    base = (template or DEFAULT_GENRE_PROMPT).strip()
    if "{genres}" in base:
        base = base.replace("{genres}", ", ".join(CANONICAL_GENRES))
    if "{items}" in base:
        return base.replace("{items}", numbered)
    return base + "\n" + numbered


# Gemini Decision 1 and 2 share the Decisions API free-tier limits:
# 200 RPM, 50,000 TPM, 10,000 RPD. Keep a margin under RPM/TPM when the
# operator does not set LLM_DECISION_RPM/TPM/RPD explicitly.
_DECISION_RPM_LIMIT = 190
_DECISION_TPM_LIMIT = 48_000
_DECISION_RPD_LIMIT = 10_000


def _provider_identity(endpoint: Mapping[str, object] | ConfiguredEndpoint) -> str:
    """Identify a model without putting endpoint URLs or credentials in the cache."""
    if isinstance(endpoint, ConfiguredEndpoint):
        api, base, model = endpoint.api, endpoint.base_url, endpoint.model
    else:
        api = str(endpoint.get("api") or "openai")
        base = str(endpoint.get("base_url") or "")
        model = str(endpoint.get("model") or "")
    host = hashlib.sha256(base.rstrip("/").encode()).hexdigest()[:24]
    return f"{api}:{host}:{model}"


def _configured_decision_endpoint(
    endpoint: Mapping[str, object] | ConfiguredEndpoint,
) -> ConfiguredEndpoint | None:
    if isinstance(endpoint, ConfiguredEndpoint):
        return endpoint if endpoint.api == "decisions" else None
    if endpoint.get("api") != "decisions":
        return None
    base = str(endpoint.get("base_url") or "").rstrip("/")
    model = str(endpoint.get("model") or "")
    if not base or not model:
        return None
    return ConfiguredEndpoint(
        api="decisions",
        base_url=base,
        model=model,
        api_key=str(endpoint.get("api_key") or ""),
        timeout=float(endpoint.get("timeout_seconds") or 30.0),
        rpm=int(endpoint.get("rpm_limit") or _DECISION_RPM_LIMIT),
        tpm=int(endpoint.get("tpm_limit") or _DECISION_TPM_LIMIT),
        rpd=int(endpoint.get("rpd_limit") or _DECISION_RPD_LIMIT),
    )


def _decision_api_answers(
    endpoint: Mapping[str, object] | ConfiguredEndpoint,
    input_text: str,
    questions: Mapping[str, object],
    label: str,
) -> dict[str, object] | None:
    """POST one Decisions API batch through the shared library provider."""
    configured = _configured_decision_endpoint(endpoint)
    if configured is None:
        return None
    try:
        return configured.decisions_batch(
            input_text,
            questions,
            wait=True,
            attempts=4,
        )
    except (RuntimeError, ValueError) as exc:
        logging.getLogger(__name__).warning("%s failed: %s", label, exc)
        return None


def _decisions_genre_batch(
    endpoint: Mapping[str, object] | ConfiguredEndpoint,
    labels: Sequence[str],
) -> dict[int, list[str]] | None:
    """Ask the Gemini Decisions API one yes/no question per genre and entry."""
    input_text = "\n".join(
        f"{index}. {label}" for index, label in enumerate(labels, start=1)
    )
    questions: dict[str, object] = {}
    for index in range(1, len(labels) + 1):
        for genre_index, genre in enumerate(CANONICAL_GENRES):
            # The Decisions API accepts only [A-Za-z0-9_-]+ as question IDs;
            # canonical genre names contain spaces and umlauts.
            questions[f"{index}__g{genre_index}"] = {
                "type": "noul",
                "instructions": f"Eintrag {index}: Gehört dieser Eintrag zum Genre '{genre}'?",
                "criteria": {
                    "true_description": f"Der Eintrag {index} ist eindeutig dem Genre {genre} zuzuordnen.",
                    "false_description": f"Der Eintrag {index} ist nicht dem Genre {genre} zuzuordnen.",
                },
            }
    answers = _decision_api_answers(
        endpoint, input_text, questions, "Decisions genre batch"
    )
    if answers is None:
        return None
    result: dict[int, list[str]] = {}
    for index in range(1, len(labels) + 1):
        scored: list[tuple[float, str]] = []
        for genre_index, genre in enumerate(CANONICAL_GENRES):
            answer = answers.get(f"{index}__g{genre_index}")
            probability = answer.get("noul") if isinstance(answer, dict) else None
            if type(probability) not in (int, float) or not 0 <= probability <= 1:
                break
            if probability >= 0.5:
                scored.append((float(probability), genre))
        else:
            # Only a complete set of negative answers is an honest unknown.
            scored.sort(reverse=True)
            result[index] = [genre for _probability, genre in scored[:3]]
    return result


@dataclass(frozen=True)
class _GenreProvider:
    endpoint: Mapping[str, object] | ConfiguredEndpoint
    identity: str
    version: int
    template: str | None = None


def _genre_providers(
    endpoints: Sequence[Mapping[str, object] | ConfiguredEndpoint], template: str
) -> list[_GenreProvider]:
    providers = []
    for endpoint in endpoints:
        configured = _configured_decision_endpoint(endpoint)
        if configured is not None:
            providers.append(_GenreProvider(
                configured, _provider_identity(configured), _GENRE_QUESTIONS_REVISION
            ))
        elif (
            not isinstance(endpoint, ConfiguredEndpoint)
            and endpoint.get("api", "openai") in ("openai", "ollama")
            and endpoint.get("base_url") and endpoint.get("model")
        ):
            providers.append(_GenreProvider(
                endpoint, _provider_identity(endpoint), genre_prompt_version(template), template
            ))
    return providers


def _llm_genre_batch(
    providers: Sequence[_GenreProvider], labels: Sequence[str]
) -> dict[int, tuple[list[str], _GenreProvider]]:
    """Renumber unanswered items for each provider, retaining original result positions."""
    result: dict[int, tuple[list[str], _GenreProvider]] = {}
    pending = list(range(1, len(labels) + 1))
    for provider in providers:
        if not pending:
            break
        endpoint = provider.endpoint
        try:
            if isinstance(endpoint, ConfiguredEndpoint):
                parsed = _decisions_genre_batch(endpoint, [labels[i - 1] for i in pending])
            else:
                numbered = "\n".join(
                    f"{index}. {labels[i - 1]}" for index, i in enumerate(pending, start=1)
                )
                answer = asyncio.run(
                    _llm_chat_content(
                        [dict(endpoint)],
                        [
                            {"role": "system", "content": "Antworte ausschließlich mit JSON."},
                            {"role": "user", "content": _genre_prompt(provider.template, numbered)},
                        ],
                    )
                )
                parsed = _parse_llm_genres(answer, len(pending)) if answer else None
        except (RuntimeError, ValueError, OSError, httpx.HTTPError) as exc:
            logging.getLogger(__name__).warning("Genre provider failed: %s", exc)
            continue
        if parsed:
            for index, values in parsed.items():
                result[pending[index - 1]] = (values, provider)
            pending = [i for i in pending if i not in result]
    return result


DISCREPANCY_RECOMMENDATION_REVISION = 7


def _discrepancy_context(path: str, row: Mapping[str, object]) -> str:
    """Factual recording and NFO data for the recommendation LLM.

    Derived scores and statuses stay in the UI/database; the model must judge
    from the actual metadata and descriptions only.
    """
    sidecar = _genre_sidecar_context(path)
    nfo = _genre_nfo_context(path)
    parts = [f"Datei: {Path(path).name}"]

    def add(key: str, value: object) -> None:
        if value is None:
            return
        text = str(value).strip()
        if text:
            parts.append(f"{key}: {text}")

    add("Titel", sidecar.get("title"))
    add("Info", sidecar.get("info_line"))
    add("Beschreibungs-Meta", sidecar.get("description_meta_line"))
    description = str(sidecar.get("description") or "")
    if description:
        add("Beschreibung", " ".join(description.split()))
    add("Jahr", sidecar.get("year") if sidecar.get("year") is not None else row.get("txt_year"))
    add(
        "Laufzeit",
        f"{sidecar.get('duration')} min" if sidecar.get("duration") else None,
    )
    countries = sidecar.get("countries") or []
    if isinstance(countries, (list, tuple)):
        add("Land", ", ".join(str(item) for item in countries if str(item).strip()))
    else:
        add("Land", countries)
    if nfo:
        add("NFO-Titel", nfo.get("title"))
        add("NFO-Jahr", nfo.get("year"))
        nfo_plot = str(nfo.get("plot") or "")
        if nfo_plot:
            add("NFO-Plot", nfo_plot)
        nfo_genres = nfo.get("genres") or []
        if nfo_genres:
            add("NFO-Genres", ", ".join(str(item) for item in nfo_genres))
    nfo_runtime = row.get("nfo_runtime")
    video_runtime = row.get("video_runtime")
    if isinstance(nfo_runtime, (int, float)):
        add("NFO-Laufzeit", f"{int(nfo_runtime)} min")
    if isinstance(video_runtime, (int, float)):
        add("Video-Laufzeit", f"{int(video_runtime)} min")
    return " | ".join(parts)


def _discrepancy_source(endpoint: ConfiguredEndpoint) -> str:
    return f"v{DISCREPANCY_RECOMMENDATION_REVISION}|{_provider_identity(endpoint)}"


def _discrepancy_recommendation_key(source: str, label: str) -> str:
    return hashlib.sha256(f"{source}|{label}".encode("utf-8")).hexdigest()


def _decisions_discrepancy_batch(
    endpoint: Mapping[str, object] | ConfiguredEndpoint,
    labels: Sequence[str],
) -> dict[int, str] | None:
    header = (
        "Die NFO ist eine XML-Metadatendatei neben der Aufnahme. "
        "Die Felder NFO-* stammen aus dieser Datei (Titel, Jahr, Plot, Genres, "
        "Laufzeit). Die übrigen Felder stammen aus den .txt/.log-Dateien neben "
        "der Aufnahme (Titel, Info, Beschreibungs-Meta, Beschreibung, Jahr, "
        "Laufzeit, Land). Beschreibungs-Meta ist der Metadaten-Teil aus der "
        "Beschreibung (z. B. Genre, Land, Jahr), Beschreibung der eigentliche "
        "Beschreibungstext. Jahr, Laufzeit und Land sind die Angaben der "
        "Aufnahme; NFO-Laufzeit ist die Laufzeit laut NFO und Video-Laufzeit "
        "die tatsächliche Länge der Videodatei. Prüfe, ob NFO und Aufnahme "
        "denselben Film beschreiben."
    )
    input_text = "\n".join(
        [header]
        + [f"{index}. {label}" for index, label in enumerate(labels, start=1)]
    )
    questions: dict[str, object] = {}
    for index in range(1, len(labels) + 1):
        questions[f"{index}__fits"] = {
            "type": "noul",
            "instructions": (
                f"Eintrag {index}: Passt die gespeicherte NFO zu den "
                "Aufnahmedaten aus .txt und .log?"
            ),
            "criteria": {
                "true_description": (
                    f"Titel, Jahr, Plot und Metadaten der NFO von Eintrag {index} "
                    "passen zu den Angaben der Aufnahme."
                ),
                "false_description": (
                    f"Die NFO von Eintrag {index} gehört zu einem anderen Film "
                    "oder widerspricht den Aufnahmedaten deutlich."
                ),
            },
        }
    answers = _decision_api_answers(
        endpoint, input_text, questions, "Decisions discrepancy batch"
    )
    if not isinstance(answers, dict):
        return None
    result: dict[int, str] = {}
    for index in range(1, len(labels) + 1):
        answer = answers.get(f"{index}__fits")
        if not isinstance(answer, dict) or answer.get("type", "noul") != "noul":
            continue
        probability = answer.get("noul")
        if probability == "unknown":
            result[index] = "unknown"
        elif type(probability) in (int, float) and 0 <= probability <= 1:
            result[index] = "fits" if probability >= 0.5 else "mismatch"
    return result


def _llm_discrepancy_batch(
    endpoints: Sequence[Mapping[str, object] | ConfiguredEndpoint],
    labels: Sequence[str],
) -> dict[int, tuple[str, str]]:
    """Return each original index's verdict and versioned provider identity."""
    result: dict[int, tuple[str, str]] = {}
    pending = list(range(1, len(labels) + 1))
    for endpoint in endpoints:
        if not pending:
            break
        configured = _configured_decision_endpoint(endpoint)
        if configured is None:
            continue
        subset = labels if len(pending) == len(labels) else [labels[i - 1] for i in pending]
        parsed = _decisions_discrepancy_batch(configured, subset)
        if not parsed:
            continue
        source = _discrepancy_source(configured)
        for index, verdict in parsed.items():
            result[pending[index - 1]] = verdict, source
        pending = [index for index in pending if index not in result]
    return result


def _run_scrape_recommendations(
    service,
    llm_endpoints: Sequence[Mapping[str, object]],
) -> None:
    state = service.scrape_recommendation_job
    logger = logging.getLogger(__name__)
    try:
        configured_endpoints = [
            configured
            for endpoint in llm_endpoints
            if (configured := _configured_decision_endpoint(endpoint)) is not None
        ]
        if not configured_endpoints:
            raise RuntimeError("Kein Decisions-Endpunkt konfiguriert")
        listing = service.library_metadata.scrape_discrepancies(
            limit=100000, sort="path"
        )
        rows = listing["rows"]
        total = len(rows)
        state.update(total=total, done=0, found=0, failed=0, unknown=0, current=None)
        sources = [_discrepancy_source(endpoint) for endpoint in configured_endpoints]
        pending: list[tuple[Mapping[str, object], str]] = []
        processed = 0
        found = 0
        failed = 0
        unknown = 0
        batch_number = 0

        def flush_batch() -> None:
            nonlocal processed, found, failed, unknown, batch_number
            batch_number += 1
            state["current"] = f"LLM {batch_number}"
            labels = [label for _row, label in pending]
            parsed = _llm_discrepancy_batch(configured_endpoints, labels)
            updates: list[dict[str, object]] = []
            for index, (row, label) in enumerate(pending, start=1):
                if index not in parsed:
                    continue
                recommendation, source = parsed[index]
                if recommendation == "unknown":
                    # Retry only on the next manual run, never as a mismatch.
                    unknown += 1
                    continue
                updates.append(
                    {
                        "path": row["path"],
                        "video_mtime": row.get("video_mtime"),
                        "nfo_recommendation": recommendation,
                        "nfo_recommendation_key": _discrepancy_recommendation_key(source, label),
                    }
                )
            if updates:
                service.library_metadata.update_recommendations_batch(updates)
                service.library_metadata_worker.apply_rows(updates)
                found += len(updates)
            missing = len(pending) - len(parsed)
            if missing:
                failed += missing
                logger.warning("Discrepancy-LLM: %d entries stay unresolved", missing)
            processed += len(pending)
            pending.clear()
            state.update(done=processed, found=found, failed=failed, unknown=unknown, current=None)

        for start in range(0, total, 10):
            block = rows[start : start + 10]
            state["current"] = f"Prepare {start + len(block)}/{total}"
            for row in block:
                path = str(row["path"])
                label = _discrepancy_context(path, row)
                if row.get("nfo_recommendation") in ("fits", "mismatch") and any(
                    row.get("nfo_recommendation_key") == _discrepancy_recommendation_key(source, label)
                    for source in sources
                ):
                    processed += 1
                    found += 1
                    state["done"] = processed
                    state["found"] = found
                    continue
                pending.append((row, label))
                if len(pending) >= 10:
                    flush_batch()
        if pending:
            flush_batch()
    except Exception as exc:  # noqa: BLE001 - report the failure on the job state
        state["error"] = str(exc)
    finally:
        state["running"] = False
        state["current"] = None
        state["finished_at"] = time.time()


def _run_genre_prefill(
    service,
    series_tv_genres: Mapping[str, Sequence[str]] | None = None,
    llm_endpoints: Sequence[Mapping[str, object] | ConfiguredEndpoint] | None = None,
) -> None:
    """Write genres in the app process, which owns the metadata DB.

    Grounded sources run first. Unresolved series and films go to the configured
    providers in batches of ten, cached by answering provider and prompt version.
    """
    state = service.genre_prefill
    try:
        library = service.last_library
        if library is None:
            raise RuntimeError("library has not been scanned yet")
        worker = service.library_metadata_worker
        with worker.lock:
            rows = dict(worker.rows)

        base = service.series_catalog_base()
        names = {
            str(row["key"]): str(row["name"])
            for row in (base.rows if base is not None else ())
            if row.get("key") and row.get("name")
        }
        if series_tv_genres is None and names:
            # Resolve everything that needs no TMDB call first (film DB, NFO,
            # EPG bucket, sibling). Only series still unresolved ask TMDB, and
            # the progress state moves per series instead of staying at 0/0
            # until the whole job ends.
            base_verdicts = grounded_genres(
                library.movies,
                rows,
                service.works.path_genres(),
                {},
                episode_patterns=service.config.series.episode_patterns,
            )
            unresolved_keys = [
                key
                for key, records in (base.members.items() if base is not None else ())
                if not any(record.path in base_verdicts for record in records)
            ]
            series_tv_genres = {}
            state.update(total=len(unresolved_keys), done=0, current=None)
            for key in unresolved_keys:
                name = names.get(key, key)
                state["current"] = name
                try:
                    raw = series_catalog_module.fetch_tv_genres(name, 8.0)
                except Exception as exc:  # noqa: BLE001 - one series must not stop the job
                    logging.getLogger(__name__).warning(
                        "TMDB genres failed for %s: %s", name, exc
                    )
                    raw = None
                if raw:
                    series_tv_genres[key] = raw
                state["done"] = int(state.get("done") or 0) + 1

        verdicts = grounded_genres(
            library.movies,
            rows,
            service.works.path_genres(),
            series_tv_genres or {},
            episode_patterns=service.config.series.episode_patterns,
        )
        updates: list[dict[str, object]] = []
        for path, (values, source) in verdicts.items():
            row = rows.get(path) or {}
            updates.append(
                {
                    "path": path,
                    "video_mtime": row.get("video_mtime"),
                    "content_genres": stored_from_values(values),
                    "genre_source": source,
                    "genre_checked": 0,
                }
            )

        providers = []
        if llm_endpoints:
            template = service.config.llm.genre_prompt or DEFAULT_GENRE_PROMPT
            providers = _genre_providers(llm_endpoints, template)
        processed_items = 0
        failed_items = 0
        if providers:
            # One item per unresolved series, plus one per unresolved film.
            # A KrimiHD folder is a filing decision, not the film's genre.
            items: dict[str, list[str]] = {}
            if base is not None:
                for key, records in base.members.items():
                    paths = [record.path for record in records]
                    if paths and not any(path in verdicts for path in paths):
                        items[key] = paths
            series_paths = {path for paths in items.values() for path in paths}
            for movie in library.movies:
                path = movie.path.as_posix()
                if path not in verdicts and path not in series_paths:
                    items[path] = [path]

            def label_for(key: str) -> str:
                paths = items[key]
                first = paths[0]
                first_row = rows.get(first) or {}
                if base is not None and key in base.members:
                    episode_labels: list[str] = []
                    for path in paths[:8]:
                        row = rows.get(path) or {}
                        info = str(row.get("info_line") or "").strip()[:120]
                        stem = Path(path).stem
                        episode_labels.append(f"{stem} [Info: {info}]" if info else stem)
                    series_name = names.get(key, key)
                    parts = [f"Serie: {series_name}", f"Episoden: {', '.join(episode_labels)}"]
                    series_title = str(first_row.get("txt_series") or "").strip()
                    if series_title:
                        parts.append(f"Serien-Titel: {series_title}")
                else:
                    parts = [f"Film: {Path(first).stem}"]
                parts.extend(_genre_context_parts(first, first_row))
                return " | ".join(parts)

            state.update(
                total=len(verdicts) + len(items),
                done=len(verdicts),
                current=None,
            )

            def record_genres(paths: list[str], values: list[str]) -> None:
                stored = stored_from_values(values)
                for path in paths:
                    row = rows.get(path) or {}
                    updates.append(
                        {
                            "path": path,
                            "video_mtime": row.get("video_mtime"),
                            "content_genres": stored,
                            "genre_source": "llm" if values else "none",
                            "genre_checked": 1,
                        }
                    )

            unresolved = list(items)
            for provider in providers:
                if not unresolved:
                    break
                cached = service.library_metadata.llm_genres_many(
                    unresolved, provider.identity, provider.version
                )
                if not cached:
                    continue
                missing = []
                for key in unresolved:
                    values = cached.get(key)
                    # Explicit unknown is checked for this job only.
                    if values:
                        record_genres(items[key], values)
                        processed_items += 1
                    else:
                        missing.append(key)
                unresolved = missing
            state["done"] = len(verdicts) + processed_items
            for start in range(0, len(unresolved), 10):
                chunk = unresolved[start : start + 10]
                labels = [label_for(key) for key in chunk]
                state["current"] = f"LLM {start // 10 + 1}"
                parsed = _llm_genre_batch(providers, labels)
                processed_items += len(chunk)
                state["done"] = len(verdicts) + processed_items
                state["current"] = None
                failed_items += len(chunk) - len(parsed)
                verdict_batch = []
                for index, (values, provider) in parsed.items():
                    key = chunk[index - 1]
                    verdict_batch.append((key, provider.identity, values, provider.version))
                    record_genres(items[key], values)
                service.library_metadata.set_llm_genres_batch(verdict_batch)

        if service.last_library is not library:
            latest = service.last_library
            current = {movie.path.as_posix(): movie.modified for movie in latest.movies} if latest else {}
            updates = [
                row for row in updates
                if row["path"] in current and current[row["path"]] == row["video_mtime"]
            ]
        service.library_metadata.update_genres_batch(updates)
        # Publish the filled genres into the worker view so they are visible
        # without a rescan. apply_genre_rows drops rows whose file was
        # replaced or removed by a parallel scan, and its rows_revision bump
        # invalidates the series catalog and mark-key caches built from the
        # old view.
        service.library_metadata_worker.apply_genre_rows(updates)
        state.update(
            running=False,
            total=len(verdicts) + (len(items) if providers else 0),
            done=len(verdicts) + processed_items,
            found=sum(1 for row in updates if row.get("genre_source") != "none"),
            failed=failed_items,
            current=None,
            finished_at=time.time(),
            error=None,
        )
    except Exception as exc:  # noqa: BLE001 - the button reports the failure
        logging.getLogger(__name__).exception("genre prefill failed")
        state.update(running=False, finished_at=time.time(), error=str(exc))


def _run_series_guide_prefill(
    service,
    candidates: list[tuple[str, str]],
) -> None:
    """Fetch missing or stale episode guides for all series in the background.

    Already fresh cached guides are skipped. Three workers overlap the network
    waits; the guide store serialises its own SQLite writes.
    """
    state = service.series_guide_prefill
    try:
        todo: list[tuple[str, str]] = []
        for key, name in candidates:
            existing = service.series_catalog.get(key)
            if existing is not None and not existing.needs_refresh:
                continue
            todo.append((key, name))
        state.update(
            running=True,
            total=len(todo),
            done=0,
            found=0,
            failed=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
        )
        status_lock = threading.Lock()

        def fetch_one(item: tuple[str, str]) -> None:
            key, name = item
            with status_lock:
                state["current"] = name
            try:
                ok = service.series_catalog.ensure(key, name)
            except Exception:  # noqa: BLE001 - one series must not stop the run
                logging.getLogger(__name__).exception(
                    "series guide prefill failed for %s", name
                )
                ok = False
            with status_lock:
                state["done"] = int(state["done"]) + 1
                if ok:
                    state["found"] = int(state["found"]) + 1
                else:
                    state["failed"] = int(state["failed"]) + 1
                state["current"] = name

        if todo:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(fetch_one, todo))
    except Exception as exc:  # noqa: BLE001 - reported in the status payload
        logging.getLogger(__name__).exception("series guide prefill failed")
        state["error"] = str(exc)
    finally:
        state["running"] = False
        state["current"] = None
        state["finished_at"] = time.time()


def _run_series_rating_prefill(
    service,
    candidates: list[tuple[str, str]],
    llm_endpoints: list[dict[str, object]] | None = None,
    base: procedures_module.SeriesCatalogBase | None = None,
) -> None:
    """Use the same catalog snapshot for candidate selection and corroboration."""
    episodes = {
        key: tuple(record.episode for record in base.members.get(key, ()) if record.episode)
        for key, _ in candidates
    } if base else {}
    with series_catalog_module.rating_lookup_run(episode_titles=episodes):
        _fill_series_ratings(service, candidates, llm_endpoints)


def _fill_series_ratings(service, candidates, llm_endpoints) -> None:
    state = service.series_rating_prefill
    try:
        cached = service.series_ratings.all()
        todo = [(key, name) for key, name in candidates if key not in cached]
        state.update(
            running=True, phase="direct", total=len(todo), done=0, found=0, failed=0,
            current=None, started_at=time.time(), finished_at=None, error=None,
        )
        unresolved: list[tuple[str, str]] = []
        for key, name in todo:
            state["current"] = name
            try:
                result = service.series_ratings.fetch_and_store_with_candidates(key, name)
            except Exception:  # noqa: BLE001 - one series must not stop the run
                logging.getLogger(__name__).exception(
                    "series rating prefill failed for %s", name
                )
                result = None
            if result is not None:
                state["found"] = int(state["found"]) + 1
            else:
                unresolved.append((key, name))
            state["done"] += 1
            time.sleep(0.25)
        if unresolved and llm_endpoints:
            state.update(phase="alternatives", total=len(unresolved), done=0, current=None)
            for start in range(0, len(unresolved), 10):
                batch = unresolved[start:start + 10]
                try:
                    titles_by_name = asyncio.run(
                        _llm_suggested_titles_batch(
                            llm_endpoints, [name for _key, name in batch]
                        )
                    )
                except Exception:  # noqa: BLE001 - LLM is best-effort in bulk
                    logging.getLogger(__name__).exception(
                        "series rating prefill LLM batch failed"
                    )
                    titles_by_name = {}
                for key, name in batch:
                    state["current"] = name
                    result = None
                    titles = titles_by_name.get(name) or []
                    if titles:
                        try:
                            result = service.series_ratings.fetch_and_store_with_titles(
                                key, name, titles
                            )
                        except Exception:  # noqa: BLE001 - one series must not stop the run
                            logging.getLogger(__name__).exception(
                                "series rating prefill title lookup failed for %s", name
                            )
                            result = None
                    if result is not None:
                        state["found"] = int(state["found"]) + 1
                    else:
                        state["failed"] = int(state["failed"]) + 1
                    state["done"] = int(state["done"]) + 1
                    time.sleep(0.25)
        else:
            state["failed"] = len(unresolved)
        state.update(phase="complete", total=len(todo), done=len(todo))
    except Exception as exc:  # noqa: BLE001 - reported in the status payload
        logging.getLogger(__name__).exception("series rating prefill failed")
        state["error"] = str(exc)
    finally:
        state["running"] = False
        state["current"] = None
        state["finished_at"] = time.time()


def _resolved_marks_by_path(
    service, mark_user: str, items: Sequence[tuple[str, float | None]]
) -> tuple[dict[str, str | None], dict[str, float | None]] | None:
    """The account's stated status and own rating per path, one shared batch.

    Library, overview, chat and the series catalog all resolve marks the same
    way: the mark keys of every recording are built in one metadata query (no
    per-file stat) and resolved through the alias table in one read, so a
    work marked under a name key or an alias matches exactly like one marked
    by TMDB id. Each item pairs a path with the file mtime the index holds.

    Returns ``(status_by_path, rating_by_path)``; ``None`` when the marks
    store or the key resolution failed. The caller must not read ``None`` as
    "nothing is marked" - a not-seen filter would then report every title,
    the seen ones included.
    """
    logger = logging.getLogger(__name__)
    try:
        stated = service.media_marks.statuses_by_work_key(mark_user)
        rated = service.media_marks.ratings_by_work_key(mark_user)
    except Exception:  # noqa: BLE001 - a DB hiccup must not 500 the listing
        logger.exception("mark rows could not be read")
        return None
    try:
        candidate_lists = service.mark_keys_many(items)
        resolved = service.media_marks.resolve_many(mark_user, candidate_lists)
    except Exception:  # noqa: BLE001 - a DB hiccup must not 500 the listing
        logger.exception("mark keys could not be resolved")
        return None
    paths = [path for path, _modified in items]
    status_by_path = {
        path: stated.get(work_key)
        for path, work_key in zip(paths, resolved, strict=True)
    }
    rating_by_path = {
        path: rated.get(work_key)
        for path, work_key in zip(paths, resolved, strict=True)
    }
    return status_by_path, rating_by_path


def _library_mark_filters(service, movies, username, status, minimum, maximum):
    """Use the same resolved work as the displayed mark, including aliases."""
    if not username or (not status and minimum is None and maximum is None):
        return {}
    resolved = _resolved_marks_by_path(
        service, username, [(movie.path.as_posix(), movie.modified) for movie in movies]
    )
    if resolved is None:
        raise HTTPException(status_code=503, detail="Persönliche Markierungen nicht verfügbar")
    statuses, ratings = resolved
    filters = {"status_of_path": statuses.get, "mark_status": status, "not_seen": status == "not_seen"}
    if status == "neu":
        filters.update(
            mark_status_ids=frozenset(service.works.all_ids()),
            tmdb_of=service.works.tmdb_for,
            new_days=service.config.media.new_window_days,
        )
    if minimum is not None or maximum is not None:
        low = minimum if minimum is not None else 1
        high = maximum if maximum is not None else 5
        filters["rating_of_path"] = lambda path: (
            (rating := ratings.get(path)) is not None and low <= rating <= high
        )
    return filters


def _series_status_maps(
    service, username: str, base, tmdb_by_path: Mapping[str, int]
) -> tuple[dict[str, str | None], dict[str, str | None], dict[str, float | None]]:
    """Per-path statuses, per-series statuses and per-series user ratings.

    Episodes are often marked under a name work key without a TMDB id
    (marking a whole series writes those), so statuses are read by resolved
    work key, not by TMDB id alone. One status per series: the most frequent
    stated status of its episodes (ties by status order), else "neu" when
    the series has film-database works but none is classified yet.

    A recording whose mark keys cannot be built (unreadable sidecar, changed
    file) contributes no status instead of failing the whole catalog listing.
    The user rating of a series is the median of its episodes' own ratings.
    """
    classified_ids = frozenset(service.media_marks.ids_with_any_status(username))
    member_paths = [
        record.path
        for row in base.rows
        for record in base.members.get(str(row["key"]), ())
    ]
    library = service.last_library
    movies = library.movies if library is not None else ()
    modified_by_path = {movie.path.as_posix(): movie.modified for movie in movies}
    # The same shared resolution the library page filters with, so a series
    # filter and a library filter never disagree about one episode's status.
    resolved = _resolved_marks_by_path(
        service, username, [(path, modified_by_path.get(path)) for path in member_paths]
    )
    if resolved is None:
        raise RuntimeError("mark resolution failed")
    status_by_path, rating_by_path = resolved
    status_rank = {
        status: rank
        for rank, status in enumerate(("neu", "schauen", "gesehen", "kein_interesse"))
    }
    series_statuses: dict[str, str | None] = {}
    series_user_ratings: dict[str, float | None] = {}
    for row in base.rows:
        records = base.members.get(str(row["key"]), ())
        own_ratings = sorted(
            value
            for record in records
            if (value := rating_by_path.get(record.path)) is not None
        )
        if own_ratings:
            middle = len(own_ratings) // 2
            series_user_ratings[str(row["key"])] = (
                float(own_ratings[middle])
                if len(own_ratings) % 2
                else (own_ratings[middle - 1] + own_ratings[middle]) / 2.0
            )
        else:
            series_user_ratings[str(row["key"])] = None
        explicit = [
            value
            for record in records
            if (value := status_by_path.get(record.path)) is not None
        ]
        if explicit:
            counts: dict[str, int] = {}
            for value in explicit:
                counts[value] = counts.get(value, 0) + 1
            series_statuses[str(row["key"])] = max(
                counts,
                key=lambda value: (
                    counts[value],
                    -status_rank.get(value, len(status_rank)),
                ),
            )
        elif any(
            (tmdb_id := tmdb_by_path.get(record.path)) is not None
            and tmdb_id not in classified_ids
            for record in records
        ):
            series_statuses[str(row["key"])] = "neu"
        else:
            series_statuses[str(row["key"])] = None
    return status_by_path, series_statuses, series_user_ratings


def _known_library_paths(service, paths: Sequence[str]) -> list[Path]:
    library = service.last_library
    if library is None:
        raise HTTPException(status_code=409, detail="Die Medienbibliothek wurde noch nicht eingelesen")
    known = {movie.path.as_posix(): movie.path for movie in library.movies}
    result: list[Path] = []
    for value in paths:
        path = known.get(value)
        if path is None:
            raise HTTPException(status_code=404, detail=f"Aufnahme ist nicht im Index: {value}")
        result.append(path)
    return result


def _refresh_nfo_metadata(service, paths: Sequence[str]) -> None:
    library = service.last_library
    if library is None:
        return
    worker_rows: dict[str, dict[str, object]] = {}
    worker = getattr(service, "library_metadata_worker", None)
    if worker is not None:
        with worker.lock:
            worker_rows = dict(worker.rows)
    rows: list[dict[str, object]] = []
    for value in paths:
        movie = library.by_path.get(value)
        if movie is None:
            continue
        path = movie.path
        known = worker_rows.get(value) or {}
        video_mtime = known.get("video_mtime")
        if video_mtime is None:
            try:
                video_mtime = path.stat().st_mtime
            except OSError:
                continue
        details = nfo_details(path)
        ratings = nfo_ratings(path)
        rows.append(
            {
                "path": value,
                "video_mtime": video_mtime,
                "nfo_year": details.year,
                "nfo_runtime": details.runtime,
                "nfo_score": details.score,
                "nfo_status": details.status,
                "year_diff": details.year_diff,
                "plot_sim_score": details.plot_sim_score,
                "nfo_score_type": details.score_type,
                "tmdb_id": nfo_tmdb_id(path),
                **ratings,
                "year": details.year or sidecar_year(path) or known.get("year"),
            }
        )
    if rows:
        service.library_metadata.update_nfo_fields(rows)
        service.library_metadata_worker.apply_rows(rows)


def _run_scrape_rescrape(service, paths: Sequence[str]) -> None:
    state = service.scrape_rescrape_job
    try:
        threshold = float(service.config.maintenance.scrape.low_score_threshold)
        for value in paths:
            state["current"] = value
            try:
                result = rescrape_recording(
                    Path(value), low_score_threshold=threshold
                )
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
                result = {"ok": False, "path": value, "error": str(exc)}
            state["results"].append(result)
            if result.get("ok"):
                state["ok"] = int(state["ok"]) + 1
            else:
                state["failed"] = int(state["failed"]) + 1
            state["done"] = int(state["done"]) + 1
        _refresh_nfo_metadata(service, paths)
    except Exception as exc:  # noqa: BLE001 - report the failure on the job state
        state["error"] = str(exc)
    finally:
        state["running"] = False
        state["current"] = None
        state["finished_at"] = time.time()


def _run_scrape_add_rating(service, paths: Sequence[str], threshold: float) -> None:
    state = service.scrape_add_rating_job
    try:
        for value in paths:
            state["current"] = value
            try:
                result = add_rating_recording(Path(value), low_score_threshold=threshold)
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
                result = {"ok": False, "path": value, "error": str(exc)}
            state["results"].append(result)
            if result.get("ok"):
                state["ok"] = int(state["ok"]) + 1
            else:
                state["failed"] = int(state["failed"]) + 1
            state["done"] = int(state["done"]) + 1
        _refresh_nfo_metadata(service, paths)
    except Exception as exc:  # noqa: BLE001 - report the failure on the job state
        state["error"] = str(exc)
    finally:
        state["running"] = False
        state["current"] = None
        state["finished_at"] = time.time()


def _delete_nfo_files(service, paths: Sequence[str], root: Path) -> dict[str, object]:
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    cleared: list[str] = []
    resolved_root = root.resolve()
    for value in paths:
        nfo = Path(value).with_suffix(".nfo")
        try:
            nfo.resolve().relative_to(resolved_root)
        except (OSError, ValueError):
            errors.append({"path": value, "error": "outside media root"})
            continue
        try:
            if nfo.exists():
                nfo.unlink()
                deleted.append(str(nfo))
            cleared.append(value)
        except OSError as exc:
            errors.append({"path": value, "error": str(exc)})
    if cleared:
        service.library_metadata.clear_nfo_fields(cleared)
        service.library_metadata_worker.invalidate_paths(cleared)
    return {"deleted": deleted, "errors": errors}


def _mark_nfo_ok_files(service, paths: Sequence[str]) -> dict[str, object]:
    updated: list[str] = []
    errors: list[dict[str, str]] = []
    for value in paths:
        try:
            result = mark_nfo_ok(Path(value))
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
            result = {"ok": False, "path": value, "error": str(exc)}
        if result.get("ok"):
            updated.append(value)
        else:
            errors.append({"path": value, "error": str(result.get("error") or "unknown")})
    if updated:
        _refresh_nfo_metadata(service, updated)
    return {"updated": updated, "errors": errors}


def create_app(
    config_path: str | Path = "/config/config.yaml",
    state_dir: str | Path = "/state",
    *,
    client: DvbmsClient | None = None,
    avior_db: AviorMongoRepository | None = None,
    library_scanner: LibraryScanner = scan_library,
    log_reader: LogFactsReader | None = None,
    media_probe: Callable[[Path], MediaFacts | None] | None = None,
    environment: Mapping[str, str] | None = None,
    start_scheduler: bool = True,
    require_auth: bool = True,
) -> FastAPI:
    service = TimerApplication(
        config_path,
        state_dir,
        client=client,
        avior_db=avior_db,
        library_scanner=library_scanner,
        log_reader=log_reader,
        media_probe=media_probe,
        environment=environment,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # The one place that knows a process starts: a browser reload is not one.
        service.log.record(
            "info",
            "service",
            "Dienst gestartet",
            key="service-boot",
            detail=f"{len(service.config.media.search_paths)} Wurzeln · {len(service.config.channels)} Sender",
        )
        service.library_metadata_worker.start()
        asyncio.create_task(service.check_avior_connection())
        # The film identity list is a copy: pulling it may fail while the film
        # database container starts, and the next cycle retries it.
        asyncio.create_task(service.sync_works())
        scheduler = asyncio.create_task(service.run_scheduler()) if start_scheduler else None
        cleanup = asyncio.create_task(service.run_finished_timer_cleanup()) if start_scheduler else None
        try:
            yield
        finally:
            for task in (scheduler, cleanup):
                if task is None:
                    continue
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await service.close()
            movie_db = getattr(_app.state, "movie_db", None)
            if movie_db is not None:
                await movie_db.aclose()

    environment_values = dict(os.environ if environment is None else environment)
    auth = AuthService(
        users=UserStore(Path(state_dir) / "users.sqlite"),
        oidc_settings=OidcSettings.from_environment(environment_values),
        admin_token=environment_values.get("ADMIN_TOKEN") or "",
        require_auth=require_auth,
        throttle=LoginThrottle(
            window_seconds=lambda: _LOGIN_WINDOW_SECONDS,
            free_failures=lambda: _LOGIN_FREE_FAILURES,
            delay_seconds=lambda: _LOGIN_DELAY_SECONDS,
            max_failures=lambda: _LOGIN_MAX_FAILURES,
            tracked_clients=lambda: _LOGIN_TRACKED_CLIENTS,
        ),
        password_policy_getter=lambda: service.config.auth.password,
        play_timezone_getter=lambda: service.config.timer.timezone,
        deploy_marker=lambda: deploy_hash(environment),
        deploy_full_marker=lambda: deploy_full_hash(environment),
        deploy_source_marker=lambda: str(deploy_info(environment)["deploy_source"]),
        library_marker=lambda: library_version(service.library_path),
    )
    auth.bootstrap_admin(environment_values)

    static_dir = Path(__file__).parent / "static"
    index_file = static_dir / "index.html"
    app = FastAPI(title="Avior Mediamanagement", lifespan=lifespan)
    # The decision list is megabytes of JSON; the browser gets it compressed and
    # the tab opens in the time of a small request.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    auth.install_oidc_session_middleware(app, environment_values, Path(state_dir))
    app.state.timer_service = service
    app.state.users = auth.users
    app.state.auth = auth
    # The film database runs as its own container behind this one. No proxy
    # negotiation: inside the compose network there is no environment to trust.
    # The client is built on the first proxied request: building it loads the
    # certificate store (263 ms on Windows), and most starts never proxy.
    movie_db_url = environment_values.get("MOVIE_DB_URL", "http://movie-db:3000")

    def movie_db_client() -> httpx.AsyncClient:
        client = getattr(app.state, "movie_db", None)
        if client is None:
            client = httpx.AsyncClient(base_url=movie_db_url, timeout=30.0, trust_env=False)
            app.state.movie_db = client
        return client

    app.middleware("http")(auth.enforce_access)
    app.include_router(
        create_auth_router(
            auth,
            config_path=service.config_path,
            config_revision=_config_revision,
            update_config=service.update_config,
        )
    )

    @app.get("/api/health")
    async def get_health():
        # Liveness plus the built commit: the container healthcheck runs without
        # a session, and the deploy check must be able to read the running code
        # without one. No other data is exposed here.
        return {"status": "ok", **deploy_info()}

    def mediathek_base_url() -> str:
        return (
            environment_values.get("MEDIATHEKVIEWWEB_URL") or "http://mediathekviewweb:8000"
        ).strip()

    async def run_mediathek_search(
        *,
        query: str,
        sort: str,
        limit: int,
        offset: int,
        min_minutes: float | None = None,
        max_minutes: float | None = None,
        future: bool = False,
        min_rating: float | None = None,
        max_rating: float | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        channel: str | None = None,
        topic: str | None = None,
        genre: str | None = None,
        program_type: str | None = None,
    ) -> dict[str, object]:
        """Run one Mediathek query, including the local fixed filters."""
        def boundary(raw: str | None) -> date | None:
            value = (raw or "").strip()
            if not value:
                return None
            parsed = _iso_date(value)
            if parsed is None or parsed.isoformat() != value:
                raise HTTPException(status_code=400, detail="Ungültiges Ausstrahlungsdatum (JJJJ-MM-TT)")
            return parsed

        first_day, last_day = boundary(from_date), boundary(to_date)
        if first_day and last_day and first_day > last_day:
            raise HTTPException(status_code=400, detail="Ausgestrahlt: Von liegt nach Bis")
        limit = max(1, min(10_000, limit))
        offset = max(0, offset)
        sort_field = sort.partition("-")[0]
        imdb_sort = sort_field == "imdb"
        taxonomy_sort = sort_field in {"genres", "types"}
        local_date = bool(first_day or last_day)
        local_imdb = (
            imdb_sort or min_rating is not None or max_rating is not None
        )
        local_taxonomy = bool(genre or program_type or taxonomy_sort)
        local = local_imdb or local_taxonomy or local_date
        result = await search_mediathek(
            mediathek_base_url(),
            query,
            sort=(
                "recorded-desc"
                if imdb_sort or taxonomy_sort
                else sort
            ),
            # A bounded scan may be incomplete; preserve the proxy's total_exact.
            limit=10_000 if local else limit,
            offset=0 if local else offset,
            min_minutes=min_minutes,
            max_minutes=max_minutes,
            future=future,
            channel=channel,
            topic=topic,
            genre=genre,
            program_type=program_type,
        )
        ratings = await asyncio.to_thread(service.imdb_ratings_by_title)
        rows = attach_imdb_ratings(result["rows"], ratings)
        if local:
            selected = (
                mediathek_taxonomy.filter_rows(
                    rows, genre=genre, program_type=program_type
                )
                if genre or program_type
                else rows
            )
            if min_rating is not None or max_rating is not None:
                selected = [
                    row
                    for row in selected
                    if row.get("imdb_rating") is not None
                    and (min_rating is None or row["imdb_rating"] >= min_rating)
                    and (max_rating is None or row["imdb_rating"] <= max_rating)
                ]
            if local_date:
                zone = ZoneInfo(service.config.timer.timezone)
                selected = [
                    row for row in selected
                    if (stamp := row.get("recorded_at"))
                    and (day := datetime.fromisoformat(stamp).astimezone(zone).date())
                    and (first_day is None or day >= first_day)
                    and (last_day is None or day <= last_day)
                ]
            if imdb_sort:
                descending = sort.endswith("-desc")
                present = [
                    row
                    for row in selected
                    if row.get("imdb_rating") is not None
                ]
                missing = [
                    row
                    for row in selected
                    if row.get("imdb_rating") is None
                ]
                present.sort(
                    key=lambda row: float(row["imdb_rating"]), reverse=descending
                )
                selected = present + missing
            elif taxonomy_sort:
                selected = mediathek_taxonomy.sort_rows(selected, sort)
            if (
                local_taxonomy
                or local_date
                or min_rating is not None
                or max_rating is not None
            ):
                result["total"] = len(selected)
            page_rows = selected[offset : offset + limit]
            result["rows"] = page_rows
            result["returned"] = len(page_rows)
            result["limit"] = limit
            result["offset"] = offset
        return result

    @app.get("/api/mediathek")
    async def get_mediathek(
        request: Request,
        q: str = "",
        sort: str = "recorded-desc",
        limit: int = 100,
        offset: int = 0,
        min_minutes: float | None = None,
        max_minutes: float | None = None,
        future: bool = False,
        min_rating: float | None = None,
        max_rating: float | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        channel: str | None = None,
        topic: str | None = None,
        genre: str | None = None,
        type: str | None = None,
    ):
        """Search MediathekViewWeb through the server, never from the browser."""
        if auth.current_user(request) is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        genre_value = mediathek_taxonomy.canonical_genre(genre) if genre else None
        if genre and genre_value is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unbekanntes Genre: {genre}; erlaubt: "
                    + ", ".join(mediathek_taxonomy.GENRES)
                ),
            )
        type_value = mediathek_taxonomy.canonical_type(type) if type else None
        if type and type_value is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unbekannter Typ: {type}; erlaubt: "
                    + ", ".join(mediathek_taxonomy.TYPES)
                ),
            )
        try:
            return await run_mediathek_search(
                query=q,
                sort=sort,
                limit=limit,
                offset=offset,
                min_minutes=min_minutes,
                max_minutes=max_minutes,
                future=future,
                min_rating=min_rating,
                max_rating=max_rating,
                from_date=from_date,
                to_date=to_date,
                channel=channel,
                topic=topic,
                genre=genre_value,
                program_type=type_value,
            )
        except MediathekError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except httpx.HTTPStatusError as exc:
            status = 503 if exc.response.status_code == 503 else 502
            raise HTTPException(status_code=status, detail=f"MediathekViewWeb: {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"MediathekViewWeb nicht erreichbar: {exc}") from exc

    @app.get("/api/mediathek/channels")
    async def get_mediathek_channels(request: Request):
        """Channel list for the dedicated Mediathek filter."""
        if auth.current_user(request) is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        try:
            return {"channels": await fetch_mediathek_options(mediathek_base_url(), "channels")}
        except (MediathekError, httpx.HTTPError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/mediathek/filters")
    async def get_mediathek_filters(request: Request):
        """Fixed Mediathek genre and programme-type lists."""
        if auth.current_user(request) is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        return mediathek_taxonomy.filter_options()

    @app.get("/api/mediathek/topics")
    async def get_mediathek_topics(request: Request, channel: str | None = None):
        """Topic list for the dedicated Mediathek filter."""
        if auth.current_user(request) is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        try:
            return {
                "topics": await fetch_mediathek_options(
                    mediathek_base_url(), "topics", channel=channel
                )
            }
        except (MediathekError, httpx.HTTPError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc


    @app.get("/api/status")
    async def get_status():
        return service.status()

    @app.get("/api/channels")
    async def get_channels():
        # The channel list changes when DVBMS rescans, not between page loads: the
        # stored copy answers until the next cycle replaces it.
        channels = service._load_records(service.channels_path, Channel)
        if channels is None:
            try:
                channels = await service.client.get_channels()
            except DvbmsError as exc:
                service.log.record(
                    "error",
                    "dvbms",
                    f"Die Senderliste ließ sich nicht lesen: {exc}",
                    key="channels",
                    link="/?goto=log",
                )
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        allowed = {channel.channel_id for channel in service.config.channels}
        return [{"channel": channel, "allowed": channel.channel_id in allowed} for channel in channels]

    @app.get("/api/decisions")
    async def get_decisions(request: Request):
        revision = service._decisions_revision
        cached = service._decisions_cache
        if cached is not None and cached[0] == revision:
            body, etag = cached[1], cached[2]
        else:
            def build_decisions() -> tuple[bytes, str]:
                patterns = service.config.series.episode_patterns
                # The names the operator or the configuration put on the exclude list, as
                # the engine matches them: a whole series covers its episodes, so a key
                # comparison alone would miss "Wissen vor acht - Erde" behind an excluded
                # "Wissen vor acht".
                excluded_names = {name: name for name in service.config.series.exclude}
                excluded_names.update(dict(service.registry.load_series_exclusions()))
                # "origin == operator" is true for an operator exclusion as well, so it
                # cannot tell whether a row sits on the include list. The keys can.
                include_keys = {key for key, _label in service.registry.load_movie_includes()}
                decisions_snapshot = list(service.last_decisions)
                events = [
                    entry["event"]
                    for entry in decisions_snapshot
                    if isinstance(entry, dict) and isinstance(entry.get("event"), EpgEvent)
                ]
                recurring = _recurring_titles((event.title, event.start) for event in events)
                genres_by_series = service.series_genres()
                result = []
                for entry in decisions_snapshot:
                    view = _decision_view(entry)
                    encoded = dict(jsonable_encoder(view))
                    event = view["event"]
                    # Decided here with the same patterns the rules use, so the UI never
                    # re-implements episode detection in another regex engine.
                    marker = episode_marker(event.title, patterns) is not None
                    repeated = normalize_title(event.title) in recurring
                    encoded["is_series"] = marker or repeated
                    encoded["series_basis"] = (
                        "episode-marker" if marker else "recurring" if repeated else None
                    )
                    encoded["is_spielfilm"] = procedures_module.matches_programme_kind(
                        event.title or "",
                        event.subtitle or "",
                        "spielfilm",
                        genres_by_series,
                    )
                    folded_title = event.title.casefold().strip()
                    own_key = series_key(event.title, patterns)
                    matched_key = next(
                        (
                            key
                            for key, label in excluded_names.items()
                            if key == own_key or _extends_label(folded_title, label)
                        ),
                        None,
                    )
                    encoded["excluded"] = matched_key is not None
                    # The row offers to take the entry off the list it sits on; the key is
                    # what that request names.
                    encoded["exclude_key"] = matched_key
                    own_include_key = include_key(
                        event.title, canonical_movie_key(event), patterns
                    )[0]
                    encoded["include_key"] = (
                        own_include_key if own_include_key in include_keys else None
                    )
                    encoded["included"] = encoded["include_key"] is not None
                    if encoded.get("included") and encoded["excluded"]:
                        # The exclusion wins, so the include entry is the harmless one and
                        # the entry includes the one click that removes it.
                        service.log.record(
                            "warning",
                            "lists",
                            f"{event.title} steht auf der Include- und der Exclude-Liste.",
                            key=f"{event.channel_id}|{series_key(event.title, patterns)}",
                            detail=(
                                "Der Ausschluss gewinnt, die Sendung wird also nicht aufgenommen. "
                                "Der Include-Eintrag bewirkt nichts mehr."
                            ),
                            link=(
                                f"{_decision_link(event)}&fix=remove-include"
                                f"&include_key={quote(str(encoded.get('include_key') or ''))}"
                            ),
                        )
                    result.append(encoded)
                encoded_bytes = json.dumps(
                    result, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                return encoded_bytes, _etag_for(encoded_bytes)

            body, etag = await asyncio.to_thread(build_decisions)
            if service._decisions_revision == revision:
                service._decisions_cache = (revision, body, etag)
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers={"ETag": etag})
        return Response(content=body, media_type="application/json", headers={"ETag": etag})

    async def _timers_snapshot() -> tuple[dict[str, object], bytes, str]:
        try:
            timers = await service.cached_timers()
        except DvbmsError as exc:
            service.log.record(
                "error",
                "dvbms",
                f"Die Timerliste ließ sich nicht lesen: {exc}",
                key="timers",
                link="/?goto=log",
            )
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - surface the cause to the operator
            # A failure the client did not wrap still has a name and a message; a
            # bare 500 hides both.
            service.log.record(
                "error",
                "timers",
                f"Timerliste: {type(exc).__name__}: {exc}",
                key=type(exc).__name__,
                detail=str(exc),
                link="/?goto=log",
            )
            raise HTTPException(
                status_code=500, detail=f"{type(exc).__name__}: {exc}"
            ) from exc

        revision = service._timers_revision
        cached = service._timers_response_cache
        if cached is not None and cached[0] == revision:
            return cached[1], cached[2], cached[3]

        def build_timers_payload() -> tuple[dict[str, object], bytes, str]:
            owners = service.registry.load_managed_timers()
            managed_ids = service.registry.managed_timer_ids_for(timers)
            payloads = service.registry.load_operation_payloads()
            now = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)
            lookup = service.build_timer_lookup(owners)
            # The reason a row shows is the current plan's verdict for that airing,
            # not the journal text from the cycle that created the timer. A reason
            # that outlives its verdict reads like a live evaluation and is wrong.
            decision_reasons: dict[tuple[str, str, str], str] = {}
            for entry in list(service.last_decisions):
                if not isinstance(entry, dict):
                    continue
                event = entry.get("event")
                reason = entry.get("timer_reason")
                if isinstance(event, EpgEvent) and isinstance(reason, str) and reason:
                    decision_reasons[
                        (event.channel_id, event.event_id or "", event.pdc or "")
                    ] = reason
            channel_names = {
                channel.channel_id: channel.name for channel in service.config.channels
            }
            # Map a live timer back to the registry entry that tracks it, so the
            # overview can explain timers the current cycle did not touch.
            timer_index = TimerOwnerIndex(timers)
            event_key_by_timer: dict[str, str] = {}
            for owner in owners:
                # Same lookup as the purge and the delete path: a stored id that
                # DVBMS reissued still resolves through the signature, or the timer
                # would show up as "no reason recorded" for the rest of its life.
                matched = timer_index.find(owner)
                if matched is not None:
                    event_key_by_timer[matched.timer_id] = owner.event_key

            patterns = service.config.series.episode_patterns
            name_excludes, subtitle_excludes = service.filename_exclusions()
            by_name, by_series = service.library_metadata.audio_layouts()
            # A series does not always carry an episode marker: "SOKO Wismar" airs
            # without one, and the overview misread 548 such timers as films. A title
            # that airs on several days is a series or a magazine.
            recurring = _recurring_titles(
                (timer.title, timer.start)
                for timer in timers
                if timer.recording or timer.start > now
            )
            genres_by_series = service.series_genres()

            def timer_view(timer: TimerRecord) -> dict[str, object]:
                value = jsonable_encoder(timer)
                marker = episode_marker(timer.title, patterns) is not None
                repeated = normalize_title(timer.title) in recurring
                value["is_series"] = marker or repeated
                value["series_basis"] = (
                    "episode-marker" if marker else "recurring" if repeated else None
                )
                value["movie_key"] = service.movie_key_for_timer(timer, owners, lookup)
                # The release year: from the airing while it is in the snapshot,
                # otherwise from the journal entry written when the timer was made.
                matched_event = service.event_for_timer(timer, lookup)
                year = None
                if matched_event is not None:
                    _info, year = event_info_line_and_year(matched_event)
                payload = payloads.get(event_key_by_timer.get(timer.timer_id, ""), {})
                if year is None:
                    payload_year = payload.get("year")
                    year = payload_year if isinstance(payload_year, int) else None
                value["year"] = year
                # The cap counts the recording, not the series: the name Avior-Go
                # writes includes the episode ("Abenteuer Wildnis - ..."), the movie
                # key includes only the title.
                if matched_event is not None:
                    value["file_name"] = _generated_file_name(
                        matched_event, name_excludes, subtitle_excludes
                    )
                else:
                    # The airing left the snapshot. Our own timers still know their
                    # Info line from the journal; a foreign one usually includes the
                    # full programme name in its own title.
                    payload_subtitle = payload.get("subtitle")
                    value["file_name"] = _generated_file_name_from_parts(
                        timer.title,
                        payload_subtitle if isinstance(payload_subtitle, str) else "",
                        name_excludes,
                        subtitle_excludes,
                    )
                # Does the library already have this recording? The name Avior-Go will
                # write decides it, and the path lets the interface offer its text files.
                library = service.last_library
                existing: str | None = None
                if library is not None:
                    generated = value.get("file_name") or timer.title
                    for movie in library.by_name_key.get(normalize_title(str(generated)), ()):
                        if movie.path.suffix.casefold() == ".mkv":
                            existing = str(movie.path)
                            break
                value["existing"] = existing
                value["open"] = timer.recording or timer.start > now
                value["channel_name"] = channel_names.get(timer.channel_id, timer.channel_id)
                # A layout for every row: the EPG names one for a few channels only.
                # The library records it for the same work, or for other episodes of
                # the series; only when neither knows it is stereo assumed, and the
                # interface says where the value came from.
                audio = (
                    epg_audio_layout(matched_event.technical_tags)
                    if matched_event is not None
                    else None
                )
                source = "epg" if audio else None
                generated_name = str(value.get("file_name") or timer.title)
                if audio is None:
                    audio = by_name.get(normalize_title(generated_name))
                    source = "library" if audio else None
                if audio is None and value.get("is_series"):
                    head = generated_name.partition(" - ")[0]
                    audio = by_series.get(normalize_title(head))
                    source = "series" if audio else None
                value["audio"] = audio or "2.0"
                value["audio_source"] = source or "assumed"
                value["subtitle"] = payload.get("subtitle") or ""
                value["is_spielfilm"] = procedures_module.matches_programme_kind(
                    timer.title or "",
                    str(value["subtitle"]),
                    "spielfilm",
                    genres_by_series,
                )
                # The plot: from the snapshot while the airing is in it, otherwise
                # from the journal entry written when the timer was created.
                value["description"] = (
                    matched_event.description
                    if matched_event is not None and matched_event.description
                    else payload.get("description") or ""
                )
                # The journal keeps the exact EPG slot. A timer itself stores the
                # padded window, and a foreign timer's padding is unknown. When the
                # broadcaster moves a programme the timer is edited but the journal
                # is not, so a stale slot next to a correct timer looks like a broken
                # timer: use the journal only while it still explains the start.
                journal_start = payload.get("start")
                journal_stop = payload.get("stop")
                journal_fits = False
                if isinstance(journal_start, str):
                    expected = timer.start + timedelta(minutes=service.config.timer.pre_minutes)
                    try:
                        journal_fits = abs(
                            (datetime.fromisoformat(journal_start) - expected).total_seconds()
                        ) <= 300
                    except ValueError:
                        journal_fits = False
                if journal_start and journal_stop and journal_fits:
                    value["epg_start"] = journal_start
                    value["epg_stop"] = journal_stop
                    value["epg_source"] = "journal"
                elif journal_start and journal_stop and matched_event is not None:
                    # The journal no longer explains the timer's start, so the
                    # programme moved and the timer was edited to the new slot. Show
                    # the slot that is really planned.
                    value["epg_start"] = matched_event.start.isoformat()
                    value["epg_stop"] = matched_event.stop.isoformat()
                    value["epg_source"] = "event"
                elif journal_start and journal_stop:
                    value["epg_start"] = journal_start
                    value["epg_stop"] = journal_stop
                    value["epg_source"] = "journal"
                elif timer.timer_id in managed_ids:
                    # Created from event.start - pre / event.stop + post.
                    value["epg_start"] = (
                        timer.start + timedelta(minutes=service.config.timer.pre_minutes)
                    ).isoformat()
                    value["epg_stop"] = (
                        timer.stop - timedelta(minutes=service.config.timer.post_minutes)
                    ).isoformat()
                    value["epg_source"] = "derived"
                else:
                    value["epg_start"] = timer.start.isoformat()
                    value["epg_stop"] = timer.stop.isoformat()
                    value["epg_source"] = "timer"
                reason = payload.get("reason")
                if matched_event is not None and timer.timer_id in managed_ids:
                    reason = decision_reasons.get(
                        (
                            matched_event.channel_id,
                            matched_event.event_id or "",
                            matched_event.pdc or "",
                        ),
                        reason,
                    )
                if not reason:
                    reason = (
                        "external timer, not created by this service"
                        if timer.timer_id not in managed_ids
                        else "reason not recorded for this timer"
                    )
                value["reason"] = reason
                # True when the journal entry for this timer carried a reason, which
                # only timers created after the journal kept it can say.
                value["reason_recorded"] = bool(payload.get("reason"))
                # No claimable owner means no comparable journal entry. Counting such
                # a timer as "no reason" would offer a button that skips it.
                value["ownership"] = (
                    "matched" if timer.timer_id in event_key_by_timer else "unmatched"
                )
                return value

            payload: dict[str, object] = {
                "managed": [timer_view(timer) for timer in timers if timer.timer_id in managed_ids],
                "external": [
                    timer_view(timer) for timer in timers if timer.timer_id not in managed_ids
                ],
            }
            # A timer whose recording already exists gets the same playback links the
            # library rows carry, so both lists offer the same actions.
            payload = service.with_play_links(payload)
            encoded_bytes = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            return payload, encoded_bytes, _etag_for(encoded_bytes)

        payload, body, etag = await asyncio.to_thread(build_timers_payload)
        if service._timers_revision == revision:
            service._timers_response_cache = (revision, payload, body, etag)
        return payload, body, etag

    @app.get("/api/timers")
    async def get_timers(request: Request):
        _payload, body, etag = await _timers_snapshot()
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers={"ETag": etag})
        return Response(content=body, media_type="application/json", headers={"ETag": etag})

    async def all_timer_rows() -> list[dict[str, object]]:
        payload, _body, _etag = await _timers_snapshot()
        return list(payload["managed"]) + list(payload["external"])

    @app.get("/api/llm-context", response_class=PlainTextResponse)
    async def get_llm_context():
        """Definitions and data sources for a chat client, as Markdown."""
        return LLM_CONTEXT.read_text(encoding="utf-8")

    @app.get("/api/procedures")
    async def get_procedures():
        """The prepared procedures with their parameters and result shapes."""
        return {"procedures": procedures_module.catalogue()}



    def authorize_stream(user: User | None) -> User:
        if not auth.require_auth or user is None or user.role not in {ROLE_ADMIN, ROLE_TI} or (
            user.play_mode != "http" or user.must_change_password or auth.is_password_expired(user)
        ):
            raise HTTPException(status_code=403, detail="HTTP-Wiedergabe nicht erlaubt")
        now = datetime.now(ZoneInfo(service.config.timer.timezone)).time()
        if not within_play_window(now, user.play_window_start, user.play_window_end):
            raise HTTPException(
                status_code=403,
                detail=f"Wiedergabe nur von {user.play_window_start} bis {user.play_window_end} Uhr möglich",
            )
        return user

    def stream_file(value: str):
        library = service.last_library
        if library is None:
            raise HTTPException(status_code=409, detail="Medienbibliothek noch nicht eingelesen")
        movie = library.by_path.get(value)
        if movie is None:
            movie = next((entry for entry in service.pending_movies() if entry.path.as_posix() == value), None)
        if movie is not None:
            path = movie.path
            try:
                info = path.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_mtime == movie.modified and path.resolve() == path.absolute():
                    return path, info
            except OSError:
                pass
        raise HTTPException(status_code=404, detail="Aufnahme nicht gefunden oder geändert")

    @app.post("/api/library/stream-token")
    async def stream_token(payload: StreamTokenRequest, request: Request):
        user = authorize_stream(auth.current_user(request))
        path, info = await asyncio.to_thread(stream_file, payload.path)
        grants = service.stream_grants
        token = grants.issue(user.username, user.created_at, path, info)
        return JSONResponse(
            {"url": f"/api/library/stream/{token}", "expires_in": grants.ttl_seconds},
            headers={"Cache-Control": "no-store"},
        )

    @app.api_route("/api/library/stream/{token}", methods=["HEAD", "GET"])
    async def library_stream(token: str, request: Request):
        grants = service.stream_grants
        grant = grants.lookup(token)
        unavailable = HTTPException(status_code=404, detail="Stream nicht gefunden oder abgelaufen")
        if grant is None:
            raise unavailable
        # A player may close its initial format probe and immediately reopen
        # the URL while the first remux is still being reaped.
        if grant.active and request.method == "GET":
            try:
                await asyncio.wait_for(grant.released.wait(), timeout=grants.reconnect_seconds)
            except TimeoutError:
                raise unavailable from None
        path, info = await asyncio.to_thread(stream_file, grant.path.as_posix())
        if not os.path.samestat(info, grant.file) or info.st_mtime_ns != grant.file.st_mtime_ns or info.st_size != grant.file.st_size:
            raise unavailable
        user = authorize_stream(await asyncio.to_thread(auth.users.get, grant.username))
        if user.created_at != grant.account_created or grants.lookup(token) is not grant:
            raise unavailable
        headers = {"Cache-Control": "no-store", "Accept-Ranges": "none"}
        if request.headers.get("range", "bytes=0-") != "bytes=0-":
            raise HTTPException(status_code=416, detail="Spulen nicht unterstützt", headers=headers)
        if request.method == "HEAD":
            return Response(media_type="video/mp2t", headers=headers)
        if not grants.start(token, grant):
            raise unavailable
        try:
            stream = await service.stream_manager.response(user.username, path)
        except BaseException:
            grants.finish(token, grant, completed=True)
            raise
        return Playback(grants, token, grant, stream)

    @app.get("/api/library")
    async def get_library(
        request: Request,
        q: str = "",
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
        root: str | None = None,
        log_status: str | None = None,
        sort: str = "name",
        days: int | None = None,
        pending: bool = False,
        year_from: int | None = None,
        year_to: int | None = None,
        genre: str | None = None,
        content_genre: str | None = None,
        program_type: str | None = None,
        resolution: str | None = None,
        audio: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        min_minutes: int | None = None,
        max_minutes: int | None = None,
        min_rating: float | None = None,
        max_rating: float | None = None,
        min_mark_rating: float | None = None,
        max_mark_rating: float | None = None,
        min_tmdb_rating: float | None = None,
        max_tmdb_rating: float | None = None,
        mark_status: str | None = None,
    ):
        """Search and page the recording index the last cycle built.

        The scanned snapshot supplies names and file times. A persistent
        background index supplies sidecar and log metadata for full-library
        filtering and ordering. Until enrichment completes, metadata-filtered
        counts are partial and derived-field sorts are provisional; marks stay
        account-specific through the works copy.
        """
        user = auth.current_user(request)
        mark_user = user.username if user is not None else None
        if mark_status is not None and mark_status not in (*MOVIE_STATUSES, "not_seen"):
            raise HTTPException(status_code=400, detail="Unbekannter Status")
        # The rating is IMDb's 0-10 scale; a range outside it can only be a
        # mistake, and an inverted range would silently return nothing.
        for bound in (min_rating, max_rating):
            if bound is not None and not 0 <= bound <= 10:
                raise HTTPException(
                    status_code=400, detail="Bewertung liegt zwischen 0 und 10"
                )
        if (
            min_rating is not None
            and max_rating is not None
            and min_rating > max_rating
        ):
            raise HTTPException(
                status_code=400, detail="Bewertung von ist größer als bis"
            )
        # The account's own rating is 1-5 stars; the BEWERTUNG column shows it.
        for bound in (min_mark_rating, max_mark_rating):
            if bound is not None and not 1 <= bound <= 5:
                raise HTTPException(
                    status_code=400, detail="Eigene Bewertung liegt zwischen 1 und 5"
                )
        if (
            min_mark_rating is not None
            and max_mark_rating is not None
            and min_mark_rating > max_mark_rating
        ):
            raise HTTPException(
                status_code=400, detail="Eigene Bewertung von ist größer als bis"
            )
        for bound in (min_tmdb_rating, max_tmdb_rating):
            if bound is not None and not 0 <= bound <= 10:
                raise HTTPException(
                    status_code=400, detail="TMDB-Bewertung liegt zwischen 0 und 10"
                )
        if (
            min_tmdb_rating is not None
            and max_tmdb_rating is not None
            and min_tmdb_rating > max_tmdb_rating
        ):
            raise HTTPException(
                status_code=400, detail="TMDB-Bewertung von ist größer als bis"
            )
        library = service.last_library
        movies = library.movies if library is not None else ()
        mark_filters = await asyncio.to_thread(
            _library_mark_filters, service, movies, mark_user, mark_status, min_mark_rating, max_mark_rating
        )
        metadata_worker = service.library_metadata_worker
        indexed_count, indexed_total = metadata_worker.progress
        metadata_complete = metadata_worker.complete
        metadata_filter = bool(
            kind
            or genre
            or program_type
            or log_status
            or from_date
            or to_date
            or resolution
            or audio
        ) or any(
            value is not None
            for value in (
                year_from,
                year_to,
                min_minutes,
                max_minutes,
                min_tmdb_rating,
                max_tmdb_rating,
            )
        )
        metadata_sort = sort in {
            "genre",
            "genre-desc",
            "program_type",
            "program_type-desc",
            "log",
            "log-desc",
            "duration",
            "duration-asc",
            "length",
            "length-desc",
            "resolution",
            "resolution-desc",
            "audio",
            "audio-desc",
            "errors",
            "errors-desc",
            "imdb",
            "imdb-desc",
            "recorded",
            "recorded-desc",
            "year",
            "year-desc",
        }
        sort_limited = metadata_sort and not metadata_complete
        sort_applied = not sort_limited
        sort_cap = indexed_count if sort_limited else 0

        # All matching, sorting and paging use the same persistent metadata view.
        # The lock keeps a batch from changing the map while this worker thread
        # reads it; sidecar parsing itself never runs in this request.
        def search(scoped_limit: int, scoped_offset: int, order: str) -> dict[str, object]:
            with metadata_worker.lock:
                return procedures_module.library_search(
                    movies,
                    query=q,
                    kind=kind,
                    limit=scoped_limit,
                    offset=scoped_offset,
                    root=root,
                    log_status=log_status,
                    sort=order,
                    roots=service.config.media.search_paths,
                    days=days,
                    year_from=year_from,
                    year_to=year_to,
                    episode_patterns=service.config.series.episode_patterns,
                    **mark_filters,
                    indexed_metadata=metadata_worker.rows,
                    genre_filter=genre,
                    content_genre=content_genre,
                    program_type=program_type,
                    resolution_filter=resolution,
                    audio_filter=audio,
                    from_date=from_date,
                    to_date=to_date,
                    min_minutes=min_minutes,
                    max_minutes=max_minutes,
                    ratings=service.works.imdb_ratings(),
                    series_ratings=service.series_ratings.all(),
                    min_rating=min_rating,
                    max_rating=max_rating,
                    min_tmdb_rating=min_tmdb_rating,
                    max_tmdb_rating=max_tmdb_rating,
                )

        result = await asyncio.to_thread(search, limit, offset, sort)
        result["sort"] = sort
        result["sort_applied"] = sort_applied
        result["sort_limited"] = sort_limited
        result["sort_cap"] = sort_cap
        result["metadata_index"] = {
            "processed": indexed_count,
            "total": indexed_total,
            "complete": metadata_complete,
            "running": metadata_worker.running,
            "pending": metadata_worker.pending,
        }
        result["total_exact"] = not (metadata_filter and not metadata_complete)
        result = service.with_play_links(result)
        result = await asyncio.to_thread(
            service.with_quality, result, mark_user, read_metadata=False
        )
        result["freshness"] = service.freshness()
        # A search can only find what the last scan covered. The response names the
        # roots that were not part of it, so an empty result does not read as
        # "this recording does not exist".
        scanned = set(service.last_scanned_roots)
        result["missing_roots"] = [
            root for root in service.config.media.search_paths if root not in scanned
        ]
        # The caller should not have to keep the configuration to say "2 of 4".
        result["roots_configured"] = len(service.config.media.search_paths)
        result["scanned_at"] = (
            service.last_library_scanned_at.isoformat()
            if service.last_library_scanned_at
            else None
        )
        if pending or (not result.get("recordings") and not result.get("total")):
            # 400 files over the share: the pool list is built in a thread, the
            # request waits once per cache window.
            pending_movies = await asyncio.to_thread(service.pending_movies)
            series_context = (
                (*movies, *pending_movies) if "series:" in q.casefold() else None
            )
            pending_view_filter = bool(
                from_date
                or to_date
                or resolution
                or audio
                or program_type
                or min_minutes is not None
                or max_minutes is not None
            )
            pending_result = await asyncio.to_thread(
                procedures_module.library_search,
                pending_movies,
                query=q,
                kind=kind,
                genre_filter=genre,
                content_genre=content_genre,
                program_type=program_type,
                limit=500 if pending_view_filter else limit,
                offset=0 if pending_view_filter else offset,
                root=root,
                log_status=log_status,
                sort=sort,
                roots=service.config.media.pending_paths,
                days=days,
                year_from=year_from,
                year_to=year_to,
                episode_patterns=service.config.series.episode_patterns,
                series_context=series_context,
            )
            if pending_result.get("recordings"):
                def enrich_pending_rows() -> list[dict[str, object]]:
                    pending_rows = service.with_play_links(
                        service.with_quality(
                            {"recordings": pending_result["recordings"]}, mark_user
                        )
                    )["recordings"]
                    pending_by_path = {movie.path.as_posix(): movie for movie in pending_movies}
                    for row in pending_rows:
                        if not isinstance(row, dict):
                            continue
                        row["pending"] = True
                        candidate = pending_by_path.get(str(row.get("path") or ""))
                        if candidate is not None:
                            facts = service.log_facts(candidate.path)
                            row["audio"] = (
                                None
                                if facts is None or facts.multichannel is None
                                else ("5.1" if facts.multichannel else "2.0")
                            )
                        current_recorded_at = row.get("recorded_at")
                        if candidate is not None and (
                            not current_recorded_at
                            or (
                                isinstance(current_recorded_at, str)
                                and len(current_recorded_at) == 10
                            )
                        ):
                            recorded_at = sidecar_recorded_at(candidate.path) or log_recorded_at(
                                candidate.path
                            )
                            if recorded_at:
                                row["recorded_at"] = recorded_at
                        matches: dict[str, MovieFile] = {}
                        if candidate is not None and library is not None:
                            # The pending row uses the same Avior output-name keys as
                            # the timer planner. Apply the same release-year handling:
                            # a different-year bare name is not this film, and Avior
                            # may have stored the matching copy with a year suffix.
                            keys = {
                                normalize_title(key)
                                for key in (candidate.canonical_key, *candidate.aliases)
                                if key
                            }
                            bare_matches: dict[str, MovieFile] = {}
                            for key in keys:
                                for movie in library.by_name_key.get(key, ()):
                                    bare_matches[movie.path.as_posix()] = movie
                            if candidate.year is None:
                                name_matches = bare_matches
                            else:
                                name_matches = {
                                    path: movie
                                    for path, movie in bare_matches.items()
                                    if movie_year(movie) in (None, candidate.year)
                                }
                                if not name_matches:
                                    for key in keys:
                                        for movie in library.by_name_key.get(
                                            f"{key}{candidate.year}", ()
                                        ):
                                            if movie_year(movie) in (None, candidate.year):
                                                name_matches[movie.path.as_posix()] = movie
                            for path, movie in name_matches.items():
                                if movie.path.suffix.casefold() == ".mkv":
                                    matches[path] = movie
                        row["library_matches"] = sorted(matches)
                        if row.get("content_genres") in (None, [], ()):
                            row["content_genres"] = _pending_content_genres(
                                matches, service.library_metadata_worker.rows
                            )
                    if pending_view_filter:
                        filtered_pending = _apply_library_view_filters(
                            {"recordings": pending_rows},
                            genre=None,
                            from_date=from_date,
                            to_date=to_date,
                            min_minutes=min_minutes,
                            max_minutes=max_minutes,
                            resolution=resolution,
                            audio=audio,
                            limit=limit,
                            offset=offset,
                        )
                        pending_rows = [
                            row
                            for row in filtered_pending["recordings"]
                            if isinstance(row, dict)
                        ]
                    return pending_rows

                result["pending"] = await asyncio.to_thread(enrich_pending_rows)
        # The genre filter must offer the whole index, not the rows of this page.
        result["genres"] = service.library_metadata.genres()
        result["content_genres"] = service.library_metadata.content_genres()
        result["content_genre_options"] = genre_options()
        result["program_types_options"] = list(mediathek_taxonomy.TYPES)
        result["resolutions"] = service.library_metadata.resolutions()
        result["audios"] = service.library_metadata.audios()
        result["years"] = service.library_metadata.years()
        return result

    @app.get("/api/library/metadata-progress")
    async def get_library_metadata_progress():
        """Live background-index progress without running a library search."""
        worker = service.library_metadata_worker
        processed, total = worker.progress
        warm_processed, warm_total = worker.warm_progress
        return {
            "processed": processed,
            "total": total,
            "complete": worker.complete,
            "running": worker.running,
            "pending": worker.pending,
            "warm_processed": warm_processed,
            "warm_total": warm_total,
            "sidecar_cache_warmed": sidecar_cache_warmed(),
        }

    @app.get("/api/library/series")
    async def get_library_series(
        request: Request,
        genre: str | None = None,
        content_genre: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        mark_status: str | None = None,
        from_date: str | None = None,
        to_date: str | None = None,
        min_episodes: int | None = None,
        max_episodes: int | None = None,
        min_seasons: int | None = None,
        max_seasons: int | None = None,
        imdb_rating_from: float | None = None,
        imdb_rating_to: float | None = None,
        user_rating_from: float | None = None,
        user_rating_to: float | None = None,
        q: str | None = None,
        sort: str = "name",
        limit: int = 100,
        offset: int = 0,
    ):
        """Catalog recorded series from the last indexed library snapshot."""
        user = auth.current_user(request)
        mark_user = user.username if user is not None else None
        if mark_status is not None and mark_status not in (*MOVIE_STATUSES, "not_seen"):
            raise HTTPException(status_code=400, detail="Unbekannter Status")
        if mark_user is None or mark_status is None:
            mark_status_ids = None
        elif mark_status == "neu":
            if service.config.media.new_window_days <= 0:
                # media.new_window_days=0 disables the state: nothing is new.
                mark_status_ids = frozenset()
            else:
                classified = frozenset(
                    service.media_marks.ids_with_any_status(mark_user)
                )
                mark_status_ids = frozenset(service.works.all_ids()) - classified
        elif mark_status == "not_seen":
            mark_status_ids = None
        else:
            mark_status_ids = frozenset(
                service.media_marks.status_ids(mark_user, mark_status)
            )

        metadata_worker = service.library_metadata_worker
        indexed_count, indexed_total = metadata_worker.progress
        metadata_complete = metadata_worker.complete
        metadata_filter = bool(genre or from_date or to_date) or any(
            value is not None for value in (year_from, year_to)
        )

        def catalog() -> dict[str, object]:
            base = service.series_catalog_base()
            if base is None:
                base = procedures_module.series_catalog_base(
                    (), service.config.series.episode_patterns, {}
                )
            tmdb_of = None
            tmdb_by_path: dict[str, int] = {}
            if mark_status_ids is not None or mark_user is not None:
                try:
                    tmdb_by_path = {
                        str(path): int(row["tmdb_id"])
                        for path, row in service.works.path_ratings().items()
                    }
                    tmdb_of = tmdb_by_path.get
                except Exception:  # noqa: BLE001 - listing must survive a DB hiccup
                    logging.getLogger(__name__).exception(
                        "works path ratings failed; listing without TMDB mapping"
                    )
                    tmdb_by_path = {}
                    tmdb_of = None
            series_statuses: dict[str, str | None] | None = None
            series_user_ratings: dict[str, float | None] | None = None
            status_by_path: dict[str, str | None] = {}
            if mark_user is not None:
                try:
                    status_by_path, series_statuses, series_user_ratings = (
                        _series_status_maps(service, mark_user, base, tmdb_by_path)
                    )
                except Exception:  # noqa: BLE001 - listing must survive a bad sidecar/DB row
                    logging.getLogger(__name__).exception(
                        "series status derivation failed; listing without statuses"
                    )
                    status_by_path, series_statuses = {}, None
                    if mark_status or user_rating_from is not None or user_rating_to is not None:
                        raise HTTPException(status_code=503, detail="Persönliche Markierungen nicht verfügbar")
            return procedures_module.filter_series_catalog(
                base,
                mark_status_ids=mark_status_ids,
                tmdb_of=tmdb_of,
                genre_filter=genre,
                content_genre=content_genre,
                name_filter=q,
                year_from=year_from,
                year_to=year_to,
                from_date=from_date,
                to_date=to_date,
                min_episodes=min_episodes,
                max_episodes=max_episodes,
                min_seasons=min_seasons,
                max_seasons=max_seasons,
                sort=sort,
                limit=limit,
                offset=offset,
                series_ratings=service.series_ratings.all(),
                series_statuses=series_statuses,
                mark_status=mark_status,
                status_of_path=status_by_path.get if status_by_path else None,
                imdb_rating_from=imdb_rating_from,
                imdb_rating_to=imdb_rating_to,
                user_rating_from=user_rating_from,
                user_rating_to=user_rating_to,
                user_ratings=series_user_ratings,
            )

        result = await asyncio.to_thread(catalog)
        result["content_genres"] = service.library_metadata.content_genres()
        result["content_genre_options"] = genre_options()
        result["metadata_index"] = {
            "processed": indexed_count,
            "total": indexed_total,
            "complete": metadata_complete,
            "running": metadata_worker.running,
            "pending": metadata_worker.pending,
        }
        result["total_exact"] = not (metadata_filter and not metadata_complete)
        return result

    def require_library_admin(request: Request) -> User:
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if user.role != ROLE_ADMIN:
            raise HTTPException(status_code=403, detail="Admin-Berechtigung erforderlich")
        return user

    def media_tv_root() -> Path:
        configured = {Path(value).as_posix().rstrip("/") for value in service.config.media.search_paths}
        if "/media/tv" not in configured:
            raise HTTPException(status_code=409, detail="/media/tv ist nicht als Medienwurzel konfiguriert")
        return MEDIA_TV_ROOT

    async def rescan_after_move(root: Path) -> None:
        """Refresh the index after a move without holding the request open.

        The move itself is already durable when this runs; the walk over
        /media/tv can take minutes on a cold directory cache and must not
        keep the dialog spinning. The scan lock serialises this with any
        other rescan, and a failure is logged instead of vanishing.
        """
        try:
            await service.rescan_library([str(root)])
        except Exception as exc:  # noqa: BLE001 - background task has no caller to raise to
            service.log.record(
                "error",
                "library",
                f"Rescan after move failed: {exc}",
                key=f"move-rescan:{root}:{exc}",
                link="/?goto=library",
            )

    @app.get("/api/library/move-targets")
    async def get_library_move_targets(request: Request):
        require_library_admin(request)
        root = media_tv_root()
        return {"directories": await asyncio.to_thread(list_directories, root)}

    @app.post("/api/library/move")
    async def post_library_move(payload: LibraryMoveRequest, request: Request):
        require_library_admin(request)
        if not payload.sources:
            raise HTTPException(status_code=422, detail="Mindestens eine Quelle ist erforderlich")
        root = media_tv_root()
        library = service.last_library
        if library is None:
            raise HTTPException(status_code=409, detail="Die Medienbibliothek wurde noch nicht eingelesen")
        known = {movie.path.resolve(): movie.path for movie in library.movies}
        sources: list[Path] = []
        source_keys: set[Path] = set()
        for value in payload.sources:
            try:
                key = Path(value).resolve(strict=True)
            except OSError:
                key = None
            path = known.get(key) if key is not None else None
            if path is None:
                raise HTTPException(status_code=404, detail=f"Aufnahme ist nicht im Index: {value}")
            sources.append(path)
            source_keys.add(key)
        if payload.series:
            if payload.series_name:
                patterns = service.config.series.episode_patterns
                wanted = series_key(payload.series_name.strip(), patterns)
                # The same split the catalog uses: the sidecar's series name
                # wins over the file head, so a two-part film and a cleaned
                # label resolve to the same set of recordings.
                worker = service.library_metadata_worker
                with worker.lock:
                    metadata_rows = dict(worker.rows)
                known_keys = procedures_module._recognized_series_keys(
                    tuple(library.movies), patterns, metadata_rows
                )
                complete_series = [
                    movie.path
                    for movie in library.movies
                    if procedures_module._series_parts_for_movie(
                        movie, patterns, known_keys, metadata_rows
                    )[0]
                    == wanted
                ]
                if not complete_series:
                    raise HTTPException(status_code=404, detail=f"Keine indizierten Episoden für Serie: {payload.series_name}")
                sources = complete_series
                source_keys = {path.resolve() for path in complete_series}
            try:
                common = Path(os.path.commonpath([str(path.parent) for path in sources]))
                common.resolve().relative_to(root.resolve())
            except (OSError, ValueError):
                common = root
            genre_root = common
            while genre_root != root and genre_root.parent != root:
                genre_root = genre_root.parent
            if genre_root.parent == root:
                candidate = common
                while candidate.parent != genre_root and candidate.parent != root:
                    candidate = candidate.parent
                if candidate.parent == genre_root:
                    indexed = {
                        movie.path.resolve()
                        for movie in library.movies
                        if candidate.resolve() in movie.path.resolve().parents
                    }
                    if indexed and indexed.issubset(source_keys):
                        sources = [candidate]
        result = await asyncio.to_thread(
            move_recordings, sources, Path(payload.target_directory), root=root
        )
        if result.moved:
            save_last_move(service.state_dir / "last-media-move.json", result)
            asyncio.create_task(rescan_after_move(root))
        return {"moved": list(result.moved), "skipped": list(result.skipped), "errors": list(result.errors)}

    @app.get("/api/library/move-undo")
    async def get_library_move_undo(request: Request):
        require_library_admin(request)
        path = service.state_dir / "last-media-move.json"
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            moves = manifest.get("moves", []) if isinstance(manifest, dict) else []
        except (OSError, ValueError, TypeError):
            moves = []
        return {"available": bool(moves), "count": len(moves)}

    @app.post("/api/library/move-undo")
    async def post_library_move_undo(request: Request):
        require_library_admin(request)
        root = media_tv_root()
        result = await asyncio.to_thread(
            undo_last_move, service.state_dir / "last-media-move.json", root=root
        )
        if result.errors:
            raise HTTPException(status_code=409, detail=result.errors[0]["error"])
        if result.moved:
            asyncio.create_task(rescan_after_move(root))
        return {"undone": list(result.moved)}

    @app.post("/api/library/rescan")
    async def post_library_rescan(payload: LibraryRescanRequest | None = None):
        """Rescan the media roots and answer from the fresh index."""
        roots = payload.roots if payload is not None else None
        return await service.rescan_library(roots)

    @app.post("/api/library/series/rating")
    async def post_library_series_rating(payload: SeriesRatingRequest, request: Request):
        """Fetch and cache the IMDb rating of one selected series.

        Deliberately one series per click: the catalog holds thousands of
        series, and a general fill would hammer IMDb for values nobody asked
        for. The cached row then rides along on every series listing.
        """
        require_library_admin(request)
        key = payload.key.strip()
        name = payload.name.strip()
        query_name = (payload.query_name or "").strip() or None
        imdb_id = (payload.imdb_id or "").strip() or None
        if not key or not name:
            raise HTTPException(status_code=422, detail="key and name are required")
        if imdb_id is not None and re.fullmatch(r"tt\d+", imdb_id) is None:
            raise HTTPException(status_code=422, detail="imdb_id must be a tt id")
        def fetch_rating():
            if query_name or imdb_id:
                return service.series_ratings.fetch_and_store(key, name, query_name, imdb_id)
            base = service.series_catalog_base()
            members = base.members.get(key, ()) if base else ()
            episodes = tuple(record.episode for record in members if record.episode)
            with series_catalog_module.rating_lookup_run(episode_titles={key: episodes}):
                return service.series_ratings.fetch_and_store(key, name)

        result = await asyncio.to_thread(fetch_rating)
        if result is None:
            raise HTTPException(
                status_code=404,
                detail="Keine IMDb-Bewertung für diese Serie gefunden",
            )
        return {
            "key": key,
            "name": name,
            "imdb_rating": result.get("imdb_rating"),
            "imdb_votes": result.get("imdb_votes"),
            "imdb_id": result.get("imdb_id"),
            "source_url": result.get("source_url"),
        }

    @app.post("/api/library/series/ratings/prefill")
    async def post_library_series_ratings_prefill(request: Request):
        """Start (once) the background IMDb rating prefill for larger series
        under SerienHD/KrimiHD. Already-cached series are skipped; progress
        is polled from ``GET …/ratings/prefill``."""
        require_library_admin(request)
        if service.series_rating_prefill.get("running"):
            return dict(service.series_rating_prefill)
        base = service.series_catalog_base()
        if base is None:
            raise HTTPException(status_code=409, detail="library has not been scanned yet")
        service.series_rating_prefill.update(
            running=True, phase="direct", total=0, done=0, found=0, failed=0,
            current=None, started_at=time.time(), finished_at=None, error=None,
        )
        threading.Thread(
            target=_run_series_rating_prefill,
            args=(service, _prefill_rating_candidates(base), _chat_endpoints(), base),
            daemon=True,
        ).start()
        return dict(service.series_rating_prefill)

    @app.get("/api/library/series/ratings/prefill")
    async def get_library_series_ratings_prefill(request: Request):
        require_library_admin(request)
        return dict(service.series_rating_prefill)

    @app.post("/api/library/series/guides/prefill")
    async def post_library_series_guides_prefill(request: Request):
        """Start (once) the background episode-guide prefill for all series."""
        require_library_admin(request)
        if service.series_guide_prefill.get("running"):
            return dict(service.series_guide_prefill)
        base = service.series_catalog_base()
        if base is None:
            raise HTTPException(status_code=409, detail="library has not been scanned yet")
        candidates = [
            (str(row["key"]), str(row["name"]))
            for row in base.rows
            if row.get("key") and row.get("name")
        ]
        service.series_guide_prefill.update(
            running=True,
            total=0,
            done=0,
            found=0,
            failed=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
        )
        threading.Thread(
            target=_run_series_guide_prefill,
            args=(service, candidates),
            daemon=True,
        ).start()
        return dict(service.series_guide_prefill)

    @app.get("/api/library/series/guides/prefill")
    async def get_library_series_guides_prefill(request: Request):
        require_library_admin(request)
        return dict(service.series_guide_prefill)

    @app.post("/api/library/series/guide-refresh")
    async def post_library_series_guide_refresh(
        payload: SeriesGuideRefreshRequest, request: Request
    ):
        """Force a fresh episode-guide fetch for one series."""
        require_library_admin(request)
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=422, detail="name is required")
        patterns = service.config.series.episode_patterns
        key = series_key(name, patterns)
        if not key:
            raise HTTPException(status_code=422, detail="the name has no usable identity")
        if service.series_catalog.is_pending(key):
            return {"refreshed": False, "pending": True, "series": name, "key": key}
        refreshed = await asyncio.to_thread(
            service.series_catalog.ensure, key, name, force=True
        )
        if not refreshed:
            raise HTTPException(
                status_code=502, detail="Keine Episodenübersicht gefunden"
            )
        return {"refreshed": True, "pending": False, "series": name, "key": key}

    @app.get("/api/library/scrape-discrepancies")
    async def get_library_scrape_discrepancies(
        request: Request,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        sort: str = Query("path"),
        order: str = Query("asc"),
        root: str | None = Query(None),
        filters: str | None = Query(None),
    ):
        """NFO/TXT year (> 2) or NFO/video runtime (> 15 min) conflicts."""
        require_library_admin(request)
        parsed_filters: dict[str, str] = {}
        if filters:
            try:
                raw = json.loads(filters)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="filters must be JSON") from exc
            if isinstance(raw, dict):
                parsed_filters = {
                    str(key): str(value)
                    for key, value in raw.items()
                    if value is not None and str(value).strip()
                }
        result = service.library_metadata.scrape_discrepancies(
            limit=limit,
            offset=offset,
            sort=sort,
            order=order,
            root=root,
            filters=parsed_filters,
        )
        for row in result["rows"]:
            links = service.config.playback.urls_for(str(row["path"]))
            if links:
                row["play"] = links
        return result

    @app.post("/api/library/scrape-discrepancies/rescrape")
    async def post_library_scrape_discrepancies_rescrape(
        payload: ScrapeDiscrepancyActionRequest, request: Request
    ):
        """Rescrape the selected recordings' .nfo files in the background."""
        require_library_admin(request)
        paths = _known_library_paths(service, payload.paths)
        if not paths:
            raise HTTPException(status_code=422, detail="Keine Aufnahmen ausgewählt")
        if service.scrape_rescrape_job.get("running") or service.scrape_add_rating_job.get("running"):
            raise HTTPException(status_code=409, detail="Ein Rescrape-Job läuft bereits")
        service.scrape_rescrape_job.update(
            running=True,
            total=len(paths),
            done=0,
            ok=0,
            failed=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
            results=[],
        )
        threading.Thread(
            target=_run_scrape_rescrape,
            args=(service, [path.as_posix() for path in paths]),
            daemon=True,
        ).start()
        return dict(service.scrape_rescrape_job)

    @app.get("/api/library/scrape-discrepancies/rescrape")
    async def get_library_scrape_discrepancies_rescrape(request: Request):
        require_library_admin(request)
        return dict(service.scrape_rescrape_job)

    @app.post("/api/library/scrape-discrepancies/add-rating")
    async def post_library_scrape_discrepancies_add_rating(
        payload: ScrapeAddRatingRequest, request: Request
    ):
        """Run add_rating for the selected recordings' existing .nfo files."""
        require_library_admin(request)
        paths = _known_library_paths(service, payload.paths)
        if not paths:
            raise HTTPException(status_code=422, detail="Keine Aufnahmen ausgewählt")
        if service.scrape_rescrape_job.get("running") or service.scrape_add_rating_job.get("running"):
            raise HTTPException(status_code=409, detail="Ein Scrape-/Rating-Job läuft bereits")
        service.scrape_add_rating_job.update(
            running=True,
            total=len(paths),
            done=0,
            ok=0,
            failed=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
            results=[],
        )
        threading.Thread(
            target=_run_scrape_add_rating,
            args=(service, [path.as_posix() for path in paths], float(payload.low_score_threshold)),
            daemon=True,
        ).start()
        return dict(service.scrape_add_rating_job)

    @app.get("/api/library/scrape-discrepancies/add-rating")
    async def get_library_scrape_discrepancies_add_rating(request: Request):
        require_library_admin(request)
        return dict(service.scrape_add_rating_job)

    @app.post("/api/library/scrape-discrepancies/delete-nfo")
    async def post_library_scrape_discrepancies_delete_nfo(
        payload: ScrapeDiscrepancyActionRequest, request: Request
    ):
        """Delete the .nfo files of the selected recordings after confirmation."""
        require_library_admin(request)
        if not payload.confirm:
            raise HTTPException(status_code=422, detail="Bestätigung erforderlich")
        paths = _known_library_paths(service, payload.paths)
        if not paths:
            raise HTTPException(status_code=422, detail="Keine Aufnahmen ausgewählt")
        return await asyncio.to_thread(
            _delete_nfo_files,
            service,
            [path.as_posix() for path in paths],
            media_tv_root(),
        )

    @app.post("/api/library/scrape-discrepancies/mark-ok")
    async def post_library_scrape_discrepancies_mark_ok(
        payload: ScrapeDiscrepancyActionRequest, request: Request
    ):
        """Write `nfo file ok` into the selected recordings' NFOs."""
        require_library_admin(request)
        paths = _known_library_paths(service, payload.paths)
        if not paths:
            raise HTTPException(status_code=422, detail="Keine Aufnahmen ausgewählt")
        return await asyncio.to_thread(
            _mark_nfo_ok_files,
            service,
            [path.as_posix() for path in paths],
        )

    @app.post("/api/library/scrape-discrepancies/recommend")
    async def post_library_scrape_discrepancies_recommend(request: Request):
        """Start the Decisions API recommendation job for checked NFOs."""
        require_library_admin(request)
        if service.scrape_recommendation_job.get("running"):
            return dict(service.scrape_recommendation_job)
        endpoints = [
            endpoint for endpoint in _decision_endpoints()
            if _configured_decision_endpoint(endpoint) is not None
        ]
        if not endpoints:
            raise HTTPException(status_code=503, detail="NFO-Empfehlungen benötigen einen Decisions-Endpunkt")
        service.scrape_recommendation_job.update(
            running=True,
            total=0,
            done=0,
            found=0,
            failed=0,
            unknown=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
        )
        threading.Thread(
            target=_run_scrape_recommendations,
            args=(service, endpoints),
            daemon=True,
        ).start()
        return dict(service.scrape_recommendation_job)

    @app.get("/api/library/scrape-discrepancies/recommend")
    async def get_library_scrape_discrepancies_recommend(request: Request):
        require_library_admin(request)
        return dict(service.scrape_recommendation_job)

    @app.post("/api/library/genres/prefill")
    async def post_library_genres_prefill(request: Request):
        """Fill genres from film DB, TMDB, siblings and EPG in the background."""
        require_library_admin(request)
        if service.genre_prefill.get("running"):
            return dict(service.genre_prefill)
        if service.last_library is None:
            raise HTTPException(status_code=409, detail="library has not been scanned yet")
        service.genre_prefill.update(
            running=True,
            total=0,
            done=0,
            found=0,
            failed=0,
            current=None,
            started_at=time.time(),
            finished_at=None,
            error=None,
        )
        threading.Thread(
            target=_run_genre_prefill,
            args=(service, None, _decision_endpoints()),
            daemon=True,
        ).start()
        return dict(service.genre_prefill)

    @app.get("/api/library/genres/prefill")
    async def get_library_genres_prefill(request: Request):
        require_library_admin(request)
        return dict(service.genre_prefill)

    @app.get("/api/library/series/rating-suggestions")
    async def get_library_series_rating_suggestions(request: Request, name: str):
        """Title candidates for the manual IMDb rating lookup.

        Deterministic candidates (IMDb find, TVMaze) for the series name and
        its variants, plus original/alternate titles from the chat model when
        one is configured. Suggestions only — nothing is fetched for the
        series until the operator picks one (or types a name).
        """
        require_library_admin(request)
        clean_name = name.strip()
        if not clean_name:
            raise HTTPException(status_code=422, detail="name is required")
        endpoints = _chat_endpoints()
        llm_titles: list[str] = []
        if endpoints:
            try:
                llm_titles = await _llm_suggested_titles(endpoints, clean_name)
            except Exception:  # noqa: BLE001 - deterministic candidates still answer
                llm_titles = []
        suggestions = await asyncio.to_thread(
            series_catalog_module.rating_title_suggestions,
            clean_name,
            service.series_catalog.timeout,
            llm_titles,
        )
        return {
            "name": clean_name,
            "suggestions": suggestions,
            "llm_available": bool(endpoints),
            "llm_titles": llm_titles,
        }

    @app.get("/api/library/marks")
    async def get_library_marks(request: Request):
        """The marks of the signed-in account: seen and still to watch."""
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        return {"marks": service.media_marks.all(user.username)}

    @app.post("/api/library/marks")
    async def post_library_mark(payload: MarkRequest, request: Request):
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if not payload.path.strip():
            raise HTTPException(status_code=422, detail="path is required")
        candidates = service.mark_keys(payload.path)
        if not candidates:
            raise HTTPException(status_code=422, detail="path has no usable identity")
        work_key = service.media_marks.resolve(user.username, candidates)
        marks = service.media_marks.set(
            user.username,
            work_key,
            candidates,
            watched=payload.watched,
            wanted=payload.wanted,
        )
        return {"key": work_key, **marks}

    @app.get("/api/library/marks/detail")
    async def get_library_mark_detail(path: str, request: Request):
        """Rating, watch status and note of one recording, for the editor."""
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        candidates = service.mark_keys(path)
        if not candidates:
            raise HTTPException(status_code=422, detail="path has no usable identity")
        work_key = service.media_marks.resolve(user.username, candidates)
        service.media_marks.bind(user.username, work_key, candidates)
        return {"key": work_key, **service.media_marks.detail(user.username, work_key)}

    @app.post("/api/library/marks/detail")
    async def post_library_mark_detail(payload: LibraryMarkEditRequest, request: Request):
        """Write all three fields; an empty value clears it."""
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if not payload.path.strip():
            raise HTTPException(status_code=422, detail="path is required")
        if payload.rating is not None and not 1 <= payload.rating <= 5:
            raise HTTPException(
                status_code=400, detail="Die Bewertung liegt zwischen 1 und 5 Sternen"
            )
        # "neu" is a state the collection computes from a work's arrival; an
        # account states one of the three decisions instead.
        if payload.status is not None and payload.status not in SETTABLE_STATUSES:
            raise HTTPException(status_code=400, detail="Unbekannter Status")
        if payload.status_at:
            try:
                datetime.strptime(payload.status_at, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="Das Statusdatum ist kein gültiges Datum"
                ) from exc
        candidates = service.mark_keys(payload.path)
        if not candidates:
            raise HTTPException(status_code=422, detail="path has no usable identity")
        work_key = service.media_marks.resolve(user.username, candidates)
        service.media_marks.edit(
            user.username,
            work_key,
            {
                "rating": payload.rating,
                "status": payload.status,
                "status_at": payload.status_at,
                "note": (payload.note or "").strip() or None,
            },
        )
        return {"key": work_key, **service.media_marks.detail(user.username, work_key)}

    @app.post("/api/library/marks/scope")
    async def post_library_mark_scope(payload: LibraryMarkScopeRequest, request: Request):
        """Mark every episode of a series or of one season at once.

        A mark belongs to a work, so one series mark is a write over the current
        episodes, never an inherited default: an episode recorded later stays
        unmarked (usually "new") until the account says otherwise.
        """
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if payload.scope not in {"series", "season"} or not payload.series.strip():
            raise HTTPException(status_code=422, detail="scope and series are required")
        if payload.scope == "season" and payload.season is None:
            raise HTTPException(status_code=422, detail="season is required for a season scope")
        if payload.rating is not None and not 1 <= payload.rating <= 5:
            raise HTTPException(
                status_code=400, detail="Die Bewertung liegt zwischen 1 und 5 Sternen"
            )
        if payload.status is not None and payload.status not in SETTABLE_STATUSES:
            raise HTTPException(status_code=400, detail="Unbekannter Status")
        if payload.status_at:
            try:
                datetime.strptime(payload.status_at, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="Das Statusdatum ist kein gültiges Datum"
                ) from exc
        library = service.last_library
        if library is None:
            raise HTTPException(
                status_code=409, detail="Die Medienbibliothek wurde noch nicht eingelesen"
            )
        today = datetime.now(ZoneInfo(service.config.timer.timezone)).date()
        episode_detail = await asyncio.to_thread(
            procedures_module.series_episodes,
            payload.series,
            decisions=[],
            timer_rows=[],
            library=library.movies,
            patterns=service.config.series.episode_patterns,
            today=today,
        )
        episodes = [
            row
            for row in (episode_detail.get("library") or [])
            if isinstance(row, dict) and row.get("path")
        ]
        if payload.scope == "season":
            episodes = [row for row in episodes if row.get("season") == payload.season]
        if not episodes:
            raise HTTPException(status_code=404, detail="Keine Folge für diesen Bereich gefunden")
        fields = {"rating": payload.rating, "status": payload.status, "status_at": payload.status_at}

        def apply_scope() -> int:
            updated = 0
            for row in episodes:
                candidates = service.mark_keys(str(row["path"]))
                if not candidates:
                    continue
                work_key = service.media_marks.resolve(user.username, candidates)
                service.media_marks.edit(user.username, work_key, fields)
                updated += 1
            return updated

        updated = await asyncio.to_thread(apply_scope)
        return {"updated": updated, "episodes": len(episodes)}

    @app.get("/api/library/sidecars")
    async def get_library_sidecars(path: str):
        """Which text files sit beside one recording."""
        recording = service.known_recording(path) or service.pool_recording(path)
        if recording is None:
            raise HTTPException(status_code=404, detail=f"unknown recording: {path}")
        return {"path": path, "kinds": sidecar_kinds(recording)}

    @app.get("/api/library/sidecar", response_class=PlainTextResponse)
    async def get_library_sidecar(path: str, kind: str):
        """The text of one sidecar: log, DVBMS info, scraper NFO, plot."""
        recording = service.known_recording(path) or service.pool_recording(path)
        if recording is None:
            raise HTTPException(status_code=404, detail=f"unknown recording: {path}")
        if kind not in sidecar_kinds(recording):
            raise HTTPException(
                status_code=404, detail=f"no {kind} beside this recording"
            )
        try:
            return await asyncio.to_thread(read_sidecar, recording, kind)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/maintenance/pools")
    async def get_maintenance_pools():
        """Every configured housekeeping task with its current finding."""
        def build_pools() -> dict[str, object]:
            tasks = []

            for pool in service.config.maintenance.recording_pools:
                scan = service.pool_scan(pool.source)
                if scan is None:
                    tasks.append(
                        {
                            "kind": "duplicate",
                            "configured": pool.configured,
                            "ready": False,
                            "source": pool.source,
                            "archive": pool.archive_path,
                            "reason": (
                                "maintenance.recording_pools is not configured"
                                if not pool.configured
                                else "the library index has not been built yet - run a cycle first"
                            ),
                            "duplicates": [],
                            "unique": [],
                            "errors": [],
                        }
                    )
                    continue
                tasks.append(
                    {
                        "kind": "duplicate",
                        "configured": True,
                        "ready": True,
                        "source": pool.source,
                        "archive": pool.archive_path,
                        "move_target": pool.move_target,
                        "scanned_at": scan.scanned_at.isoformat() if scan.scanned_at else None,
                        "recordings": len(scan.recordings),
                        **service.pool_report(scan),
                    }
                )

            for pool in service.config.maintenance.short_pools:
                scan = service.short_scan(pool)
                tasks.append(
                    {
                        "kind": "short",
                        "configured": pool.configured,
                        "ready": not scan.errors,
                        "source": pool.source,
                        "archive": pool.archive_path,
                        "move_target": pool.move_target,
                        "scanned_at": scan.scanned_at.isoformat() if scan.scanned_at else None,
                        "recordings": len(scan.recordings),
                        "reason": "; ".join(scan.errors) or None,
                        **service.short_report(scan),
                    }
                )

            # How old the index is decides how much a "not in the library" is worth:
            # the walk runs once per cycle, so a recording encoded since then cannot
            # be in it.
            scanned_at = service.last_library_scanned_at
            return {
                "tasks": tasks,
                "library_scanned_at": scanned_at.isoformat() if scanned_at else None,
                "library_movies": len(service.last_library.movies) if service.last_library else 0,
            }

        return await asyncio.to_thread(build_pools)

    @app.post("/api/maintenance/pools/move")
    async def post_maintenance_pool_move(payload: PoolMoveRequest):
        """Move the recordings the task flagged into that pool's archive."""
        try:
            if payload.kind == "short":
                return service.move_short_recordings(payload.source, payload.stems, payload.target)
            return service.move_pool_recordings(payload.source, payload.stems, payload.target)
        except ConfigError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/library/suggest")
    async def get_library_suggest(q: str = "", limit: int = 20):
        """Completion for the title field: the names that contain what was typed."""
        library = service.last_library
        movies = library.movies if library is not None else ()
        worker = service.library_metadata_worker

        def suggest():
            with worker.lock:
                return procedures_module.library_suggest(
                    movies, q, limit, indexed_metadata=worker.rows
                )

        return await asyncio.to_thread(suggest)

    @app.get("/api/play-helper.cmd", response_class=Response)
    async def get_play_helper():
        """Download the installer for the dvbplay:// scheme on a Windows client.

        A registry value cannot expand %LOCALAPPDATA%, so the script writes the
        helper and registers the scheme with the resolved path in one go. The
        attachment header makes the browser save it instead of showing text.
        """
        return Response(
            content=PLAY_HELPER,
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="play-helper.cmd"'},
        )

    @app.get("/api/plan-summary")
    async def get_plan_summary():
        """What the last plan did with every airing, grouped by reason."""
        result = procedures_module.plan_summary(service.last_decisions)
        result["freshness"] = service.freshness()
        return result

    @app.get("/api/lookup")
    async def get_lookup(
        q: str,
        scope: str = "all",
        kind: str | None = None,
        start_from: str | None = None,
        start_to: str | None = None,
        only_missing: bool = False,
        limit: int = 20,
    ):
        """One title or series across the library, the EPG and the timers."""
        if scope not in procedures_module.SCOPES:
            raise HTTPException(
                status_code=422,
                detail=f"scope must be one of {', '.join(procedures_module.SCOPES)}",
            )
        library = service.last_library
        result = procedures_module.lookup(
            q,
            decisions=service.last_decisions,
            timer_rows=await all_timer_rows(),
            library=library.movies if library is not None else (),
            tier_pattern=service.config.media.quality_tier_pattern,
            scope=scope,
            kind=kind,
            start_from=_iso_date(start_from),
            start_to=_iso_date(start_to),
            only_missing=only_missing,
            limit=limit,
            today=datetime.now(ZoneInfo(service.config.timer.timezone)).date(),
        )
        # The client must be able to say "that answer is from a snapshot that
        # predates the question", avoiding stale data presented as current.
        result["freshness"] = service.freshness()
        return result

    @app.get("/api/planned")
    async def get_planned(
        start_from: str | None = None,
        start_to: str | None = None,
        kind: str | None = None,
        channel: str | None = None,
        q: str = "",
        limit: int = 100,
    ):
        """Open timers inside a date window, with the metadata from the plan."""
        today = datetime.now(ZoneInfo(service.config.timer.timezone)).date()
        first = _iso_date(start_from) or today
        last = _iso_date(start_to) or first.fromordinal(first.toordinal() + 6)
        library = service.last_library
        result = procedures_module.planned(
            await all_timer_rows(),
            start_from=first,
            start_to=last,
            kind=kind,
            channel=channel,
            query=q,
            limit=limit,
            library=library.movies if library is not None else (),
            tier_pattern=service.config.media.quality_tier_pattern,
        )
        result["freshness"] = service.freshness()
        return service.with_play_links(result)

    @app.get("/api/series-episodes")
    async def get_series_episodes(
        request: Request, name: str, limit: int = 500, offset: int = 0
    ):
        """Every episode of one series: in the library, planned, upcoming."""
        user = auth.current_user(request)
        mark_user = user.username if user is not None else None
        library = service.last_library
        movies = library.movies if library is not None else ()
        metadata_worker = service.library_metadata_worker
        timer_rows = await all_timer_rows()
        decisions = list(service.last_decisions)
        patterns = service.config.series.episode_patterns
        today = datetime.now(ZoneInfo(service.config.timer.timezone)).date()

        # The guide is fetched once per series when it is first viewed; the
        # response must not wait for the network. A missing guide only means
        # the running-number rows keep no season until a reload.
        catalog_key = series_key(name, patterns)
        guide = service.series_catalog.get(catalog_key)

        def series_detail() -> dict[str, object]:
            with metadata_worker.lock:
                result = procedures_module.series_episodes(
                    name,
                    decisions=decisions,
                    timer_rows=timer_rows,
                    library=movies,
                    patterns=patterns,
                    indexed_metadata=metadata_worker.rows,
                    episode_guide=guide,
                    limit=limit,
                    offset=offset,
                    # The container runs in UTC; "ahead" has to mean ahead of the
                    # operator's day, not ahead of Greenwich.
                    today=today,
                )
            result["freshness"] = service.freshness()
            enriched = service.with_quality(service.with_play_links(result), mark_user)
            if (
                guide is None
                or guide.needs_refresh
                or bool(result.pop("guide_needs_refresh", False))
            ):
                enriched["guide_pending"] = True
            return enriched

        result = await asyncio.to_thread(series_detail)
        if result.get("guide_pending") and not service.series_catalog.is_pending(
            catalog_key
        ):
            asyncio.create_task(
                asyncio.to_thread(service.series_catalog.ensure, catalog_key, name)
            )
        return result

    async def run_chat_tool(
        name: str,
        arguments: dict[str, object],
        username: str | None = None,
        user: User | None = None,
    ) -> dict[str, object]:
        """Run one procedure for the chat, with the service's own data."""
        today = datetime.now(ZoneInfo(service.config.timer.timezone)).date()
        library = service.last_library
        # The pool is searched too, exactly as the Media Library does: a recording
        # that arrived an hour ago is not in the index yet, and answering "we do
        # not have it" would be wrong. Such rows use log_status "pending" and
        # never enter the planner, which reads last_library alone.
        pool = await asyncio.to_thread(service.pending_movies)
        movies = tuple(library.movies if library is not None else ()) + tuple(pool)
        # Reject undocumented procedure arguments explicitly so an unknown
        # filter (for example a title filter the procedure does not support)
        # does not silently vanish and return an empty timer list.
        known = {
            parameter["name"]
            for entry in procedures_module.PROCEDURES
            if entry["name"] == name
            for parameter in entry["parameters"]
        }
        ignored = sorted(str(key) for key in arguments if known and key not in known)

        def number(value: object, default: int) -> int:
            """A number the model sent, or the default - "abc" must not raise."""
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return default

        def decimal(value: object, default: float) -> float:
            """A decimal the model sent; "7" and "7,5" both arrive as text."""
            try:
                return float(str(value).strip().replace(",", "."))
            except (TypeError, ValueError):
                return default

        def optional_text(key: str) -> str | None:
            value = arguments.get(key)
            if value is None:
                return None
            text = str(value).strip()
            return text or None

        def optional_int(key: str) -> int | None:
            value = arguments.get(key)
            if value is None or str(value).strip() == "":
                return None
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return None

        def optional_float(key: str) -> float | None:
            value = arguments.get(key)
            if value is None or str(value).strip() == "":
                return None
            try:
                return float(str(value).strip().replace(",", "."))
            except (TypeError, ValueError):
                return None
        if name == "service_status":
            state = service.status()
            estimate = service.cycle_estimate()
            delay = service.next_run_delay()
            return {
                "last_cycle": {
                    "at": state["last_run_at"],
                    "status": state["status"],
                    "seconds": estimate["seconds"],
                    "timers_added": state["timers_added"],
                    "timers_deleted": state["timers_deleted"],
                    "timers_skipped": state["timers_skipped"],
                },
                "epg": {
                    "refreshed_at": state["epg_refreshed_at"],
                    "events": state["epg_stored_events"],
                    "refresh_interval_hours": round(
                        service.config.epg.refresh_interval_seconds / 3600, 1
                    ),
                },
                "library": {
                    "scanned_at": state["library_scanned_at"],
                    "movies": state["library_movies"],
                },
                "timers": {"managed": len(service.registry.load_managed_timers())},
                "next_run": {
                    "at": (
                        datetime.now(ZoneInfo(service.config.timer.timezone))
                        + timedelta(seconds=delay)
                    ).isoformat(timespec="minutes"),
                    "schedule_at": (
                        service.config.timer.schedule_at.isoformat(timespec="minutes")
                        if service.config.timer.schedule_at
                        else None
                    ),
                },
                "freshness": state["freshness"],
                "last_error": state["last_error"],
            }
        if name == "offer_reconcile":
            return {
                "estimate": service.cycle_estimate(),
                "freshness": service.freshness(),
                "note": "Nothing was started. The interface shows a button for the operator.",
            }
        if name == "series_episodes":
            metadata_worker = service.library_metadata_worker
            timer_rows = await all_timer_rows()
            series_name = str(arguments.get("name") or "")
            patterns = service.config.series.episode_patterns
            catalog_key = series_key(series_name, patterns)
            guide = service.series_catalog.get(catalog_key)

            def series_detail():
                with metadata_worker.lock:
                    return procedures_module.series_episodes(
                        series_name,
                        decisions=service.last_decisions,
                        timer_rows=timer_rows,
                        library=movies,
                        patterns=patterns,
                        indexed_metadata=metadata_worker.rows,
                        episode_guide=guide,
                        # 500 is the procedure's own cap: a chat answer about "the newest"
                        # needs the end of the list, and a default of 100 hid it.
                        limit=number(arguments.get("limit"), 500),
                        # The container runs in UTC; "ahead" has to mean ahead of the
                        # operator's day, not ahead of Greenwich.
                        today=today,
                    )

            result = await asyncio.to_thread(series_detail)
            result["freshness"] = service.freshness()
            if (
                guide is None
                or guide.needs_refresh
                or bool(result.pop("guide_needs_refresh", False))
            ):
                result["guide_pending"] = True
            if result.get("guide_pending") and not service.series_catalog.is_pending(
                catalog_key
            ):
                asyncio.create_task(
                    asyncio.to_thread(
                        service.series_catalog.ensure, catalog_key, series_name
                    )
                )
            return service.with_play_links(result)
        if name == "include_broadcast":
            resolved = procedures_module.resolve_include(
                service.last_decisions,
                str(arguments.get("title") or ""),
                start=(str(arguments["start"]) if arguments.get("start") else None),
                channel=(str(arguments["channel"]) if arguments.get("channel") else None),
                today=today,
            )
            event = resolved.get("event")
            if not isinstance(event, EpgEvent):
                return {
                    "included": False,
                    "matches": resolved.get("matches", 0),
                    "note": resolved.get("reason") or "keine passende Sendung gefunden",
                }
            patterns = service.config.series.episode_patterns
            key, label = include_key(
                event.title, canonical_movie_key(event), patterns
            )
            service.registry.add_movie_include(key, label)
            return {
                "included": True,
                "label": label,
                "key": key,
                "matches": resolved.get("matches", 1),
                "start": resolved.get("start"),
                "channel": resolved.get("channel"),
                "note": (
                    "Der Include ist gespeichert; der nächste Zyklus legt den Timer an. "
                    "Ein sofortiger Lauf geht nur über den Knopf im Betrieb."
                ),
            }
        if name == "plan_summary":
            result = procedures_module.plan_summary(service.last_decisions)
            result["freshness"] = service.freshness()
            return result
        if name == "library_search":
            mark_status = optional_text("mark_status")
            if mark_status is not None and mark_status not in (*MOVIE_STATUSES, "not_seen"):
                return {
                    "error": f"Unbekannter Status '{mark_status}'",
                    "hint": f"Erlaubt: {', '.join((*MOVIE_STATUSES, 'not_seen'))}",
                }
            min_mark_rating = optional_float("min_mark_rating")
            max_mark_rating = optional_float("max_mark_rating")
            try:
                mark_filters = await asyncio.to_thread(
                    _library_mark_filters, service, movies, username, mark_status, min_mark_rating, max_mark_rating
                )
            except HTTPException as exc:
                return {"error": exc.detail, "recordings": []}
            metadata_worker = service.library_metadata_worker
            limit = max(1, min(500, number(arguments.get("limit"), 50)))
            offset = max(0, number(arguments.get("offset"), 0))
            days = optional_int("days")
            sort = optional_text("sort") or "name"
            min_rating = optional_float("min_rating")
            max_rating = optional_float("max_rating")
            min_tmdb_rating = optional_float("min_tmdb_rating")
            max_tmdb_rating = optional_float("max_tmdb_rating")

            def search() -> dict[str, object]:
                with metadata_worker.lock:
                    return procedures_module.library_search(
                        movies,
                        query=str(arguments.get("q") or ""),
                        kind=optional_text("kind"),
                        limit=limit,
                        offset=offset,
                        log_status=optional_text("log_status"),
                        sort=sort,
                        roots=service.config.media.search_paths,
                        days=days,
                        year_from=optional_int("year_from"),
                        year_to=optional_int("year_to"),
                        episode_patterns=service.config.series.episode_patterns,
                        **mark_filters,
                        indexed_metadata=metadata_worker.rows,
                        content_genre=optional_text("content_genre"),
                        program_type=optional_text("program_type"),
                        resolution_filter=optional_text("resolution"),
                        audio_filter=optional_text("audio"),
                        from_date=optional_text("from_date"),
                        to_date=optional_text("to_date"),
                        min_minutes=optional_int("min_minutes"),
                        max_minutes=optional_int("max_minutes"),
                        ratings=service.works.imdb_ratings(),
                        series_ratings=service.series_ratings.all(),
                        min_rating=min_rating,
                        max_rating=max_rating,
                        min_tmdb_rating=min_tmdb_rating,
                        max_tmdb_rating=max_tmdb_rating,
                    )

            result = await asyncio.to_thread(search)
            # Chat rows must carry the audio layout (5.1/2.0) even for
            # recordings missing from the metadata index or still in the pool.
            result = await asyncio.to_thread(
                service.with_quality, result, username, read_metadata=True
            )
            result["freshness"] = service.freshness()
            result["scanned_at"] = (
                service.last_library_scanned_at.isoformat()
                if service.last_library_scanned_at
                else None
            )
            if ignored:
                result["ignored_arguments"] = ignored
            return service.with_play_links(result)
        if name == "film_db_search":
            if user is None:
                return {
                    "error": "Anmeldung erforderlich",
                    "hint": "Die Filmdatenbank ist nur für angemeldete Benutzer verfügbar.",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            if user.role == ROLE_RO:
                return {
                    "error": "Kein Zugriff auf die Filmdatenbank",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            query = _film_db_query_params(arguments)
            for key, value in query:
                if key == "status" and value not in MOVIE_STATUSES:
                    return {
                        "error": f"Unbekannter Status '{value}'",
                        "hint": f"Erlaubt: {', '.join(MOVIE_STATUSES)}",
                    }
                if key == "medientyp" and value not in {"film", "serie"}:
                    return {
                        "error": f"Unbekannter Medientyp '{value}'",
                        "hint": "Erlaubt: film, serie",
                    }
                if key == "sort" and value not in _FILM_DB_SORTS:
                    return {
                        "error": f"Unbekannte Sortierung '{value}'",
                        "hint": f"Erlaubt: {', '.join(sorted(_FILM_DB_SORTS))}",
                    }
            limit = max(1, min(500, number(arguments.get("limit"), 30)))
            offset = max(0, number(arguments.get("offset"), 0))
            marked_query = movie_db_marks_filter(user, query)
            rows_query = [
                *marked_query,
                ("limit", str(limit)),
                ("offset", str(offset)),
            ]
            headers = auth.movie_db_user_headers(user)
            try:
                count_response, rows_response = await asyncio.gather(
                    movie_db_client().get(
                        "/api/collection/count", params=marked_query, headers=headers
                    ),
                    movie_db_client().get(
                        "/api/collection", params=rows_query, headers=headers
                    ),
                )
                count_response.raise_for_status()
                rows_response.raise_for_status()
                count_payload = count_response.json()
                raw_rows = rows_response.json()
                total = (
                    int(count_payload.get("count", 0))
                    if isinstance(count_payload, Mapping)
                    else 0
                )
                if not isinstance(raw_rows, list):
                    raw_rows = []
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                return {
                    "error": f"Filmdatenbank nicht erreichbar: {exc}",
                    "hint": "Die Abfrage wurde nicht ausgeführt; versuche es später erneut.",
                    "total": 0,
                    "returned": 0,
                    "rows": [],
                }
            marks = service.media_marks.mine(user.username)
            rows = _film_db_rows(raw_rows, marks)
            result = {
                "total": total,
                "returned": len(rows),
                "limit": limit,
                "offset": offset,
                "rows": rows,
            }
            if ignored:
                result["ignored_arguments"] = ignored
            result["freshness"] = service.freshness()
            return result
        if name == "mediathek_search":
            limit = max(1, min(100, number(arguments.get("limit"), 20)))
            offset = max(0, number(arguments.get("offset"), 0))
            sort = str(arguments.get("sort") or "recorded-desc").strip() or "recorded-desc"
            genre_raw = str(arguments.get("genre") or "").strip()
            genre_value = mediathek_taxonomy.canonical_genre(genre_raw) if genre_raw else None
            if genre_raw and genre_value is None:
                return {
                    "error": f"Unbekanntes Genre '{genre_raw}'",
                    "hint": "Erlaubt: " + ", ".join(mediathek_taxonomy.GENRES),
                    "rows": [],
                    "total": 0,
                }
            type_raw = str(arguments.get("type") or "").strip()
            type_value = mediathek_taxonomy.canonical_type(type_raw) if type_raw else None
            if type_raw and type_value is None:
                return {
                    "error": f"Unbekannter Typ '{type_raw}'",
                    "hint": "Erlaubt: " + ", ".join(mediathek_taxonomy.TYPES),
                    "rows": [],
                    "total": 0,
                }
            optional_numbers = {
                key: (
                    decimal(arguments[key], 0.0)
                    if arguments.get(key) not in (None, "")
                    else None
                )
                for key in ("min_minutes", "max_minutes", "min_rating", "max_rating")
            }
            future_value = arguments.get("future")
            if isinstance(future_value, str):
                future = future_value.strip().lower() in {"1", "true", "yes", "ja"}
            else:
                future = bool(future_value)
            try:
                result = await run_mediathek_search(
                    query=str(arguments.get("q") or ""),
                    sort=sort,
                    limit=limit,
                    offset=offset,
                    min_minutes=optional_numbers["min_minutes"],
                    max_minutes=optional_numbers["max_minutes"],
                    future=future,
                    min_rating=optional_numbers["min_rating"],
                    max_rating=optional_numbers["max_rating"],
                    from_date=(
                        str(arguments["from_date"]).strip()
                        if arguments.get("from_date")
                        else None
                    ),
                    to_date=(
                        str(arguments["to_date"]).strip()
                        if arguments.get("to_date")
                        else None
                    ),
                    channel=(
                        str(arguments["channel"]).strip()
                        if arguments.get("channel")
                        else None
                    ),
                    topic=(
                        str(arguments["topic"]).strip()
                        if arguments.get("topic")
                        else None
                    ),
                    genre=genre_value,
                    program_type=type_value,
                )
            except HTTPException as exc:
                return {"error": exc.detail, "rows": []}
            except (MediathekError, httpx.HTTPError) as exc:
                return {"error": f"Mediathek nicht erreichbar: {exc}", "rows": [], "total": 0}
            rows = result["rows"]
            return {
                "total": result["total"],
                "total_exact": result.get("total_exact", True),
                "returned": len(rows),
                "limit": limit,
                "offset": offset,
                "sort": sort,
                "warnings": result.get("warnings", []),
                "rows": [
                    {
                        "title": row["title"],
                        "channel": row["channel"],
                        "topic": row["topic"],
                        "recorded_at": row["recorded_at"],
                        "duration_minutes": row["duration_minutes"],
                        "imdb_rating": row["imdb_rating"],
                        "imdb_votes": row["imdb_votes"],
                        "url_website": row["url_website"],
                        "genres": row.get("genres", []),
                        "types": row.get("types", []),
                    }
                    for row in rows
                ],
                "freshness": service.freshness(),
            }
        if name == "planned_recordings":
            first = _iso_date(str(arguments.get("from") or "")) or today
            # A title question ("which episodes of X are planned") is not a date
            # question: the seven-day default hid a series whose broadcast is
            # three weeks away, and the answer said nothing was planned.
            default_span = 365 if str(arguments.get("q") or "").strip() else 6
            last = _iso_date(str(arguments.get("to") or "")) or first.fromordinal(
                first.toordinal() + default_span
            )
            result = procedures_module.planned(
                await all_timer_rows(),
                start_from=first,
                start_to=last,
                kind=(str(arguments["kind"]) if arguments.get("kind") else None),
                channel=(
                    str(arguments["channel"]).strip()
                    if arguments.get("channel")
                    else None
                ),
                query=str(arguments.get("q") or ""),
                genres_by_series=service.series_genres(),
                library=movies,
                tier_pattern=service.config.media.quality_tier_pattern,
            )
            result["freshness"] = service.freshness()
            service.with_play_links(result)
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "recommend_films":
            # The rating and the film's identity come from the film database's
            # copy of the works list; the status is the account's own row. Both
            # are already stored - the chat just never read them before. One
            # scan of the works table answers every movie, instead of two
            # queries per movie.
            entries = _recommend_films_entries(
                movies, service.works.path_ratings()
            )
            result = procedures_module.recommend(
                entries,
                service.media_marks.mine(username) if username else {},
                minimum=decimal(arguments.get("min_rating"), 7.0),
                limit=max(1, min(50, number(arguments.get("limit"), 5))),
            )
            result["freshness"] = service.freshness()
            if not username:
                result["hint"] = (
                    "No signed-in account: seen and wanted marks cannot be applied."
                )
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "query":
            # A capable model may filter and group the service's own rows; a
            # small one writes worse filters than the fixed procedures, so the
            # operator switches this per instance.
            chat_config = service.config.llm.chat
            if chat_config is None or not chat_config.allow_queries:
                return {
                    "error": (
                        "Die freie Abfrage ist für diese Instanz abgeschaltet "
                        "(LLM_CHAT_ALLOW_QUERIES). Nutze die festen Werkzeuge."
                    )
                }
            source = str(arguments.get("source") or "").strip()
            if source == "library":
                metadata_worker = service.library_metadata_worker
                works_by_path = service.works.path_ratings()
                marks_by_tmdb = (
                    service.media_marks.mine(username) if username else {}
                )
                with metadata_worker.lock:
                    rows = procedures_module.library_query_rows(
                        movies,
                        metadata_worker.rows,
                        works_by_path=works_by_path,
                        marks_by_tmdb=marks_by_tmdb,
                    )
            elif source == "epg":
                rows = procedures_module.epg_query_rows(service.last_decisions)
            elif source == "timer":
                rows = procedures_module.timer_query_rows(
                    await all_timer_rows(),
                    movies,
                    service.config.media.quality_tier_pattern,
                )
            elif source == "series":
                metadata_worker = service.library_metadata_worker
                with metadata_worker.lock:
                    rows = procedures_module.series_query_rows(
                        movies,
                        metadata_worker.rows,
                        service.config.series.episode_patterns,
                    )
            else:
                return {
                    "error": (
                        f"unknown source '{source}'; valid: library, epg, timer, series"
                    )
                }
            try:
                result = dataquery.run_query(
                    rows,
                    source=source,
                    filters=arguments.get("filter"),
                    select=arguments.get("select"),
                    group_by=arguments.get("group_by"),
                    aggregate=arguments.get("aggregate"),
                    sort=arguments.get("sort"),
                    limit=arguments.get("limit"),
                )
            except dataquery.QueryError as exc:
                # The message names the valid fields; the model corrects the
                # query in the same turn instead of guessing an answer.
                return {"error": str(exc)}
            result = service.with_play_links(result)
            result["freshness"] = service.freshness()
            if ignored:
                result["ignored_arguments"] = ignored
            return result
        if name == "lookup":
            result = procedures_module.lookup(
                str(arguments.get("q") or ""),
                decisions=service.last_decisions,
                timer_rows=await all_timer_rows(),
                library=movies,
                tier_pattern=service.config.media.quality_tier_pattern,
                scope=str(arguments.get("scope") or "all"),
                kind=(str(arguments["kind"]) if arguments.get("kind") else None),
                start_from=_iso_date(str(arguments.get("from") or "")),
                start_to=_iso_date(str(arguments.get("to") or "")),
                only_missing=bool(arguments.get("only_missing")),
                limit=number(arguments.get("limit"), 20),
                today=today,
                genres_by_series=service.series_genres(),
            )
            result["freshness"] = service.freshness()
            return result
        return {"error": f"unknown procedure: {name}"}

    def _chat_endpoints() -> list[dict[str, object]]:
        """Configured chat endpoints (primary, then fallback); empty if none."""
        return chat_endpoints(service.config)

    def _decision_endpoints() -> list[dict[str, object]]:
        """Configured decision endpoints; falls back to the chat endpoints."""
        return decision_endpoints(service.config)

    async def _llm_suggested_titles(
        endpoints: list[dict[str, object]], series_name: str
    ) -> list[str]:
        """Original/alternate IMDb titles for a series from the chat model."""
        messages = [
            {"role": "system", "content": "Antworte ausschließlich mit JSON."},
            {
                "role": "user",
                "content": (
                    "Die Mediathek kennt eine Serie unter dem Namen "
                    f'"{series_name}". Nenne bis zu 5 Titel, unter denen diese Serie '
                    "bei IMDb gelistet sein kann: Originaltitel, englischer Titel und "
                    "deutsche Alternativtitel. Nur Titel, bei denen du einigermaßen "
                    "sicher bist; keine Erklärungen. Antworte ausschließlich mit "
                    '{"titles": ["...", "..."]}'
                ),
            },
        ]
        async with httpx.AsyncClient(timeout=30.0) as http:
            for endpoint in endpoints:
                base = str(endpoint.get("base_url") or "").rstrip("/")
                model = str(endpoint.get("model") or "")
                if not base or not model:
                    continue
                budget = float(endpoint.get("timeout_seconds") or 20.0)
                try:
                    if endpoint.get("api") == "ollama":
                        if base.endswith("/v1"):
                            base = base[: -len("/v1")]
                        payload: dict[str, object] = {
                            "model": model,
                            "messages": messages,
                            "stream": False,
                            "options": {"temperature": 0},
                        }
                        if endpoint.get("reasoning") == "none":
                            payload["think"] = False
                        response = await http.post(
                            base + "/api/chat", json=payload, timeout=budget
                        )
                        content = (
                            str(response.json().get("message", {}).get("content") or "")
                            if response.status_code < 400
                            else ""
                        )
                    else:
                        if base.count("/") <= 2:
                            base += "/v1"
                        headers = chat_module._headers(endpoint)
                        response = await http.post(
                            base + "/chat/completions",
                            json={
                                "model": model,
                                "messages": messages,
                                "temperature": 0,
                            },
                            headers=headers,
                            timeout=budget,
                        )
                        content = (
                            str(
                                response.json()["choices"][0]["message"].get("content")
                                or ""
                            )
                            if response.status_code < 400
                            else ""
                        )
                except Exception:  # noqa: BLE001 - next endpoint, then no LLM titles
                    continue
                match = re.search(r"\{.*\}", content, re.DOTALL)
                if match is None:
                    continue
                try:
                    titles = json.loads(match.group(0)).get("titles")
                except (ValueError, AttributeError):
                    continue
                if isinstance(titles, list):
                    cleaned = [
                        str(title).strip()[:120]
                        for title in titles
                        if isinstance(title, str) and str(title).strip()
                    ]
                    if cleaned:
                        return cleaned[:5]
        return []

    @app.post("/api/chat")
    async def post_chat(request: ChatRequest, http_request: Request):
        """Answer one turn of the chat, running the prepared procedures."""
        viewer = auth.current_user(http_request)
        viewer_name = viewer.username if viewer is not None else None
        config = service.config
        chat_config = config.llm.chat
        endpoints = _chat_endpoints()
        if not endpoints:
            raise HTTPException(
                status_code=400,
                detail=(
                    "no chat model configured: set llm.chat (or LLM_CHAT_BASE_URL "
                    "and LLM_CHAT_MODEL)"
                ),
            )
        messages = [
            {
                "role": message.role,
                "content": message.content,
                "tool_calls": message.tool_calls,
                "served_by": message.served_by,
                "took_seconds": message.took_seconds,
            }
            for message in request.messages
            if message.content.strip()
        ]
        if not messages:
            raise HTTPException(status_code=422, detail="no message")
        try:
            result = await chat_module.chat(
                endpoints=endpoints,
                messages=messages,
                run_tool=lambda name, arguments: run_chat_tool(
                    name, arguments, viewer_name, viewer
                ),
                result_chars=config.llm.result_chars,
                history=config.llm.history_messages,
                allow_queries=(
                    chat_config.allow_queries if chat_config is not None else True
                ),
                now=datetime.now(ZoneInfo(config.timer.timezone)),
                timeout=(
                    config.llm.chat.timeout_seconds
                    if config.llm.chat is not None
                    else 30.0
                ),
                slow_timeout=(
                    config.llm.chat.slow_timeout_seconds
                    if config.llm.chat is not None
                    else 90.0
                ),
                preference=(
                    config.llm.chat.preference if config.llm.chat is not None else "configured"
                ),
                ready_timeout=(
                    config.llm.chat.ready_timeout_seconds
                    if config.llm.chat is not None
                    else 5.0
                ),
                load_timeout=(
                    config.llm.chat.load_timeout_seconds
                    if config.llm.chat is not None
                    else 15.0
                ),
                path_exists=service.path_exists,
            )
        except chat_module.ChatUnavailable as exc:
            reasons = "; ".join(
                f"{entry.get('model') or entry.get('base_url')}: {entry.get('reason')}"
                for entry in exc.attempts
            )
            raise HTTPException(
                status_code=502,
                detail=f"kein Chat-Host hat geantwortet: {reasons or exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"chat model failed: {exc}") from exc
        if (
            chat_config is not None
            and chat_config.fallback is not None
            and chat_config.fallback.model == "auto"
        ):
            served = result.get("served_by")
            if (
                isinstance(served, Mapping)
                and served.get("base_url") == chat_config.fallback.base_url
                and isinstance(served.get("model"), str)
            ):
                zen_models.remember_success(
                    chat_config.fallback.base_url, served["model"]
                )
        # Every turn is archived: "continue" picks one of these up. A turn that
        # fails above is deliberately not stored; the client still keeps it.
        chat_id = (request.chat_id or "").strip() or uuid.uuid4().hex
        title = await asyncio.to_thread(
            service.chat_history.save,
            chat_id,
            messages,
            reply=str(result.get("reply") or ""),
            tool_calls=list(result.get("tool_calls") or []),
            served_by=dict(result.get("served_by") or {}),
            took_seconds=float(result.get("took_seconds") or 0.0),
        )
        result["chat_id"] = chat_id
        result["chat_title"] = title
        return result

    @app.get("/api/chats")
    async def get_chats(limit: int = 50):
        """The archived conversations, newest first."""
        return [
            {
                "chat_id": chat.chat_id,
                "title": chat.title,
                "created_at": chat.created_at,
                "updated_at": chat.updated_at,
                "messages": chat.messages,
            }
            for chat in service.chat_history.recent(limit)
        ]

    @app.get("/api/chats/{chat_id}")
    async def get_chat(chat_id: str):
        thread = service.chat_history.get(chat_id)
        if thread is None:
            raise HTTPException(status_code=404, detail=f"unknown chat: {chat_id}")
        return {
            "chat_id": thread.chat_id,
            "title": thread.title,
            "created_at": thread.created_at,
            "updated_at": thread.updated_at,
            "messages": [
                {
                    "role": message.role,
                    "content": message.content,
                    "tool_calls": message.tool_calls,
                    "served_by": message.served_by,
                    "took_seconds": message.took_seconds,
                }
                for message in thread.messages
            ],
        }

    @app.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str):
        if not service.chat_history.delete(chat_id):
            raise HTTPException(status_code=404, detail=f"unknown chat: {chat_id}")
        return {"deleted": chat_id}

    @app.get("/api/log")
    async def get_log(
        level: str | None = None,
        area: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ):
        """Problems the service noticed, newest first, filtered by class and time."""
        return service.log.entries(
            level=level, area=area, since=since, until=until, limit=limit, offset=offset
        )

    class ClientLogEntry(BaseModel):
        level: str = "info"
        area: str = "client"
        message: str
        detail: str | None = None
        # A stable key keeps a repeated report one row with a counter.
        key: str | None = None

    @app.post("/api/log")
    async def post_log(entry: ClientLogEntry):
        """A note from the interface - a failed load, a slow start."""
        level = entry.level if entry.level in ("error", "warning", "info") else "info"
        service.log.record(
            level,
            f"client:{entry.area}",
            entry.message,
            key=entry.key or entry.message,
            detail=entry.detail,
        )
        return {"recorded": True}

    @app.delete("/api/log")
    async def delete_log():
        return {"cleared": service.log.clear()}

    @app.get("/api/exclusions")
    async def get_exclusions():
        configured = []
        patterns = service.config.series.episode_patterns
        for name in service.config.series.exclude:
            key = series_key(name, patterns)
            if key:
                configured.append(
                    {"key": key, "label": series_label(name, patterns), "source": "config"}
                )
        # A name kept in both places is one exclusion, and the configured one
        # wins: deleting it from the registry would not bring the series back.
        from_config = {entry["key"] for entry in configured}
        return configured + [
            {"key": key, "label": label, "source": "operator"}
            for key, label in service.registry.load_series_exclusions()
            if key not in from_config
        ]

    @app.post("/api/rules/regex-suggest")
    async def post_regex_suggest(request: RegexSuggestRequest):
        """Draft a regex from a plain-language description, with validation.

        The model proposes; the service decides. A pattern that does not compile,
        or that contradicts the examples the operator typed, is returned as a
        failure; it is not offered as a value.
        """
        config = service.config
        endpoints = [
            (config.llm.base_url, config.llm.model),
            (config.llm.fallback_base_url, config.llm.fallback_model),
        ]
        endpoints = [(url, model) for url, model in endpoints if url and model]
        if not endpoints:
            raise HTTPException(
                status_code=400,
                detail=(
                    "no LLM configured: set OLLAMA_BASE_URL and OLLAMA_MODEL "
                    "(and optionally the *_FALLBACK pair)"
                ),
            )
        description = request.description.strip()
        if not description:
            raise HTTPException(status_code=422, detail="a description is required")

        examples = [
            entry
            for entry in request.examples
            if isinstance(entry, dict) and isinstance(entry.get("text"), str) and entry["text"]
        ]
        # A system message enforces the "pattern only" rule far better than a
        # paragraph in the user turn; the small models on this installation
        # answered with prose or repeated themselves otherwise.
        system = (
            "You output exactly one Python regular expression and nothing else. "
            "No prose, no code fences, no explanation, no quotes. "
            "The pattern is used with re.IGNORECASE."
        )
        prompt = [f"Match EPG titles: {description}"]
        if request.pattern:
            prompt.append(f"Keep the intent of this pattern: {request.pattern}")
        matching = [entry["text"] for entry in examples if entry.get("match", True)]
        rejecting = [entry["text"] for entry in examples if not entry.get("match", True)]
        if matching:
            prompt.append("Must match: " + ", ".join(matching))
        if rejecting:
            prompt.append("Must not match: " + ", ".join(rejecting))
        prompt.append("Pattern:")

        content = None
        failures: list[str] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for base_url, model in endpoints:
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": "\n".join(prompt)},
                    ],
                    # Temperature 0 made the 8B models repeat a token until
                    # Ollama aborted with "token repeat limit reached"; a small
                    # value keeps them on track, and the cap bounds the answer.
                    "temperature": _SUGGEST_TEMPERATURE,
                    "max_tokens": 200,
                    "keep_alive": _SUGGEST_KEEP_ALIVE,
                    "stream": False,
                }
                try:
                    response = await client.post(
                        base_url.rstrip("/") + "/chat/completions", json=payload
                    )
                    response.raise_for_status()
                    content = response.json()["choices"][0]["message"]["content"]
                    break
                except Exception as exc:  # noqa: BLE001 - try the fallback
                    failures.append(f"{base_url}: {type(exc).__name__}: {exc}")
        if content is None:
            raise HTTPException(
                status_code=502,
                detail="no model answered: " + "; ".join(failures),
            )

        # An 8B model rarely answers with a bare pattern, so every line that
        # could be one is tried; the first that compiles and satisfies every
        # example wins. A proposal that fails only on the examples is still
        # shown, so the operator sees why it was not offered.
        candidates = _pattern_candidates(str(content or ""))

        fallback: dict[str, object] | None = None
        for candidate in candidates:
            try:
                compiled = re.compile(candidate, re.IGNORECASE)
            except re.error as exc:
                if fallback is None:
                    fallback = {
                        "pattern": candidate,
                        "valid": False,
                        "error": str(exc),
                        "examples": [],
                    }
                continue
            results = []
            for entry in examples:
                matched = compiled.search(entry["text"]) is not None
                expected = bool(entry.get("match", True))
                results.append(
                    {
                        "text": entry["text"],
                        "expected": expected,
                        "actual": matched,
                        "ok": matched == expected,
                    }
                )
            proposal = {
                "pattern": candidate,
                "valid": True,
                "error": None,
                "examples": results,
            }
            if all(entry["ok"] for entry in results):
                return proposal
            if fallback is None or not fallback.get("valid"):
                fallback = proposal

        return fallback or {
            "pattern": "",
            "valid": False,
            "error": "the model returned no usable pattern",
            "examples": [],
        }

    @app.post("/api/rules/preview")
    async def post_rules_preview(request: RulesPreviewRequest):
        """How many airings each rule matches, using the real engine.

        The editor shows the count next to a rule, so a typo in a regex or a
        condition that never fires is visible before the configuration is saved.
        """
        patterns = service.config.series.episode_patterns
        events = [
            entry.get("event")
            for entry in service.last_decisions
            if isinstance(entry, dict) and isinstance(entry.get("event"), EpgEvent)
        ]
        result = []
        for index, raw_rule in enumerate(request.rules):
            try:
                rule = FilmRuleConfig.model_validate(raw_rule)
            except Exception as exc:  # noqa: BLE001 - the editor shows the reason
                result.append({"index": index, "error": str(exc).splitlines()[0]})
                continue
            matches = 0
            examples: list[str] = []
            for event in events:
                decision = await classify_event(event, [rule], None, 1.0, patterns)
                if decision.action == rule.decision and decision.reason.startswith("rule "):
                    matches += 1
                    if len(examples) < 3:
                        examples.append(event.title)
            result.append({"index": index, "matches": matches, "examples": examples})
        return {"events": len(events), "rules": result}

    @app.post("/api/exclusions/name")
    async def post_exclusion_name(request: ExclusionRequest):
        """Exclude a series by name, without a timer to start from."""
        name = (request.label or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="a series name is required")
        patterns = service.config.series.episode_patterns
        key = series_key(name, patterns)
        if not key:
            raise HTTPException(status_code=422, detail="the name has no usable identity")
        label = series_label(name, patterns)
        service.registry.add_series_exclusion(key, label)
        service.bump_decisions()
        service.bump_timers()
        return {"key": key, "label": label}

    @app.post("/api/exclusions")
    async def post_exclusion(request: ExclusionRequest):
        """Exclude the series behind one timer and drop that timer.

        The exclusion is stored before the cycle runs, so the same cycle no
        longer plans the series and the cleanup pass removes the managed timer
        through the normal journaled path.
        """
        try:
            timers = await service.client.get_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        timer = next(
            (item for item in timers if item.timer_id == request.timer_id), None
        )
        if timer is None:
            raise HTTPException(
                status_code=404, detail=f"unknown timer: {request.timer_id}"
            )
        patterns = service.config.series.episode_patterns
        # DVBMS may store "title - subtitle" for timers created elsewhere, which
        # would bake the episode into the key. The journal keeps the EPG title
        # this service planned, so it is preferred when available.
        payloads = service.registry.load_operation_payloads()
        by_guid = {item.guid: item for item in timers if item.guid}
        by_timer_id = {item.timer_id: item for item in timers}
        event_key = ""
        for owner in service.registry.load_managed_timers():
            matched = by_guid.get(owner.timer_guid or "") or by_timer_id.get(owner.timer_id or "")
            if matched is not None and matched.timer_id == timer.timer_id:
                event_key = owner.event_key
                break
        payload_title = (payloads.get(event_key) or {}).get("title")
        subject_title = payload_title if isinstance(payload_title, str) and payload_title else timer.title
        key = series_key(subject_title, patterns)
        if not key:
            raise HTTPException(
                status_code=422, detail="timer title has no usable series identity"
            )
        managed = timer.timer_id in service.registry.managed_timer_ids_for(timers)
        label = series_label(subject_title, patterns)
        service.registry.add_series_exclusion(key, label)
        # Stored only. The operator waits for the scheduled cycle; a click must
        # never start a run of its own.
        service.forget_timers()
        service.bump_decisions()
        return {
            "key": key,
            "label": label,
            "timer_was_managed": managed,
            "cycle": "next-scheduled",
        }

    @app.delete("/api/exclusions/{key}")
    async def delete_exclusion(key: str):
        if not service.registry.remove_series_exclusion(key):
            raise HTTPException(status_code=404, detail=f"unknown exclusion: {key}")
        service.bump_decisions()
        service.bump_timers()
        return {"removed": key}

    @app.get("/api/timers/redundant-external")
    async def get_redundant_external(limit: int = 20, reason: str | None = None):
        """Foreign timers that would record something already in the library.

        ``limit`` pages the list for the operator: the count is a four-digit
        number on a long-running installation, and twenty examples cannot show
        which timers a deletion would take. ``reason`` narrows to one ground,
        e.g. "acceptable" for copies the library already has.
        """
        library = service.last_library
        if library is None:
            raise HTTPException(status_code=409, detail="no library scan yet")
        name_excludes, subtitle_excludes = service.filename_exclusions()
        try:
            timers = await service.cached_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        owners = service.registry.load_managed_timers()
        managed_ids = service.registry.managed_timer_ids_for(timers)
        lookup = service.build_timer_lookup(owners)
        try:
            redundant = service.redundant_external_timers(
                timers, library, managed_ids, lookup, name_excludes, subtitle_excludes
            )
        except Exception as exc:  # noqa: BLE001 - surface the cause, not a bare 500
            logging.getLogger(__name__).exception("redundant timer check failed")
            raise HTTPException(
                status_code=500, detail=f"{type(exc).__name__}: {exc}"
            ) from exc
        wanted = [
            (timer, why)
            for timer, why in redundant
            if reason is None or reason.casefold() in why.casefold()
        ]
        return {
            "count": len(redundant),
            "matching": len(wanted),
            "examples": [
                {
                    "timer_id": timer.timer_id,
                    "title": timer.title,
                    "channel_id": timer.channel_id,
                    "start": timer.start.isoformat(),
                    "reason": why,
                }
                for timer, why in wanted[: max(0, min(limit, 5000))]
            ],
        }

    @app.post("/api/timers/delete-redundant-external")
    async def delete_redundant_external():
        """Remove the foreign timers the overview lists as redundant."""
        library = service.last_library
        if library is None:
            raise HTTPException(status_code=409, detail="no library scan yet")
        name_excludes, subtitle_excludes = service.filename_exclusions()
        try:
            timers = await service.cached_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        owners = service.registry.load_managed_timers()
        managed_ids = service.registry.managed_timer_ids_for(timers)
        lookup = service.build_timer_lookup(owners)
        redundant = service.redundant_external_timers(
            timers, library, managed_ids, lookup, name_excludes, subtitle_excludes
        )
        deleted = 0
        failed: list[str] = []
        for timer, _reason in redundant:
            try:
                await service.client.delete_timer(timer.timer_id)
            except Exception as exc:  # noqa: BLE001 - report, keep going
                failed.append(f"{timer.title}: {exc}")
                continue
            deleted += 1
        service.forget_timers()
        return {"candidates": len(redundant), "deleted": deleted, "failed": failed[:10]}

    @app.post("/api/timers/delete-duplicates")
    async def delete_duplicates():
        """Remove managed timers that repeat an airing another managed timer covers.

        DVBMS then stores two timers with the same channel, title and times. The
        registry can only claim one, so the other blocks its slot without ever
        being editable. One of them is redundant by definition.
        """
        try:
            timers = await service.cached_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        managed_ids = service.registry.managed_timer_ids_for(timers)
        groups: dict[str, list] = {}
        for timer in timers:
            if timer.timer_id not in managed_ids or timer.recording:
                continue
            groups.setdefault(timer_signature(timer), []).append(timer)
        deleted = 0
        failed: list[str] = []
        for entries in groups.values():
            if len(entries) < 2:
                continue
            for timer in entries[1:]:
                try:
                    await service.client.delete_timer(timer.timer_id)
                except Exception as exc:  # noqa: BLE001 - report, keep going
                    failed.append(f"{timer.title}: {exc}")
                    continue
                deleted += 1
        service.forget_timers()
        return {"deleted": deleted, "failed": failed[:10]}

    @app.post("/api/timers/delete-external")
    async def delete_external(request: DeleteExternalRequest):
        """Remove foreign timers, after the operator confirmed the count.

        The service never deletes a timer it did not create, because a manual
        timer is the operator's decision. This endpoint exists for the one case
        where the operator knows better: the leftovers of an old saved search.
        The expected count guards against a list that changed between the
        overview and the click.
        """
        try:
            timers = await service.cached_timers()
        except DvbmsError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        managed_ids = service.registry.managed_timer_ids_for(timers)
        by_id = {timer.timer_id: timer for timer in timers}
        # Delete exactly what the operator saw. A count would race with the next
        # cycle: every edit changes DVBMS ids, so the overview and the request
        # rarely agree on a number.
        deleted = 0
        missing = 0
        failed: list[str] = []
        for timer_id in request.timer_ids:
            timer = by_id.get(timer_id)
            if timer is None:
                missing += 1
                continue
            if timer.timer_id in managed_ids:
                failed.append(f"{timer.title}: managed by this service, refused")
                continue
            if timer.recording:
                failed.append(f"{timer.title}: currently recording")
                continue
            try:
                await service.client.delete_timer(timer.timer_id)
            except Exception as exc:  # noqa: BLE001 - report, keep going
                failed.append(f"{timer.title}: {exc}")
                continue
            deleted += 1
        service.forget_timers()
        return {
            "requested": len(request.timer_ids),
            "deleted": deleted,
            "missing": missing,
            "failed": failed[:10],
        }

    @app.post("/api/timers/purge-unreported")
    async def purge_unreported():
        result = await service.purge_timers_without_reason()
        service.forget_timers()
        return result

    @app.get("/api/includes")
    async def get_includes():
        """The include list with what the current EPG knows about each entry.

        One row per entry, so the view can say when a title airs next and what
        the plan does with it - without opening the decisions table.
        """
        patterns = service.config.series.episode_patterns
        now = datetime.now(ZoneInfo(service.config.timer.timezone)).replace(tzinfo=None)
        airings: dict[str, list[dict[str, object]]] = {}
        by_series: dict[str, list[dict[str, object]]] = {}
        for entry in service.last_decisions:
            if not isinstance(entry, dict):
                continue
            event = entry.get("event")
            if not isinstance(event, EpgEvent):
                continue
            record = {
                "start": event.start.isoformat(),
                "channel": event.channel_name or event.channel_id,
                "action": entry.get("timer_action"),
                "decision": entry.get("action"),
            }
            movie = entry.get("movie_key")
            if isinstance(movie, str):
                airings.setdefault(movie, []).append(record)
            key = series_key(event.title, patterns)
            if key:
                by_series.setdefault(key, []).append(record)
        rows = []
        for include, label, created_at in service.registry.load_movie_includes_detailed():
            kind, _, suffix = include.partition(":")
            matches = airings.get(suffix, []) if kind == "movie" else by_series.get(suffix, [])
            upcoming = sorted(
                (item for item in matches if str(item["start"]) > now.isoformat()),
                key=lambda item: str(item["start"]),
            )
            rows.append(
                {
                    "key": include,
                    "label": label,
                    "kind": kind,
                    "created_at": created_at,
                    "airings": len(matches),
                    "upcoming": len(upcoming),
                    "next_start": upcoming[0]["start"] if upcoming else None,
                    "next_channel": upcoming[0]["channel"] if upcoming else None,
                    "next_plan": upcoming[0]["action"] if upcoming else None,
                }
            )
        return sorted(rows, key=lambda row: (str(row["label"]).casefold(), str(row["key"])))

    @app.post("/api/includes")
    async def post_includes(request: IncludeRequest):
        """Record operator-selected broadcasts and plan them immediately."""
        if not request.items:
            raise HTTPException(status_code=422, detail="no broadcasts selected")
        patterns = service.config.series.episode_patterns
        for item in request.items:
            key, label = include_key(item.label or item.key, item.key, patterns)
            service.registry.add_movie_include(key, label)
        service.bump_decisions()
        service.bump_timers()
        return {"added": len(request.items), "cycle": "next-scheduled"}

    @app.delete("/api/includes/{key}")
    async def delete_include(key: str):
        if not service.registry.remove_movie_include(key):
            raise HTTPException(status_code=404, detail=f"unknown include: {key}")
        service.bump_decisions()
        service.bump_timers()
        return {"removed": key}

    @app.get("/api/history")
    async def get_history():
        return service.registry.load_recent_operations()

    @app.get("/api/runs")
    async def get_runs(limit: int = 50):
        """One row per cycle: when it ran, how it ended, what it changed."""
        return [
            {
                "run_id": run.run_id,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "status": run.status,
                "trigger": run.trigger,
                "error": run.error,
                "added": run.added,
                "edited": run.edited,
                "deleted": run.deleted,
                "skipped": run.skipped,
                "epg_events": run.epg_events,
                "library_movies": run.library_movies,
                "managed_timers": run.managed_timers,
            }
            for run in service.run_history.recent(limit)
        ]

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str):
        run = service.run_history.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")
        return {
            "run_id": run.run_id,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "status": run.status,
            "trigger": run.trigger,
            "error": run.error,
            "error_detail": run.error_detail,
            "added": run.added,
            "edited": run.edited,
            "deleted": run.deleted,
            "skipped": run.skipped,
            "sections": run.sections,
            "conflicts": list(run.conflicts),
            "epg_events": run.epg_events,
            "library_movies": run.library_movies,
            "managed_timers": run.managed_timers,
            "operations": [
                {
                    "operation_id": operation.operation_id,
                    "event_key": operation.event_key,
                    "movie_key": operation.movie_key,
                    "action": operation.action,
                    "status": operation.status,
                    "error": operation.error,
                    "updated_at": operation.updated_at,
                }
                for operation in service.run_history.operations(run_id)
            ],
        }

    @app.get("/api/config")
    async def get_config(response: Response):
        response.headers["X-Config-Revision"] = _config_revision(service.config_path)
        return service.public_config()

    @app.put("/api/config")
    async def put_config(update: ConfigUpdate):
        if update.revision is not None:
            current = _config_revision(service.config_path)
            if current != update.revision:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "the configuration changed since the editor loaded it; "
                        "reload before saving"
                    ),
                )
        try:
            await service.update_config(update.yaml)
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # The file is saved and the service picks it up at once, but no cycle
        # starts: the next scheduled run applies it to the timers.
        return {
            "saved": True,
            "reconcile": "next-scheduled",
            # The file just changed, so the editor needs the new fingerprint or
            # its next save would look stale.
            "revision": _config_revision(service.config_path),
            "status": service.status(),
            "config": service.public_config(),
        }

    @app.post("/api/reconcile")
    async def post_reconcile():
        return await service.reconcile_once(trigger="manual")

    @app.post("/api/replan")
    async def post_replan(
        refresh_epg: bool = False,
        scan_library: bool = False,
        dry_run: bool = False,
    ):
        """Re-run classify, plan and commit against the stored inputs.

        A rule change touches neither the EPG snapshot nor the library, so both
        are reused by default. `dry_run` stops before anything is written and
        reports the plan instead.
        """
        return await service.reconcile_once(
            trigger="replan",
            refresh_epg=refresh_epg,
            scan_library=scan_library,
            commit=not dry_run,
        )

    @app.post("/api/chat/reconcile")
    async def post_chat_reconcile(confirmed: bool = False):
        """The cycle for a chat client: it has to say yes on the operator's behalf.

        The GUI button uses /api/reconcile directly - a click is the confirmation.
        A language model cannot click, so its own path demands the flag and
        refuses without it, returning the measured duration it should have quoted.
        """
        if not confirmed:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "a reconcile changes timers; call again with confirmed=true "
                        "after the operator agreed"
                    ),
                    "estimate": service.cycle_estimate(),
                    "freshness": service.freshness(),
                },
            )
        started = time.perf_counter()
        result = await service.reconcile_once(trigger="manual")
        result["took_seconds"] = round(time.perf_counter() - started, 1)
        return result

    # --- the film database ------------------------------------------------
    # Its marks belong to an account of this service, so they live here and the
    # client asks this origin. The rest of /movie-db/* is the container, which is
    # told who is signed in through headers it cannot get from a browser.

    def movie_mark_user(request: Request) -> User:
        user = auth.current_user(request)
        if user is None:
            raise HTTPException(status_code=401, detail="Anmeldung erforderlich")
        if user.role == ROLE_RO:
            # The film database is not part of the read-only menu; the tab is
            # hidden for that role and its data is refused here as well.
            raise HTTPException(
                status_code=403, detail="Kein Zugriff auf die Filmdatenbank"
            )
        return user

    def movie_tmdb_id(tmdb_id: int) -> int:
        if tmdb_id <= 0:
            raise HTTPException(status_code=400, detail="Ungültige Film-ID")
        return tmdb_id

    @app.get("/movie-db/api/me/user-data")
    async def get_movie_user_data(request: Request):
        user = movie_mark_user(request)
        return {
            "mine": {
                str(key): value
                for key, value in service.media_marks.mine(user.username).items()
            },
            "ratings": {
                str(key): value for key, value in service.media_marks.ratings().items()
            },
        }

    @app.put("/movie-db/api/me/movies/{tmdb_id}/rating", status_code=204)
    async def put_movie_rating(
        tmdb_id: int, payload: MovieRatingRequest, request: Request
    ) -> None:
        user = movie_mark_user(request)
        if not 1 <= payload.sterne <= 5:
            raise HTTPException(
                status_code=400, detail="Die Bewertung liegt zwischen 1 und 5 Sternen"
            )
        service.media_marks.set_rating(
            user.username, movie_tmdb_id(tmdb_id), payload.sterne
        )

    @app.put("/movie-db/api/me/movies/{tmdb_id}/watch-status", status_code=204)
    async def put_movie_watch_status(
        tmdb_id: int, payload: MovieStatusRequest, request: Request
    ) -> None:
        user = movie_mark_user(request)
        if payload.status not in MOVIE_STATUSES:
            raise HTTPException(status_code=400, detail="Unbekannter Status")
        if payload.status_at:
            try:
                datetime.strptime(payload.status_at, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="Das Statusdatum ist kein gültiges Datum"
                ) from exc
        status = None if payload.status == "neu" else payload.status
        service.media_marks.set_status(
            user.username, movie_tmdb_id(tmdb_id), status, payload.status_at
        )

    @app.put("/movie-db/api/me/movies/{tmdb_id}/note", status_code=204)
    async def put_movie_note(
        tmdb_id: int, payload: MovieNoteRequest, request: Request
    ) -> None:
        user = movie_mark_user(request)
        text = payload.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Die Notiz ist leer")
        service.media_marks.set_note(user.username, movie_tmdb_id(tmdb_id), text)

    @app.delete("/movie-db/api/me/movies/{tmdb_id}/note", status_code=204)
    async def delete_movie_note(tmdb_id: int, request: Request) -> None:
        user = movie_mark_user(request)
        service.media_marks.delete_note(user.username, movie_tmdb_id(tmdb_id))

    def movie_db_marks_filter(user: User, query: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Übersetzt die Marken-Filter in ID-Listen, die die Filmdatenbank versteht.

        Status und eigene Bewertung gehören dem Konto und liegen hier, die Filme
        drüben: der Proxy rechnet die eine Hälfte in die andere um. Alles andere
        geht unverändert weiter.
        """
        sentinel = "-1"  # keine positive TMDB-Kennung, also ein leeres Ergebnis
        status = next((value for key, value in query if key == "status" and value), "")
        rating_min = next(
            (value for key, value in query if key == "rating_min" and value), ""
        )
        sort = next((value for key, value in query if key == "sort" and value), "")
        rest = [
            (key, value)
            for key, value in query
            if key not in {"status", "rating_min", "order_ids"}
        ]
        include: list[int] | None = None
        if status in MOVIE_STATUSES and status == "neu":
            others = service.media_marks.ids_with_other_status(user.username, status)
            if others:
                rest.append(("exclude_ids", ",".join(str(entry) for entry in others)))
        elif status in MOVIE_STATUSES:
            include = service.media_marks.status_ids(user.username, status)
        try:
            minimum = int(float(rating_min))
        except (TypeError, ValueError):
            minimum = 0
        if 1 <= minimum <= 5:
            rated = set(service.media_marks.rated_ids(user.username, minimum))
            # Zwei Filter zugleich schneiden sich; die Filmdatenbank bekommt das
            # Ergebnis als eine Liste.
            include = sorted(rated if include is None else rated.intersection(include))
        if include is not None:
            # "neu" ist die Abwesenheit einer Marke: dort zählt die Ausschlussliste.
            rest.append(
                ("ids", ",".join(str(entry) for entry in include) or sentinel)
            )
        if sort == "bewertung":
            ranked = service.media_marks.ids_by_average()
            rest.append(("order_ids", ",".join(str(entry) for entry in ranked) or sentinel))
        return rest

    @app.api_route(
        "/movie-db/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        include_in_schema=False,
    )
    async def proxy_movie_db(path: str, request: Request):
        user = auth.current_user(request)
        if user is not None and user.role == ROLE_RO:
            # Neither the page nor its API: the read-only role does not have the film
            # database in its menu.
            return JSONResponse(
                {"detail": "Kein Zugriff auf die Filmdatenbank"}, status_code=403
            )
        if path.startswith("api/") and user is None:
            return JSONResponse({"detail": "Anmeldung erforderlich"}, status_code=401)
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in _MOVIE_DB_DROP_HEADERS
            and not key.lower().startswith("x-user-")
        }
        if user is not None:
            headers.update(auth.movie_db_user_headers(user))
        query = request.query_params.multi_items()
        if user is not None and path in {"api/collection", "api/collection/count"}:
            query = movie_db_marks_filter(user, query)
        try:
            answer = await movie_db_client().request(
                request.method,
                "/" + path,
                params=query,
                content=await request.body(),
                headers=headers,
            )
        except httpx.HTTPError as exc:
            return JSONResponse(
                {"detail": f"Filmdatenbank nicht erreichbar: {exc}"}, status_code=502
            )
        return Response(
            content=answer.content,
            status_code=answer.status_code,
            headers={
                key: value
                for key, value in answer.headers.items()
                if key.lower() not in _MOVIE_DB_DROP_HEADERS
            },
        )

    if static_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    async def get_index():
        if index_file.is_file():
            # The asset names carry the build hash; the HTML that references
            # them must never be served from a heuristic cache, or a deploy
            # keeps the old bundle in an open tab.
            return FileResponse(index_file, headers={"Cache-Control": "no-cache"})
        return JSONResponse({"message": "Frontend is not built yet", "status": service.last_status})

    return app
