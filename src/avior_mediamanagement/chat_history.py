"""Owner-scoped conversations. Only the server appends completed turns."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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


def _timestamp(previous: str | None) -> str:
    # updated_at doubles as a revision, even on a coarse or adjusted clock.
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    if previous is not None and now <= previous:
        return (datetime.fromisoformat(previous) + timedelta(microseconds=1)).isoformat(
            timespec="microseconds"
        )
    return now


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
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id TEXT PRIMARY KEY,
                    owner TEXT,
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
                CREATE TRIGGER IF NOT EXISTS delete_chat_messages AFTER DELETE ON chats
                BEGIN
                    DELETE FROM chat_messages WHERE chat_id = OLD.chat_id;
                END;
                """
            )
            # NULL is reserved for pre-account archives, not a shared user.
            chat_columns = connection.execute("PRAGMA table_info(chats)")
            if not any(row["name"] == "owner" for row in chat_columns):
                connection.execute("ALTER TABLE chats ADD COLUMN owner TEXT")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS chats_by_owner ON chats(owner, updated_at)"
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
        owner: str,
        admin: bool = False,
        expected_updated_at: str | None = None,
        reply: str,
        tool_calls: Sequence[dict[str, object]] = (),
        served_by: dict[str, object] | None = None,
        took_seconds: float = 0.0,
    ) -> str:
        """Append one completed turn if the model answered the current revision."""
        if not owner or len(messages) != 1 or messages[0].get("role") != "user":
            raise ValueError("Expected an owner and one new user message")
        question = messages[0].get("content")
        if not question or not question.strip() or not reply:
            raise ValueError("Expected a complete turn")
        calls = json.dumps(tool_calls, ensure_ascii=False)
        attribution = json.dumps(served_by, ensure_ascii=False) if served_by else ""
        with self._connect() as connection:
            # Serialize the revision check and append across connections/processes.
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT owner, title, updated_at FROM chats WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            if row is None:
                if expected_updated_at is not None:
                    raise ValueError("Chat no longer available")
                now = _timestamp(None)
                title = title_from(messages)
                connection.execute(
                    "INSERT INTO chats(chat_id, owner, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (chat_id, owner, title, now, now),
                )
                seq = 0
            else:
                if row["owner"] != owner and not (admin and row["owner"] is None):
                    raise ValueError("Chat no longer available")
                if expected_updated_at is None or row["updated_at"] != expected_updated_at:
                    raise ValueError("Chat has changed")
                title = row["title"]
                connection.execute(
                    "UPDATE chats SET updated_at = ? WHERE chat_id = ?",
                    (_timestamp(expected_updated_at), chat_id),
                )
                seq = connection.execute(
                    "SELECT COALESCE(MAX(seq), -1) + 1 FROM chat_messages WHERE chat_id = ?",
                    (chat_id,),
                ).fetchone()[0]
            connection.executemany(
                "INSERT INTO chat_messages(chat_id, seq, role, content, tool_calls, served_by, "
                "took_seconds) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (chat_id, seq, "user", question, "[]", "", 0),
                    (chat_id, seq + 1, "assistant", reply, calls, attribution, took_seconds),
                ),
            )
            if seq + 2 > MAX_MESSAGES:
                connection.execute(
                    "DELETE FROM chat_messages WHERE chat_id = ? AND seq < ?",
                    (chat_id, seq + 2 - MAX_MESSAGES),
                )
            if row is None:
                connection.execute(
                    "DELETE FROM chats WHERE chat_id IN (SELECT chat_id FROM chats "
                    "WHERE owner = ? ORDER BY updated_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
                    (owner, MAX_CHATS),
                )
        return title

    def recent(
        self, limit: int = 50, *, owner: str, admin: bool = False
    ) -> list[ChatSummary]:
        bounded = max(1, min(limit, MAX_CHATS))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT c.chat_id, c.title, c.created_at, c.updated_at, "
                "(SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.chat_id) AS messages "
                "FROM chats c WHERE c.owner = ? OR (? AND c.owner IS NULL) "
                "ORDER BY c.updated_at DESC, c.rowid DESC LIMIT ?",
                (owner, admin, bounded),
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

    def get(self, chat_id: str, *, owner: str, admin: bool = False) -> ChatThread | None:
        with self._connect() as connection:
            # Read the revision and its messages from the same snapshot.
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT * FROM chats WHERE chat_id = ? AND (owner = ? OR (? AND owner IS NULL))",
                (chat_id, owner, admin),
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

    def delete(self, chat_id: str, *, owner: str, admin: bool = False) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM chats WHERE chat_id = ? AND (owner = ? OR (? AND owner IS NULL))",
                (chat_id, owner, admin),
            )
            return cursor.rowcount > 0
