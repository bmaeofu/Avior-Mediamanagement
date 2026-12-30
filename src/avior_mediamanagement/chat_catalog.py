"""Static source dictionary and filter reference. Never reads application rows."""

from functools import lru_cache

from . import dataquery
from .schema_library import TABLES as LIBRARY
from .schema_movies import TABLES as MOVIES
from .schema_operations import TABLES as OPERATIONS

TABLES = {**LIBRARY, **MOVIES, **OPERATIONS}

_SNAPSHOTS = {
    'library-index.json': (
        'Name-only scan: version fingerprint, scanned_at timestamp, scanned_roots, root_counts and root_bytes per root, '
        'scan_errors and movies. Each movie: path, canonical_key (normalized identity), aliases (other names), '
        'modified (file mtime in epoch seconds), year (release), log_status, duration_seconds, width/height in pixels, '
        'audio_codecs and audio_channels per track, probe_error, info_line, txt_duration_minutes. Optional metadata: '
        'event_id, pdc (programme identifier), timer_name, timer_duration_seconds (planned), recorded_duration_seconds '
        '(actual), errors, total_size_bytes. Enrich by library_metadata.path + video_mtime. '
        'library-dirs.json caches directory listings by modification time. The recording pool is not the library: '
        'its files appear in library_search, lookup, series_episodes and query.library with log_status pending.'
    ),
    'decisions.json': (
        'One classification per EPG airing: event (channel_id, epg_id, event_id, pdc, channel_name, start/stop, '
        'title, subtitle, description, content_code and technical_tags), movie_key (work match), action (rule verdict), '
        'reason (evidence), confidence, origin and all_audio_tracks override. A rule inclusion is not a scheduled timer. '
        'Use query.epg.timer_action and timer_reason for planning. last-run.json records the last cycle, not a broadcast.'
    ),
    'timers.json': (
        'DVBMS snapshot: timer_id (mutable), guid (stable identity), channel_id, event_id, pdc, start/stop '
        '(recording interval), title, source and recording (currently active). channels.json maps channel_id '
        'to epg_id and display name. Ownership comes from managed_timers, not title similarity.'
    ),
    'MediathekViewWeb': (
        'Online offer, not a recording. title, channel, topic, genres (content), types (programme formats), '
        'recorded_at (broadcast time), duration_minutes, imdb_rating (library lookup), url_website (page), '
        'url_hd, url_sd, url_lq (streams). future includes upcoming offers. Partial totals are not exact.'
    ),
    'Avior-Go': (
        'External exclusion and quality policy, not the film collection. Include matches override log exclusions. '
        'Lower quality: lower_quality_action discard or keep. Higher quality: higher_quality_action replace or keep. '
        'Use the actual decision reason, not an assumed policy.'
    ),
}

_RULES = """
Datenwörterbuch: Struktur und Bedeutung, keine Datensätze. Nur die in diesem Zug angebotenen Werkzeuge
und deren Parameter dürfen Daten lesen. Keine SQL-Abfragen. Schemawissen ist kein Beleg für einen Treffer.
Unterscheide Speicherfelder, Filter der Oberfläche und Werkzeugparameter. Nutze niemals einen UI-Namen
als Werkzeugparameter, wenn das Werkzeug einen anderen Schlüssel hat. Ein fehlender Wert ist nicht 0.
Bei query: source=series zählt Serien, library einzelne Dateien, epg Sendungen, timer Aufnahmeaufträge.
series.imdb_rating = IMDb der Serie, series.rating = eigene Sterne. library.imdb_rating = Film-Datenbank,
library.tmdb_rating = NFO. library_search kann zusätzlich auf Serien-IMDb zurückgreifen. Kein Austausch
zwischen Bewertungsquellen. Hat eine Quelle einen Filter nicht, nutze eine passende erlaubte Abfrage
oder benenne die Grenze. Eine nicht mögliche Filterung sagt nichts über die Anzahl der Treffer aus.
library_search.q: Leerzeichen UND, Anführungszeichen für Phrasen, ! negiert, | für Alternativen,
path: Pfad, ext: bzw. *. Endung, dm: Änderungszeit (7d, today, YYYY-MM-DD), series:yes bzw. !series:yes.
Bei library_search content_genre/program_type, mediathek_search genre/type und film_db_search genre/medientyp
verbinden | getrennte Werte Alternativen innerhalb eines Feldes, unterschiedliche Felder gelten gemeinsam.
Filtergrenzen min/max sind inklusiv. Für strikte Vergleiche query mit > oder < nutzen. Filmdatenbank:
imdb_min/max und tmdb_min/max sind öffentliche Werte, rating_min/max eigene Sterne. Jahr ist kein Aufnahmedatum.
"""


@lru_cache(maxsize=1)
def chapters() -> dict[str, str]:
    # Import lazily: the search route uses the chat transport.
    from .ai_search import filter_catalog

    sections = dict(_SNAPSHOTS)
    for key, (description, fields) in TABLES.items():
        sections[key] = '\n'.join([description, *(f'{name}: {detail}' for name, detail in fields.items())])
    for source, fields in dataquery.FIELDS.items():
        sections['query.' + source] = '\n'.join(
            f'{key} ({kind}): {dataquery.HINTS[source][key]}' for key, kind in fields.items()
        )
    for view in ('overview', 'library', 'series', 'timers', 'planning', 'mediathek', 'movie-db'):
        fields = filter_catalog(view)
        sections['UI.' + view] = '\n'.join(
            f"{name}: {label} ({', '.join(spec) if isinstance(spec, tuple) else spec})"
            for name, (label, spec) in fields.items()
        )
    return sections


@lru_cache(maxsize=1)
def full_reference() -> str:
    return _RULES + '\n'.join(f'\n[{key}]\n{text}' for key, text in chapters().items())


def reference_tool() -> dict:
    return {
        'type': 'function',
        'function': {
            'name': 'describe_data',
            'description': 'Read field meanings, relationships or UI filters. Static reference only, never actual data.',
            'parameters': {'type': 'object', 'properties': {
                'topic': {'type': 'string', 'enum': list(chapters())},
                'page': {'type': 'integer', 'description': 'Page, starting at 1.'},
            }, 'required': ['topic']},
        },
    }


def describe(arguments: dict) -> dict:
    topic = arguments.get('topic')
    page = arguments.get('page', 1)
    if not isinstance(topic, str) or topic not in chapters() or not isinstance(page, int) or page < 1:
        return {'error': 'Choose a listed topic and a positive page number.'}
    # Avoid truncating a definition in the native model tool budget.
    pages = ['']
    for line in chapters()[topic].splitlines():
        if len(pages[-1]) + len(line) > 950:
            pages.append('')
        pages[-1] += line + '\n'
    if page > len(pages):
        return {'error': 'No such reference page.'}
    return {'topic': topic, 'page': page, 'pages': len(pages), 'reference': pages[page - 1]}
