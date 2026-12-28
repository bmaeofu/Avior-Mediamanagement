import json
from datetime import datetime
from pathlib import Path
from threading import Lock
from types import SimpleNamespace as NS

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from avior_mediamanagement import assistants
from avior_mediamanagement.auth import ROLE_ADMIN, ROLE_RO, ROLE_TI


@pytest.fixture
def rig(monkeypatch):
    user = NS(role=ROLE_ADMIN, username='alice')
    service = NS(config=object(), library_metadata_worker=NS(rows={}, lock=Lock()))
    app = FastAPI()
    prompts = []
    answers = []

    async def respond(endpoint, messages):
        prompts.append(json.loads(messages[-1]['content']))
        return json.dumps(answers.pop(0))

    monkeypatch.setattr(assistants.chat, 'json_content', respond)
    assistants.register_assistants(
        app, service, NS(current_user=lambda request: user),
        lambda config, *, for_job: [{'model': 'one'}, {'model': 'two'}],
    )
    with TestClient(app) as client:
        yield NS(user=user, service=service, prompts=prompts, answers=answers,
                 ask=lambda **data: client.post('/api/ai/assist', json=data))


@pytest.mark.parametrize(('role', 'kind'), [
    (ROLE_RO, 'decision'), (ROLE_RO, 'recommendations'), (ROLE_TI, 'nfo'), (ROLE_TI, 'series'),
])
def test_scope_checked_before_reading_data(rig, role, kind):
    rig.user.role = role
    assert rig.ask(kind=kind).status_code == 403
    assert not rig.prompts


def test_log_only_sends_aggregate_buckets_for_visible_entries(rig):
    rig.user.role = ROLE_RO
    rig.service.log = NS(entries=lambda **kw: {'entries': [
        dict(entry_id=i, area='client:private-token', level='error', message='secret',
             detail='password', occurrences=2) for i in range(3)
    ]})
    rig.answers.append({'text': 'Repeated client errors.'})
    result = rig.ask(kind='log', log={'ids': [1, 2]})
    assert result.status_code == 200
    assert rig.prompts == [{'groups': [{'area': 'client', 'level': 'error', 'occurrences': 4}]}]


def test_decision_is_read_from_current_plan_and_rejects_stale_identity(rig):
    rig.user.role = ROLE_TI
    event = dict(channel_id='1', event_id='2', pdc=None, start='2026-04-04T20:00:00+02:00')
    rig.service.last_decisions = [dict(
        event=NS(**{**event, 'start': datetime.fromisoformat(event['start'])}, description='private'),
        action='include', reason='selected by operator', timer_action='skip',
        timer_reason='broadcast has already ended', copy_path='/private', origin='operator',
    )]
    assert rig.ask(kind='decision', event={**event, 'event_id': '3'}).status_code == 404
    rig.answers.extend([{}, {'text': 'Too late to record.'}])
    result = rig.ask(kind='decision', event=event)
    assert result.json()['text'] == 'Too late to record.'
    assert rig.prompts[1]['timer_reason'] == 'broadcast has already ended'
    assert 'private' not in str(rig.prompts)


def test_nfo_projects_only_check_evidence(rig):
    rig.service.library_metadata_worker.rows['/private'] = dict(
        nfo_status='Check nfo file: secret', nfo_year=2011, txt_year=2022, info_line='private',
    )
    rig.answers.append({'text': 'Check both years.'})
    assert rig.ask(kind='nfo', key='/unknown').status_code == 404
    assert rig.ask(kind='nfo', key='/private').status_code == 200
    assert rig.prompts == [{'nfo_year': 2011, 'txt_year': 2022}]


def test_series_suggestions_must_resolve_before_display(rig, monkeypatch):
    rig.service.series_catalog_base = lambda: NS(
        rows=[dict(key='a', name='Series', first_year=1997)],
        members={'a': [NS(episode='Pilot', path='/private')]},
    )
    rig.service.series_catalog = NS(timeout=1)
    rig.answers.append({'titles': ['Unknown', 'Original']})

    def candidates(name, timeout, titles):
        assert titles == ['Unknown', 'Original']
        return [{'query': 'Unknown', 'imdb_id': None}, {'query': 'Original', 'imdb_id': 'tt1234567'}]

    monkeypatch.setattr(assistants.series_catalog, 'rating_title_suggestions', candidates)
    result = rig.ask(kind='series', key='a')
    assert result.json()['suggestions'] == [{'query': 'Original', 'imdb_id': 'tt1234567'}]
    assert 'Pilot' in str(rig.prompts) and '1997' in str(rig.prompts)
    assert 'private' not in str(rig.prompts)


def test_personal_choices_are_from_unseen_inventory_and_never_model_titles(rig):
    rig.user.role = ROLE_TI
    names = ['Favourite', 'Seen', 'Declined', 'Candidate']
    rig.service.last_library = NS(movies=[
        NS(path=Path('private', name), modified=1, aliases=[name], year=2000) for name in names
    ])
    rig.service.library_metadata_worker.rows = {
        f'private/{name}': {'genre': 'Crime', 'video_mtime': 1} for name in names
    }
    rig.service.mark_keys_many = lambda items: [[Path(path).name] for path, _ in items]
    rig.service.media_marks = NS(
        statuses_by_work_key=lambda user: {'Seen': 'gesehen', 'Declined': 'kein_interesse'},
        ratings_by_work_key=lambda user: {'Favourite': 5} if user == 'alice' else {},
        resolve_many=lambda user, candidates: [keys[0] for keys in candidates],
    )
    rig.answers.append({'ids': [888, 1, 1], 'title': 'Invented'})
    result = rig.ask(kind='recommendations')
    assert [row['title'] for row in result.json()['picks']] == ['Candidate']
    assert 'Favourite' in str(rig.prompts)
    assert all(value not in str(rig.prompts) for value in ('private', 'Seen', 'Declined'))
    rig.user.username = 'bob'
    assert rig.ask(kind='recommendations').json()['empty'] == 'ratings'
    assert len(rig.prompts) == 1
