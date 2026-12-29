import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from avior_mediamanagement.direct_chat import direct_answer


NOW = datetime.fromisoformat('2026-07-01T00:12:00+02:00')
TOOLS = {'library_search', 'planned_recordings', 'service_status'}


def ask(question, tool, history=(), allowed=TOOLS):
    return asyncio.run(direct_answer(question, list(history), tool, allowed, NOW))


def archived(answer):
    return {'role': 'assistant', 'content': answer['reply'], 'tool_calls': answer['tool_calls']}


@pytest.mark.parametrize('question', ['Wie viele Filme habe ich?', 'How many movies do I have?'])
def test_counts_works_not_recording_files(question):
    tool = AsyncMock(return_value={'movie_count': 17, 'total': 24})
    answer = ask(question, tool)
    tool.assert_awaited_once_with('library_search', {'count_movies': True})
    assert '17' in answer['reply'] and '24' not in answer['reply']
    assert answer['served_by']['api'] == 'direct' and answer['reconcile_offer'] is None
    assert json.loads(answer['tool_calls'][0]['result'])['movie_count'] == 17


@pytest.mark.parametrize(('question', 'args'), [
    ('Was wird heute aufgenommen?', {'from': '2026-07-01', 'to': '2026-07-01'}),
    ('Next recordings today?', {'from': '2026-07-01', 'to': '2026-07-01', 'upcoming_only': True}),
    ('Welche Timer sind aktuell aktiv?', {'active_only': True}),
    ('Show active timers', {'active_only': True}),
])
def test_timers_use_service_day_or_current_instant(question, args):
    tool = AsyncMock(return_value={'total': 21, 'timers': [{'title': 'A'}]})
    answer = ask(question, tool, allowed={'planned_recordings'})
    tool.assert_awaited_once_with('planned_recordings', args)
    assert '21' in answer['reply']
    assert json.loads(answer['tool_calls'][0]['result'])['rows'][0]['title'] == 'A'


@pytest.mark.parametrize(("choice", "order"), [
    ("Nicht nach Aufnahme, sondern nach Erstausstrahlung", "first_aired"),
    ("Nach Erstausstrahlung, nur Folgen in meiner Bibliothek", "first_aired_owned"),
    ("Nach Aufnahmedatum in meiner Bibliothek", "recorded"),
    ("Nach Folgennummer", "number"),
])
def test_series_order_answer_is_binding(choice, order):
    tools = TOOLS | {"series_episodes"}
    tool = AsyncMock(return_value={"series": "Tatort", "order": order, "rows": [], "total": 0,
                                  "guide_episode_count": 8, "undated_count": 8})
    request = "Bitte die 5 letzten Folgen der Serie Tatort anzeigen"
    prompt = ask(request, tool, allowed=tools)
    response = ask(choice, tool, [{"role": "user", "content": request}, archived(prompt)], tools)
    tool.assert_awaited_once_with("series_episodes", {"name": "Tatort", "limit": 5, "order": order})
    if order.startswith("first_aired"):
        assert "Erstausstrahlung" in response["reply"]
        assert "Aufnahmedatum" not in response["reply"]


def test_episode_order_can_be_reused_and_corrected_in_an_existing_chat():
    tools = TOOLS | {"series_episodes"}
    previous = {"role": "assistant", "content": "Tatort", "tool_calls": [{
        "name": "series_episodes", "ok": True,
        "arguments": {"name": "Tatort", "limit": 5, "order": "recorded"},
    }]}
    history = [{"role": "user", "content": "Nach Aufnahmedatum in meiner Bibliothek"}, previous]
    tool = AsyncMock(return_value={"series": "Tatort", "order": "recorded", "rows": []})
    ask("Bitte die 3 letzten Folgen der Serie Tatort anzeigen", tool, history, tools)
    tool.assert_awaited_once_with("series_episodes", {"name": "Tatort", "limit": 3, "order": "recorded"})
    tool.reset_mock()
    ask("Nach Folgennummer", tool, history, tools)
    tool.assert_awaited_once_with("series_episodes", {"name": "Tatort", "limit": 5, "order": "number"})
    other = ask("Die letzten 5 Folgen von Wilder", tool, history, tools)
    assert other["tool_calls"][0]["name"] == "ask_clarification"


def test_imdb_vote_followup_keeps_the_series_query_and_missing_counts():
    previous = {"source": "series", "select": "name,imdb_rating", "sort": "-imdb_rating",
                "filter": [{"field": "imdb_rating", "op": ">", "value": 7}], "limit": 15}
    history = [{"role": "assistant", "tool_calls": [{"name": "query", "arguments": previous, "ok": True}]}]
    tool = AsyncMock(return_value={"total": 2, "rows": [
        {"name": "Alpha", "imdb_rating": 9.3, "imdb_votes": 7191},
        {"name": "Beta", "imdb_rating": 9, "imdb_votes": None},
    ]})
    question = "Bitte mit der Anzahl der Bewertungen aus IMDB"
    assert ask(question, tool, history, TOOLS) is None
    tool.assert_not_awaited()
    result = ask(question, tool, history, TOOLS | {"query"})
    tool.assert_awaited_once_with("query", {**previous, "select": "name,imdb_rating,imdb_votes"})
    assert previous["select"] == "name,imdb_rating"
    assert json.loads(result["tool_calls"][0]["result"])["rows"][1]["imdb_votes"] is None
    assert "IMDb" in result["reply"]


@pytest.mark.parametrize(("name", "args"), [
    ("query", {"source": "library", "select": "title,imdb_rating", "sort": "-imdb_rating"}),
    ("library_search", {"program_type": "Spielfilm", "min_rating": 7.6, "min_votes": 50000}),
    ("film_db_search", {"medientyp": "film", "imdb_min": 7.6, "imdb_stimmen_min": 50000}),
])
def test_film_vote_followup_preserves_source_and_selection(name, args):
    history = [{"role": "assistant", "tool_calls": [{"name": name, "arguments": args, "ok": True}]}]
    key = "recordings" if name == "library_search" else "rows"
    tool = AsyncMock(return_value={"total": 1, key: [{"title": "Film A", "imdb_votes": 50231}]})
    result = ask("Bitte mit der Anzahl der Bewertungen aus IMDB", tool, history, {name})
    expected = {**args, "select": "title,imdb_rating,imdb_votes"} if name == "query" else args
    tool.assert_awaited_once_with(name, expected)
    assert json.loads(result["tool_calls"][0]["result"])["rows"][0]["imdb_votes"] == 50231


def test_last_cycle_uses_service_timezone():
    tool = AsyncMock(return_value={'last_cycle': {'at': '2026-06-30T22:04:00Z'}})
    answer = ask('Wann war der letzte Suchlauf?', tool)
    assert '00:04' in answer['reply'] and '01.07.2026' in answer['reply']
    tool.return_value = {'last_cycle': {'at': None}}
    assert 'no' in ask('When was the last run?', tool)['reply'].lower()


@pytest.mark.parametrize('question', ['Habe ich „Dune“ bereits?', 'Do I have "Dune" in my library?'])
def test_exact_title_not_fragment(question):
    tool = AsyncMock(return_value={'total': 0, 'recordings': []})
    answer = ask(question, tool)
    tool.assert_awaited_once_with('library_search', {'exact_title': 'Dune'})
    assert 'Dune' in answer['reply'] and '0' in answer['reply']


def test_refine_full_search_and_offer_only_visible_third_recording():
    rows = [{'name': f'Film {n}', 'path': f'/media/{n}.mkv', 'play': {'smb': f'smb://share/{n}'}}
            for n in range(1, 5)]
    tool = AsyncMock(return_value={'total': 55, 'recordings': rows})
    history = [archived(ask('Zeige mir ungesehene Krimis.', tool))]
    original = history[0]['tool_calls'][0]['arguments']
    assert original == {'mark_status': 'not_seen', 'content_genre': 'Krimi'}
    unsupported = ask('Nur deutsche.', tool, history)
    assert 'nicht' in unsupported['reply'] and 'Deutsch' in unsupported['reply']
    tool.assert_awaited_once()
    history.append(archived(unsupported))
    for question in ('Ab IMDb 7.', 'Last 5 years', 'Sortiere nach Erscheinungsjahr.'):
        history.append(archived(ask(question, tool, history)))
    assert tool.await_args.args[1] == {'mark_status': 'not_seen', 'content_genre': 'Krimi',
                                       'min_rating': 7, 'year_from': 2022, 'year_to': 2026,
                                       'sort': 'year-desc'}
    assert 'sort' not in original
    play = ask('Spiele den dritten Film ab.', tool, history)
    assert tool.await_count == 4
    call, = play['tool_calls']
    assert call['name'] == 'play_recording'
    assert json.loads(call['result'])['rows'] == [rows[2]]
    assert 'bestätig' in play['reply'].lower()


def test_context_keeps_filters_but_not_page_and_never_uses_hidden_rows():
    call = {'name': 'library_search', 'ok': True, 'arguments': {'q': 'Poirot', 'offset': 15},
            'result': json.dumps({'total': 90, 'rows': [{'path': '/one'}]})}
    history = [{'role': 'assistant', 'tool_calls': [call]}]
    tool = AsyncMock(return_value={'total': 0, 'recordings': []})
    assert not ask('Play the third one', tool, history)['tool_calls']
    tool.assert_not_awaited()
    ask('IMDb 7.5 or higher', tool, history)
    tool.assert_awaited_once_with('library_search', {'q': 'Poirot', 'min_rating': 7.5})


@pytest.mark.parametrize(('question', 'filters'), [
    ('Nur die letzten 5 Jahre', {'year_from': 2022, 'year_to': 2026}),
    ('Aus den letzten fünf Jahren', {'year_from': 2022, 'year_to': 2026}),
    ('Sort by year ascending', {'sort': 'year'}),
    ('Ab IMDb 7,5', {'min_rating': 7.5}),
    ('Davon nur ungesehene Krimis', {'mark_status': 'not_seen', 'content_genre': 'Krimi'}),
])
def test_refine_prior_search(question, filters):
    tool = AsyncMock(return_value={'total': 4, 'recordings': []})
    history = [archived(ask('Show me unwatched crime movies', tool))]
    history[0]['tool_calls'][0]['arguments']['min_minutes'] = 90
    ask(question, tool, history)
    assert tool.await_args.args[1] == {
        'mark_status': 'not_seen', 'content_genre': 'Krimi', 'min_minutes': 90, **filters,
    }


def test_this_movie_needs_one_visible_title():
    tool = AsyncMock(return_value={'total': 0, 'recordings': []})
    call = {'name': 'mediathek_search', 'ok': True, 'arguments': {},
            'result': json.dumps({'rows': [{'title': 'Arrival'}]})}
    history = [{'role': 'assistant', 'tool_calls': [call]}]
    question = 'Habe ich diesen Film bereits?'
    assert ask(question, tool, history) is None
    ask(question, tool, history, TOOLS | {'mediathek_search'})
    tool.assert_awaited_once_with('library_search', {'exact_title': 'Arrival'})
    call['result'] = json.dumps({'rows': [{'title': 'Arrival'}, {'title': 'Contact'}]})
    assert ask(question, tool, history, TOOLS | {'mediathek_search'}) is None


def test_fallback_for_ambiguous_or_forbidden_requests():
    tool = AsyncMock()
    for question in ('Wie viele Filme habe ich seit 2022?', 'Was wird heute auf Arte aufgenommen?',
                     'Habe ich diesen Film bereits?', 'Habe ich heute?', 'Do I have any movies?',
                     'Ab IMDb 7', 'Play third', 'Sort by year'):
        assert ask(question, tool) is None
    prior = {'role': 'assistant', 'tool_calls': [{'name': 'library_search', 'arguments': {},
              'result': json.dumps({'rows': [{'path': '/private'}]})}]}
    for question in ('How many films do I have?', 'Unseen crime movies', 'Play first', 'Only German'):
        assert ask(question, tool, [prior], {'service_status', 'planned_recordings', 'query'}) is None
    assert ask('Play first', tool, [prior, {'role': 'assistant', 'content': 'Another topic'}]) is None
    assert ask('Sort by year', tool, [{'tool_calls': prior['tool_calls'] * 2}]) is None
    tool.assert_not_awaited()


def test_incomplete_search_never_claims_an_exact_total_or_applied_filter():
    tool = AsyncMock(return_value={'total': 50, 'total_exact': False})
    assert 'mindestens 50' in ask('Ungesehene Krimis', tool)['reply']
    tool.return_value = {'total': 99, 'mark_status_error': 'Status fehlt', 'recordings': [{'name': 'X'}]}
    answer = ask('Ungesehene Krimis', tool)
    assert '99' not in answer['reply'] and not answer['tool_calls'][0]['ok']
    assert 'rows' not in json.loads(answer['tool_calls'][0]['result'])
