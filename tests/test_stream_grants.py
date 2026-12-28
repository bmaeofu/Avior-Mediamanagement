import logging

from avior_mediamanagement import stream_grants
from avior_mediamanagement.serve import StreamLogFilter
from avior_mediamanagement.stream_grants import StreamGrants


def test_grant_allows_only_one_early_disconnect_retry(tmp_path, monkeypatch):
    now = 0.0
    monkeypatch.setattr(stream_grants, 'monotonic', lambda: now)
    store = StreamGrants()
    path = tmp_path / 'recording.ts'
    path.write_bytes(b'video')
    token = store.issue('anna', 'created', path, path.stat())
    grant = store.lookup(token)
    assert grant.username == 'anna' and grant.path == path
    assert store.start(token, grant)
    assert not store.start(token, grant)
    now = 1.0
    store.finish(token, grant, completed=False)
    assert store.start(token, grant)
    store.finish(token, grant, completed=False)
    assert store.lookup(token) is None


def test_completed_late_and_expired_grants_never_restart(tmp_path, monkeypatch):
    now = 0.0
    monkeypatch.setattr(stream_grants, 'monotonic', lambda: now)
    store = StreamGrants()
    path = tmp_path / 'recording.ts'
    path.write_bytes(b'video')
    for completed, elapsed in [(True, 1), (False, 5)]:
        token = store.issue('anna', 'created', path, path.stat())
        grant = store.lookup(token)
        assert store.start(token, grant)
        now += elapsed
        store.finish(token, grant, completed=completed)
        assert store.lookup(token) is None
    token = store.issue('anna', 'created', path, path.stat())
    now += store.ttl_seconds
    assert store.lookup(token) is None


def test_stream_token_is_redacted_in_access_and_error_logs():
    for template, args in [('GET %s HTTP/1.1', ('/api/library/stream/private-key',)),
                           ('Error on /api/library/stream/private-key', ()),
                           ('Error on /api/library/stream/sprivate-key', ())]:
        record = logging.LogRecord('uvicorn', logging.INFO, '', 0, template, args, None)
        assert StreamLogFilter().filter(record)
        assert 'private-key' not in record.getMessage()
        assert '/api/library/stream/' in record.getMessage()
