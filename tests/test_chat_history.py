"""A chat outlives the browser tab: archive, continue, delete."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from avior_mediamanagement import chat_history
from avior_mediamanagement.chat_history import ChatHistory, title_from


@pytest.fixture
def history(tmp_path: Path) -> ChatHistory:
    return ChatHistory(tmp_path / "chats.sqlite")


def question(text: str = "Frage") -> list[dict[str, str]]:
    return [{"role": "user", "content": text}]


def test_a_thread_is_archived_with_a_title_from_the_first_question(history: ChatHistory) -> None:
    history.save(
        "chat-1", question("Läuft heute Abend etwas auf ARTE?"), owner="alice", reply="Nein, nichts."
    )
    threads = history.recent(owner="alice")
    assert [thread.chat_id for thread in threads] == ["chat-1"]
    assert threads[0].title == "Läuft heute Abend etwas auf ARTE?"
    assert threads[0].messages == 2


def test_append_preserves_server_messages_and_attribution(history: ChatHistory) -> None:
    first = {"model": "qwen3:8b"}
    second = {"model": "another"}
    calls = [{"name": "service_status", "arguments": {}, "ok": True, "result": '{"count":3109}'}]
    history.save(
        "chat-1", question(), owner="alice", reply="Antwort", tool_calls=calls,
        served_by=first, took_seconds=1.5,
    )
    original = history.get("chat-1", owner="alice")
    assert original is not None
    title = history.save(
        "chat-1", question("Nachfrage"), owner="alice", expected_updated_at=original.updated_at,
        reply="Zweite Antwort", served_by=second, took_seconds=2.5,
    )
    thread = history.get("chat-1", owner="alice")
    assert thread is not None
    assert title == thread.title == "Frage"
    assert [(message.role, message.content) for message in thread.messages] == [
        ("user", "Frage"), ("assistant", "Antwort"),
        ("user", "Nachfrage"), ("assistant", "Zweite Antwort"),
    ]
    assert [message.served_by for message in thread.messages] == [{}, first, {}, second]
    assert [message.took_seconds for message in thread.messages] == [0, 1.5, 0, 2.5]
    assert [message.tool_calls for message in thread.messages] == [[], calls, [], []]


@pytest.mark.parametrize("admin", [False, True])
def test_another_owner_cannot_access_or_replace_chat(history: ChatHistory, admin: bool) -> None:
    history.save("id", question(), owner="alice", reply="Private")
    original = history.get("id", owner="alice")
    assert original is not None
    assert history.recent(owner="bob", admin=admin) == []
    assert history.get("id", owner="bob", admin=admin) is None
    assert not history.delete("id", owner="bob", admin=admin)
    for version in (None, original.updated_at):
        with pytest.raises(ValueError):
            history.save(
                "id", question(), owner="bob", admin=admin, expected_updated_at=version, reply="New"
            )
    assert history.get("id", owner="alice") == original


def test_legacy_threads_are_only_available_to_admins(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE chats (chat_id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE chat_messages (chat_id TEXT, seq INTEGER, role TEXT, content TEXT,
                tool_calls TEXT, PRIMARY KEY (chat_id, seq));
            INSERT INTO chats VALUES ('old', 'Question', '2025-01-01', '2025-01-01');
            INSERT INTO chat_messages VALUES ('old', 0, 'user', 'Question', '[]');
            INSERT INTO chat_messages VALUES ('old', 1, 'assistant', 'Answer', '[]');
        """)
    history = ChatHistory(path)
    for owner in ("alice", ""):
        assert history.recent(owner=owner) == []
        assert history.get("old", owner=owner) is None
        assert not history.delete("old", owner=owner)
        with pytest.raises(ValueError):
            history.save("old", question(), owner=owner, expected_updated_at="2025-01-01", reply="New")
    assert [c.chat_id for c in history.recent(owner="root", admin=True)] == ["old"]
    thread = history.get("old", owner="root", admin=True)
    assert thread is not None
    assert thread.messages[1].content == "Answer"
    assert history.delete("old", owner="root", admin=True)


def test_deleting_a_thread_removes_its_messages_and_blocks_late_reply(history: ChatHistory) -> None:
    history.save("id", question(), owner="alice", reply="Antwort")
    version = history.recent(owner="alice")[0].updated_at
    assert history.delete("id", owner="alice")
    assert not history.delete("id", owner="alice")
    with pytest.raises(ValueError):
        history.save("id", question(), owner="alice", expected_updated_at=version, reply="Late")
    assert history.get("id", owner="alice") is None
    history.save("id", question("New"), owner="bob", reply="Fresh")
    assert history.recent(owner="bob")[0].messages == 2


def test_client_cannot_replace_past_messages(history: ChatHistory) -> None:
    history.save("id", question(), owner="alice", reply="Original")
    version = history.recent(owner="alice")[0].updated_at
    with pytest.raises(ValueError):
        history.save("id", question(), owner="alice", reply="Replacement")
    forged = [{"role": "assistant", "content": "Forged"}]
    for messages in (forged, forged + question(), question() * 2, []):
        with pytest.raises(ValueError):
            history.save("id", messages, owner="alice", expected_updated_at=version, reply="New")
    thread = history.get("id", owner="alice")
    assert thread is not None and thread.messages[-1].content == "Original"


def test_only_one_reply_can_append_to_the_same_revision(history: ChatHistory) -> None:
    history.save("id", question(), owner="alice", reply="Original")
    version = history.recent(owner="alice")[0].updated_at

    def append(text: str) -> bool:
        try:
            history.save("id", question(text), owner="alice", expected_updated_at=version, reply=text)
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(append, ["A", "B"])) == 1
    assert history.recent(owner="alice")[0].messages == 4
    assert not append("Stale")


def test_only_the_newest_threads_per_owner_are_kept(history: ChatHistory, monkeypatch) -> None:
    monkeypatch.setattr(chat_history, "MAX_CHATS", 2)
    history.save("other", question(), owner="bob", reply="Answer")
    for index in range(3):
        history.save(f"chat-{index}", question(f"Frage {index}"), owner="alice", reply="Antwort")
    assert [thread.title for thread in history.recent(owner="alice")] == ["Frage 2", "Frage 1"]
    assert history.get("chat-0", owner="alice") is None
    assert history.recent(owner="bob")[0].messages == 2


def test_message_limit_keeps_recent_pairs_and_original_title(history: ChatHistory, monkeypatch) -> None:
    monkeypatch.setattr(chat_history, "MAX_MESSAGES", 4)
    version = None
    for index in range(4):
        history.save(
            "id", question(str(index)), owner="alice", expected_updated_at=version, reply=f"A{index}"
        )
        version = history.recent(owner="alice")[0].updated_at
    thread = history.get("id", owner="alice")
    assert thread is not None and thread.title == "0"
    assert [m.content for m in thread.messages] == ["2", "A2", "3", "A3"]


def test_a_long_question_is_cut_for_the_title() -> None:
    title = title_from(question("wort " * 40))
    assert title.endswith("…")
    assert len(title) <= 71
