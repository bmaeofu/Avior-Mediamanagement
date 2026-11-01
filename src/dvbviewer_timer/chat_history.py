"""Archived chat conversations.

The chat itself is stateless: the client sends the thread, the model answers. The
archive makes a thread outlives the browser tab - "continue" picks a stored
conversation and hands its messages back to the client.

The client stays authoritative for a running thread: the full list it sends is
stored again with the reply, so a retried turn cannot leave duplicates behind.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

# Kept conversations. A chat is a few kilobytes; the cap keeps the state file
# from growing forever after months of use.
MAX_CHATS = 100
MAX_MESSAGES = 500
TITLE_CHARS = 70


@dataclass(frozen=True)
class ChatSummary:
    chat_id: str
    title: str
    created_at: str
    updated_at: str
    messages: int


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str
    tool_calls: list[dict[str, object]] = field(default_factory=list)
    # Which instance and model wrote this answer. Several endpoints serve the
    # chat, so the fact belongs to the message - a running footer only ever named
    # the last one.
    served_by: dict[str, object] = field(default_factory=dict)
    # How long the model took for this answer; 0 when it is unknown (an archive
    # written before the column existed).
    took_seconds: float = 0.0


@dataclass(frozen=True)
class ChatThread:
    chat_id: str
    title: str
    created_at: str
    updated_at: str
    messages: tuple[ChatMessage, ...]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def title_from(messages: Sequence[dict[str, str]]) -> str:
    """The first question names the conversation."""
    for message in messages:
        if message.get("role") == "user":
            text = " ".join(str(message.get("content") or "").split())
            if text:
                return text[:TITLE_CHARS] + ("…" if len(text) > TITLE_CHARS else "")
    return "Chat"


class ChatHistory:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_messages (
                    chat_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_calls TEXT NOT NULL DEFAULT '[]',
                    served_by TEXT NOT NULL DEFAULT '',
                    took_seconds REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (chat_id, seq)
                );
                CREATE INDEX IF NOT EXISTS chat_messages_by_chat
                    ON chat_messages(chat_id, seq);
                """
            )
            # An archive written before the column existed keeps working: the
            # rows simply have no attribution.
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(chat_messages)")
            }
            if "served_by" not in columns:
                connection.execute(
                    "ALTER TABLE chat_messages ADD COLUMN served_by TEXT NOT NULL DEFAULT ''"
                )
            if "took_seconds" not in columns:
                connection.execute(
                    "ALTER TABLE chat_messages ADD COLUMN took_seconds REAL NOT NULL DEFAULT 0"
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def save(
        self,
        chat_id: str,
        messages: Sequence[dict[str, str]],
        *,
        reply: str,
        tool_calls: Sequence[dict[str, object]] = (),
        served_by: dict[str, object] | None = None,
        took_seconds: float = 0.0,
    ) -> str:
        """Store the thread the client holds, plus the answer just written.

        The client sends back the messages it holds, so their attribution has to
        survive the round trip; the answer written now gets the attribution of
        this turn.
        """
        thread = [
            {
                "role": message.get("role"),
                "content": message.get("content") or "",
                "served_by": message.get("served_by") or {},
                "took_seconds": message.get("took_seconds") or 0.0,
                # The answer's own tool calls carry its playback links. Keeping
                # them only for the newest answer left every earlier answer
                # without its links after a reload.
                "tool_calls": list(message.get("tool_calls") or []),
            }
            for message in messages
            if message.get("role") in {"user", "assistant"}
        ]
        if reply:
            thread.append(
                {
                    "role": "assistant",
                    "content": reply,
                    "served_by": served_by or {},
                    "took_seconds": took_seconds,
                    "tool_calls": list(tool_calls),
                }
            )
        thread = thread[-MAX_MESSAGES:]
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT created_at, title FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            title = row["title"] if row is not None else title_from(messages)
            if row is None:
                connection.execute(
                    "INSERT INTO chats(chat_id, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (chat_id, title, now, now),
                )
            else:
                connection.execute(
                    "UPDATE chats SET updated_at = ? WHERE chat_id = ?", (now, chat_id)
                )
            connection.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            rows = []
            for index, message in enumerate(thread):
                calls = (
                    json.dumps(list(message.get("tool_calls") or ()), ensure_ascii=False)
                    if message["role"] == "assistant"
                    else "[]"
                )
                attribution = (
                    json.dumps(message.get("served_by") or {}, ensure_ascii=False)
                    if message["role"] == "assistant"
                    else "{}"
                )
                rows.append(
                    (
                        chat_id,
                        index,
                        message["role"],
                        message["content"],
                        calls,
                        "" if attribution == "{}" else attribution,
                        float(message.get("took_seconds") or 0.0),
                    )
                )
            connection.executemany(
                "INSERT INTO chat_messages(chat_id, seq, role, content, tool_calls, served_by, "
                "took_seconds) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._prune(connection)
        return title

    def _prune(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            "DELETE FROM chats WHERE chat_id NOT IN "
            "(SELECT chat_id FROM chats ORDER BY updated_at DESC, rowid DESC LIMIT ?)",
            (MAX_CHATS,),
        )
        connection.execute(
            "DELETE FROM chat_messages WHERE chat_id NOT IN (SELECT chat_id FROM chats)"
        )

    def recent(self, limit: int = 50) -> list[ChatSummary]:
        bounded = max(1, min(limit, MAX_CHATS))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT c.chat_id, c.title, c.created_at, c.updated_at, "
                "(SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.chat_id) AS messages "
                "FROM chats c ORDER BY c.updated_at DESC, c.rowid DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [
            ChatSummary(
                chat_id=row["chat_id"],
                title=row["title"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                messages=row["messages"],
            )
            for row in rows
        ]

    def get(self, chat_id: str) -> ChatThread | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            if row is None:
                return None
            messages = connection.execute(
                "SELECT role, content, tool_calls, served_by, took_seconds FROM chat_messages "
                "WHERE chat_id = ? ORDER BY seq",
                (chat_id,),
            ).fetchall()
        return ChatThread(
            chat_id=row["chat_id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            messages=tuple(
                ChatMessage(
                    role=message["role"],
                    content=message["content"],
                    tool_calls=json.loads(message["tool_calls"] or "[]"),
                    served_by=json.loads(message["served_by"] or "{}"),
                    took_seconds=float(message["took_seconds"] or 0.0),
                )
                for message in messages
            ),
        )

    def delete(self, chat_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM chats WHERE chat_id = ?", (chat_id,))
            connection.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            return cursor.rowcount > 0
