"""Conservative, model-free answers over the same permissioned tools as chat."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from . import dataquery
from .chat import clarification_call, episode_list_reply, result_view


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
    ('votes', r'(?:bitte )?(?:auch )?(?:mit )?(?:der |die )?(?:anzahl (?:der |an )?)?'
     r'(?:imdb[ -]?)?(?:stimmen(?:anzahl)?|bewertungen|votes)(?: (?:aus|von|bei|auf) imdb)?(?: anzeigen)?',
     r'(?:please )?(?:include |with |show )?(?:the )?(?:number of )?imdb votes(?: count)?'),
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


_EPISODE_CHOICES = {
    'Nach Erstausstrahlung laut Episodenguide': 'first_aired',
    'Nach Aufnahmedatum in meiner Bibliothek': 'recorded',
    'Nach Erstausstrahlung, nur Folgen in meiner Bibliothek': 'first_aired_owned',
    'Nach Folgennummer in meiner Bibliothek': 'number',
}
_LATEST = re.compile(
    r'(?:bitte )?(?:zeige? (?:mir )?)?(?:die )?(?:(?P<before>\d{1,3}|fünf) )?'
    r'(?P<mode>letzten?|neuesten?|zuletzt aufgenommenen?|zuletzt veröffentlichten?) '
    r'(?:(?P<after>\d{1,3}|fünf) )?(?:folgen|episoden) (?:der serie|von) '
    r'(?P<name>.+?)(?: nach (?P<order>Erstausstrahlung|Release|Aufnahmedatum|Folgennummer))?'
    r'(?: anzeigen| zeigen| auflisten)?[.?! ]*',
    re.IGNORECASE,
)


async def _episode_list(question: str, history: Sequence[dict], run_tool) -> dict | None:
    # Resolve a choice from the server's own thread, including older archived
    # questions. Never let a model substitute a different list for that choice.
    request = question
    order = None
    calls = history[-1].get('tool_calls', []) if history else []
    previous = next((
        c['arguments'] for c in reversed(calls)
        if c.get('name') == 'series_episodes' and c.get('ok')
        and isinstance(c.get('arguments', {}).get('name'), str)
    ), None)

    async def ordered(name: str, limit: int, mode: str) -> dict:
        args = {'name': name, 'limit': limit, 'order': mode}
        result = await run_tool('series_episodes', args)
        return _answer(episode_list_reply(result), 'series_episodes', args, result_view(result, rows=limit))
    if len(history) >= 2 and (previous or any(c.get('name') == 'ask_clarification' for c in calls)):
        answer = question.strip().rstrip('.!?')
        order = _EPISODE_CHOICES.get(answer)
        if not order:
            answer = answer.casefold().split('sondern ')[-1]
            order = {
                'folgennummer': 'number', 'episodennummer': 'number',
                'erstausstrahlung': 'first_aired', 'release': 'first_aired',
                'aufnahmedatum': 'recorded', 'aufnahme': 'recorded',
            }.get(answer.removeprefix('nach '))
        if order:
            if previous:
                size = str(previous.get('limit', ''))
                limit = int(size) if re.fullmatch(r'[1-9]\d{0,2}', size) else 5
                return await ordered(previous['name'], min(limit, 500), order)
            request = history[-2]['content']
    text = ' '.join(request.split())
    text = re.sub(r'[?.! ]+wei(?:ss|ß)t du[,]? was ich meine[?.! ]*$', '', text, flags=re.IGNORECASE)
    match = _LATEST.fullmatch(text)
    if not match:
        return None
    name = match['name'].strip(' „“”\"')
    if not name or re.search(
        r'\b(?:nach|sortiert|bibliothek|library|staffel|aufgenommen|ausgestrahlt|seit|aus dem|verfügbar)\b',
        name, re.IGNORECASE,
    ):
        return None
    count = match['before'] or match['after'] or '5'
    limit = 5 if count.casefold() == 'fünf' else int(count)
    if not 1 <= limit <= 500:
        return None
    if not order:
        mode = (match['order'] or match['mode']).casefold()
        if 'aufgenommen' in mode or mode == 'aufnahmedatum':
            order = 'recorded'
        elif 'veröffentlicht' in mode or mode in ('release', 'erstausstrahlung'):
            order = 'first_aired'
        elif mode == 'folgennummer':
            order = 'number'
        elif (previous and previous['name'].casefold() == name.casefold()
              and previous.get('order') in _EPISODE_CHOICES.values()):
            order = previous['order']
        else:
            prompt = 'Nach welcher Reihenfolge soll ich die Folgen auswählen?'
            reply = _answer(prompt)
            reply['tool_calls'] = [clarification_call(prompt, list(_EPISODE_CHOICES))]
            return reply
    return await ordered(name, limit, order)


async def direct_answer(
    question: str, history: Sequence[dict], run_tool: Callable[[str, dict], Awaitable[dict]],
    allowed_tools: set[str], now: datetime,
) -> dict | None:
    """Return None for normal chat. Never discover or contact a model here."""
    if 'series_episodes' in allowed_tools:
        episodes = await _episode_list(question, history, run_tool)
        if episodes is not None:
            return episodes
    if history and any(call.get('name') == 'ask_clarification' for call in history[-1].get('tool_calls', [])):
        return None
    intent = _intent(question)
    if not intent:
        return None
    kind, value, en = intent
    name = 'library_search'
    args: dict = {}
    if kind == 'votes':
        prior = _previous_search(history, allowed_tools & {'query', 'library_search', 'film_db_search', 'recommend_films'})
        if not prior or ('bewertungen' in question.casefold() and 'imdb' not in question.casefold()):
            return None
        name = prior['name']
        args = prior['arguments'].copy()
        if name == 'query':
            if args.get('source') not in ('series', 'library') or args.get('group_by'):
                return None
            dataquery.with_imdb_votes(args, requested=True)
        result = await run_tool(name, args)
        if 'error' in result:
            return _answer('Query failed.' if en else 'Die Abfrage ist fehlgeschlagen.')
        reply = ('IMDb votes for the same selection. A dash means unknown.' if en else
                 'IMDb-Stimmen für dieselbe Auswahl. Ein Strich bedeutet: Anzahl unbekannt.')
        return _answer(reply, name, args, result_view(result))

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
