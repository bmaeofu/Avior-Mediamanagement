"""Conservative, model-free answers over the same permissioned tools as chat."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from .chat import result_view


# Match the entire question. A date, channel or extra condition we don't understand
# must go through normal chat, never become a broader query here.
_QUESTIONS = (
    ('movies', r'wie viele filme (?:habe|hab) ich(?: in (?:der|meiner) (?:medien)?bibliothek)?',
     r'how many (?:movies|films) (?:do i have|are there)(?: in (?:my|the) library)?'),
    ('last', r'(?:wann war der |wann lief der )?letzte[r]? (?:suchlauf|lauf|abgleich|planungslauf)|wann wurde zuletzt geplant',
     r'(?:when was the )?last (?:search |planning )?run'),
    ('active', r'welche timer sind (?:(?:gerade|aktuell|jetzt) )?aktiv|(?:zeige? (?:mir )?)?(?:aktuell )?aktive timer',
     r'(?:show (?:me )?|list )?active timers|(?:which|what) timers are (?:currently )?active(?: now)?'),
    ('today', r'was wird heute aufgenommen|welche aufnahmen sind (?:für )?heute geplant|(?:zeige? (?:mir )?)?(?:geplante )?aufnahmen (?:für )?heute',
     r"what(?: is|'s) (?:being recorded|scheduled to record) today|(?:show (?:me )?)?(?:planned |scheduled )?recordings (?:for )?today"),
    ('upcoming', r'was wird heute (?:noch|als nächstes) aufgenommen|(?:zeige? (?:mir )?(?:die )?)?nächste[n]? aufnahmen (?:für )?heute',
     r'(?:show (?:me )?(?:the )?)?(?:next|upcoming) recordings (?:for )?today'),
    ('crime', r'(?:zeige? (?:mir )?(?:alle )?)?ungesehenen? krimis',
     r'(?:show (?:me )?(?:all )?)?(?:unseen|unwatched) crime (?:films|movies)'),
    ('crime_filter', r'(?:davon )?nur ungesehene krimis', r'only (?:unseen|unwatched) crime (?:films|movies)'),
    ('german', r'nur deutsche(?: filme| krimis)?|nur deutsch', r'only german(?: films| movies)?|german only'),
    ('this_title', r'habe ich diesen film(?: bereits| schon)?',
     r'do i (?:already )?have this (?:film|movie)(?: already)?'),
    ('years', r'(?:nur )?(?:aus den |die )?letzten? (?:5|fünf) jahren?',
     r'(?:only )?(?:from )?(?:the )?last (?:5|five) years'),
    ('year_sort', r'(?:sortiere?n? |sortiert )?nach (?:erscheinungsjahr|jahr)(?: (aufsteigend|absteigend))?',
     r'sort(?:ed)? by (?:release )?year(?: (ascending|descending))?'),
    ('rating', r'(?:ab imdb|imdb (?:ab|mindestens)) (\d(?:[.,]\d)?|10)',
     r'imdb (?:at least )?(\d(?:\.\d)?|10)(?: or higher|\+)'),
    ('play', r'spiele? (?:den |die |das )?(ersten?|zweiten?|dritten?|[1-9]\d?\.?)(?: film| aufnahme| ergebnis)? ab',
     r'play (?:the )?(first|second|third|[1-9]\d?)(?: one| movie| film| recording| result)?'),
)
_TITLE = r'(?:["„“«]([^"“”»]+)["“”»]|([\w-]+))'
_TITLE_QUESTIONS = (
    rf'habe ich (?:den film )?{_TITLE}(?: schon| bereits)?(?: in (?:meiner|der) (?:medien)?bibliothek)?',
    rf'do i (?:already )?have (?:the movie )?{_TITLE}(?: already)?(?: in my library)?',
    rf'ist {_TITLE} in (?:meiner|der) (?:medien)?bibliothek',
    rf'is {_TITLE} in (?:my|the) library',
)
_NO_GERMAN = (
    'Ein Filter für Deutsch (Sprache oder Produktionsland) ist nicht verfügbar. Die bisherige Suche bleibt unverändert.',
    'German language and production country filters are not available. The previous search is unchanged.',
)


def _intent(question: str) -> tuple[str, str, bool] | None:
    text = ' '.join(question.split()).rstrip('?.!').strip()
    for kind, german, english in _QUESTIONS:
        for en, pattern in enumerate((german, english)):
            if match := re.fullmatch(pattern, text, re.I):
                return kind, (match.group(1) or '').lower() if match.groups() else '', bool(en)
    for index, pattern in enumerate(_TITLE_QUESTIONS):
        if match := re.fullmatch(pattern, text, re.I):
            quoted, single = match.groups()
            if single and (single.islower() or single.lower() in {
                'den', 'das', 'es', 'ihn', 'sie', 'diesen', 'schon', 'bereits', 'heute',
                'filme', 'aufnahmen', 'it', 'that', 'this', 'movies', 'films',
            }):
                return None
            title = (quoted or single).strip()
            if title:
                return 'title', title, bool(index % 2)
    return None


def _previous_search(history: Sequence[dict], sources: set[str]) -> dict | None:
    for message in reversed(history):
        if message.get('role') == 'user' or message.get('content') in _NO_GERMAN:
            continue
        calls = message.get('tool_calls') or []
        if len(calls) != 1:
            return None
        call = calls[0]
        if (call.get('name') in sources and call.get('ok', True)
                and isinstance(call.get('arguments'), dict) and not call['arguments'].get('count_movies')):
            return call
        return None
    return None


def _answer(reply: str, name: str = '', args: dict | None = None, view: dict | None = None) -> dict:
    calls = []
    if view is not None:
        calls.append({'name': name, 'arguments': args, 'ok': 'error' not in view,
                      'result': json.dumps(view, ensure_ascii=False, default=str)})
    return {'reply': reply, 'tool_calls': calls, 'reconcile_offer': None,
            'served_by': {'model': 'Direct', 'api': 'direct', 'base_url': ''}}


def _visible_rows(call: dict) -> list:
    try:
        view = json.loads(call.get('result') or '{}')
    except (TypeError, ValueError):
        return []
    rows = view.get('rows') if isinstance(view, dict) else None
    return rows if isinstance(rows, list) else []


def _play(call: dict, ordinal: str, en: bool) -> dict:
    # Never re-run a search for a position: a changing order could play a different file.
    if ordinal[0].isdigit():
        position = int(ordinal.rstrip('.'))
    elif ordinal in {'erste', 'ersten', 'first'}:
        position = 1
    elif ordinal in {'zweite', 'zweiten', 'second'}:
        position = 2
    else:
        position = 3
    rows = _visible_rows(call)
    row = rows[position - 1] if len(rows) >= position else None
    if not isinstance(row, dict) or not row.get('path'):
        return _answer('That recording is not in the displayed results.' if en else
                       'Diese Aufnahme ist in den angezeigten Treffern nicht verfügbar.')
    selection = {key: row[key] for key in ('name', 'title', 'path', 'play') if key in row}
    reply = 'Confirm playback with the Play button.' if en else 'Bitte bestätige die Wiedergabe mit der Abspieltaste.'
    return _answer(reply, 'play_recording', {'position': position}, {'rows': [selection]})


async def direct_answer(
    question: str, history: Sequence[dict], run_tool: Callable[[str, dict], Awaitable[dict]],
    allowed_tools: set[str], now: datetime,
) -> dict | None:
    """Return None for normal chat. Never discover or contact a model here."""
    # Never treat a short answer to a clarification as an unrelated shortcut.
    if history and any(call.get('name') == 'ask_clarification' for call in history[-1].get('tool_calls', [])):
        return None
    if not history and 'series_episodes' in allowed_tools and re.fullmatch(
        r'(?:bitte )?(?:zeige? (?:mir )?)?(?:die )?(?:\d+ )?(?:letzten?|neuesten?) '
        r'(?:\d+ )?(?:folgen|episoden) (?:der serie|von) .+',
        ' '.join(question.split()), re.IGNORECASE,
    ) and not re.search(
        r'aufnahm|aufgenommen|ausstrahl|release|veröffentlicht|erschienen|bibliothek|library|'
        r'bestand|episodenguide|folgennummer|staffel|sortiert|nach |gesendet|geplant|verfügbar',
        question, re.IGNORECASE,
    ):
        from .chat import clarification_call

        prompt = 'Nach welcher Reihenfolge soll ich die Folgen auswählen?'
        answer = _answer(prompt)
        answer['tool_calls'] = [clarification_call(prompt, [
            'Nach Erstausstrahlung laut Episodenguide',
            'Nach Aufnahmedatum in meiner Bibliothek',
            'Nach Erstausstrahlung, nur Folgen in meiner Bibliothek',
        ])]
        return answer
    intent = _intent(question)
    if not intent:
        return None
    kind, value, en = intent
    name = 'library_search'
    args: dict = {}
    if kind == 'last':
        name = 'service_status'
    elif kind in {'active', 'today', 'upcoming'}:
        name = 'planned_recordings'
    if name not in allowed_tools:
        return None

    if kind == 'this_title':
        sources = allowed_tools & {'library_search', 'mediathek_search', 'film_db_search', 'planned_recordings'}
        prior = _previous_search(history, sources)
        rows = _visible_rows(prior) if prior else []
        if len(rows) != 1 or not isinstance(rows[0], dict):
            return None
        value = rows[0].get('title') or rows[0].get('name')
        if not isinstance(value, str) or not value.strip():
            return None
        kind = 'title'

    if kind == 'movies':
        args['count_movies'] = True
    elif kind == 'title':
        args['exact_title'] = value
    elif kind == 'active':
        args['active_only'] = True
    elif kind in {'today', 'upcoming'}:
        today = now.date().isoformat()
        args = {'from': today, 'to': today}
        if kind == 'upcoming':
            args['upcoming_only'] = True
    elif kind == 'crime':
        args = {'mark_status': 'not_seen', 'content_genre': 'Krimi'}
    elif kind != 'last':
        prior = _previous_search(history, {'library_search'})
        if not prior:
            return None
        if kind == 'german':
            return _answer(_NO_GERMAN[en])
        if kind == 'play':
            return _play(prior, value, en)
        args = prior['arguments'].copy()
        args.pop('offset', None)
        if kind == 'crime_filter':
            args.update(mark_status='not_seen', content_genre='Krimi')
        elif kind == 'rating':
            args['min_rating'] = float(value.replace(',', '.'))
        elif kind == 'years':
            args.update(year_from=now.year - 4, year_to=now.year)
        else:
            args['sort'] = 'year' if value in {'aufsteigend', 'ascending'} else 'year-desc'

    result = await run_tool(name, args)
    if ('error' in result or result.get('mark_status_error') or result.get('ignored_arguments')
            or result.get('ignored_terms') or result.get('ignored_query') or result.get('kind_ignored')):
        reply = ('Could not apply the full request.' if en else
                 'Die Anfrage konnte nicht vollständig ausgeführt werden.')
        return _answer(reply, name, args, {'error': reply})
    view = result_view(result)
    if kind == 'last':
        stamp = result['last_cycle']['at']
        if stamp:
            at = datetime.fromisoformat(stamp) if isinstance(stamp, str) else stamp
            if at.tzinfo:
                at = at.astimezone(now.tzinfo)
            reply = f'Last run: {at:%Y-%m-%d %H:%M}.' if en else f'Letzter Suchlauf: {at:%d.%m.%Y %H:%M}.'
        else:
            reply = 'No run recorded yet.' if en else 'Noch kein Suchlauf erfasst.'
    elif kind == 'movies':
        count = result['movie_count']
        view = {'movie_count': count}
        reply = (f'Estimated number of distinct movies: {count}.' if en else
                 f'Geschätzte Anzahl unterschiedlicher Filme: {count}.')
    else:
        total = result['total']
        count = str(total) if result.get('total_exact', True) else ('at least ' if en else 'mindestens ') + str(total)
        if kind == 'title':
            label = f'Exact matches for “{value}”' if en else f'Exakte Treffer für „{value}“'
        elif kind == 'active':
            label = 'Recording now' if en else 'Jetzt laufende Aufnahmen'
        elif kind == 'today':
            label = 'Recordings planned today' if en else 'Heute geplante Aufnahmen'
        elif kind == 'upcoming':
            label = 'Upcoming recordings today' if en else 'Heute noch anstehende Aufnahmen'
        else:
            label = 'Library matches' if en else 'Treffer in der Bibliothek'
        reply = f'{label}: {count}.'
    return _answer(reply, name, args, view)
