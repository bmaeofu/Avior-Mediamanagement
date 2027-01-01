"""Prepared procedures for a chat client.

A language model must not query 16,000 EPG rows and a 67,000-file library itself.
Each entry below is a fixed procedure with a documented parameter list and a
stable result shape; the model only chooses the parameters and phrases the
result. `GET /api/procedures` serves this catalogue, so a client can be
configured directly from the running service so it never goes stale.
"""

from __future__ import annotations

import difflib
import time

import re
import collections
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Sequence

from . import dataquery
from . import mediathek_taxonomy as mediathek_taxonomy
from .domain import SKIP_AIRING_ENDED, SKIP_TIMER_MISSING_ON_AIR, EpgEvent
from .content_genres import first_for_sort, values_from_stored
from .genres import directory_genre, library_genre, matches
from .rules import (
    _marker_match,
    episode_in_season_number,
    episode_marker,
    season_from_path,
    season_number,
    series_key,
    series_label,
)
from .library import MovieFile, normalize_title, sidecar_series_fields
from .probe import audio_layout
from .series_catalog import EpisodeGuide, _title_lookup_keys, episode_title_key

# The three sources a question can draw on.
SCOPES = ("all", "library", "epg", "timer")
_EPISODE_ORDERS = ("inventory", "first_aired", "first_aired_owned", "recorded", "number")

PROCEDURES: list[dict[str, object]] = [
    {
        "name": "lookup",
        "path": "/api/lookup",
        "summary": "One title or series across the library, the EPG and the timers.",
        "description": (
            "Answers 'do we have it', 'is it planned' and 'when does it air' for a "
            "fragment of a title or a series name. Sources are merged by title, so a "
            "recording, an upcoming airing and a timer for the same work appear as one "
            "match. The verdict is computed here, never guessed: planned, have_it, "
            "airing_not_planned or not_found."
        ),
        "parameters": [
            {
                "name": "q",
                "type": "string",
                "required": True,
                "description": "Title fragment or series name, case-insensitive. 'stralsund' finds every Stralsund airing.",
            },
            {
                "name": "scope",
                "type": "string",
                "required": False,
                "default": "all",
                "values": list(SCOPES),
                "description": "Which sources to consult: all, library, epg or timer.",
            },
            {
                "name": "kind",
                "type": "string",
                "required": False,
                "values": ["krimi", "spielfilm", "doku"],
                "description": "Genre filter on the EPG Info line. Empty means any kind.",
            },
            {
                "name": "from",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "First day of airings and timers to consider. Empty means from today.",
            },
            {
                "name": "to",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "Last day of airings and timers to consider. Empty means no upper bound.",
            },
            {
                "name": "only_missing",
                "type": "boolean",
                "required": False,
                "default": False,
                "description": (
                    "Keep only works that air but have neither a timer nor a recording. "
                    "Leave it off unless the operator asks what is still missing - it "
                    "hides everything already planned or recorded."
                ),
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 20,
                "description": "Maximum matches, 1 to 100.",
            },
        ],
        "returns": {
            "query": "the query as given",
            "matches": [
                {
                    "title": "display title of the work",
                    "key": "normalised identity, the key the service uses",
                    "kind": "movie or series, from the EPG title",
                    "is_series": "whether the EPG title carries an episode marker",
                    "library": {
                        "count": "recordings found",
                        "best": "highest resolution, e.g. 1920x1080",
                        "audio": "channel count of the best recording",
                        "path": "one example path, for the operator",
                    },
                    "epg": {
                        "airings": "matching airings in the window",
                        "next_start": "ISO datetime of the next one, null when none",
                        "next_channel": "channel of the next one",
                        "rule": "the rule decision for it: include, exclude, unresolved",
                    },
                    "timer": {
                        "planned": "true when a timer exists for a future airing",
                        "next_start": "ISO datetime of the planned recording",
                        "channel": "channel of the planned recording",
                        "reason": "why the plan does or does not schedule it",
                    },
                    "verdict": "planned | have_it | airing_not_planned | not_found",
                }
            ],
            "truncated": "true when more matches existed than the limit allowed",
            "filtered_out": "matches hidden by only_missing; 0 when it was off",
            "hint": "present when only_missing emptied the result",
        },
    },
    {
        "name": "plan_summary",
        "path": "/api/plan-summary",
        "summary": "What the last plan did with every airing, and why.",
        "description": (
            "Counts the last plan. The question names the field: "
            "'prevented because an acceptable copy exists' -> "
            "prevented_by_acceptable_copy; 'prevented by the timer cap' -> "
            "prevented_by_timer_cap; 'prevented because it had started' -> "
            "prevented_by_started_airing; 'newly planned' -> added; 'timer already "
            "exists' -> kept. `decisions` is the number of airings in the snapshot, "
            "not a number of recordings - never use it as an answer about "
            "recordings. No parameters."
        ),
        "parameters": [],
        "returns": {
            "prevented_by_acceptable_copy": "airings not recorded because an acceptable copy is in the library - this is the answer to that question",
            "prevented_by_acceptable_copy_detail": "the same count split by reason",
            "prevented_by_timer_cap": "airings not recorded because the movie already has its two timers",
            "prevented_by_started_airing": "airings that had already ended, or were on air without a timer",
            "added": "timers this plan creates",
            "kept": "airings whose timer already exists",
            "decisions": "airings in the snapshot",
            "by_action": "how many airings each action got",
            "skipped_by_reason": "the skip reasons with their counts",
            "reasons": "the most frequent reasons across all actions",
        },
    },
    {
        "name": "series_episodes",
        "path": "/api/series-episodes",
        "summary": "Every episode of one series: in the library, planned, upcoming.",
        "description": (
            "Answers 'is the film X in the media library' for a series, 'which "
            "episodes of X exist' and 'how many seasons with how many episodes'. "
            "For the latest released episodes use first_aired, or first_aired_owned "
            "for releases in the library. Neither includes future or undated episodes. "
            "Use recorded for recent recordings and number for highest episode numbers. "
            "Those orders return only one paged list, rows. The default inventory returns library "
            "(recordings with path), planned (timers), airing (upcoming broadcasts "
            "with their rule decision), and per-season counts in `seasons`, "
            "`season_count`, `episodes_without_season` plus the cached guide "
            "distribution in `guide_seasons`/`guide_episode_count` when available. "
            "Counting one list means answering from that list, not from memory."
        ),
        "parameters": [
            {
                "name": "name",
                "type": "string",
                "required": True,
                "description": "Series name as the operator writes it, e.g. 'Kommissar Van der Valk'.",
            },
            {
                "name": "order",
                "type": "string",
                "required": False,
                "default": "inventory",
                "values": list(_EPISODE_ORDERS),
                "description": (
                    "inventory: library, planned and airing lists; first_aired: latest releases "
                    "with library availability; first_aired_owned: latest releases held; "
                    "recorded: newest recordings; number: highest known library episode numbers."
                ),
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 100,
                "description": "Maximum rows per list, 1 to 500.",
            },
        ],
        "returns": {
            "series": "the series name as recognised",
            "key": "its normalised identity",
            "library_count": "episodes recorded",
            "planned_count": "episodes with a timer",
            "airing_count": "episodes still to air",
            "seasons": "library episodes grouped by season: [{season, episodes}]",
            "season_count": "number of seasons present in the library",
            "episodes_without_season": "library rows whose season could not be determined",
            "guide_seasons": "complete season/episode distribution from the cached episode guide, when available",
            "guide_episode_count": "episodes in the cached guide, 0 when no guide is available",
            "order": "selected non-inventory order",
            "rows": "non-inventory episodes, newest or highest first; release rows include first_aired and in_library",
            "total": "matching rows before paging",
            "returned": "number of rows on this page",
            "offset": "number of rows skipped",
            "limit": "maximum rows on this page",
            "undated_count": "guide entries without a release date, or library episodes without a date for recorded",
            "library": "name, path and resolution per recording",
            "planned": "start, channel and title per timer",
            "airing": "start, channel, title, rule and plan per broadcast",
        },
    },
    {
        "name": "include_broadcast",
        "path": "/api/includes",
        "method": "POST",
        "summary": "Propose a broadcast for the operator to confirm.",
        "description": (
            "Use only after the operator explicitly asks to record something - "
            "'bitte aufnehmen', 'dann plane die Aufnahme'. This read-only tool "
            "does not save an include or create a timer. Ask the operator to confirm "
            "the proposal in the interface. Pass the exact title, start (YYYY-MM-DD) and channel "
            "when the answer named them. If the title is not found or ambiguous, "
            "say so and include nothing."
        ),
        "parameters": [
            {
                "name": "title",
                "type": "string",
                "required": True,
                "description": "The title exactly as it appeared in the tool result.",
            },
            {
                "name": "start",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "The day of the airing, to pick between several.",
            },
            {
                "name": "channel",
                "type": "string",
                "required": False,
                "description": "Channel name or part of it, to pick between several.",
            },
        ],
        "returns": {
            "included": "always false; the operator must confirm separately",
            "proposal": "the work's key and label when the match is unambiguous",
            "matches": "how many airings matched the title",
            "note": "what happens next",
        },
    },
    {
        "name": "service_status",
        "path": "/api/status",
        "summary": "When the last cycle ran, when the EPG and the library were read.",
        "description": (
            "Answers 'wann wurde zuletzt geplant', 'wann wurde der EPG aktualisiert', "
            "'wie viele Timer verwalten wir' and similar questions about the service "
            "itself. No parameters: it always describes the current state."
        ),
        "parameters": [],
        "returns": {
            "last_cycle": {
                "at": "when the last reconciliation started",
                "status": "ok, error or configuration-required",
                "seconds": "how long it took",
                "timers_added": "timers created in that cycle",
                "timers_deleted": "timers removed in that cycle",
                "timers_skipped": "airings it deliberately did not record",
            },
            "epg": {
                "refreshed_at": "when the snapshot was read from DVBMS",
                "events": "events in the snapshot",
                "refresh_interval_hours": "how long the snapshot stays valid",
            },
            "library": {"scanned_at": "when the library index was built", "movies": "recordings indexed"},
            "timers": {"managed": "timers this service owns"},
            "next_run": {"at": "when the next automatic cycle starts", "schedule_at": "the configured daily time"},
            "freshness": "stale flag, reasons and the measured duration of a cycle",
            "last_error": "the message of the last failed cycle, null when it succeeded",
        },
    },
    {
        "name": "reconcile",
        "path": "/api/chat/reconcile",
        "method": "POST",
        "summary": "Run one cycle now, after the operator confirmed it.",
        "description": (
            "Refreshes the EPG when due, rescans the library, classifies again and "
            "reconciles the timers. Every read procedure reports a 'freshness' block; "
            "when it says stale, say so and offer this, but never call it before the "
            "operator agreed - it changes timers in DVBMS. Tell them how long it takes "
            "first: 'freshness.reconcile_estimate.label' carries the measured duration "
            "of the last cycle."
        ),
        "parameters": [
            {
                "name": "confirmed",
                "type": "boolean",
                "required": True,
                "description": (
                    "True only after the operator answered yes to the offer. The "
                    "endpoint itself refuses without it."
                ),
            },
        ],
        "returns": {
            "status": "ok, error or configuration-required",
            "cycle_estimate": "seconds and a label before the run",
            "timings": "measured seconds per phase of this run",
            "timers_added": "timers created",
            "timers_deleted": "timers removed",
            "last_error": "the failure, when status is error",
        },
    },
    {
        "name": "library_search",
        "path": "/api/library",
        "summary": "Search the recordings the service holds with every Media-Library filter.",
        "description": (
            "Searches the library index built by the last cycle and supports every "
            "filter of the Media Library and Overview: title, media-path bucket "
            "(`kind`), canonical Genre (`content_genre`), resolution, audio layout "
            "(`audio`, e.g. 5.1 or 2.0), duration, production year, recording date, "
            "IMDb rating, TMDb rating, own 1-5 rating, log status, mark status and "
            "sorting. Recordings that are still on the recording drive (Aufnahme-Laufwerk, "
            "recording pool) are included in every search with log_status 'pending' and "
            "the name Avior-Go will give them - say so in an answer ('recorded, not yet "
            "in the library'). log_status 'pending' lists only the recording drive. "
            "Read-only."
        ),
        "parameters": [
            {
                "name": "q",
                "type": "string",
                "required": False,
                "description": (
                    "Title fragment, case-insensitive. Empty means no title filter. "
                    "Use `content_genre` for a real genre."
                ),
            },
            {
                "name": "kind",
                "type": "string",
                "required": False,
                "values": ["krimi", "doku", "spielfilm", "serie", "musik", "unterhaltung"],
                "description": (
                    "Media path bucket (Mediapfad), not a canonical genre. Values "
                    "match the recording's directory/Info line, e.g. krimi or doku."
                ),
            },
            {
                "name": "content_genre",
                "type": "string",
                "required": False,
                "description": (
                    "Canonical genre from the Genre filter, e.g. Krimi, Drama, "
                    "Dokumentarfilm, Science Fiction, Thriller, Action, Komödie. "
                    "Case-insensitive exact match."
                ),
            },
            {
                "name": "program_type",
                "type": "string",
                "required": False,
                "values": list(mediathek_taxonomy.TYPES),
                "description": (
                    "Fixed programme type from the Type filter, e.g. Spielfilm, "
                    "Fernsehfilm, Dokumentation, Serie, Musiksendung. "
                    "Case-insensitive exact match against the recording's metadata."
                ),
            },
            {
                "name": "resolution",
                "type": "string",
                "required": False,
                "description": "Exact resolution as shown in the filter, e.g. 1920x1080 or 1280x720.",
            },
            {
                "name": "audio",
                "type": "string",
                "required": False,
                "values": ["5.1", "2.0", "1.0"],
                "description": (
                    "Audio layout of the recording, e.g. '5.1' or '2.0'. Use this "
                    "for '5.1 Audio'; `audio_channels` in query is the numeric "
                    "track count (6 for 5.1)."
                ),
            },
            {
                "name": "log_status",
                "type": "string",
                "required": False,
                "values": ["current", "outdated", "missing", "unknown", "pending"],
                "description": (
                    "Log state from the Avior log / library scan; 'pending' = still "
                    "on the recording drive (Aufnahme-Laufwerk)."
                ),
            },
            {
                "name": "from_date",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "Earliest recording date (broadcast date), inclusive.",
            },
            {
                "name": "to_date",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "Latest recording date, inclusive.",
            },
            {
                "name": "year_from",
                "type": "integer",
                "required": False,
                "description": "Earliest production/release year of the work.",
            },
            {
                "name": "year_to",
                "type": "integer",
                "required": False,
                "description": "Latest production/release year of the work.",
            },
            {
                "name": "min_minutes",
                "type": "integer",
                "required": False,
                "description": "Shortest runtime in minutes, inclusive.",
            },
            {
                "name": "max_minutes",
                "type": "integer",
                "required": False,
                "description": "Longest runtime in minutes, inclusive.",
            },
            {
                "name": "min_rating",
                "type": "number",
                "required": False,
                "description": "Lowest IMDb rating 0-10, inclusive.",
            },
            {
                "name": "max_rating",
                "type": "number",
                "required": False,
                "description": "Highest IMDb rating 0-10, inclusive.",
            },
            {
                "name": "min_votes",
                "type": "integer",
                "required": False,
                "description": "Minimum IMDb vote count, nonnegative and inclusive. Excludes unknown counts.",
            },
            {
                "name": "max_votes",
                "type": "integer",
                "required": False,
                "description": "Maximum IMDb vote count, nonnegative and inclusive. Excludes unknown counts.",
            },
            {
                "name": "min_mark_rating",
                "type": "number",
                "required": False,
                "description": "Lowest own account rating 1-5 stars, inclusive.",
            },
            {
                "name": "max_mark_rating",
                "type": "number",
                "required": False,
                "description": "Highest own account rating 1-5 stars, inclusive.",
            },
            {
                "name": "min_tmdb_rating",
                "type": "number",
                "required": False,
                "description": "Lowest TMDb rating 0-10, inclusive.",
            },
            {
                "name": "max_tmdb_rating",
                "type": "number",
                "required": False,
                "description": "Highest TMDb rating 0-10, inclusive.",
            },
            {
                "name": "mark_status",
                "type": "string",
                "required": False,
                "values": ["neu", "schauen", "gesehen", "kein_interesse", "not_seen"],
                "description": (
                    "Account status filter: neu, schauen, gesehen, kein_interesse, "
                    "or not_seen (negation of gesehen)."
                ),
            },
            {
                "name": "days",
                "type": "integer",
                "required": False,
                "description": (
                    "Only recordings whose file changed within this many days. Use "
                    "it for 'added this week' - without it the answer is the whole "
                    "library, not the new arrivals."
                ),
            },
            {
                "name": "sort",
                "type": "string",
                "required": False,
                "description": (
                    "Result order: name, name-desc, year, year-desc, content_genre, "
                    "content_genre-desc, log, log-desc, length, length-desc, "
                    "resolution, resolution-desc, audio, audio-desc, errors, "
                    "errors-desc, imdb, imdb-desc, imdb_votes, imdb_votes-desc, "
                    "recorded, recorded-desc, episode, episode-desc. Empty keeps name."
                ),
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 50,
                "description": "Maximum recordings returned, 1 to 500.",
            },
            {
                "name": "offset",
                "type": "integer",
                "required": False,
                "default": 0,
                "description": "Number of matching recordings to skip before returning rows.",
            },
        ],
        "returns": {
            "query": "the title fragment as given",
            "kind": "the media-path bucket filter as given",
            "content_genre": "the canonical genre filter as given",
            "total": "every recording that matches - answer counting questions with this",
            "returned": "how many rows the list below holds, capped by limit",
            "rendered": (
                "with `days`: the finished 'what was added' answer as text - print it "
                "unchanged instead of rebuilding the list"
            ),
            "genres_known": "recordings whose genre is known from the Info line or the directory",
            "ignored_query": "the title fragment that was dropped because it only named the genre",
            "hint": "present when the request cannot be answered from the index",
            "scanned_at": "when the index was last built",
            "recordings": [
                {
                    "name": "file name without extension",
                    "path": "absolute path inside the container",
                    "genre": "media-path bucket (Mediapfad)",
                    "content_genres": "canonical genres of the recording",
                    "year": "production year of the work",
                    "width": "pixels, null when the log did not state it",
                    "height": "pixels, null when the log did not state it",
                    "resolution": "e.g. 1920x1080",
                    "audio": "audio layout, e.g. 5.1 or 2.0",
                    "audio_channels": "channel counts per track",
                    "errors": "recorded error count from the log",
                    "imdb_rating": "IMDb rating 0-10 when known",
                    "imdb_votes": "IMDb vote count or null when unknown",
                    "tmdb_rating": "TMDb rating 0-10 when known",
                    "log_status": "current, outdated, missing or unknown",
                    "recorded_at": "recording date",
                    "duration_minutes": "runtime, null when unknown",
                }
            ],
        },
    },
    {
        "name": "mediathek_search",
        "path": "/api/mediathek",
        "summary": "Search the MediathekViewWeb catalogue (streaming offers, not recordings).",
        "description": (
            "Answers 'is this available in the Mediathek', 'which films are streaming "
            "in the Mediathek right now' and similar availability questions. This is "
            "the broadcasters' streaming catalogue (MediathekViewWeb), not the Media-"
            "Library: a hit here is watchable online, not recorded and has no recording "
            "path. Never use library_search for a Mediathek question. Rows carry the "
            "library's IMDb rating where the title is already in the library. For "
            "Spielfilm questions use the fixed `type: Spielfilm` filter; the "
            "broadcaster topic list is a separate sender-maintained dimension "
            "(`Spielfilm`, `Spielfilm-Highlights`, `Spielfilme`, `Spielfilme für "
            "Familien`) and must not be combined with it unless a topic was asked for. "
            "The broadcast date is filterable with `from_date`/`to_date` (YYYY-MM-DD) "
            "and shown as the 'Aired'/'Ausgestrahlt' column; when the operator asks "
            "about future or date-bound broadcasts, pass `future: true` together "
            "with the date bounds instead of listing all upcoming offers unfiltered."
        ),
        "parameters": [
            {
                "name": "q",
                "type": "string",
                "required": False,
                "default": "",
                "description": (
                    "Optional search text. Supports quoted phrases, `|` for OR, "
                    "`!term` to exclude locally, and field prefixes `channel:`, "
                    "`topic:`, `title:` and `description:` (for example "
                    "`topic:Spielfilm`, `channel:3Sat`, `title:Tatort`). Omit for "
                    "the current Mediathek offers; combine with the explicit "
                    "channel, topic, duration, broadcast-date, future and rating filters."
                ),
            },
            {
                "name": "channel",
                "type": "string",
                "required": False,
                "description": (
                    "Only offers from this sender as listed in the Mediathek channel "
                    "list (e.g. `3Sat`, `ZDF`, `ARD`, `ARTE.DE`). This is a MVW "
                    "sender name, not necessarily the EPG channel name."
                ),
            },
            {
                "name": "topic",
                "type": "string",
                "required": False,
                "description": (
                    "Only offers in this broadcaster topic as listed by MVW. "
                    "Examples: `Spielfilm`, `Spielfilm-Highlights`, `Spielfilme`, "
                    "`Spielfilme für Familien`, `Tatort`. Set this only when the "
                    "operator explicitly asks for a sender topic; for questions about "
                    "Spielfilme or Spielfilm-Charakter use `type: Spielfilm` instead. "
                    "Topics are sender-maintained categories, not content genres."
                ),
            },
            {
                "name": "genre",
                "type": "string",
                "required": False,
                "description": (
                    "Fixed content-genre filter, classified locally after an MVW "
                    "prefilter. Allowed: "
                    + ", ".join(mediathek_taxonomy.GENRES)
                    + "."
                ),
            },
            {
                "name": "type",
                "type": "string",
                "required": False,
                "description": (
                    "Fixed programme-type filter, classified locally after an MVW "
                    "prefilter. Allowed: "
                    + ", ".join(mediathek_taxonomy.TYPES)
                    + "."
                ),
            },
            {
                "name": "min_minutes",
                "type": "number",
                "required": False,
                "description": "Only offers at least this many minutes long.",
            },
            {
                "name": "max_minutes",
                "type": "number",
                "required": False,
                "description": "Only offers at most this many minutes long.",
            },
            {
                "name": "min_rating",
                "type": "number",
                "required": False,
                "description": "Only offers whose library IMDb rating is at least this (omit for any).",
            },
            {
                "name": "max_rating",
                "type": "number",
                "required": False,
                "description": "Only offers whose library IMDb rating is at most this (omit for any).",
            },
            {
                "name": "from_date",
                "type": "string",
                "required": False,
                "description": (
                    "Only offers broadcast on or after this date (YYYY-MM-DD); "
                    "matches the Mediathek column 'Aired'/'Ausgestrahlt'. Dates "
                    "are calendar days in the service timezone, not UTC day "
                    "boundaries. Combine with `future: true` when the operator "
                    "asks about future broadcasts."
                ),
            },
            {
                "name": "to_date",
                "type": "string",
                "required": False,
                "description": (
                    "Only offers broadcast on or before this date (YYYY-MM-DD), "
                    "inclusive; an open end keeps every later offer. Combine "
                    "with `from_date` and `future: true` for date-bound future questions."
                ),
            },
            {
                "name": "future",
                "type": "boolean",
                "required": False,
                "default": False,
                "description": (
                    "Include upcoming broadcasts in addition to the offers "
                    "already available (default: only available ones). This "
                    "widens the set - it never restricts it to future-only."
                ),
            },
            {
                "name": "sort",
                "type": "string",
                "required": False,
                "default": "recorded-desc",
                "description": (
                     "Sort order: `recorded-desc`, `recorded`, `title`, `title-desc`, "
                     "`channel`, `topic`, `length`, `length-desc`, `imdb-desc`, `imdb`, "
                     "`genres`, `genres-desc`, `types`, `types-desc`."
                ),
            },
            {
                "name": "offset",
                "type": "integer",
                "required": False,
                "default": 0,
                "description": "Number of matching offers to skip (use for later pages).",
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 20,
                "description": "Maximum offers returned, 1 to 100.",
            },
        ],
        "returns": {
            "total": (
                "every offer that matches - answer counting questions with this, "
                "not with the number of rows you list yourself"
            ),
            "total_exact": (
                "false when the count cannot be proven complete - the upstream "
                "candidate set was capped or a local index is still building; "
                "then `total` is a lower bound and a warning explains the gap"
            ),
            "returned": "how many rows the page below holds, capped by limit",
            "limit": "the limit that was applied",
            "warnings": (
                "terms MVW could not evaluate (e.g. unsupported field prefixes), "
                "plus the reason whenever `total_exact` is false"
            ),
            "rows": [
                {
                    "title": "offer title as listed by the sender",
                    "channel": "sender",
                    "topic": "topic as listed",
                    "recorded_at": "broadcast date/time, ISO",
                    "duration_minutes": "runtime in minutes",
                    "imdb_rating": "library IMDb rating or null",
                    "imdb_votes": "votes or null",
                    "url_website": "sender page for the offer",
                    "genres": "fixed content genres classified from the offer metadata",
                    "types": "fixed programme types classified from the offer metadata",
                }
            ],
        },
    },
    {
        "name": "film_db_search",
        "path": "/movie-db/api/collection",
        "summary": "Search the film database (Filmdatenbank) with every filter of its collection view.",
        "description": (
            "Searches the curated film database - films and series with TMDB/IMDb "
            "data, cast, directors, countries, genres, runtime, ratings and the "
            "account's marks - not the Media Library recordings. Use this for "
            "'In welchen Filmen spielt X mit' (schauspieler), films by a director "
            "or from a country, genre collections, ratings, runtime, year, status "
            "or type film/series. Results are film-database entries without "
            "recording paths; never present them as recordings. Counts come from "
            "`total`, rows from `rows`."
        ),
        "parameters": [
            {
                "name": "q",
                "type": "string",
                "required": False,
                "description": "Title fragment, case-insensitive.",
            },
            {
                "name": "text",
                "type": "string",
                "required": False,
                "description": "Free-text search across title, directors, writers, cast and country.",
            },
            {
                "name": "schauspieler",
                "type": "string",
                "required": False,
                "description": "Actor name fragment in the cast. Use for 'In welchen Filmen spielt Michael Caine mit'.",
            },
            {
                "name": "regisseur",
                "type": "string",
                "required": False,
                "description": "Director name fragment.",
            },
            {
                "name": "genre",
                "type": "string",
                "required": False,
                "description": "Genre name, e.g. Drama, Krimi, Komödie, Science Fiction, Action, Dokumentarfilm.",
            },
            {
                "name": "land",
                "type": "string",
                "required": False,
                "description": "Country name, e.g. Deutschland, USA, Großbritannien.",
            },
            {
                "name": "jahr",
                "type": "integer",
                "required": False,
                "description": "Exact production/release year.",
            },
            {
                "name": "jahr_min",
                "type": "integer",
                "required": False,
                "description": "Earliest release year, inclusive. Use year bounds instead of jahr for ranges.",
            },
            {
                "name": "jahr_max",
                "type": "integer",
                "required": False,
                "description": "Latest release year, inclusive.",
            },
            {
                "name": "tmdb_min",
                "type": "number",
                "required": False,
                "description": "Lowest TMDB rating 0-10, inclusive.",
            },
            {
                "name": "tmdb_max",
                "type": "number",
                "required": False,
                "description": "Highest TMDB rating 0-10, inclusive.",
            },
            {
                "name": "imdb_min",
                "type": "number",
                "required": False,
                "description": "Lowest IMDb rating 0-10, inclusive.",
            },
            {
                "name": "imdb_max",
                "type": "number",
                "required": False,
                "description": "Highest IMDb rating 0-10, inclusive.",
            },
            {
                "name": "imdb_stimmen_min",
                "type": "integer",
                "required": False,
                "description": "Minimum IMDb vote count, nonnegative and inclusive. Excludes unknown counts.",
            },
            {
                "name": "imdb_stimmen_max",
                "type": "integer",
                "required": False,
                "description": "Maximum IMDb vote count, nonnegative and inclusive. Excludes unknown counts.",
            },
            {
                "name": "rating_min",
                "type": "number",
                "required": False,
                "description": "Lowest own account rating 1-5 stars, inclusive.",
            },
            {
                "name": "rating_max",
                "type": "number",
                "required": False,
                "description": "Highest own account rating 1-5 stars, inclusive.",
            },
            {
                "name": "status",
                "type": "string",
                "required": False,
                "values": ["neu", "schauen", "gesehen", "kein_interesse"],
                "description": "Account watch status: neu, schauen, gesehen or kein_interesse.",
            },
            {
                "name": "medientyp",
                "type": "string",
                "required": False,
                "description": "Only films or only series.",
            },
            {
                "name": "runtime_min",
                "type": "integer",
                "required": False,
                "description": "Shortest runtime in minutes, inclusive.",
            },
            {
                "name": "runtime_max",
                "type": "integer",
                "required": False,
                "description": "Longest runtime in minutes, inclusive.",
            },
            {
                "name": "fehlt",
                "type": "string",
                "required": False,
                "description": (
                    "Comma list of missing metadata fields: jahr, poster, overview, "
                    "land, regisseure, autoren, cast, imdb_bewertung, laufzeit. "
                    "Matches entries missing at least one of them."
                ),
            },
            {
                "name": "sort",
                "type": "string",
                "required": False,
                "values": [
                    "zuletzt_hinzugefuegt",
                    "titel",
                    "jahr",
                    "bewertung",
                    "tmdb_bewertung",
                    "imdb_bewertung",
                    "imdb_stimmen_aufsteigend",
                    "imdb_stimmen_absteigend",
                    "laufzeit_aufsteigend",
                    "laufzeit_absteigend",
                ],
                "description": "Sort order of the film database list.",
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 30,
                "description": "Maximum entries returned, 1 to 500.",
            },
            {
                "name": "offset",
                "type": "integer",
                "required": False,
                "default": 0,
                "description": "Number of matching entries to skip before returning rows.",
            },
        ],
        "returns": {
            "total": "every matching film-database entry - answer counting questions with this",
            "returned": "how many rows the list below holds, capped by limit",
            "limit": "the applied limit",
            "offset": "the applied offset",
            "rows": [
                {
                    "tmdb_id": "TMDB id, negative for manual entries",
                    "title": "title in the film database",
                    "year": "release year or null",
                    "media_type": "film or serie",
                    "genres": "list of genre names",
                    "countries": "list of countries",
                    "directors": "list of directors",
                    "cast": "first cast names",
                    "runtime_minutes": "runtime in minutes or null",
                    "tmdb_rating": "TMDB rating 0-10 or null",
                    "imdb_rating": "IMDb rating 0-10 or null",
                    "imdb_votes": "IMDb vote count or null when unknown",
                    "my_rating": "account's own rating 1-5 or null",
                    "my_status": "account's status or null",
                }
            ],
        },
    },
    {
        "name": "planned_recordings",
        "path": "/api/planned",
        "summary": "Timers inside a date range, with their metadata.",
        "description": (
            "Answers 'which recordings are planned today / next week'. Returns the "
            "open timers with the metadata the plan carries: title, subtitle, "
            "channel, start, runtime and the reason the timer exists."
        ),
        "parameters": [
            {
                "name": "from",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "First day. Empty means today.",
            },
            {
                "name": "to",
                "type": "string",
                "required": False,
                "format": "YYYY-MM-DD",
                "description": "Last day. Empty means from plus six days.",
            },
            {
                "name": "kind",
                "type": "string",
                "required": False,
                "values": ["krimi", "spielfilm", "doku"],
                "description": (
                    "Programme-kind filter on the Info line (spielfilm, krimi, doku), "
                    "not a content genre."
                ),
            },
            {
                "name": "channel",
                "type": "string",
                "required": False,
                "description": (
                    "Channel name or part of it, case-insensitive: 'arte' finds "
                    "ARTE HD. Use it whenever the question names a channel; the "
                    "rows come back already filtered."
                ),
            },
            {
                "name": "q",
                "type": "string",
                "required": False,
                "description": (
                    "Title or series fragment, case-insensitive: 'van der Valk' "
                    "keeps the timers of that series. Empty means every title."
                ),
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 100,
                "description": "Maximum timers, 1 to 500.",
            },
        ],
        "returns": {
            "from": "first day of the window",
            "to": "last day of the window",
            "count": "timers returned",
            "new_count": "timers whose film is not in the library",
            "new": "the rows whose film is not in the library, ready to list",
            "existing": "the rows whose film is in the library and is recorded anyway, with `reason`",
            "rendered": "the same two lists as text - print this instead of re-reading the rows",
            "reasons": "how many timers name which reason, most frequent first",
            "in_library_count": "timers whose film already has a recording",
            "truncated": "true when the limit cut the list",
            "timers": [
                {
                    "start": "ISO datetime",
                    "channel": "channel name",
                    "title": "the airing's title",
                    "subtitle": "Info line, usually genre and production year",
                    "runtime_minutes": "from the timer",
                    "reason": "why the service scheduled it",
                }
            ],
        },
    },
    {
        "name": "recommend_films",
        "path": "/api/library",
        "summary": "Library films worth watching, by IMDb rating, minus what the account settled.",
        "description": (
            "Answers 'which films should I watch' from the recordings the service "
            "holds. The rating is the IMDb value the film database scraped, never "
            "estimated. Works the signed-in account marked as seen, wanted or not "
            "interesting are left out, and each copy of one film counts once. A "
            "film without a rating in the film database is not recommended - say so "
            "instead of guessing a number."
        ),
        "parameters": [
            {
                "name": "min_rating",
                "type": "number",
                "required": False,
                "default": 7,
                "description": "Lowest IMDb rating, 0 to 10. 'ab 7' means 7.",
            },
            {
                "name": "limit",
                "type": "integer",
                "required": False,
                "default": 5,
                "description": "Maximum films returned, 1 to 50.",
            },
        ],
        "returns": {
            "min_rating": "the threshold used",
            "total": "films above it that the account has not settled",
            "excluded_seen": "how many were dropped because the account marked them seen",
            "excluded_wanted": "how many because they are wanted or marked not interesting",
            "without_rating": "recordings the film database has no rating for",
            "films": [
                {
                    "title": "the film's title",
                    "year": "release year, null when unknown",
                    "imdb_rating": "IMDb value, one decimal",
                    "imdb_votes": "IMDb vote count or null when unknown",
                    "path": "one recording the operator can play",
                }
            ],
        },
    },
]


PROCEDURES.append(
    {
        "name": "query",
        "path": "/api/query",
        "summary": (
            "A read-only query over recordings, series, EPG decisions and timers "
            "with allow-listed fields - for questions no fixed procedure answers "
            "(years, genres, durations, combinations, counts)."
        ),
        "description": dataquery.describe(),
        "returns": (
            "total (every match before the limit), returned, limit, truncated "
            "and rows; with group_by one row per value plus count/avg/min/max."
        ),
        "parameters": [
            {
                "name": "source",
                "type": "string",
                "required": True,
                "values": list(dataquery.FIELDS),
                "description": "Which rows to query: library, series, epg or timer.",
            },
            {
                "name": "filter",
                "type": "string",
                "description": (
                    'JSON array of conditions, ANDed: [{"field": "year", "op": ">=", '
                    '"value": 2015}, {"field": "genre", "op": "contains", "value": "krimi"}]. '
                    "Empty means every row of the source."
                ),
            },
            {
                "name": "select",
                "type": "string",
                "description": "Comma list of columns for each row. Empty means the compact default set.",
            },
            {
                "name": "group_by",
                "type": "string",
                "description": "One field to group by; the result has one row per value.",
            },
            {
                "name": "aggregate",
                "type": "string",
                "description": (
                    'JSON array used with group_by: [{"fn": "count"}, '
                    '{"fn": "avg", "field": "year"}]. Default: count.'
                ),
            },
            {
                "name": "sort",
                "type": "string",
                "description": "Comma list such as 'year desc' or '-year, title'. Empty keeps the default order.",
            },
            {
                "name": "limit",
                "type": "integer",
                "description": "Rows to return, 1-200. total always counts every match.",
            },
        ],
    }
)


for _procedure in PROCEDURES:
    if _procedure["name"] in {"lookup", "planned_recordings", "recommend_films", "query", "series_episodes"}:
        _procedure["parameters"].append({
            "name": "offset",
            "type": "integer",
            "required": False,
            "default": 0,
            "description": "Rows to skip after filtering and sorting.",
        })


def catalogue() -> list[dict[str, object]]:
    return PROCEDURES


@dataclass
class _Work:
    """One work gathered from up to three sources."""

    title: str
    key: str
    is_series: bool = False
    library: list[MovieFile] = field(default_factory=list)
    airings: list[dict[str, object]] = field(default_factory=list)
    timers: list[dict[str, object]] = field(default_factory=list)

    def add_library(self, movie: MovieFile) -> None:
        self.library.append(movie)

    def add_airing(self, entry: dict[str, object]) -> None:
        self.airings.append(entry)

    def add_timer(self, entry: dict[str, object]) -> None:
        self.timers.append(entry)


def _work_key(title: str, tier_pattern: str | None) -> str:
    name = title
    if tier_pattern:
        try:
            name = re.sub(tier_pattern, "", name, flags=re.IGNORECASE).strip()
        except re.error:
            name = title
    return normalize_title(name)


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None
    return None


def _matches_kind(text: str, kind: str | None) -> bool:
    return not kind or kind.casefold() in text.casefold()


def series_genres(movies: Iterable[MovieFile]) -> dict[str, str]:
    """The genre each recorded series lives in, decided by its own directory.

    15182 of 17082 airings carry no genre in their Info line, but 3032 of them
    belong to a series the library already files - the recording knows what the
    EPG does not say.
    """
    seen: dict[str, dict[str, int]] = defaultdict(dict)
    for movie in movies:
        genre = directory_genre(movie.path)
        head = movie.path.stem.partition(" - ")[0].strip().casefold()
        if not genre or not head:
            continue
        seen[head][genre] = seen[head].get(genre, 0) + 1
    return {
        head: max(counts.items(), key=lambda item: item[1])[0]
        for head, counts in seen.items()
        if sum(counts.values()) >= 2
    }


def matches_programme_kind(
    title: str,
    subtitle: str,
    kind: str | None,
    genres_by_series: Mapping[str, str] | None = None,
) -> bool:
    """Whether an airing matches a programme-kind filter.

    Decided by the Info line, the title, then the recorded series' directory;
    shared by planned_recordings and the planning/timer lists.
    """
    if not kind:
        return True
    if matches(title, kind=kind, subtitle=subtitle):
        return True
    if genres_by_series:
        head = title.partition(" - ")[0].strip().casefold()
        return genres_by_series.get(head) == kind.strip().casefold()
    return False


def _timer_reason(
    timer: Mapping[str, object] | None,
    airings: Sequence[dict[str, object]],
    best: MovieFile | None,
) -> str | None:
    """Why there is or is not a timer, in words the operator already knows.

    The planner only writes a reason where it emitted an intent; an airing that
    is silent because the recording already matches has none, and "the plan skipped
    this airing" explains nothing. A recording is its own reason.
    """
    if timer is not None:
        return str(timer.get("reason") or "")
    if airings:
        reason = airings[0].get("reason")
        if reason and "did not reach" not in str(reason):
            return str(reason)
    if best is not None and best.width and best.height:
        return f"a recording already exists at {best.width}x{best.height}"
    if best is not None:
        return "a recording already exists in the library"
    return str(airings[0].get("reason")) if airings else None


def _best(movies: Sequence[MovieFile]) -> MovieFile | None:
    if not movies:
        return None
    return max(
        movies,
        key=lambda movie: (
            (movie.width or 0) * (movie.height or 0),
            max(movie.audio_channels, default=0),
        ),
    )


def lookup(
    query: str,
    *,
    decisions: Sequence[dict[str, object]],
    timer_rows: Sequence[Mapping[str, object]],
    library: Sequence[MovieFile],
    tier_pattern: str | None = None,
    scope: str = "all",
    kind: str | None = None,
    start_from: date | None = None,
    start_to: date | None = None,
    only_missing: bool = False,
    limit: int = 20,
    offset: int = 0,
    today: date | None = None,
    genres_by_series: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Merge the three sources for one query and decide each work's state.

    The verdict is a comparison, not a judgement: a future timer means planned,
    a recording means have_it, an airing without either means airing_not_planned.
    Both facts stay in the result, so "planned, and we already have it" survives.
    """
    needle = query.strip().casefold()
    if not needle:
        return {"query": query, "matches": [], "truncated": False}
    day_from = start_from or today or date.today()
    works: dict[str, _Work] = defaultdict(lambda: _Work("", ""))

    def work_for(title: str) -> _Work | None:
        if not match_query(query, name=title):
            return None
        key = _work_key(title, tier_pattern)
        if not key:
            return None
        if key not in works:
            works[key] = _Work(title, key)
        return works[key]

    if scope in {"all", "epg"}:
        for entry in decisions:
            event = entry.get("event")
            if not isinstance(event, EpgEvent):
                continue
            if not matches_programme_kind(
                event.title or "", event.subtitle or "", kind, genres_by_series
            ):
                continue
            work = work_for(event.title or "")
            if work is None:
                continue
            start = event.start
            if start.date() < day_from:
                continue
            if start_to and start.date() > start_to:
                continue
            work.is_series = work.is_series or bool(entry.get("is_series"))
            work.add_airing(
                {
                    "start": start.isoformat(),
                    "channel": event.channel_name or event.channel_id,
                    "rule": entry.get("action"),
                    "plan": entry.get("timer_action"),
                    "reason": entry.get("timer_reason"),
                    "subtitle": event.subtitle or "",
                }
            )

    if scope in {"all", "timer"}:
        for timer in timer_rows:
            title = str(timer.get("title") or "")
            if not matches_programme_kind(
                title, str(timer.get("subtitle") or ""), kind, genres_by_series
            ):
                continue
            work = work_for(title)
            if work is None:
                continue
            start = _as_date(timer.get("start"))
            if start is not None and start < day_from:
                continue
            if start is not None and start_to and start > start_to:
                continue
            work.add_timer(dict(timer))

    if scope in {"all", "library"}:
        for movie in library:
            # A pool file uses DVBViewer's scheme; `search_name` is the name
            # the library will give it, and the one the operator asked for.
            name = movie.search_name or movie.path.stem
            if needle not in name.casefold():
                continue
            if not _matches_kind(movie.info_line or "", kind):
                continue
            key = _work_key(name, tier_pattern)
            if not key:
                continue
            if key not in works:
                works[key] = _Work(name, key)
            works[key].add_library(movie)

    matches: list[dict[str, object]] = []
    hidden_by_filter = 0
    for work in works.values():
        open_timers = [timer for timer in work.timers if not timer.get("recording")]
        next_timer = min(
            (timer for timer in open_timers if _as_date(timer.get("start"))),
            key=lambda timer: str(timer.get("start")),
            default=None,
        )
        future_airings = sorted(work.airings, key=lambda entry: str(entry.get("start")))
        planned = next_timer is not None
        best = _best(work.library)
        # "Only what is missing" asks about airings without a recording; with a
        # library-only scope it would hide exactly the rows the caller asked for.
        if only_missing and scope != "library" and (planned or work.library):
            hidden_by_filter += 1
            continue
        if planned:
            verdict = "planned"
        elif work.library:
            verdict = "have_it"
        elif future_airings:
            verdict = "airing_not_planned"
        else:
            verdict = "not_found"
        matches.append(
            {
                "title": work.title,
                "key": work.key,
                "kind": "series" if work.is_series else "movie",
                "is_series": work.is_series,
                "library": {
                    "count": len(work.library),
                    # Still in the recording pool: recorded, but not in the index
                    # yet - the answer must not call it a library copy.
                    "pending": bool(work.library)
                    and all(movie.log_status == "pending" for movie in work.library),
                    "best": (
                        f"{best.width}x{best.height}"
                        if best is not None and best.width and best.height
                        else None
                    ),
                    "audio": (max(best.audio_channels, default=0) or None) if best is not None else None,
                    "path": str(best.path) if best is not None else None,
                },
                "epg": {
                    "airings": len(work.airings),
                    "next_start": future_airings[0]["start"] if future_airings else None,
                    "next_channel": future_airings[0]["channel"] if future_airings else None,
                    "rule": future_airings[0]["rule"] if future_airings else None,
                },
                "timer": {
                    "planned": planned,
                    "next_start": next_timer.get("start") if next_timer else None,
                    "channel": next_timer.get("channel_name") if next_timer else None,
                    "reason": _timer_reason(next_timer, future_airings, best),
                },
                "verdict": verdict,
            }
        )

    order = {"planned": 0, "airing_not_planned": 1, "have_it": 2, "not_found": 3}
    matches.sort(key=lambda item: (order[str(item["verdict"])], str(item["title"]).casefold()))
    bounded = max(1, min(limit, 100))
    offset = max(0, offset)
    page = matches[offset : offset + bounded]
    result: dict[str, object] = {
        "query": query,
        "matches": page,
        "limit": bounded,
        "offset": offset,
        "total": len(matches),
        "returned": len(page),
        "truncated": len(matches) > offset + bounded,
        # An empty list is an answer only if nothing was hidden by a filter. The
        # model asked for `unplanned_only` on a question about existing episodes,
        # got nothing, and told the operator the EPG contained no data.
        "filtered_out": hidden_by_filter,
        "filter_ignored": bool(only_missing and scope == "library"),
        **(
            {
                "hint": (
                    f"Nothing is missing: all {hidden_by_filter} matching work(s) are "
                    "already planned or recorded. That is the answer - not an empty "
                    "result and not stale data."
                )
            }
            if hidden_by_filter and not matches
            else {}
        ),
    }
    if not matches and not hidden_by_filter:
        titles = [str(entry.get("event").title) for entry in decisions if isinstance(entry.get("event"), EpgEvent)]
        titles.extend(str(timer.get("title") or "") for timer in timer_rows)
        titles.extend(movie.path.stem for movie in library)
        with_suggestions(result, query, titles, "EPG, Timern und Library")
    return result


def genre_from_path(path: Path) -> str:
    """The genre the recording's directory names, or "" when it names none."""
    return directory_genre(path)


def _series_heads(movies: Iterable[MovieFile]) -> dict[str, int]:
    """How often each series name occurs: the episode marker alone fails.

    "SOKO Wismar" airs without an episode number, and a knowledge magazine has
    no marker either; a name that returns on several days is a series all the
    same. The library provides the evidence, so the counter is built once.
    """
    counts: dict[str, int] = defaultdict(int)
    for movie in movies:
        head = movie.path.stem.partition(" - ")[0].strip().casefold()
        if head:
            counts[head] += 1
    return counts


# A question about a genre names the genre: "wie viele Krimis". The model passed
# that word as the title fragment too, and 11490 crime recordings became the 386
# whose file name contains "Krimi".
_GENRE_WORDS = frozenset(
    {
        "krimi",
        "krimis",
        "krimiserie",
        "krimiserien",
        "doku",
        "dokus",
        "dokumentation",
        "dokumentationen",
        "spielfilm",
        "spielfilme",
        "film",
        "filme",
        "serie",
        "serien",
        "musikvideo",
        "musikvideos",
    }
)


RECURRING_SERIES = 3

_SERIES_YEAR_SUFFIX = re.compile(r"\s*\((?:19|20)\d{2}\)\s*$")
# "(1/2)", "(3/5)", on disk "(1_2)": the part of a film split across discs. It
# belongs to the episode; because the sidecar Title includes it,
# every part would otherwise look like a separate series.
_PART_MARKER = re.compile(r"\s*\(\s*\d{1,3}\s*[/_]\s*\d{1,3}\s*\)\s*$")

def _folder_series_name(movie: MovieFile) -> str | None:
    """The folder that names the series: "KrimiHD/Der Bozen-Krimi/…".

    A folder is the series only when its name really begins the recording's
    name - "Der Bozen-Krimi" beside "Der Bozen-Krimi Zuendstoff", while
    "FilmeHD3" beside "American Beauty" is a batch folder and says nothing.
    """
    folder = movie.path.parent.name.strip()
    if not folder:
        return None
    key = normalize_title(folder)
    stem = normalize_title(movie.path.stem)
    if not key or len(key) >= len(stem) or not stem.startswith(key):
        return None
    # The folder must be a whole word sequence in the name: "SOKO Köln" and
    # "Der Bozen-Krimi - Blutrache" qualify, "Agatha Christies Poirot" does not
    # ("Christie" continues into "Christies"), so a bucket folder called
    # "Agatha Christie" cannot swallow Poirot and Marple.
    stem_folded = movie.path.stem.casefold()
    folder_folded = folder.casefold()
    if not stem_folded.startswith(folder_folded):
        return None
    rest = stem_folded[len(folder_folded):]
    return folder if rest[:1].isspace() else None


def _recording_name(movie: MovieFile) -> str:
    """The library name; a pool file's own stem ends in its channel and time."""
    return movie.search_name or movie.path.stem


def _indexed_series_name(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> str | None:
    # The series folder wins over the sidecar: its Title names the episode
    # ("Der Bozen-Krimi - Blutrache"), which would make every film its own series.
    # A *shared* bucket folder must not merge distinct series: "SOKO" holds the
    # 5113, Köln, Leipzig and Potsdam files, and their sidecars name each series
    # more precisely ("SOKO Köln"). Only that more specific name may win.
    row = indexed_metadata.get(movie.path.as_posix())
    value = row.get("series_name") if row is not None else None
    name = _PART_MARKER.sub("", value.strip()) if isinstance(value, str) else ""
    name = name.strip()
    folder = _folder_series_name(movie)
    if folder:
        # Only a short, name-like suffix wins ("SOKO Köln" over "SOKO"); a
        # sidecar that continues with the episode ("Der Bozen-Krimi - Blutrache")
        # must not turn each film into its own series.
        rest = (
            name[len(folder):].strip()
            if name.casefold().startswith(folder.casefold() + " ")
            else ""
        )
        if rest and not rest.startswith(("-", ":", "\u2013", "\u2014")) and len(rest.split()) == 1:
            return name
        return _PART_MARKER.sub("", folder).strip() or folder
    # Without a series folder, a colon in the sidecar Title separates the
    # series from the episode ("besseresser: Die Tricks in Fanta"). The
    # colon itself never reaches the file name (not allowed there), so the
    # head must still begin the stem as a whole word.
    if ": " in name:
        head = name.split(": ", 1)[0].strip()
        if head and _recording_name(movie).casefold().startswith(head.casefold()):
            rest = _recording_name(movie)[len(head):]
            if rest[:1].isspace():
                return _PART_MARKER.sub("", head).strip() or head
    return name or None


def _recognized_series_keys(
    movies: Sequence[MovieFile],
    patterns: Sequence[object],
    indexed_metadata: Mapping[str, Mapping[str, object]] | None = None,
) -> frozenset[str]:
    metadata_rows = indexed_metadata or {}
    heads = _series_heads(movies)
    keys = {
        series_key(head, patterns)
        for head, count in heads.items()
        if count >= RECURRING_SERIES
    }
    for movie in movies:
        metadata_name = _indexed_series_name(movie, metadata_rows)
        if metadata_name:
            key = series_key(metadata_name, patterns)
            if key:
                keys.add(key)
        segments = [segment.strip() for segment in _recording_name(movie).split(" - ") if segment.strip()]
        # The final segment is episode text; patterns also match titles like "Folge 4".
        for index, segment in enumerate(segments):
            if index == len(segments) - 1 and (
                len(segments) > 1 or _SERIES_YEAR_SUFFIX.search(segment)
            ):
                continue
            if episode_marker(segment, patterns):
                key = series_key(segment, patterns)
                if key:
                    keys.add(key)
    keys.discard("")
    return frozenset(keys)


def _series_parts(
    title: str,
    patterns: Sequence[object],
    known_series_keys: frozenset[str],
) -> tuple[str, str, str]:
    """Return (series_key, series_label, yearless_episode_title)."""
    segments = [segment.strip() for segment in title.split(" - ") if segment.strip()]
    if not segments:
        key = series_key(title, patterns)
        return key, series_label(title, patterns), ""
    has_terminal_year = (
        len(segments) > 1 and _SERIES_YEAR_SUFFIX.search(segments[-1]) is not None
    )
    marker_end = len(segments) - 1 if len(segments) > 1 else len(segments)
    marker_positions = [
        index
        for index, segment in enumerate(segments[:marker_end])
        if episode_marker(segment, patterns)
        or re.search(r"\(\s*\d{1,6}\s*\)\s*$", segment)
    ]
    known_positions = [
        index
        for index in marker_positions
        if series_key(segments[index], patterns) in known_series_keys
    ]
    position = (
        known_positions[-1]
        if known_positions
        else (marker_positions[0] if marker_positions else 0)
    )
    head = segments[position]
    key = series_key(head, patterns)
    episode = " - ".join(segments[position + 1 :]).strip()
    if has_terminal_year and key in known_series_keys:
        episode = _SERIES_YEAR_SUFFIX.sub("", episode)
    return key, series_label(head, patterns), episode.strip(" -:.,;")


def _clean_series_label(name: str, patterns: Sequence[object]) -> str:
    """The display name: the marker names the episode, not the series.

    "Agatha Christies Hjerson (2)" and "1864 … (1/8)" are labels of parts; the
    catalog, the suggestions and the episode header show the work's name.
    """
    cleaned = _PART_MARKER.sub("", series_label(name, patterns).strip()).strip()
    return cleaned or name.strip()


def _series_parts_for_name(
    title: str, name: str, patterns: Sequence[object]
) -> tuple[str, str, str] | None:
    """Split a title around its exact sidecar Series name, if present."""
    key = series_key(name, patterns)
    if not key:
        return None
    segments = [segment.strip() for segment in title.split(" - ") if segment.strip()]
    for start in range(len(segments)):
        for end in range(start + 1, len(segments) + 1):
            candidate = " - ".join(segments[start:end])
            candidate_key = series_key(candidate, patterns)
            if candidate_key != key:
                without_number = re.sub(r"\s*\(\s*\d{1,6}\s*\)\s*$", "", candidate)
                candidate_key = series_key(without_number, patterns)
            if candidate_key != key:
                continue
            episode_parts = segments[:start] + segments[end:]
            episode = " - ".join(episode_parts).strip(" -:.,;")
            episode = _SERIES_YEAR_SUFFIX.sub("", episode)
            return key, _clean_series_label(name, patterns), episode
    return None


def _series_parts_for_movie(
    movie: MovieFile,
    patterns: Sequence[object],
    known_series_keys: frozenset[str],
    indexed_metadata: Mapping[str, Mapping[str, object]],
) -> tuple[str, str, str]:
    metadata_name = _indexed_series_name(movie, indexed_metadata)
    # A complete filename marker ("Wilder (S02_E01) - …") names the series
    # itself: the segment carrying Sxx_Exx is the series, even when the
    # sidecar still calls it "Wilder II" (season 2 of the same series).
    # Without this, roman-numeral season titles split one series into
    # Wilder / Wilder II / Wilder III / Wilder IV in the catalog.
    if (
        season_number(_recording_name(movie), patterns) is not None
        and episode_in_season_number(_recording_name(movie), patterns) is not None
    ):
        # A marker on the last segment of a compound series name must
        # not drop its prefix when the sidecar confirms the entire name.
        if metadata_name and " - " in metadata_name and series_key(_recording_name(movie), patterns) == series_key(metadata_name, patterns):
            parsed = _series_parts_for_name(_recording_name(movie), metadata_name, patterns)
            if parsed is not None:
                return parsed
        return _series_parts(_recording_name(movie), patterns, known_series_keys)
    if metadata_name:
        parsed = _series_parts_for_name(_recording_name(movie), metadata_name, patterns)
        if parsed is not None:
            return parsed
        key = series_key(metadata_name, patterns)
        if key:
            # The name may be the folder that begins the file name; then the
            # rest is the episode ("Der Bozen-Krimi Zuendstoff" -> "Zuendstoff").
            episode = _recording_name(movie)
            if episode.casefold().startswith(metadata_name.casefold()):
                episode = episode[len(metadata_name):].strip(" -:.,;")
            return key, _clean_series_label(metadata_name, patterns), episode
    return _series_parts(_recording_name(movie), patterns, known_series_keys)


def _series_production_number(
    title: str,
    patterns: Sequence[object],
    wanted_key: str,
    series_name: str | None = None,
) -> int | None:
    if series_name:
        segments = [segment.strip() for segment in title.split(" - ") if segment.strip()]
        for start in range(len(segments)):
            for end in range(start + 1, len(segments) + 1):
                candidate = " - ".join(segments[start:end])
                candidate_key = series_key(candidate, patterns)
                if candidate_key != wanted_key:
                    without_number = re.sub(r"\s*\(\s*\d{1,6}\s*\)\s*$", "", candidate)
                    candidate_key = series_key(without_number, patterns)
                if candidate_key != wanted_key:
                    continue
                for segment in segments[start:end]:
                    number = episode_number(segment)
                    if number is not None:
                        return number
    for segment in title.split(" - "):
        if series_key(segment, patterns) != wanted_key:
            continue
        number = episode_number(segment)
        if number is not None:
            return number
    return None


_YEAR_ONLY_RE = re.compile(r"\(\s*(?:19|20)\d{2}\s*\)")


def _episode_number_for(
    movie: MovieFile, metadata_rows: Mapping[str, Mapping[str, object]], *, read_sidecars: bool
) -> str | None:
    """DVBViewer's Episode= value from the cache, then from the sidecar."""
    row = metadata_rows.get(movie.path.as_posix())
    if row is not None:
        value = row.get("episode_number")
        if value is not None:
            return str(value)
    return sidecar_series_fields(movie.path)[2] if read_sidecars else None


def episode_identity_key(
    episode: str,
    title: str,
    patterns: Sequence[object],
    *,
    episode_number: str | None = None,
) -> str:
    """Group identity: the cached sidecar Episode number when present.

    The `.txt` is authoritative: "Das Geheimnis der Bibel (1/2)" and "(2/2)"
    both say "Auf der Jagd nach verschollenen Papyri", but carry Episode=1
    and Episode=2 -> two episodes. A file-name marker alone is never counted
    as an episode; it only stands in when no sidecar number exists and the
    title carries no episode text ("Babylon Berlin (29)").
    """
    if episode_number and episode_number.strip().isdigit():
        return f"#{int(episode_number)}"
    key = normalize_title(episode)
    if not key:
        segments = [segment.strip() for segment in title.split(" - ") if segment.strip()]
        for segment in segments[:-1] if len(segments) > 1 else segments:
            marker = _marker_match(segment, patterns)
            if marker is not None:
                key = normalize_title(marker.group(0))
                break
    return key


def movie_genre(movie: MovieFile, heads: Mapping[str, int] | None = None) -> str:
    """The recording's genre: its directory, its title, or its recurrence."""
    genre = library_genre(movie.path, movie.path.stem, info_line=movie.info_line or "")
    if genre:
        return genre
    if heads:
        head = movie.path.stem.partition(" - ")[0].strip().casefold()
        if heads.get(head, 0) >= RECURRING_SERIES:
            return "serie"
    return ""


def _matches_genre(movie: MovieFile, kind: str | None, heads: Mapping[str, int] | None = None) -> bool:
    if not kind:
        return True
    needle = kind.strip().casefold()
    if needle and needle in (movie.info_line or "").casefold():
        return True
    return movie_genre(movie, heads) == needle


def _matched_episode_pair(
    guide: EpisodeGuide | Mapping[int, tuple[int, int]] | None,
    season: int | None,
    marker: int | None,
    title: str,
    number: int | None,
) -> tuple[int, int] | None:
    if season is not None and marker is not None:
        return season, marker
    by_running = guide.by_running if isinstance(guide, EpisodeGuide) else guide
    pair = by_running.get(number) if by_running is not None and number is not None else None
    if isinstance(guide, EpisodeGuide) and title:
        # A conflicting title must not turn a broadcaster's production number
        # into evidence that we hold a different release. Repeated titles need
        # an independent season or number to disambiguate them.
        for key in _title_lookup_keys(title):
            candidates = guide.by_title.get(key)
            if not candidates:
                continue
            if season is not None:
                candidates = tuple(candidate for candidate in candidates if candidate[0] == season)
            if len(candidates) == 1:
                return candidates[0]
            return pair if pair in candidates else None
        pair = guide.lookup(title=title)
    return pair if pair is not None and (season is None or pair[0] == season) else None


def series_episodes(
    name: str,
    *,
    decisions: Iterable[Mapping[str, object]],
    timer_rows: Iterable[Mapping[str, object]],
    library: Iterable[MovieFile],
    patterns: Sequence[object] = (),
    indexed_metadata: Mapping[str, Mapping[str, object]] | None = None,
    episode_guide: EpisodeGuide | Mapping[int, tuple[int, int]] | None = None,
    read_sidecars: bool = True,
    order: str = "inventory",
    limit: int = 500,
    offset: int = 0,
    today: date | None = None,
) -> dict[str, object]:
    """Every episode of one series: what the library has, what is planned, what airs.

    The library and the EPG name an episode differently ("Serie - Folge" as a file,
    "Serie (716)" in the guide), so both sides are reduced to the same series key
    first. The episodes are grouped once, which is what a question like "which
    episodes exist" needs - asking the model to collect them from 500 rows is what
    produced the wrong lists.
    """
    if order not in _EPISODE_ORDERS:
        raise ValueError(f"Unknown episode order: {order}")
    wanted = series_key(name.strip(), patterns)
    if not wanted:
        return {"series": name, "reason": "kein Serienname angegeben"}
    library_movies = tuple(library)
    metadata_rows = indexed_metadata or {}
    known_series_keys = _recognized_series_keys(library_movies, patterns, metadata_rows)
    def head_matches(head: str) -> bool:
        """The series key, exactly.

        A phrase like "in aller" is resolved once, before the loop, and only
        when it names a single series - see below. Matching it per row pulled
        "SOKO Köln" and a concert with a violinist called Sokolov into "SOKO",
        and "Agatha Christie" into Poirot, Marple and two documentaries.
        """
        return series_key(head, patterns) == wanted

    # "Bitte In aller Freundschaft episode 334 abspielen" is a request, not a
    # series name. Before giving up, look for a series the library knows inside
    # the phrase - the operator named it, only the surrounding words are noise.
    requested = name.strip()
    matched_from: str | None = None
    # The sentence fallback below looks for a series name inside the phrase. It
    # must not run when the phrase uses the search syntax: "!wilsberg in aller"
    # would otherwise lose its exclusion to the first name it contains.
    uses_syntax = any(character in requested for character in '"!|:')
    labels: list[str] = []
    for movie in library_movies:
        _key, label, _episode = _series_parts_for_movie(
            movie, patterns, known_series_keys, metadata_rows
        )
        labels.append(label)
    distinct_labels = list(dict.fromkeys(labels))
    if not uses_syntax and not any(
        series_key(label, patterns) == wanted for label in distinct_labels
    ):
        # The phrase must be a *prefix* of exactly one series key: "in aller"
        # resolves, "Agatha Christie" does not (it prefixes Poirot, Marple and
        # a documentary), and a possessive like "Christie's" cannot make one of
        # them look like the only match.
        candidates = [
            label
            for label in distinct_labels
            if series_key(label, patterns).startswith(wanted)
        ]
        if len(candidates) == 1:
            wanted, matched_from = series_key(candidates[0], patterns), candidates[0]
        elif not candidates:
            inside = {
                series_key(label, patterns): label
                for label in distinct_labels
                if len(series_key(label, patterns)) >= 6
                and series_key(label, patterns) in wanted
            }
            if len(inside) == 1:
                wanted = next(iter(inside))
                matched_from = inside[wanted]

    def parts_of(title: str) -> tuple[str, str]:
        _key, label, episode = _series_parts(title, patterns, known_series_keys)
        return label, episode

    def parts_of_movie(movie: MovieFile) -> tuple[str, str, str]:
        return _series_parts_for_movie(movie, patterns, known_series_keys, metadata_rows)

    def head_of(title: str) -> str:
        return parts_of(title)[0]

    def episode_of(title: str) -> str:
        return parts_of(title)[1]

    # Every head seen in this pass, so an empty answer can name the series the
    # operator probably meant: "freundchaft" misses by one letter, and a service
    # that answers "0 recordings" to that is wrong in the most expensive way.
    heads: list[str] = []

    release_order = order in ("first_aired", "first_aired_owned")
    guide_entries = {
        (int(item["season"]), int(item["episode"])): item
        for item in episode_guide.entries
    } if order != "inventory" and isinstance(episode_guide, EpisodeGuide) else {}
    guide_prefix = requested.casefold() if guide_entries else ""
    paths: dict[tuple[int, int], str] = {}
    recorded_times: dict[str, float] = {}
    held: dict[str, dict[str, object]] = {}
    for movie in library_movies:
        if release_order and not guide_entries:
            break
        series_id, label, raw_episode = parts_of_movie(movie)
        if order == "inventory":
            heads.append(label)
        if not head_matches(label):
            # A transcoded file may have no series folder or separator, and
            # its TXT title may contain both names. Require an exact guide title.
            stem = _recording_name(movie)
            if not guide_prefix or not stem.casefold().startswith(guide_prefix):
                continue
            suffix = stem[len(requested):]
            if not suffix or suffix[0] not in " :-":
                continue
            raw_episode = suffix.strip(" :-")
            if not isinstance(episode_guide, EpisodeGuide) or episode_title_key(raw_episode) not in episode_guide.by_title:
                continue
            series_id = wanted
        episode = raw_episode or _recording_name(movie)
        episode_number = _episode_number_for(movie, metadata_rows, read_sidecars=read_sidecars)
        key = "" if release_order else episode_identity_key(
            raw_episode, _recording_name(movie), patterns, episode_number=episode_number
        )
        entry = held.get(key) if order == "inventory" else None
        if entry is None:
            number = _series_production_number(
                _recording_name(movie),
                patterns,
                series_id,
                _indexed_series_name(movie, metadata_rows),
            )
            if number is None and episode_number:
                value = str(episode_number).strip()
                if value.isdigit():
                    number = int(value)
            season = season_number(_recording_name(movie), patterns) or season_from_path(
                movie.path
            )
            marker_episode = episode_in_season_number(_recording_name(movie), patterns)
            if order != "inventory":
                season = int(season) if season is not None else None
                marker_episode = int(marker_episode) if marker_episode is not None else None
                pair = _matched_episode_pair(
                    episode_guide, season, marker_episode, raw_episode, number
                )
                if release_order:
                    if pair is not None:
                        paths.setdefault(pair, str(movie.path))
                    continue
                if pair is not None:
                    season, marker_episode = pair
                    key = f"S{season}E{marker_episode}"
                    running = guide_entries.get(pair, {}).get("running")
                    if running is not None:
                        number = int(running)
                elif number is not None:
                    key = f"#{number}"
                if order == "number" and (number is None or key in held):
                    continue
                recorded_at = _library_recorded_at_for(movie, metadata_rows)
                if order == "recorded":
                    try:
                        moment = datetime.fromisoformat(recorded_at).timestamp() if recorded_at else None
                    except ValueError:
                        moment = None
                    if moment is None:
                        held.setdefault(key, {})
                        continue
                    if key in recorded_times and recorded_times[key] >= moment:
                        continue
                    recorded_times[key] = moment
                held[key] = {
                    "episode": episode, "season": season, "episode_in_season": marker_episode,
                    "number": number, "recorded_at": recorded_at,
                    "in_library": movie.log_status != "pending",
                    "path": str(movie.path),
                }
                if movie.log_status == "pending":
                    held[key]["log_status"] = "pending"
                continue
            # A complete marker ("S03_E01", "Staffel 3, Folge 12") needs no
            # guide. Otherwise the episode title is the reliable guide key; the
            # running number ("Die Heiland (7)" -> S2E1 because season 1 has six
            # episodes) is only the fallback when no title exists.
            if season is not None and marker_episode is not None:
                guide_pair = None
            elif episode_guide is None:
                guide_pair = None
            elif isinstance(episode_guide, EpisodeGuide):
                guide_pair = episode_guide.lookup(title=episode, number=number)
            else:
                guide_pair = (
                    episode_guide.get(int(number)) if number is not None else None
                )
            held[key] = {
                "episode": episode,
                "season": (
                    int(season)
                    if season is not None
                    else (guide_pair[0] if guide_pair is not None else None)
                ),
                # "S03_E01" and "Staffel 3, Folge 12" carry both numbers;
                # only a bare running number needs the cached guide.
                "episode_in_season": (
                    int(marker_episode)
                    if marker_episode is not None
                    else (guide_pair[1] if guide_pair is not None else None)
                ),
                # The production number sits in the file name - "In aller
                # Freundschaft (1000) - Ringtausch". Without it the answer can
                # only count rows, and a running index reads like an episode
                # number.
                "number": number,
                # Number and title in one string. Given separately, a small model
                # paired "334" with the title of the first row and reported
                # "Episode 334 - Schadensbegrenzung", which is episode 3.
                "title": (
                    f"{label} ({number}) - {episode}"
                    if number is not None and episode
                    else episode
                ),
                "copies": 1,
                "year": movie.year,
                # "Die 20 neuesten Aufnahmen" is a question about the recording
                # date, which the episode number cannot answer.
                "recorded_at": _library_recorded_at_for(movie, metadata_rows),
                "path": str(movie.path),
                "nfo_status": _nfo_status_for(movie, metadata_rows),
                "resolution": (
                    f"{movie.width}x{movie.height}" if movie.width and movie.height else None
                ),
            }
            if movie.log_status == "pending":
                held[key]["log_status"] = "pending"
        else:
            entry["copies"] = int(entry["copies"]) + 1

    day = today or date.today()
    cap = max(1, min(limit, 500))
    start = max(0, offset)
    if order != "inventory":
        undated_count = 0
        rows: list[dict[str, object]] = []
        if release_order:
            for pair, item in guide_entries.items():
                first_aired = item.get("first_aired")
                if not isinstance(first_aired, str):
                    undated_count += 1
                    continue
                try:
                    released = date.fromisoformat(first_aired)
                except ValueError:
                    undated_count += 1
                    continue
                path = paths.get(pair)
                if released > day or (order == "first_aired_owned" and path is None):
                    continue
                running = item.get("running")
                row = {
                    "episode": item.get("title"), "number": int(running) if running is not None else None,
                    "season": pair[0] or None, "episode_in_season": pair[1] if pair[0] else None,
                    "first_aired": released.isoformat(), "in_library": path is not None,
                }
                if path is not None:
                    row["path"] = path
                rows.append(row)
            rows.sort(key=lambda row: (row["first_aired"], row["number"] or 0), reverse=True)
        elif order == "recorded":
            undated_count = len(held) - len(recorded_times)
            rows = [held[key] for key in sorted(recorded_times, key=recorded_times.__getitem__, reverse=True)]
        else:
            rows = sorted(held.values(), key=lambda row: row["number"], reverse=True)
        page = rows[start : start + cap]
        return {
            "series": matched_from or series_label(requested, patterns),
            "key": wanted, "order": order, "total": len(rows), "returned": len(page),
            "rows": page, "offset": start, "limit": cap, "undated_count": undated_count,
            "guide_episode_count": len(guide_entries),
        }

    planned: list[dict[str, object]] = []
    for timer in timer_rows:
        title = str(timer.get("title") or "")
        heads.append(head_of(title))
        if series_key(head_of(title), patterns) != wanted:
            continue
        if timer.get("recording"):
            continue
        planned.append(
            {
                "start": timer.get("start"),
                "channel": timer.get("channel_name") or timer.get("channel_id"),
                "title": title,
            }
        )

    airing: list[dict[str, object]] = []
    # Series the library and the timers name. An EPG title without an episode
    # number is otherwise read as its first segment, which made every airing of
    # "In aller Freundschaft - Die jungen Ärzte" count as In aller Freundschaft.
    def known(title: str) -> str:
        return series_key(title, patterns)

    known_heads = {key for head in heads if (key := known(head))}

    def event_head(title: str) -> str:
        segments = [segment.strip() for segment in title.split(" - ") if segment.strip()]
        for segment in reversed(segments[1:]):
            if known(segment) in known_heads:
                return segment
        return head_of(title)

    for entry in decisions:
        event = entry.get("event")
        if not isinstance(event, EpgEvent):
            continue
        head = event_head(event.title)
        heads.append(head)
        if not head_matches(head):
            continue
        if event.start.date() < day:
            continue
        airing.append(
            {
                "start": event.start.isoformat(),
                "channel": event.channel_name or event.channel_id,
                "title": event.title,
                "rule": entry.get("action"),
                "plan": entry.get("timer_action"),
            }
        )

    def ordered(rows: list[dict[str, object]], key: str) -> list[dict[str, object]]:
        rows.sort(key=lambda row: str(row.get(key) or ""))
        return rows[: max(1, min(limit, 500))]

    library_rows = list(held.values())
    # The library answers "which episodes exist" with numbers, so it is sorted by
    # number - an alphabetical list of 327 titles is not an inventory.
    library_rows.sort(
        key=lambda row: (
            row.get("number") is None,
            row.get("number") or 0,
            str(row.get("episode") or "").casefold(),
        )
    )
    season_totals: dict[int, int] = collections.defaultdict(int)
    episodes_without_season = 0
    for row in library_rows:
        season = row.get("season")
        if isinstance(season, int) and season > 0:
            season_totals[season] += 1
        else:
            episodes_without_season += 1
    seasons = [
        {"season": season, "episodes": count}
        for season, count in sorted(season_totals.items())
    ]
    guide_seasons: list[dict[str, int]] = []
    if isinstance(episode_guide, EpisodeGuide):
        guide_counts: dict[int, set[int]] = {}
        for entry in episode_guide.entries:
            try:
                season = int(entry["season"])
                episode = int(entry["episode"])
            except (KeyError, TypeError, ValueError):
                continue
            if season > 0:
                guide_counts.setdefault(season, set()).add(episode)
        guide_seasons = [
            {"season": season, "episodes": len(episodes)}
            for season, episodes in sorted(guide_counts.items())
        ]

    library_page = library_rows[start : start + cap]
    planned_page = ordered(planned, "start")
    airing_page = ordered(airing, "start")
    # The newest *recordings*, not the highest episode numbers. The episode
    # list is number-sorted, so a question about the recording date would
    # otherwise be answered from the wrong end.
    recorded_rows = [
        row for row in library_rows if isinstance(row.get("recorded_at"), str)
    ]
    recorded_rows.sort(
        key=lambda row: (str(row["recorded_at"]), row.get("number") or 0),
        reverse=True,
    )
    newest_recorded = [
        {
            name: row.get(name)
            for name in (
                "episode",
                "title",
                "number",
                "season",
                "episode_in_season",
                "recorded_at",
                "path",
            )
        }
        for row in recorded_rows[:20]
    ]
    result: dict[str, object] = {
        "series": matched_from or series_label(requested, patterns),
        "key": wanted,
        "library_count": len(library_rows),
        "planned_count": len(planned),
        "airing_count": len(airing),
        "seasons": seasons,
        "season_count": len(seasons),
        "episodes_without_season": episodes_without_season,
        "guide_seasons": guide_seasons,
        "guide_episode_count": sum(entry["episodes"] for entry in guide_seasons),
        "library": library_page,
        "planned": planned_page,
        "airing": airing_page,
    }
    if newest_recorded:
        result["newest_recorded"] = newest_recorded
    if (
        isinstance(episode_guide, EpisodeGuide)
        and not episode_guide.needs_refresh
        and episode_guide.fetched_at is not None
    ):
        for row in library_rows:
            if row.get("season") is not None and row.get("episode_in_season") is not None:
                continue
            recorded_at = row.get("recorded_at")
            if not isinstance(recorded_at, str) or not recorded_at:
                continue
            try:
                recorded_moment = datetime.fromisoformat(recorded_at).timestamp()
            except ValueError:
                continue
            if recorded_moment > episode_guide.fetched_at:
                result["guide_needs_refresh"] = True
                break
    # A count that is larger than the list is the trap that produced "the newest
    # episode is 937": the list had been cut at 100 rows, and its last row was
    # reported as the end of the series.
    if (
        start
        or len(library_page) < len(library_rows)
        or len(planned_page) < len(planned)
        or len(airing_page) < len(airing)
    ):
        result["truncated"] = True
        result["returned"] = len(library_page)
        result["offset"] = start
        result["hint"] = (
            f"Die Bibliotheksliste zeigt Folgen {start + 1}–"
            f"{start + len(library_page)} von {len(library_rows)}; die Zahl im "
            "Zählfeld ist die vollständige. Weitere Seiten sind abrufbar, die "
            "letzte gezeigte Zeile ist nicht das Ende."
        )
    if matched_from:
        result["matched_from"] = matched_from
    if not library_rows and not planned and not airing:
        suggestions = near_series(wanted, heads, patterns)
        result["suggestions"] = suggestions
        result["hint"] = (
            f"Keine Serie {result['series']!r} in Library, EPG oder Timern. "
            + (
                "Gemeint ist vermutlich: " + ", ".join(suggestions) + "."
                if suggestions
                else "Kein ähnlicher Name gefunden."
            )
        )
    return result


def nearest_labelled(
    wanted_key: str, labelled: Mapping[str, str], limit: int = 5
) -> list[str]:
    """Display names whose key is close to a key that matched nothing.

    Without this fallback, a misspelt query returns zero results, which reads
    like "the data is not there". Similarity is computed
    on the very keys the search uses, so a suggestion is always a name that
    works when tried. A dropped letter survives as a substring as well
    ("freundschaft" is inside "freundschaft" only after the fix, so both rules
    are needed).
    """
    if not wanted_key or not labelled:
        return []
    close = list(difflib.get_close_matches(wanted_key, list(labelled), n=limit, cutoff=0.75))
    # The substring rule keeps a dropped letter, but on a whole request sentence
    # it also collects every short word - "Er", "N" - which is noise.
    shortest = max(4, int(len(wanted_key) * 0.25))
    for key in labelled:
        if key in close or len(key) < shortest:
            continue
        if wanted_key in key or key in wanted_key:
            close.append(key)
    ranked = sorted(
        close, key=lambda key: -difflib.SequenceMatcher(None, wanted_key, key).ratio()
    )
    # The full title and its head are two keys for one name; report it once.
    names: list[str] = []
    for key in ranked:
        name = labelled[key]
        if name not in names:
            names.append(name)
    return names[:limit]


def near_titles(wanted: str, candidates: Iterable[str], limit: int = 5) -> list[str]:
    """Titles from any source that come closest to a query that found nothing.

    A recording is stored as "Serie (1000) - Folge", so the whole file name is a
    bad comparison target for a query that names only the series. Both the full
    title and its head take part, and both point at the same display name.
    """
    labelled: dict[str, str] = {}
    for title in candidates:
        text = str(title or "").strip()
        if not text:
            continue
        for variant in (text, re.sub(r"\s*\([^)]*\)\s*$", "", text.partition(" - ")[0])):
            key = normalize_title(variant)
            if key and key not in labelled:
                labelled[key] = text
    return nearest_labelled(normalize_title(wanted), labelled, limit)


def with_suggestions(
    result: dict[str, object], wanted: str, candidates: Iterable[str], what: str
) -> dict[str, object]:
    """Attach near misses to an empty result, so "nothing found" cannot be read
    as "nothing there"."""
    suggestions = near_titles(wanted, candidates)
    result["suggestions"] = suggestions
    result["hint"] = (
        f"Kein Treffer für {wanted!r} in {what}. "
        + (
            "Gemeint ist vermutlich: " + ", ".join(suggestions) + "."
            if suggestions
            else "Auch kein ähnlicher Name vorhanden - die Daten fehlen wirklich."
        )
    )
    return result


def episode_number(head: str) -> int | None:
    """The number in "Serie (1000)" - the production number, not a position."""
    match = re.search(r"\(\s*(\d{1,6})\s*\)\s*$", head.strip())
    return int(match.group(1)) if match else None


def near_series(
    wanted: str, heads: Iterable[str], patterns: Sequence[object], limit: int = 5
) -> list[str]:
    """Series names close to a key that matched nothing.

    The suggestion is what the operator would type, so the episode marker goes -
    even when no episode pattern is configured, a trailing "(1154)" is a number
    and not part of a name.
    """
    labels: dict[str, str] = {}
    for head in heads:
        label = re.sub(r"\s*\(\s*\d{1,6}\s*\)\s*$", "", series_label(head, patterns)).strip()
        label = label or head
        key = normalize_title(label)
        if key and key not in labels:
            labels[key] = label
    return nearest_labelled(wanted, labels, limit)


def iso_date(value: str | None) -> date | None:
    """A date query parameter, or None when it is absent or unreadable."""
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def resolve_include(
    decisions: Iterable[Mapping[str, object]],
    title: str,
    *,
    start: str | None = None,
    channel: str | None = None,
    today: date | None = None,
) -> dict[str, object]:
    """The airing the operator means when they ask to record a title.

    The chat may only include what it can find in the snapshot: the title has to
    match exactly (normalised), optionally narrowed by day and channel. Anything
    ambiguous is reported without guessing.
    """
    needle = normalize_title(title)
    if not needle:
        return {"matches": 0, "event": None, "reason": "kein Titel angegeben"}
    day = None
    if start:
        try:
            day = date.fromisoformat(start.strip()[:10])
        except ValueError:
            day = None
    room = (channel or "").strip().casefold()

    found: list[EpgEvent] = []
    for entry in decisions:
        event = entry.get("event")
        if not isinstance(event, EpgEvent):
            continue
        if normalize_title(event.title) != needle:
            continue
        if day is not None and event.start.date() != day:
            continue
        if room and room not in (event.channel_name or "").casefold():
            continue
        if today is not None and event.start.date() < today:
            continue
        found.append(event)

    if not found:
        result: dict[str, object] = {
            "matches": 0,
            "event": None,
            "reason": "keine Sendung mit diesem Titel im EPG-Snapshot",
        }
        titles = [
            str(entry["event"].title)
            for entry in decisions
            if isinstance(entry.get("event"), EpgEvent)
        ]
        with_suggestions(result, title, titles, "dem EPG-Snapshot")
        return result
    found.sort(key=lambda event: event.start)
    event = found[0]
    return {
        "matches": len(found),
        "event": event,
        "channel": event.channel_name or event.channel_id,
        "start": event.start.isoformat(),
    }


def recommend(
    entries: Iterable[Mapping[str, object]],
    statuses_by_path: Mapping[str, str | None],
    *,
    minimum: float = 7.0,
    limit: int = 5,
    offset: int = 0,
) -> dict[str, object]:
    """Films at or above an IMDb rating that the account has not settled.

    Resolve marks before deduplicating: a name-only mark on another copy
    must exclude the whole work, irrespective of the scan order.
    """
    without_rating = 0
    candidates: dict[int, Mapping[str, object]] = {}
    excluded: dict[int, str] = {}
    for entry in entries:
        raw_id = entry.get("tmdb_id")
        if raw_id is None:
            without_rating += 1
            continue
        tmdb_id = int(raw_id)
        status = statuses_by_path.get(str(entry.get("path") or ""))
        if status in {"gesehen", "schauen", "kein_interesse"}:
            if status == "gesehen" or tmdb_id not in excluded:
                excluded[tmdb_id] = status
        raw_rating = entry.get("imdb_rating")
        if raw_rating is None:
            without_rating += 1
            continue
        rating = float(raw_rating)
        if rating < minimum:
            continue
        candidates.setdefault(tmdb_id, entry)
    excluded_seen = 0
    excluded_wanted = 0
    films = []
    for tmdb_id, entry in candidates.items():
        if tmdb_id in excluded:
            if excluded[tmdb_id] == "gesehen":
                excluded_seen += 1
            else:
                excluded_wanted += 1
            continue
        films.append(
            {
                "title": str(entry.get("title") or ""),
                "year": entry.get("year"),
                "imdb_rating": round(float(entry["imdb_rating"]), 1),
                "imdb_votes": entry.get("imdb_votes"),
                "path": entry.get("path"),
            }
        )
    films.sort(key=lambda film: (-float(film["imdb_rating"]), str(film["title"]).casefold()))
    offset = max(0, offset)
    limit = max(1, min(limit, 50))
    page = films[offset : offset + limit]
    return {
        "min_rating": minimum,
        "total": len(films),
        "excluded_seen": excluded_seen,
        "excluded_wanted": excluded_wanted,
        "without_rating": without_rating,
        "films": page,
        "returned": len(page),
        "limit": limit,
        "offset": offset,
        "truncated": len(films) > offset + limit,
    }


def plan_summary(decisions: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """What the last plan did with every airing, grouped by its reason.

    Answers "how many recordings are prevented because an acceptable copy exists",
    "how many hit the timer cap" and similar questions without the caller having
    to walk 17k decisions.
    """
    actions: collections.Counter[str] = collections.Counter()
    reasons: collections.Counter[str] = collections.Counter()
    skipped: collections.Counter[str] = collections.Counter()
    for entry in decisions:
        action = str(entry.get("timer_action") or "unknown")
        actions[action] += 1
        reason = str(entry.get("timer_reason") or "")
        if reason:
            reasons[reason[:160]] += 1
        if action == "skip" and reason:
            skipped[reason[:160]] += 1
    # The questions people actually ask, answered as a single number. Asking the
    # model to add two entries of a nested dict went wrong: it reported the
    # airing count as "planned films" and invented the rest.
    copy_reasons = {
        reason: count
        for reason, count in skipped.items()
        if _is_acceptable_copy_skip(reason)
    }
    return {
        "prevented_by_acceptable_copy": sum(copy_reasons.values()),
        "prevented_by_acceptable_copy_detail": copy_reasons,
        "prevented_by_timer_cap": skipped.get("max_open_timers_per_movie reached", 0),
        "prevented_by_started_airing": (
            skipped.get(SKIP_AIRING_ENDED, 0) + skipped.get(SKIP_TIMER_MISSING_ON_AIR, 0)
        ),
        "added": actions.get("add", 0),
        "kept": actions.get("keep", 0),
        "decisions": sum(actions.values()),
        "by_action": dict(actions.most_common()),
        "skipped_by_reason": dict(skipped.most_common()),
        "reasons": dict(reasons.most_common(15)),
    }


def _is_acceptable_copy_skip(reason: str) -> bool:
    """Whether a skip reason says an existing copy keeps the airing out.

    The planner phrases that verdict several ways: an exact or unknown-quality
    match, a healthy copy at the airing's quality, and a better copy that Avior-Go
    would keep instead of the new recording.
    """
    return (
        reason == "acceptable existing movie"
        or reason == "a copy at this quality is already in the library"
        or reason.startswith("an existing copy already matches")
        or reason.endswith("; discarded")
    )


def count_known_genres(
    movies: Iterable[MovieFile], heads: Mapping[str, int] | None = None
) -> int:
    """Recordings whose genre the index can name at all.

    The Info line includes one, and a directory name covers the rest. Both need a
    look at the path, so the caller counts once per index (never once per
    search).
    """
    return sum(1 for movie in movies if movie.info_line or movie_genre(movie, heads))


def name_sort_key(name: str) -> str:
    """Order names the way the interface collates them.

    Umlauts keep their base letter (``Ü`` sorts at ``U``, not behind ``Z``) and
    ``ß`` becomes ``ss``, so the page the server pages and the order the table
    displays use the same key. Without this the last page of a descending title
    sort contained the umlaut names while the browser re-sorted them into the middle.
    """
    folded = unicodedata.normalize("NFKD", name.casefold())
    return "".join(character for character in folded if not unicodedata.combining(character))


def _library_metadata_for(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> Mapping[str, object] | None:
    row = indexed_metadata.get(movie.path.as_posix())
    return row if row is not None and row.get("video_mtime") == movie.modified else None


def _library_year_for(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> int | None:
    row = _library_metadata_for(movie, indexed_metadata)
    value = row.get("year") if row is not None else None
    return int(value) if isinstance(value, int) else movie.year


def _library_info_line_for(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> str:
    row = _library_metadata_for(movie, indexed_metadata)
    if row is not None:
        value = row.get("info_line")
        return value if isinstance(value, str) else ""
    return movie.info_line or ""


def _library_genre_for(
    movie: MovieFile,
    indexed_metadata: Mapping[str, Mapping[str, object]],
    heads: Mapping[str, int] | None,
) -> str:
    row = _library_metadata_for(movie, indexed_metadata)
    if row is None:
        return movie_genre(movie, heads)
    value = row.get("genre")
    if isinstance(value, str) and value:
        return value
    genre = library_genre(
        movie.path, movie.path.stem, info_line=_library_info_line_for(movie, indexed_metadata)
    )
    if genre:
        return genre
    head = movie.path.stem.partition(" - ")[0].strip().casefold()
    return "serie" if heads and heads.get(head, 0) >= RECURRING_SERIES else ""


def _library_recorded_at_for(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> str | None:
    row = _library_metadata_for(movie, indexed_metadata)
    value = row.get("recorded_at") if row is not None else None
    return value if isinstance(value, str) and value else None


def _nfo_status_for(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]]
) -> str:
    """Simplified NFO state for the episode inventory table."""
    row = indexed_metadata.get(movie.path.as_posix())
    status = row.get("nfo_status") if row is not None else None
    if isinstance(status, str) and status.strip().casefold().startswith("check nfo file"):
        return "check"
    if row is not None and "nfo_mtime" in row:
        has_nfo = row.get("nfo_mtime") is not None
    else:
        has_nfo = movie.nfo_modified is not None or bool(status)
    return "ok" if has_nfo else "missing"


def _recording_moment(
    movie: MovieFile, indexed_metadata: Mapping[str, Mapping[str, object]] | None
) -> float:
    """Epoch of the recording date, else of the file's mtime."""
    if indexed_metadata:
        # The index keys paths as POSIX (also on Windows, where str(Path)
        # would use backslashes and never find the row).
        meta = indexed_metadata.get(movie.path.as_posix())
        if isinstance(meta, Mapping):
            value = meta.get("recorded_at")
            if isinstance(value, str) and value:
                try:
                    return datetime.fromisoformat(value).timestamp()
                except ValueError:
                    pass
    return movie.modified or 0


def _imdb_pair(row: Mapping[str, object] | None) -> tuple[float | None, int | None] | None:
    """Never borrow a missing count from another rating source."""
    if row is None:
        return None
    rating, votes = row.get("imdb_rating"), row.get("imdb_votes")
    score = float(rating) if isinstance(rating, (float, int)) else None
    count = int(votes) if isinstance(votes, (float, int)) else None
    return (score, count) if score is not None or count is not None else None


def _rating_in_range(
    value: float | None, low: float | None, high: float | None
) -> bool:
    if low is None and high is None:
        return True
    if value is None:
        return False
    return (low is None or value >= low) and (high is None or value <= high)


def library_search(
    movies: Iterable[MovieFile],
    *,
    query: str = "",
    exact_title: str | None = None,
    kind: str | None = None,
    limit: int | None = 50,
    offset: int = 0,
    root: str | None = None,
    log_status: str | None = None,
    sort: str = "name",
    roots: Sequence[str] = (),
    days: int | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    genres_known: int | None = None,
    episode_patterns: Sequence[object] = (),
    series_context: Iterable[MovieFile] | None = None,
    mark_status_ids: frozenset[int] | None = None,
    tmdb_of: Callable[[str], int | None] | None = None,
    new_days: int | None = None,
    indexed_metadata: Mapping[str, Mapping[str, object]] | None = None,
    genre_filter: str | None = None,
    content_genre: str | None = None,
    program_type: str | None = None,
    resolution_filter: str | None = None,
    audio_filter: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    min_minutes: int | None = None,
    max_minutes: int | None = None,
    ratings: Mapping[str, float] | None = None,
    votes: Mapping[str, int] | None = None,
    matching_copies: Callable[[MovieFile], Mapping[str, MovieFile]] | None = None,
    min_rating: float | None = None,
    max_rating: float | None = None,
    min_votes: int | None = None,
    max_votes: int | None = None,
    min_tmdb_rating: float | None = None,
    max_tmdb_rating: float | None = None,
    mark_rating_ids: frozenset[int] | None = None,
    series_ratings: Mapping[str, Mapping[str, object]] | None = None,
    not_seen: bool = False,
    status_of_path: Callable[[str], str | None] | None = None,
    mark_status: str | None = None,
    rating_of_path: Callable[[str], bool] | None = None,
) -> dict[str, object]:
    """The recordings in the index that match a title fragment or a genre.

    `total` counts every match and is what a counting question wants; `returned`
    is capped by `limit`. Keeping the two names distinct prevents the model from
    reporting the capped page size ("50") when asked how many crime titles the
    library has.
    """
    # The suggestions re-read the collection, so a generator argument would be
    # empty by then.
    movies = list(movies)
    needle = query.strip().casefold()
    heads = _series_heads(movies) if kind or genre_filter else None
    ignored_query = ""
    effective_query = query
    if kind and needle in _GENRE_WORDS:
        # The word only repeats the genre; filtering titles by it drops the
        # recordings whose name does not happen to contain it.
        ignored_query = query.strip()
        needle = ""
        effective_query = ""
    root_prefix = (root or "").strip().rstrip("/")
    status_needle = (log_status or "").strip().casefold()
    # "added in the last N days" is a question about the file, and the scan reads
    # the modification time from the directory listing it already reads. Without
    # this, "what arrived this week" was answered with the size of the whole genre.
    cutoff = None
    if days is not None:
        cutoff = time.time() - max(1, days) * 86400
    new_window_disabled = new_days is not None and new_days <= 0
    if new_days is not None and not new_window_disabled:
        # The computed "new" window tightens whatever the caller asked: a work
        # recorded earlier is not new, whatever else it is. The recording date
        # decides (the same one the row shows); the file mtime only covers
        # recordings without a stated date - a re-encode moves it.
        arrived = time.time() - max(1, new_days) * 86400
        cutoff = arrived if cutoff is None else max(cutoff, arrived)
    # The query is parsed once, not once per recording: match_query re-splits its
    # argument, and with 8,000 recordings that was most of the search time.
    terms = _query_terms(effective_query)
    series_filters: list[bool] = []
    name_terms: list[str] = []
    for term in terms:
        normalized = term.casefold()
        if normalized == "series:yes":
            series_filters.append(True)
        elif normalized == "!series:yes":
            series_filters.append(False)
        else:
            name_terms.append(term)
    terms = name_terms
    series_heads = (
        _series_heads(series_context if series_context is not None else movies)
        if series_filters
        else None
    )

    def matches_series(movie: MovieFile) -> bool:
        if not series_filters:
            return True
        head = movie.path.stem.partition(" - ")[0].strip().casefold()
        return episode_marker(movie.path.stem, episode_patterns) is not None or bool(
            series_heads and series_heads.get(head, 0) >= RECURRING_SERIES
        )

    moment = time.time()

    def comparable(title: str) -> str:
        # A file name cannot hold a colon: "Tatort: X" is stored as "Tatort X"
        # in the pool and as "Tatort - X" in the library.
        return re.sub(r"(?:\s*:\s+|\s+[-\u2013]\s+|\s+)", " ", title).strip().casefold()

    exact = comparable(exact_title) if exact_title else None

    def matches_query(movie: MovieFile) -> bool:
        if exact and exact not in (
            comparable(movie.search_name or movie.path.stem), comparable(movie.sidecar_title or "")
        ):
            return False
        if not terms:
            return True
        name = movie.search_name or movie.path.stem
        recorded_path = movie.path.as_posix()
        return all(
            _term_matches(term, name, recorded_path, movie.modified, moment)
            for term in terms
        )

    metadata_rows = indexed_metadata or {}

    def metadata_for(movie: MovieFile) -> Mapping[str, object] | None:
        return _library_metadata_for(movie, metadata_rows)

    def year_for(movie: MovieFile) -> int | None:
        return _library_year_for(movie, metadata_rows)

    def info_line_for(movie: MovieFile) -> str:
        return _library_info_line_for(movie, metadata_rows)

    def genre_for(movie: MovieFile) -> str:
        return _library_genre_for(movie, metadata_rows, heads)

    def content_genres_for(movie: MovieFile) -> list[str]:
        row = metadata_for(movie)
        if row is None:
            return []
        return values_from_stored(row.get("content_genres"))

    program_heads: Mapping[str, int] | None = None

    def is_series_for(movie: MovieFile) -> bool:
        nonlocal program_heads
        row = metadata_for(movie)
        if row is not None:
            txt_series = row.get("txt_series")
            if isinstance(txt_series, str) and txt_series.strip():
                return True
        if episode_marker(movie.path.stem, episode_patterns) is not None:
            return True
        head = movie.path.stem.partition(" - ")[0].strip().casefold()
        if not head:
            return False
        if program_heads is None:
            program_heads = _series_heads(movies)
        return program_heads.get(head, 0) >= RECURRING_SERIES

    def program_types_for(movie: MovieFile) -> list[str]:
        return mediathek_taxonomy.classify_library_metadata(
            title=movie.search_name or movie.path.stem,
            info_line=info_line_for(movie),
            content_genres=content_genres_for(movie),
            series=is_series_for(movie),
        )

    def matches_kind(movie: MovieFile) -> bool:
        if not kind:
            return True
        needle = kind.strip().casefold()
        if needle and needle in info_line_for(movie).casefold():
            return True
        row = metadata_for(movie)
        if row is not None and isinstance(row.get("genre"), str) and row["genre"]:
            return str(row["genre"]).casefold() == needle
        return _matches_genre(movie, kind, heads)

    def duration_minutes_for(movie: MovieFile) -> int | None:
        row = metadata_for(movie)
        value = row.get("duration_minutes") if row is not None else None
        if isinstance(value, (int, float)):
            return round(value)
        return round(movie.duration_seconds / 60) if movie.duration_seconds else None

    def duration_seconds_for(movie: MovieFile) -> float | None:
        minutes = duration_minutes_for(movie)
        return minutes * 60 if minutes is not None else movie.duration_seconds

    def status_for(movie: MovieFile) -> str:
        row = metadata_for(movie)
        value = row.get("log_status") if row is not None else None
        return value if isinstance(value, str) and value else movie.log_status

    def recorded_at_for(movie: MovieFile) -> str | None:
        return _library_recorded_at_for(movie, metadata_rows)

    def recording_imdb(movie: MovieFile) -> tuple[float | None, int | None] | None:
        pair = _imdb_pair(metadata_for(movie))
        if pair is not None:
            return pair
        path = movie.path.as_posix()
        score = ratings.get(path) if ratings is not None else None
        count = votes.get(path) if votes is not None else None
        return (score, count) if score is not None or count is not None else None

    def film_db_tmdb_id_for(movie: MovieFile) -> int | None:
        """The film database's TMDB id for this path, None when there is no entry.

        `tmdb_of` reads the works copy of the film database's file list. A
        broken row must not fail the whole listing: it simply has no link.
        """
        if tmdb_of is None:
            return None
        try:
            return tmdb_of(movie.path.as_posix())
        except Exception:  # noqa: BLE001 - one bad works row has no entry
            return None

    def tmdb_rating_for(movie: MovieFile) -> float | None:
        row = metadata_for(movie)
        value = row.get("tmdb_rating") if row is not None else None
        return float(value) if isinstance(value, (int, float)) else None

    _series_rating_cache: dict[str, tuple[float | None, int | None]] = {}
    _known_series_keys: frozenset[str] | None = None
    _rating_heads: Mapping[str, int] | None = None

    def series_rating_entry(movie: MovieFile) -> tuple[float | None, int | None]:
        """Cached series-level IMDb rating/votes for this recording's series.

        The rating belongs to the series key, not the file, so one lookup
        answers every episode of a series; the head counts the request
        already built are reused instead of counting the library again.
        """
        nonlocal _known_series_keys, _rating_heads
        if series_ratings is None:
            return (None, None)
        if _rating_heads is None:
            _rating_heads = heads if heads is not None else _series_heads(movies)
        if _known_series_keys is None:
            _known_series_keys = frozenset(
                series_key(head, episode_patterns)
                for head, count in _rating_heads.items()
                if count >= RECURRING_SERIES
            )
        key = _series_parts_for_movie(
            movie, episode_patterns, _known_series_keys, metadata_rows
        )[0]
        if key in _series_rating_cache:
            return _series_rating_cache[key]
        result = _imdb_pair(series_ratings.get(key)) or (None, None)
        _series_rating_cache[key] = result
        return result

    def imdb_for(movie: MovieFile) -> tuple[float | None, int | None]:
        pair = recording_imdb(movie)
        if pair is None and matching_copies is not None:
            copies = matching_copies(movie)
            for path in sorted(copies):
                pair = recording_imdb(copies[path])
                if pair is not None:
                    break
        return pair if pair is not None else series_rating_entry(movie)

    def matches_imdb(movie: MovieFile) -> bool:
        score, count = imdb_for(movie)
        return _rating_in_range(score, min_rating, max_rating) and _rating_in_range(
            count, min_votes, max_votes
        )

    filter_imdb = any(value is not None for value in (min_rating, max_rating, min_votes, max_votes))

    def resolution_for(movie: MovieFile) -> str | None:
        row = metadata_for(movie)
        value = row.get("resolution") if row is not None else None
        if isinstance(value, str) and value:
            return value
        return f"{movie.width}x{movie.height}" if movie.width and movie.height else None

    def dimensions_for(movie: MovieFile) -> tuple[int | None, int | None]:
        resolution = resolution_for(movie)
        match = re.fullmatch(r"(\d{3,4})x(\d{3,4})", resolution or "")
        return (int(match.group(1)), int(match.group(2))) if match else (None, None)

    def audio_for(movie: MovieFile) -> str | None:
        row = metadata_for(movie)
        value = row.get("audio") if row is not None else None
        if isinstance(value, str) and value:
            return value
        channels = max(movie.audio_channels) if movie.audio_channels else 0
        return audio_layout(channels)

    def errors_for(movie: MovieFile) -> int | None:
        row = metadata_for(movie)
        if row is not None:
            value = row.get("errors")
            return int(value) if isinstance(value, int) else None
        return movie.metadata.errors if movie.metadata is not None else None

    def sort_by_value(value_for: Callable[[MovieFile], object | None], descending: bool) -> None:
        present = [(value_for(movie), movie) for movie in found]
        present_values = [(value, movie) for value, movie in present if value is not None]
        missing = [movie for value, movie in present if value is None]
        present_values.sort(key=lambda entry: name_sort_key(entry[1].path.stem))
        present_values.sort(key=lambda entry: entry[0], reverse=descending)  # type: ignore[arg-type]
        missing.sort(key=lambda movie: name_sort_key(movie.path.stem))
        found[:] = [movie for _value, movie in present_values] + missing

    genre_needle = (genre_filter or "").strip().casefold()
    content_genres = mediathek_taxonomy.facet_values(content_genre)
    program_types = mediathek_taxonomy.facet_values(
        mediathek_taxonomy.canonical_type(program_type) or program_type
    )
    resolution_needle = (resolution_filter or "").strip().casefold()
    audio_needle = (audio_filter or "").strip().casefold()
    date_from = (from_date or "").strip()
    date_to = (to_date or "").strip()

    found = [
        movie
        for movie in movies
        if (cutoff is None or _recording_moment(movie, indexed_metadata) >= cutoff)
        and matches_query(movie)
        and all(matches_series(movie) == expected for expected in series_filters)
        and matches_kind(movie)
        and (not genre_needle or genre_needle in genre_for(movie).casefold())
        and (
            not content_genres
            or not content_genres.isdisjoint(map(str.casefold, content_genres_for(movie)))
        )
        and (
            not program_types
            or not program_types.isdisjoint(map(str.casefold, program_types_for(movie)))
        )
        and (
            not resolution_needle
            or (resolution_for(movie) or "").casefold() == resolution_needle
        )
        and (not audio_needle or (audio_for(movie) or "").casefold() == audio_needle)
        and (
            not root_prefix
            or movie.path.as_posix().startswith(root_prefix + "/")
            or movie.path.as_posix() == root_prefix
        )
        and (not status_needle or status_for(movie).casefold() == status_needle)
        and not new_window_disabled
        and (
            (status_of_path(movie.path.as_posix()) == mark_status)
            if status_of_path is not None and mark_status not in (None, "neu", "not_seen")
            else (
                mark_status_ids is None
                or (tmdb_of is not None and tmdb_of(movie.path.as_posix()) in mark_status_ids
                    and (status_of_path is None or status_of_path(movie.path.as_posix()) is None))
            )
        )
        and (
            not not_seen
            or status_of_path is None
            or status_of_path(movie.path.as_posix()) != "gesehen"
        )
        and (year_from is None or (year_for(movie) is not None and year_for(movie) >= year_from))
        and (year_to is None or (year_for(movie) is not None and year_for(movie) <= year_to))
        and (
            not date_from
            or (recorded_at_for(movie) is not None and recorded_at_for(movie)[:10] >= date_from)
        )
        and (
            not date_to
            or (recorded_at_for(movie) is not None and recorded_at_for(movie)[:10] <= date_to)
        )
        and (min_minutes is None or (duration_minutes_for(movie) is not None and duration_minutes_for(movie) >= min_minutes))
        and (max_minutes is None or (duration_minutes_for(movie) is not None and duration_minutes_for(movie) <= max_minutes))
        and (not filter_imdb or matches_imdb(movie))
        and (
            rating_of_path(movie.path.as_posix()) if rating_of_path is not None else (
                mark_rating_ids is None
                or (tmdb_of is not None and tmdb_of(movie.path.as_posix()) in mark_rating_ids)
            )
        )
        and (
            (min_tmdb_rating is None and max_tmdb_rating is None)
            or (
                tmdb_rating_for(movie) is not None
                and (min_tmdb_rating is None or tmdb_rating_for(movie) >= min_tmdb_rating)
                and (max_tmdb_rating is None or tmdb_rating_for(movie) <= max_tmdb_rating)
            )
        )
    ]
    if sort == "duration":
        sort_by_value(duration_seconds_for, descending=True)
    elif sort == "duration-asc":
        sort_by_value(duration_seconds_for, descending=False)
    elif sort in {"length", "length-desc"}:
        sort_by_value(duration_minutes_for, descending=sort.endswith("-desc"))
    elif sort in {"year", "year-desc"}:
        sort_by_value(year_for, descending=sort.endswith("-desc"))
    elif sort in {"genre", "genre-desc"}:
        sort_by_value(
            lambda movie: genre_for(movie).casefold() or None,
            descending=sort.endswith("-desc"),
        )
    elif sort in {"content_genre", "content_genre-desc"}:
        sort_by_value(
            lambda movie: (
                value.casefold()
                if (value := first_for_sort(content_genres_for(movie))) is not None
                else None
            ),
            descending=sort.endswith("-desc"),
        )
    elif sort in {"program_type", "program_type-desc"}:
        sort_by_value(
            lambda movie: (
                ", ".join(program_types_for(movie)).casefold() or None
            ),
            descending=sort.endswith("-desc"),
        )
    elif sort in {"log", "log-desc"}:
        def log_status_sort_value(movie: MovieFile) -> str | None:
            value = status_for(movie).casefold()
            return value if value and value != "unknown" else None

        sort_by_value(log_status_sort_value, descending=sort.endswith("-desc"))
    elif sort in {"resolution", "resolution-desc"}:
        def resolution_value(movie: MovieFile) -> int | None:
            resolution = resolution_for(movie)
            match = re.fullmatch(r"(\d{3,4})x(\d{3,4})", resolution or "")
            return int(match.group(1)) * int(match.group(2)) if match else None

        sort_by_value(resolution_value, descending=sort.endswith("-desc"))
    elif sort in {"audio", "audio-desc"}:
        sort_by_value(
            lambda movie: {"2.0": 1, "5.1": 2}.get(audio_for(movie) or ""),
            descending=sort.endswith("-desc"),
        )
    elif sort in {"errors", "errors-desc"}:
        sort_by_value(errors_for, descending=sort.endswith("-desc"))
    elif sort in {"imdb", "imdb-desc"}:
        sort_by_value(lambda movie: imdb_for(movie)[0], descending=sort.endswith("-desc"))
    elif sort in {"imdb_votes", "imdb_votes-desc"}:
        sort_by_value(lambda movie: imdb_for(movie)[1], descending=sort.endswith("-desc"))
    elif sort in {"recorded", "recorded-desc"}:
        sort_by_value(recorded_at_for, descending=sort.endswith("-desc"))
    elif sort in {"episode", "episode-desc"}:
        descending = sort == "episode-desc"

        def episode_key(movie: MovieFile) -> tuple[bool, int, str]:
            name = movie.search_name or movie.path.stem
            head = name.partition(" - ")[0]
            number = episode_number(head)
            if number is None:
                return (True, 0, name_sort_key(name))
            return (False, -number if descending else number, name_sort_key(name))

        found.sort(key=episode_key)
    elif sort == "name-desc":
        found.sort(key=lambda movie: name_sort_key(movie.path.stem), reverse=True)
    else:
        found.sort(key=lambda movie: name_sort_key(movie.path.stem))
    # Pending rows need their library matches and log data before paging.
    bounded = len(found) if limit is None else max(1, min(limit, 500))
    start = max(0, offset)
    # The scan remains name-only. Sidecar metadata is added in the background;
    # count only known genre rows; do not treat every title as classified.
    if genres_known is None:
        if indexed_metadata is None:
            genres_known = count_known_genres(movies, heads)
        else:
            genres_known = sum(
                1 for movie in movies if info_line_for(movie) or genre_for(movie)
            )
    # Series label per returned row for the frontend's series jump: the same
    # gate as the series:yes filter (episode marker or a head occurring at
    # least RECURRING_SERIES times), plus a sidecar/folder name that parses
    # into a non-empty episode. Only the returned page pays for the split.
    row_series_heads = heads if heads is not None else _series_heads(movies)
    known_row_series = frozenset(
        series_key(head, episode_patterns)
        for head, count in row_series_heads.items()
        if count >= RECURRING_SERIES
    )

    def series_name_for(movie: MovieFile) -> str | None:
        key, label, episode = _series_parts_for_movie(
            movie, episode_patterns, known_row_series, metadata_rows
        )
        if not episode or not key:
            return None
        if episode_marker(_recording_name(movie), episode_patterns) is not None:
            return label
        head = _recording_name(movie).partition(" - ")[0].strip().casefold()
        if row_series_heads.get(head, 0) >= RECURRING_SERIES:
            return label
        metadata_name = _indexed_series_name(movie, metadata_rows)
        if metadata_name:
            parsed = _series_parts_for_name(_recording_name(movie), metadata_name, episode_patterns)
            if parsed is not None and parsed[2]:
                return label
            # A folder/sidecar name that begins the file name but is not
            # followed by " - " (a documentary series in its own folder,
            # "besseresser Die Tricks in Fanta ..."): the fallback split in
            # _series_parts_for_movie already produced this episode from it.
            if series_key(metadata_name, episode_patterns) == key:
                return label
        return None

    rows = []
    for movie in found[start : start + bounded]:
        width, height = dimensions_for(movie)
        imdb_rating, imdb_votes = imdb_for(movie)
        rows.append(
            {
                "name": movie.search_name or movie.path.stem,
                "series_name": series_name_for(movie),
                "genre": genre_for(movie),
                "content_genres": content_genres_for(movie),
                "program_types": program_types_for(movie),
                "year": year_for(movie),
                "path": movie.path.as_posix(),
                "width": width,
                "height": height,
                "resolution": resolution_for(movie),
                "audio_channels": list(movie.audio_channels),
                "audio": audio_for(movie),
                "errors": errors_for(movie),
                "imdb_rating": imdb_rating,
                "imdb_votes": imdb_votes,
                "film_db_tmdb_id": film_db_tmdb_id_for(movie),
                "recorded_at": recorded_at_for(movie),
                "log_status": status_for(movie),
                "duration_minutes": duration_minutes_for(movie),
                "modified": movie.modified,
            }
        )
    statuses = sorted({status_for(movie) for movie in movies if status_for(movie)})
    rendered = (
        _render_library(found, days=days, genre=(kind or genre_filter or ""))
        if days is not None
        else None
    )
    result: dict[str, object] = {
        "query": query,
        "ignored_query": ignored_query,
        "kind": kind or "",
        "content_genre": content_genre or "",
        "program_type": program_type or "",
        "root": root or "",
        "log_status": log_status or "",
        "sort": sort,
        "days": days,
        "total": len(found),
        "returned": len(rows),
        "limit": bounded,
        "offset": start,
        "genres_known": genres_known,
        "recordings": rows,
        "roots": [path.rstrip("/") for path in roots],
        "log_statuses": statuses,
    }
    if rendered is not None:
        result["rendered"] = rendered
    if not_seen and status_of_path is None:
        # The account's statuses could not be resolved. Reporting every row
        # as "not seen" without a word would claim seen works are unseen, so
        # the failure is stated and the filter is not counted as applied.
        result["mark_status_error"] = (
            "Der persönliche Status konnte nicht aufgelöst werden; "
            "der Filter 'nicht gesehen' wurde nicht angewendet."
        )
    problems = query_problems(effective_query)
    if problems:
        result["ignored_terms"] = problems
        result["hint"] = (
            "Diese Begriffe konnte die Suche nicht anwenden: "
            + ", ".join(problems)
            + ". Für das Alter einer Datei gilt `dm:7d`, `dm:today`, `dm:2025`, "
            "`dm:2025-08` oder `dm:2025-08-20`."
        )
    elif kind and not genres_known:
        result["hint"] = (
            "No recording in the index carries a genre: neither the Info line of "
            "the .txt sidecar nor a genre directory (KrimiHD, DokHD, FilmeHD) is "
            "known. A genre count cannot be answered from the library - say so, "
            "and do not count titles that happen to contain the genre word."
        )
    elif query.strip() and not found:
        with_suggestions(
            result, query, (movie.path.stem for movie in movies), "der Library"
        )
    return result


def _common_directory(directories: set[str]) -> str | None:
    """The folder a series lives in, or the deepest parent its copies share."""
    if not directories:
        return None
    if len(directories) == 1:
        return next(iter(directories))
    parts = [PurePosixPath(value).parts for value in sorted(directories)]
    shared = list(parts[0])
    for other in parts[1:]:
        size = 0
        while size < len(shared) and size < len(other) and shared[size] == other[size]:
            size += 1
        shared = shared[:size]
    return str(PurePosixPath(*shared)) if shared else None


@dataclass(frozen=True, slots=True)
class SeriesCatalogRecord:
    genre: str
    episode: str
    content_genres: tuple[str, ...]
    year: int | None
    recorded_date: str | None
    path: str


@dataclass(frozen=True, slots=True)
class SeriesCatalogBase:
    rows: tuple[dict[str, object], ...]
    members: dict[str, tuple[SeriesCatalogRecord, ...]]
    genres: tuple[str, ...]


def series_catalog_base(
    movies: Iterable[MovieFile],
    episode_patterns: Sequence[object],
    indexed_metadata: Mapping[str, Mapping[str, object]],
    *,
    read_sidecars: bool = True,
) -> SeriesCatalogBase:
    """One pass over the library: which works are series, and their facts.

    A work is a series from two distinct episodes on; copies of one episode
    collapse into one key, so a film cannot become a series. The row carries the
    series-level fields a question needs (predominant genre, first/last
    production year, recorded range) and the per-record membership the caller's
    filters decide. Both the Series tab and the chat's query source start here,
    so their counts cannot drift apart.
    """
    library_movies = tuple(movies)
    metadata_rows = indexed_metadata or {}
    known_series_keys = _recognized_series_keys(
        library_movies, episode_patterns, metadata_rows
    )
    heads = _series_heads(library_movies)
    # This list names a work from two episodes on; the recognition used by the
    # filters and the planner waits for three airings. The extra keys widen only
    # this catalog, and the episode count below still has to be at least two.
    catalog_keys = known_series_keys | frozenset(
        key
        for key in (
            series_key(head, episode_patterns)
            for head, count in heads.items()
            if count >= 2
        )
        if key
    )

    aggregates: dict[str, tuple[str, set[str], set[str]]] = {}
    members: dict[str, list[SeriesCatalogRecord]] = {}
    # One indexed recording per series, so "move the whole series" has a source
    # the move route can validate before it expands to every episode.
    first_paths: dict[str, str] = {}
    # Every folder the series' recordings live in; the row shows the common one.
    directories: dict[str, set[str]] = {}
    # The genres the catalog actually holds - the GUI offers these in the
    # filter, independent of which page of the media library is loaded.
    record_genres: dict[str, set[str]] = {}
    genre_counts: dict[str, collections.Counter[str]] = {}
    genre_labels: dict[str, dict[str, str]] = {}
    year_bounds: dict[str, list[int | None]] = {}
    date_bounds: dict[str, list[str | None]] = {}
    for movie in library_movies:
        key, name, episode = _series_parts_for_movie(
            movie, episode_patterns, catalog_keys, metadata_rows
        )
        if key not in catalog_keys:
            continue
        aggregate = aggregates.get(key)
        if aggregate is None:
            name, episode_keys, season_keys = name, set(), set()
        else:
            name, episode_keys, season_keys = aggregate

        episode_number = _episode_number_for(movie, metadata_rows, read_sidecars=read_sidecars)
        episode_key = episode_identity_key(
            episode, movie.path.stem, episode_patterns, episode_number=episode_number
        )
        if not episode_key:
            episode_key = normalize_title(movie.path.stem)
        if episode_key:
            episode_keys.add(episode_key)
        # The episode marker first; a folder named "Staffel 4" answers for the
        # many recordings whose names carry only a counter ("Babylon Berlin (29)").
        season = season_number(movie.path.stem, episode_patterns) or season_from_path(
            movie.path
        )
        if season is not None:
            season_keys.add(season)

        genre = _library_genre_for(movie, metadata_rows, heads)
        record_genres.setdefault(key, set()).add(genre)
        if genre:
            folded = genre.casefold()
            genre_labels.setdefault(key, {}).setdefault(folded, genre)
            genre_counts.setdefault(key, collections.Counter())[folded] += 1
        year = _library_year_for(movie, metadata_rows)
        if year is not None:
            low, high = year_bounds.get(key, [None, None])
            year_bounds[key] = [
                year if low is None or year < low else low,
                year if high is None or year > high else high,
            ]
        recorded_at = _library_recorded_at_for(movie, metadata_rows)
        if recorded_at:
            stamp = recorded_at[:10]
            low, high = date_bounds.get(key, [None, None])
            date_bounds[key] = [
                stamp if low is None or stamp < low else low,
                stamp if high is None or stamp > high else high,
            ]
        recorded_date = recorded_at[:10] if recorded_at else None
        member_row = metadata_rows.get(movie.path.as_posix()) or {}
        content_values = tuple(values_from_stored(member_row.get("content_genres")))
        members.setdefault(key, []).append(
            SeriesCatalogRecord(
                genre=genre,
                episode=episode,
                content_genres=content_values,
                year=year,
                recorded_date=recorded_date,
                path=movie.path.as_posix(),
            )
        )
        aggregates[key] = (name, episode_keys, season_keys)
        first_paths.setdefault(key, movie.path.as_posix())
        directories.setdefault(key, set()).add(movie.path.parent.as_posix())

    def predominant_genre(key: str) -> str:
        counts = genre_counts.get(key)
        if not counts:
            return ""
        labels = genre_labels.get(key, {})
        # Count first, then the name: a tie must not depend on insertion order.
        folded = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
        return labels.get(folded, folded)

    rows = [
        {
            "key": key,
            "name": name,
            "path": first_paths.get(key),
            "directories": sorted(directories.get(key, set())),
            "directory": _common_directory(directories.get(key, set())),
            "seasons": len(seasons) if seasons else None,
            "episodes": len(episodes),
            "genre": predominant_genre(key),
            "content_genres": sorted(
                {
                    value
                    for record in members.get(key, ())
                    for value in record.content_genres
                },
                key=str.casefold,
            ),
            "first_year": year_bounds.get(key, [None, None])[0],
            "last_year": year_bounds.get(key, [None, None])[1],
            "recorded_from": date_bounds.get(key, [None, None])[0],
            "recorded_to": date_bounds.get(key, [None, None])[1],
        }
        for key, (name, episodes, seasons) in aggregates.items()
        if len(episodes) >= 2
    ]
    row_keys = [str(row["key"]) for row in rows]
    genres = tuple(
        sorted(
            {
                genre
                for key in row_keys
                for genre in record_genres.get(key, set())
                if genre
            }
        )
    )
    return SeriesCatalogBase(
        rows=tuple(rows),
        members={key: tuple(members.get(key, ())) for key in row_keys},
        genres=genres,
    )


def filter_series_catalog(
    base: SeriesCatalogBase,
    *,
    mark_status_ids: frozenset[int] | None = None,
    tmdb_of: Callable[[str], int | None] | None = None,
    genre_filter: str | None = None,
    content_genre: str | None = None,
    name_filter: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    min_episodes: int | None = None,
    max_episodes: int | None = None,
    min_seasons: int | None = None,
    max_seasons: int | None = None,
    sort: str = "name",
    limit: int = 100,
    offset: int = 0,
    series_ratings: Mapping[str, Mapping[str, object]] | None = None,
    series_statuses: Mapping[str, str | None] | None = None,
    mark_status: str | None = None,
    status_of_path: Callable[[str], str | None] | None = None,
    imdb_rating_from: float | None = None,
    imdb_rating_to: float | None = None,
    imdb_votes_from: int | None = None,
    imdb_votes_to: int | None = None,
    user_rating_from: float | None = None,
    user_rating_to: float | None = None,
    user_ratings: Mapping[str, float | None] | None = None,
) -> dict[str, object]:
    """Filter, sort and page a cached series catalog snapshot.

    ``series_ratings`` carries the on-demand IMDb ratings cached per series
    key; the page rows gain ``imdb_rating``/``imdb_votes``/``imdb_id`` (null
    when never fetched) without touching the cached snapshot rows.
    ``series_statuses`` carries the account's watch status per series key;
    page rows gain ``status`` (null without a film-database work or account).
    Inclusive bounds apply independently to the series IMDb rating, vote
    count and ``user_ratings`` (median own rating of the series' episodes).
    Missing values never match an active bound.
    """
    # "der bozen" finds "Der Bozen-Krimi"; runs of spaces collapse like everywhere
    # else, so a pasted name with two spaces still matches.
    name_needle = " ".join((name_filter or "").split()).casefold()
    genre_needle = (genre_filter or "").strip().casefold()
    content_genres = mediathek_taxonomy.facet_values(content_genre)
    date_from = (from_date or "").strip()
    date_to = (to_date or "").strip()

    def record_matches(record: SeriesCatalogRecord) -> bool:
        if genre_needle and genre_needle not in record.genre.casefold():
            return False
        if year_from is not None or year_to is not None:
            if record.year is None:
                return False
            if year_from is not None and record.year < year_from:
                return False
            if year_to is not None and record.year > year_to:
                return False
        if mark_status_ids is not None:
            matched = tmdb_of is not None and tmdb_of(record.path) in mark_status_ids
            if (
                not matched
                and mark_status not in (None, "neu")
                and status_of_path is not None
            ):
                # Episodes marked under a name work key have no TMDB id to
                # match, but the account's stated status still counts.
                matched = status_of_path(record.path) == mark_status
            if not matched:
                return False
        if date_from or date_to:
            if date_from and (
                record.recorded_date is None or record.recorded_date < date_from
            ):
                return False
            if date_to and (
                record.recorded_date is None or record.recorded_date > date_to
            ):
                return False
        return True

    def within_counts(row: Mapping[str, object]) -> bool:
        episodes = int(row["episodes"])
        seasons = row["seasons"]
        if min_episodes is not None and episodes < min_episodes:
            return False
        if max_episodes is not None and episodes > max_episodes:
            return False
        if min_seasons is not None and (seasons is None or int(seasons) < min_seasons):
            return False
        if max_seasons is not None and (seasons is None or int(seasons) > max_seasons):
            return False
        return True

    record_filters_active = (
        bool(genre_needle)
        or year_from is not None
        or year_to is not None
        or mark_status_ids is not None
        or bool(date_from)
        or bool(date_to)
    )
    # The filter picks which of those rows match; the full number stays visible
    # so "12 of 623 series" is answerable without clearing the filters.
    ratings = series_ratings or {}
    filter_scores = imdb_rating_from is not None or imdb_rating_to is not None
    filter_votes = imdb_votes_from is not None or imdb_votes_to is not None

    def imdb_value(row: Mapping[str, object], column: str) -> float | int | None:
        entry = ratings.get(str(row["key"]))
        value = entry.get(column) if entry is not None else None
        if value is None:
            return None
        return int(value) if column == "imdb_votes" else float(value)

    rows = [
        row
        for row in base.rows
        if (
            mark_status != "not_seen"
            or (series_statuses or {}).get(str(row["key"])) != "gesehen"
        )
        and within_counts(row)
        and (
            not filter_scores
            or _rating_in_range(imdb_value(row, "imdb_rating"), imdb_rating_from, imdb_rating_to)
        )
        and (
            not filter_votes
            or _rating_in_range(imdb_value(row, "imdb_votes"), imdb_votes_from, imdb_votes_to)
        )
        and _rating_in_range(
            (user_ratings or {}).get(str(row["key"])),
            user_rating_from,
            user_rating_to,
        )
        and (not name_needle or name_needle in str(row["name"]).casefold())
        and (
            not content_genres
            or not content_genres.isdisjoint(map(str.casefold, row.get("content_genres") or ()))
        )
        and (
            not record_filters_active
            or any(
                record_matches(record)
                for record in base.members.get(str(row["key"]), ())
            )
        )
    ]
    valid_sorts = {
        "name",
        "name-desc",
        "directory",
        "directory-desc",
        "seasons",
        "seasons-desc",
        "episodes",
        "episodes-desc",
        "year",
        "year-desc",
        "genre",
        "genre-desc",
        "content_genre",
        "content_genre-desc",
        "recorded",
        "recorded-desc",
        "rating",
        "rating-desc",
        "imdb_votes",
        "imdb_votes-desc",
        "status",
        "status-desc",
        "user_rating",
        "user_rating-desc",
    }
    sort_value = sort if sort in valid_sorts else "name"
    field = sort_value.removesuffix("-desc")
    descending = sort_value.endswith("-desc")
    if field == "content_genre":
        present = [row for row in rows if row.get("content_genres")]
        missing = [row for row in rows if not row.get("content_genres")]
        present.sort(
            key=lambda row: first_for_sort(row.get("content_genres") or ()).casefold(),  # type: ignore[union-attr]
            reverse=descending,
        )
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing
    elif field == "name":
        rows.sort(key=lambda row: name_sort_key(str(row["name"])), reverse=descending)
    elif field == "directory":
        present = [row for row in rows if row["directory"]]
        missing = [row for row in rows if not row["directory"]]
        present.sort(key=lambda row: str(row["directory"]).casefold(), reverse=descending)
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing
    elif field == "status":
        statuses = series_statuses or {}
        status_order = {"neu": 0, "schauen": 1, "gesehen": 2, "kein_interesse": 3}

        def status_of(row: Mapping[str, object]) -> str | None:
            value = statuses.get(str(row["key"]))
            return str(value) if value else None

        present = [row for row in rows if status_of(row) is not None]
        missing = [row for row in rows if status_of(row) is None]
        present.sort(key=lambda row: name_sort_key(str(row["name"])))
        present.sort(
            key=lambda row: status_order.get(str(status_of(row)), len(status_order)),
            reverse=descending,
        )
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing
    elif field == "user_rating":
        ratings_by_series = user_ratings or {}

        def user_rating_of(row: Mapping[str, object]) -> float | None:
            value = ratings_by_series.get(str(row["key"]))
            return float(value) if value is not None else None

        present = [row for row in rows if user_rating_of(row) is not None]
        missing = [row for row in rows if user_rating_of(row) is None]
        present.sort(key=lambda row: name_sort_key(str(row["name"])))
        present.sort(key=lambda row: float(user_rating_of(row) or 0.0), reverse=descending)
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing
    elif field in {"rating", "imdb_votes"}:
        column = "imdb_rating" if field == "rating" else "imdb_votes"

        def imdb_sort_key(row: Mapping[str, object]) -> tuple[bool, float, str]:
            value = imdb_value(row, column)
            number = value if value is not None else 0
            return value is None, -number if descending else number, name_sort_key(str(row["name"]))

        rows.sort(key=imdb_sort_key)
    elif field in {"year", "genre", "recorded"}:
        key_field = "first_year" if field == "year" else "genre" if field == "genre" else "recorded_from"
        present = [row for row in rows if row[key_field] is not None]
        missing = [row for row in rows if row[key_field] is None]
        if field == "genre":
            present.sort(key=lambda row: str(row[key_field]).casefold(), reverse=descending)
        else:
            present.sort(key=lambda row: str(row[key_field]), reverse=descending)
        present.sort(key=lambda row: name_sort_key(str(row["name"])))
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing
    else:
        present = [row for row in rows if row[field] is not None]
        missing = [row for row in rows if row[field] is None]
        present.sort(key=lambda row: name_sort_key(str(row["name"])))
        present.sort(key=lambda row: int(row[field]), reverse=descending)
        missing.sort(key=lambda row: name_sort_key(str(row["name"])))
        rows = present + missing

    bounded = max(1, min(limit, 500))
    start = max(0, offset)
    raw_page = rows[start : start + bounded]
    statuses = series_statuses or {}
    page = []
    for row in raw_page:
        entry = ratings.get(str(row["key"]))
        page.append({
            **row,
            "imdb_rating": entry.get("imdb_rating") if entry is not None else None,
            "imdb_votes": entry.get("imdb_votes") if entry is not None else None,
            "imdb_id": entry.get("imdb_id") if entry is not None else None,
            "status": statuses.get(str(row["key"])),
            "user_rating": (user_ratings or {}).get(str(row["key"])),
        })
    return {
        "series": page,
        "total": len(rows),
        "total_all": len(base.rows),
        "genres": list(base.genres),
        "returned": len(page),
        "limit": bounded,
        "offset": start,
        "sort": sort_value,
    }


def library_series(
    movies: Iterable[MovieFile],
    *,
    episode_patterns: Sequence[object] = (),
    indexed_metadata: Mapping[str, Mapping[str, object]] | None = None,
    mark_status_ids: frozenset[int] | None = None,
    tmdb_of: Callable[[str], int | None] | None = None,
    genre_filter: str | None = None,
    content_genre: str | None = None,
    name_filter: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    min_episodes: int | None = None,
    max_episodes: int | None = None,
    min_seasons: int | None = None,
    max_seasons: int | None = None,
    sort: str = "name",
    limit: int = 100,
    offset: int = 0,
    series_ratings: Mapping[str, Mapping[str, object]] | None = None,
    series_statuses: Mapping[str, str | None] | None = None,
    mark_status: str | None = None,
    status_of_path: Callable[[str], str | None] | None = None,
    imdb_rating_from: float | None = None,
    imdb_rating_to: float | None = None,
    imdb_votes_from: int | None = None,
    imdb_votes_to: int | None = None,
    user_rating_from: float | None = None,
    user_rating_to: float | None = None,
    user_ratings: Mapping[str, float | None] | None = None,
) -> dict[str, object]:
    """Catalog recognized series with full counts and per-record filters."""
    base = series_catalog_base(movies, episode_patterns, indexed_metadata or {})
    return filter_series_catalog(
        base,
        mark_status_ids=mark_status_ids,
        tmdb_of=tmdb_of,
        genre_filter=genre_filter,
        content_genre=content_genre,
        name_filter=name_filter,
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
        series_ratings=series_ratings,
        series_statuses=series_statuses,
        mark_status=mark_status,
        status_of_path=status_of_path,
        imdb_rating_from=imdb_rating_from,
        imdb_rating_to=imdb_rating_to,
        imdb_votes_from=imdb_votes_from,
        imdb_votes_to=imdb_votes_to,
        user_rating_from=user_rating_from,
        user_rating_to=user_rating_to,
        user_ratings=user_ratings,
    )


def count_films(
    movies: Iterable[MovieFile],
    base: SeriesCatalogBase,
    works_by_path: Mapping[str, Mapping[str, object]],
    patterns: Sequence[object],
) -> int:
    """Count distinct non-episode works, even when only some copies have IDs."""
    episodes = {record.path for records in base.members.values() for record in records}
    ids: set[int] = set()
    named: set[str] = set()
    identified: set[str] = set()
    for movie in movies:
        path = movie.path.as_posix()
        if path in episodes or episode_marker(movie.path.stem, patterns) is not None:
            continue
        key = movie.canonical_key or normalize_title(movie.search_name or movie.path.stem)
        work = works_by_path.get(path)
        if work and isinstance(work.get("tmdb_id"), int):
            ids.add(work["tmdb_id"])
            identified.add(key)
        else:
            named.add(key)
    named.difference_update(identified)
    return len(ids) + len(named)


def series_query_rows(
    base: SeriesCatalogBase,
    *,
    series_ratings: Mapping[str, Mapping[str, object]] | None = None,
    statuses: Mapping[str, str | None] | None = None,
    ratings: Mapping[str, float | None] | None = None,
) -> list[dict[str, object]]:
    """One row per series with IMDb scores, vote counts and personal ratings."""
    scores = series_ratings or {}
    rows = []
    for row in base.rows:
        key = str(row["key"])
        entry = scores.get(key)
        rows.append({
            "name": row["name"],
            "episodes": row["episodes"],
            "seasons": row["seasons"],
            "genre": row["genre"],
            "first_year": row["first_year"],
            "last_year": row["last_year"],
            "recorded_from": row["recorded_from"],
            "recorded_to": row["recorded_to"],
            "imdb_rating": entry.get("imdb_rating") if entry is not None else None,
            "imdb_votes": entry.get("imdb_votes") if entry is not None else None,
            "mark_status": statuses.get(key) if statuses else None,
            "rating": ratings.get(key) if ratings else None,
        })
    return rows


_DAY_WINDOW = re.compile(r"^(\d{1,4})\s*(?:d|days?|tage?n?)$", re.IGNORECASE)
_ISO_DAY = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")


def _dm_hit(value: str, modified: float | None, now: float) -> bool | None:
    """True/False for a usable dm: window, None when the value means nothing.

    "dm:2025", "dm:2025-08", "dm:2025-08-20", "dm:7d" and "dm:today" are windows.
    Anything else must not silently drop every row: an unrecognised value is
    reported as an ignored term; it does not filter with False.
    """
    value = value.strip().casefold()
    if value in {"today", "heute"}:
        return modified is not None and now - modified <= 86400
    if window := _DAY_WINDOW.match(value):
        return (
            modified is not None and now - modified <= int(window.group(1)) * 86400
        )
    if iso := _ISO_DAY.match(value):
        year, month, day = iso.groups()
        prefix = year + (f"-{month}" if month else "") + (f"-{day}" if day else "")
        # A window needs a timestamp; without one the row cannot match.
        return (
            modified is not None
            and time.strftime("%Y-%m-%d", time.localtime(modified)).startswith(prefix)
        )
    return None


def _search_forms(value: str) -> tuple[str, str]:
    """A title or term in short and long keyboard spelling.

    'Süßer' becomes ('susser', 'suesser'); 'susser' and 'suesser' both become
    a form that matches it. Both variants are needed: collapsing 'ue' to 'u'
    alone would corrupt unrelated words such as 'quer'. Identity and duplicate
    keys never use this fold - it is only the keyboard layer of search.
    """
    folded = value.casefold()
    short = folded.translate(str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss"}))
    long = folded.translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return short, long


def _query_terms(query: str) -> list[str]:
    """Split a search into terms, keeping quoted phrases together.

    The field behaves like Everything's: whitespace separates terms that must all
    match, quotes keep a phrase with spaces in one piece.
    """
    terms: list[str] = []
    current: list[str] = []
    quoted = False
    for character in query:
        if character == '"':
            quoted = not quoted
            continue
        if character.isspace() and not quoted:
            if current:
                terms.append("".join(current))
                current = []
            continue
        current.append(character)
    if current:
        terms.append("".join(current))
    # Everything accepts "*.docx | *.xlsx" with spaces around the bar. Splitting
    # on whitespace first made the bare "|" its own term, which then matched
    # nothing - or everything. The neighbours become one alternation.
    merged: list[str] = []
    for term in terms:
        if term == "|" and merged:
            merged[-1] = merged[-1] + "|"
            continue
        if merged and merged[-1].endswith("|") and not merged[-1][:-1].endswith("\\"):
            merged[-1] = merged[-1] + term
            continue
        merged.append(term)
    return [term for term in merged if term != "|"]


def _term_matches(
    term: str, name: str, path: str, modified: float | None, now: float
) -> bool:
    negate = term.startswith("!")
    if negate:
        term = term[1:]
    if not term:
        return True
    field = "name"
    lowered = term.casefold()
    if lowered.startswith("*."):
        # Everything's shorthand for a suffix: "*.mkv" is not a text fragment,
        # it asks for the file end.
        field, term = "ext", term[2:]
    elif lowered.startswith("path:"):
        field, term = "path", term[5:]
    elif lowered.startswith("dm:"):
        field, term = "modified", term[3:]
    elif lowered.startswith("ext:"):
        field, term = "ext", term[4:]

    if field == "name":
        haystack_forms = _search_forms(name)
    elif field == "path":
        haystack_forms = _search_forms(path)
    elif field == "ext":
        # The end of the file name, not a fragment anywhere in the path: a
        # recording called "...mp4-Trick" is no mp4.
        filename = path.rsplit("/", 1)[-1]
        suffix = filename.rsplit(".", 1)[-1] if "." in filename else ""
        suffix_forms = _search_forms(suffix) if suffix else ("", "")
        # Everything accepts "jpg;png;gif" and the field already accepted "|".
        wanted = [
            form.lstrip(".")
            for part in re.split(r"[|;]", term)
            if part.strip()
            for form in _search_forms(part.strip())
        ]
        if not wanted:
            return True
        return any(suffix_form in wanted for suffix_form in suffix_forms) != negate
    else:
        # dm: windows are ranges, not text: "dm:7d", "dm:today", "dm:2026-10".
        hit = _dm_hit(term, modified, now)
        if hit is None:
            # A value this parser does not know must not swallow the result: it
            # counts as no term, and query_problems() reports it.
            return True
        return hit != negate

    alternatives = [part for part in term.split("|") if part]
    hit = any(_text_matches(alternative, haystack_forms) for alternative in alternatives)
    if not alternatives:
        return True
    return hit != negate


def _text_matches(term: str, haystack_forms: tuple[str, str]) -> bool:
    """Match a fragment, or the whole name when the term contains a wildcard."""
    term_forms = _search_forms(term)
    if not any("*" in form or "?" in form for form in term_forms):
        return any(t in h for t in term_forms for h in haystack_forms)

    for folded in term_forms:
        parts: list[str] = []
        index = 0
        while index < len(folded):
            character = folded[index]
            if character == "*":
                if index + 1 < len(folded) and folded[index + 1] == "*":
                    parts.append(".*")
                    index += 2
                else:
                    parts.append(r"[^/\\]*")
                    index += 1
            elif character == "?":
                parts.append(r"[^/\\]")
                index += 1
            else:
                parts.append(re.escape(character))
                index += 1
        pattern = re.compile("".join(parts))
        if any(pattern.fullmatch(haystack) for haystack in haystack_forms):
            return True
    return False


def query_problems(query: str) -> list[str]:
    """Terms the search could not apply, so the answer can say so.

    "dm:irgendwas" is a window the parser does not know. Ignoring it silently
    would look like "nothing found" for a different reason than the operator
    thinks.
    """
    problems: list[str] = []
    for term in _query_terms(query):
        body = term[1:] if term.startswith("!") else term
        if body.casefold().startswith("dm:"):
            if _dm_hit(body[3:], time.time(), time.time()) is None:
                problems.append(term)
    return problems


def match_query(
    query: str,
    *,
    name: str,
    path: str = "",
    modified: float | None = None,
    now: float | None = None,
) -> bool:
    """Everything-like matching over one recording: all terms must match.

    "wilsberg dm:7d" finds Wilsberg files that changed in the last week;
    "wilsberg|tatort !trailer" is an alternation with an exclusion;
    "ext:mp4" or "*.mp4" asks for the file end. Without a query everything
    matches, so the caller can pass it unconditionally.
    """
    terms = _query_terms(query)
    if not terms:
        return True
    moment = time.time() if now is None else now
    return all(
        _term_matches(term, name, path or name, modified, moment) for term in terms
    )


def library_suggest(
    movies: Iterable[MovieFile],
    query: str,
    limit: int = 20,
    indexed_metadata: Mapping[str, Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Series names and titles that contain the typed fragment.

    Two lists, because they answer two questions: "In aller Freundschaft" is what
    an operator means by a series, and the single episode is what he types after
    it. Series come first, then the recordings. The sidecar's series name wins
    over the file head: a two-part film is "1937 - Das Ende der Unschuld", not
    the "1937" before its first dash.
    """
    needle = query.strip().casefold()
    bounded = max(1, min(limit, 50))
    if not needle:
        return {"query": query, "series": [], "titles": []}
    metadata_rows = indexed_metadata or {}

    # A file can carry the marker twice ("Serie (923) (923) - Folge") and the old
    # form uses a season/episode pair ("Serie (S11_E14) - Folge"). Both are markers,
    # not part of the name, so the stripping repeats until nothing is left. The
    # "(1/2)" of a two-part film is the same kind of marker; the "/" cannot appear
    # in a file name, so the on-disk spelling uses "_".
    marker = re.compile(
        r"\s*\(\s*(?:[Ss]\d{1,2}[\s_/]?[Ee]\d{1,2}|\d{1,2}\s*[/_]\s*\d{1,2}|\d{1,6})\s*\)\s*$"
    )

    def series_part(title: str) -> str:
        head = title.partition(" - ")[0].strip()
        previous = None
        while previous != head:
            previous = head
            head = marker.sub("", head).strip()
        return head

    series: dict[str, str] = {}
    starts: list[str] = []
    contains: list[str] = []
    for movie in movies:
        name = movie.path.stem
        metadata_name = _indexed_series_name(movie, metadata_rows)
        head = series_part(name)
        if metadata_name:
            # The sidecar Title names the episode ("… (2)"), so the marker has
            # to go before the name is offered as the series.
            stripped = metadata_name
            previous = None
            while previous != stripped:
                previous = stripped
                stripped = marker.sub("", stripped).strip()
            head = stripped or metadata_name
        if head and head.casefold() != name.casefold() and needle in head.casefold():
            series.setdefault(head.casefold(), head)
        if needle not in name.casefold():
            continue
        # A word that starts with the fragment is a better bet than one that
        # contains it in the middle.
        if name.casefold().startswith(needle) or any(
            part.startswith(needle) for part in name.casefold().replace("-", " ").split()
        ):
            starts.append(name)
        else:
            contains.append(name)

    names = sorted(series.values(), key=str.casefold)[:bounded]
    titles = sorted(starts, key=str.casefold)[:bounded]
    if len(titles) < bounded:
        titles += sorted(contains, key=str.casefold)[: bounded - len(titles)]
    return {"query": query, "series": names, "titles": titles}


def planned(
    timer_rows: Iterable[Mapping[str, object]],
    *,
    start_from: date,
    start_to: date,
    kind: str | None = None,
    channel: str | None = None,
    query: str = "",
    limit: int = 100,
    offset: int = 0,
    active_only: bool = False,
    upcoming_after: datetime | None = None,
    genres_by_series: Mapping[str, str] | None = None,
    library: Iterable[MovieFile] = (),
    tier_pattern: str | None = None,
) -> dict[str, object]:
    """Timers in a window, optionally only those on one channel.

    The filter is here and not in the model's head: asked what airs on ARTE it
    mixed in a recording from hr-fernsehen, because "filter the rows yourself"
    is a promise a small model does not keep.
    """
    # "Which of these are new" must not be answered by a second call: asked for
    # the planned films and the new ones among them, the model ran one lookup per
    # title with only_missing set, got an empty list and reported films as
    # missing that sit in the library. The row includes the answer directly.
    recorded: dict[str, MovieFile] = {}
    for movie in library:
        key = _work_key(movie.path.stem, tier_pattern)
        if key:
            recorded.setdefault(key, movie)

    rows: list[dict[str, object]] = []
    channel_needle = (channel or "").strip().casefold()
    # Asked which episodes of a series are planned, the model passed a title
    # filter - which this procedure did not have, so the argument was dropped
    # and the answer claimed there were no timers.
    title_needle = query.strip().casefold()
    genre_candidates: list[dict[str, object]] = []
    timer_titles: list[str] = []
    for timer in timer_rows:
        timer_titles.append(str(timer.get("title") or ""))
        if bool(timer.get("recording")) != active_only:
            continue
        start = _as_date(timer.get("start"))
        if not active_only and (start is None or not start_from <= start <= start_to):
            continue
        if upcoming_after is not None:
            try:
                instant = datetime.fromisoformat(str(timer.get("start")))
            except ValueError:
                continue
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=upcoming_after.tzinfo)
            if instant <= upcoming_after:
                continue
        room = str(timer.get("channel_name") or timer.get("channel") or timer.get("channel_id") or "")
        if channel_needle and channel_needle not in room.casefold():
            continue
        if title_needle:
            label = f"{timer.get('title') or ''} {timer.get('subtitle') or ''}"
            if not match_query(query, name=label):
                continue
        entry = (
            {
                "start": timer.get("start"),
                "channel": timer.get("channel_name") or timer.get("channel_id"),
                "title": timer.get("title"),
                "subtitle": timer.get("subtitle") or "",
                "runtime_minutes": timer.get("runtime_minutes"),
                "reason": timer.get("reason") or "",
                "in_library": bool(recorded.get(_work_key(str(timer.get("title") or ""), tier_pattern))),
                "existing": (
                    str(recorded[_work_key(str(timer.get("title") or ""), tier_pattern)].path)
                    if recorded.get(_work_key(str(timer.get("title") or ""), tier_pattern))
                    else None
                ),
            },
            str(timer.get("subtitle") or ""),
            str(timer.get("title") or ""),
        )
        genre_candidates.append(entry)
        rows.append(entry[0])
    result = _planned_result(
        rows,
        genre_candidates,
        kind,
        query,
        channel,
        start_from,
        start_to,
        limit,
        genres_by_series,
        offset=offset,
    )
    # A title filter that matched no timer is a typo far more often than an
    # empty timer list: the operator reads "keine Timer" as "nichts geplant".
    if title_needle and not rows:
        with_suggestions(result, query, timer_titles, "den Timern")
    return result


def _render_plan(
    total: int,
    new_count: int,
    in_library: int,
    new_rows: Sequence[Mapping[str, object]],
    existing_rows: Sequence[Mapping[str, object]],
) -> str:
    """The two lists as plain text, so the answer does not depend on re-reading
    a JSON structure that is easy to misread."""

    def line(row: Mapping[str, object]) -> str:
        start = str(row.get("start") or "")[:16].replace("T", " ")
        return f"- {start} — {row.get('title')}"

    parts = [
        f"Von {total} geplanten Filmen sind {new_count} neu und {in_library} schon in der Library.",
        "",
        "Neu (noch keine Aufnahme):",
        *[line(row) for row in new_rows[:40]],
    ]
    if in_library:
        parts += [
            "",
            "Schon vorhanden, wird trotzdem aufgenommen:",
            *[
                # The path belongs here: asked to name the file, the model started
                # a library search of its own and listed 500 unrelated recordings.
                f"{line(row)} — {row.get('existing') or 'Pfad unbekannt'}"
                f" ({(row.get('reason') or 'ohne Angabe')})"
                for row in existing_rows[:40]
            ],
        ]
    return "\n".join(parts)


_GENRE_NOUNS = {
    "krimi": ("Krimi", "Krimis"),
    "doku": ("Doku", "Dokus"),
    "spielfilm": ("Spielfilm", "Spielfilme"),
    "serie": ("Serie", "Serien"),
    "musik": ("Musikaufnahme", "Musikaufnahmen"),
    "unterhaltung": ("Unterhaltungssendung", "Unterhaltungssendungen"),
}


def _render_library(movies: Sequence[MovieFile], *, days: int, genre: str) -> str:
    """The "what was added" answer as text, newest file first.

    The model rebuilt this list from the rows and then added titles that were
    not there, listed one twice and stated a count it had made up. The text is
    written here from the same rows, so the answer only has to be copied.
    """
    noun = genre.strip().casefold()
    singular, plural = _GENRE_NOUNS.get(noun, ("Aufnahme", "Aufnahmen"))
    total = len(movies)
    window = f"In den letzten {days} Tagen"
    if total == 0:
        head = f"{window} kam nichts Neues dazu."
    elif total == 1:
        head = f"{window} kam 1 {singular} dazu."
    else:
        head = f"{window} kamen {total} {plural} dazu."
    ordered = sorted(movies, key=lambda movie: movie.modified or 0, reverse=True)
    lines: list[str] = []
    for movie in ordered[:40]:
        name = movie.search_name or movie.path.stem
        if movie.modified:
            stamp = datetime.fromtimestamp(movie.modified).strftime("%d.%m. %H:%M")
            lines.append(f"- {stamp} — {name}")
        else:
            lines.append(f"- {name}")
    parts = [head]
    if lines:
        parts += ["", *lines]
    if total > len(lines):
        parts += ["", "Die vollständige Liste steht in der Oberfläche."]
    return "\n".join(parts)


def _planned_result(
    rows: list[dict[str, object]],
    genre_candidates: list[tuple[dict[str, object], str, str]],
    kind: str | None,
    query: str,
    channel: str | None,
    start_from: date,
    start_to: date,
    limit: int,
    genres_by_series: Mapping[str, str] | None = None,
    *,
    offset: int,
) -> dict[str, object]:
    """Apply the genre last, and only if it leaves something behind.

    The genre of a timer lives in the EPG Info line, not in its title: asked for
    a series, the model added `kind: krimi` and the filter emptied a list that
    had the timer in it. A genre that removes every row while the other filters
    found some is reported as ignored so the answer does not falsely say "nothing planned".
    """
    kind_ignored = False
    if kind and genre_candidates:
        kept = [
            row
            for row, subtitle, title in genre_candidates
            if matches_programme_kind(title, subtitle, kind, genres_by_series)
        ]
        if kept:
            rows = kept
        else:
            kind_ignored = True
    rows.sort(key=lambda row: str(row["start"]))
    bounded = max(1, min(limit, 500))
    # Order matters: the model reads the result until it is cut at result_chars.
    # `new` comes before the full list, otherwise it falls off the end and the
    # model lists the head of `timers` instead - calling films new that their own
    # row marks as recorded.
    new_rows = [row for row in rows if not row["in_library"]]
    existing_rows = [row for row in rows if row["in_library"]]
    new_count = len(new_rows)
    offset = max(0, offset)
    page = rows[offset : offset + bounded]
    result: dict[str, object] = {
        "from": start_from.isoformat(),
        "to": start_to.isoformat(),
        "channel": channel or "",
        "query": query,
        "kind": kind or "",
        "count": len(page),
        "total": len(rows),
        "returned": len(page),
        "limit": bounded,
        "offset": offset,
        "new_count": new_count,
        "in_library_count": len(rows) - new_count,
        # First, so the text survives the cut at result_chars: placed after the
        # row lists it fell off the end and the model rebuilt the lists itself.
        "rendered": _render_plan(
            len(rows), new_count, len(rows) - new_count, new_rows, existing_rows
        ),
        "new": [row for row in page if not row["in_library"]][:50],
        # The mirror image: films the library already has that are recorded
        # again, each with the reason. Without it the model relabelled the `new`
        # list as "already present" when asked the other question.
        "existing": [row for row in page if row["in_library"]][:50],
        "timers": page,
        # Why a film that is already recorded gets a timer anyway - the quality
        # markers are in `reason`, so the answer does not have to guess.
        "reasons": dict(
            collections.Counter(
                str(row["reason"] or "ohne Angabe") for row in rows
            ).most_common()
        ),
        "truncated": len(rows) > offset + bounded,
    }
    if kind_ignored:
        result["kind_ignored"] = True
        result["hint"] = (
            "The genre filter matched none of these timers' Info lines, so it was "
            "dropped; the rows below match the other filters."
        )
    return result


def library_query_rows(
    movies: Iterable[MovieFile],
    indexed_metadata: Mapping[str, Mapping[str, object]],
    *,
    works_by_path: Mapping[str, Mapping[str, object]] | None = None,
    statuses_by_path: Mapping[str, str | None] | None = None,
    ratings_by_path: Mapping[str, float | None] | None = None,
    new_days: int = 0,
) -> list[dict[str, object]]:
    """The library as flat rows for the chat's query procedure.

    Only fields the scan already carries are published: reading a file, a log
    or a rating here would turn one chat question into a disk walk. The ratings
    come as prebuilt maps: the film database's works copy (one read) and the
    account's marks (one read), never a query per recording.
    """
    rows: list[dict[str, object]] = []
    cutoff = time.time() - new_days * 86400 if new_days > 0 else None
    for movie in movies:
        row = _library_metadata_for(movie, indexed_metadata)
        value = row.get("duration_minutes") if row is not None else None
        if isinstance(value, (int, float)):
            minutes: int | None = round(value)
        else:
            minutes = (
                round(movie.duration_seconds / 60)
                if movie.duration_seconds
                else movie.txt_duration_minutes
            )
        modified = (
            datetime.fromtimestamp(movie.modified).isoformat(timespec="minutes")
            if movie.modified
            else None
        )
        recorded_at = _library_recorded_at_for(movie, indexed_metadata)
        recorded_year = (
            int(recorded_at[:4])
            if recorded_at and recorded_at[:4].isdigit()
            else None
        )
        path = movie.path.as_posix()
        work = works_by_path.get(path) if works_by_path else None
        tmdb_id = work.get("tmdb_id") if work else None
        imdb_rating, imdb_votes = _imdb_pair(row) or _imdb_pair(work) or (None, None)
        row_data = row or {}
        content_genres = values_from_stored(row_data.get("content_genres"))
        resolution = row_data.get("resolution")
        width, height = movie.width, movie.height
        if isinstance(resolution, str) and resolution:
            match = re.fullmatch(r"(\d{3,4})x(\d{3,4})", resolution)
            if match:
                width, height = int(match.group(1)), int(match.group(2))
        else:
            resolution = f"{width}x{height}" if width and height else None
        audio = row_data.get("audio")
        if not isinstance(audio, str) or not audio:
            channels = max(movie.audio_channels) if movie.audio_channels else 0
            audio = audio_layout(channels)
        audio_channels = {"1.0": 1, "2.0": 2, "5.1": 6}.get(audio or "")
        if audio_channels is None:
            audio_channels = max(movie.audio_channels) if movie.audio_channels else None
        log_status = row_data.get("log_status")
        if not isinstance(log_status, str) or not log_status:
            log_status = movie.log_status
        errors = row_data.get("errors")
        mark_status = statuses_by_path.get(path) if statuses_by_path else None
        if mark_status is None and cutoff is not None and _recording_moment(movie, indexed_metadata) >= cutoff:
            mark_status = "neu"
        rows.append(
            {
                "title": movie.search_name or movie.path.stem,
                "path": movie.path.as_posix(),
                "year": _library_year_for(movie, indexed_metadata),
                "genre": _library_genre_for(movie, indexed_metadata, None),
                "content_genres": ", ".join(content_genres),
                "log_status": log_status,
                "width": width,
                "height": height,
                "resolution": resolution,
                "audio": audio,
                "audio_channels": audio_channels,
                "errors": int(errors) if isinstance(errors, int) else None,
                "duration_minutes": minutes,
                "recorded_at": recorded_at,
                "recorded_year": recorded_year,
                "modified": modified,
                "imdb_rating": imdb_rating,
                "imdb_votes": imdb_votes,
                "tmdb_rating": row_data.get("tmdb_rating"),
                "rating": ratings_by_path.get(path) if ratings_by_path else None,
                "mark_status": mark_status,
                "film_db_tmdb_id": tmdb_id if isinstance(tmdb_id, int) else None,
            }
        )
    return rows


def epg_query_rows(decisions: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The last plan's airings as flat rows: one per decision with an event."""
    rows: list[dict[str, object]] = []
    for entry in decisions:
        event = entry.get("event")
        if not isinstance(event, EpgEvent):
            continue
        rows.append(
            {
                "title": event.title or "",
                "subtitle": event.subtitle or "",
                "channel": event.channel_name or event.channel_id or "",
                "start": event.start.isoformat(timespec="minutes"),
                "stop": event.stop.isoformat(timespec="minutes") if event.stop else "",
                "action": str(entry.get("action") or ""),
                "reason": str(entry.get("reason") or ""),
                "timer_action": str(entry.get("timer_action") or ""),
                "timer_reason": str(entry.get("timer_reason") or ""),
                "is_series": bool(entry.get("is_series")),
            }
        )
    return rows


def timer_query_rows(
    timer_rows: Iterable[Mapping[str, object]],
    library: Iterable[MovieFile],
    tier_pattern: str | None,
) -> list[dict[str, object]]:
    """The timers as flat rows, each marked whether the library already has it."""
    recorded: set[str] = set()
    for movie in library:
        key = _work_key(movie.path.stem, tier_pattern)
        if key:
            recorded.add(key)
    rows: list[dict[str, object]] = []
    for timer in timer_rows:
        title = str(timer.get("title") or "")
        key = _work_key(title, tier_pattern)
        rows.append(
            {
                "title": title,
                "subtitle": str(timer.get("subtitle") or ""),
                "channel": str(
                    timer.get("channel_name") or timer.get("channel_id") or ""
                ),
                "start": str(timer.get("start") or ""),
                "stop": str(timer.get("stop") or ""),
                "runtime_minutes": timer.get("runtime_minutes"),
                "reason": str(timer.get("reason") or ""),
                "status": str(timer.get("status") or ""),
                "in_library": bool(key and key in recorded),
            }
        )
    return rows
