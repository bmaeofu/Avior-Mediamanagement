import logging

from avior_mediamanagement import stream_grants
from avior_mediamanagement.serve import StreamLogFilter
from avior_mediamanagement.stream_grants import StreamGrants


def test_session_is_bound_to_player_and_bounded_even_while_seeking(tmp_path, monkeypatch):
    now = 0.0
    monkeypatch.setattr(stream_grants, "monotonic", lambda: now)
    store = StreamGrants()
    path = tmp_path / "recording.ts"
    path.write_bytes(b"video")
    token = store.issue("anna", "created", path, path.stat(), max_hours=2, idle_minutes=5)
    grant = store.lookup(token, "client")
    assert grant.username == "anna" and grant.path == path
    now = 40
    grant.begin("client")
    assert store.lookup(token, "other") is None
    now = 600
    assert store.lookup(token, "client") is grant
    grant.end()
    now += 299
    assert store.lookup(token, "client") is grant
    grant.begin("client")
    now = 2 * 3600 - 1
    assert store.lookup(token, "client") is grant
    now += 1
    assert store.lookup(token, "client") is None
    grant.end()


def test_stream_token_is_redacted_in_access_and_error_logs():
    for template, args in [('GET %s HTTP/1.1', ('/api/library/stream/private-key',)),
                           ('Error on /api/library/stream/private-key', ()),
                           ('Error on /api/library/stream/sprivate-key', ())]:
        record = logging.LogRecord('uvicorn', logging.INFO, '', 0, template, args, None)
        assert StreamLogFilter().filter(record)
        assert 'private-key' not in record.getMessage()
        assert '/api/library/stream/' in record.getMessage()
