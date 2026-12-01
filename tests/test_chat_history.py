"""A chat outlives the browser tab: archive, continue, delete."""

from __future__ import annotations

from pathlib import Path

import pytest

from avior_mediamanagement.chat_history import ChatHistory, title_from


def test_a_thread_is_archived_with_a_title_from_the_first_question(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path / "chats.sqlite")
    history.save(
        "chat-1",
        [{"role": "user", "content": "Läuft heute Abend etwas auf ARTE?"}],
        reply="Nein, nichts.",
    )

    threads = history.recent()
    assert [thread.chat_id for thread in threads] == ["chat-1"]
    assert threads[0].title == "Läuft heute Abend etwas auf ARTE?"
    assert threads[0].messages == 2


def test_a_later_turn_replaces_the_thread_instead_of_appending_it_twice(
    tmp_path: Path,
) -> None:
    history = ChatHistory(tmp_path / "chats.sqlite")
    history.save("chat-1", [{"role": "user", "content": "Frage"}], reply="Antwort")
    history.save(
        "chat-1",
        [
            {"role": "user", "content": "Frage"},
            {"role": "assistant", "content": "Antwort"},
            {"role": "user", "content": "Nachfrage"},
        ],
        reply="Zweite Antwort",
    )

    thread = history.get("chat-1")
    assert thread is not None
    assert [(message.role, message.content) for message in thread.messages] == [
        ("user", "Frage"),
        ("assistant", "Antwort"),
        ("user", "Nachfrage"),
        ("assistant", "Zweite Antwort"),
    ]
    assert history.recent()[0].title == "Frage"


def test_tool_calls_of_the_last_answer_are_kept(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path / "chats.sqlite")
    history.save(
        "chat-1",
        [{"role": "user", "content": "Wie viele Timer?"}],
        reply="3109.",
        tool_calls=[{"name": "service_status", "arguments": {}, "ok": True}],
    )

    thread = history.get("chat-1")
    assert thread is not None
    assert thread.messages[-1].tool_calls == [
        {"name": "service_status", "arguments": {}, "ok": True}
    ]


def test_deleting_a_thread_removes_its_messages(tmp_path: Path) -> None:
    history = ChatHistory(tmp_path / "chats.sqlite")
    history.save("chat-1", [{"role": "user", "content": "Frage"}], reply="Antwort")

    assert history.delete("chat-1") is True
    assert history.get("chat-1") is None
    assert history.recent() == []
    assert history.delete("chat-1") is False


@pytest.mark.slow
def test_only_the_newest_threads_are_kept(tmp_path: Path) -> None:
    from avior_mediamanagement.chat_history import MAX_CHATS

    history = ChatHistory(tmp_path / "chats.sqlite")
    for index in range(MAX_CHATS + 3):
        history.save(
            f"chat-{index}",
            [{"role": "user", "content": f"Frage {index}"}],
            reply="Antwort",
        )

    threads = history.recent(limit=MAX_CHATS)
    assert len(threads) == MAX_CHATS
    assert threads[0].title == f"Frage {MAX_CHATS + 2}"


def test_a_long_question_is_cut_for_the_title(tmp_path: Path) -> None:
    title = title_from([{"role": "user", "content": "wort " * 40}])

    assert title.endswith("…")
    assert len(title) <= 71


def test_each_answer_keeps_the_instance_that_wrote_it(tmp_path: Path) -> None:
    """Several endpoints serve the chat; a running footer only named the last."""
    history = ChatHistory(tmp_path / "chats.sqlite")
    first = {"model": "qwen3:8b", "base_url": "http://192.168.178.65:11434"}
    second = {"model": "gpt-6-luna", "base_url": "http://192.168.178.40:11434"}

    history.save("chat-1", [{"role": "user", "content": "Wer?"}], reply="Ich.", served_by=first)
    history.save(
        "chat-1",
        [
            {"role": "user", "content": "Wer?"},
            {"role": "assistant", "content": "Ich.", "served_by": first},
            {"role": "user", "content": "Und jetzt?"},
        ],
        reply="Jetzt ich.",
        served_by=second,
    )

    thread = history.get("chat-1")

    assert thread is not None
    assert [message.served_by for message in thread.messages] == [{}, first, {}, second]
