from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from pymongo import MongoClient
from pymongo.errors import PyMongoError


class AviorMongoError(RuntimeError):
    """Avior's MongoDB filename-filter collections could not be read safely."""


# Avior-Go's two quality actions. A worse recording is either thrown away or
# kept beside the better copy; a better one either replaces the existing copy or
# is kept beside it. "replace" does not exist for a worse recording, and
# "discard" does not exist for a better one.
LOWER_QUALITY_ACTIONS = ("discard", "keep")
HIGHER_QUALITY_ACTIONS = ("keep", "replace")


@dataclass(frozen=True)
class DuplicatePolicy:
    """Avior-Go's duplicate rules, read from its Mongo database.

    ``strip_patterns`` decide which names count as the same work: they are
    removed before the comparison key is built. The two actions decide what
    Avior-Go does with a new recording that duplicates an existing file — the
    timer service mirrors that decision, because a recording that Avior-Go
    discards is a wasted timer.
    """

    strip_patterns: tuple[str, ...] = ()
    lower_quality_action: str = "discard"
    higher_quality_action: str = "replace"


class AviorMongoRepository:
    """Read Avior's Mongo-backed filename exclusion lists."""

    NAME_COLLECTION = "name_exclude"
    SUBTITLE_COLLECTION = "sub_exclude"
    LOG_INCLUDE_COLLECTION = "log_include"
    LOG_EXCLUDE_COLLECTION = "log_exclude"
    STRIP_PATTERN_COLLECTION = "duplicate_strip_patterns"
    LOWER_QUALITY_COLLECTION = "lower_quality_action"
    HIGHER_QUALITY_COLLECTION = "higher_quality_action"

    def __init__(
        self,
        url: str,
        *,
        database: str = "Avior",
        timeout_seconds: int = 10,
        client: Any | None = None,
    ) -> None:
        self.database = database
        timeout_ms = timeout_seconds * 1000
        self._client = client or MongoClient(
            url,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
        )
        self._db = self._client[database]
        self._closed = False

    def get_filename_exclusions(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return (
            self._load_exclusions(self.NAME_COLLECTION),
            self._load_exclusions(self.SUBTITLE_COLLECTION),
        )

    def get_log_includes(self) -> tuple[str, ...]:
        """Terms whose presence in a recording log makes a refresh worthwhile."""
        return self._load_exclusions(self.LOG_INCLUDE_COLLECTION)

    def get_log_excludes(self) -> tuple[str, ...]:
        """Terms that mark a file as keep-worthy in the log match.

        Avior-Go's LogMatchModule runs in "include" mode on the running
        installation, where an include match wins over an exclude match and an
        exclude-only match keeps the file. The list is read so the comparison
        has both sides; it cannot veto an include hit in that mode.
        """
        return self._load_exclusions(self.LOG_EXCLUDE_COLLECTION)

    def get_duplicate_policy(self) -> DuplicatePolicy:
        """Avior-Go's duplicate rules: strip patterns and the two quality actions."""
        return DuplicatePolicy(
            strip_patterns=self._load_exclusions(self.STRIP_PATTERN_COLLECTION),
            lower_quality_action=self._load_action(
                self.LOWER_QUALITY_COLLECTION, "discard", LOWER_QUALITY_ACTIONS
            ),
            higher_quality_action=self._load_action(
                self.HIGHER_QUALITY_COLLECTION, "replace", HIGHER_QUALITY_ACTIONS
            ),
        )

    def _load_action(self, collection: str, default: str, allowed: Sequence[str]) -> str:
        """One value per collection. Avior-Go defaults when the list is empty."""
        values = self._load_exclusions(collection)
        if not values:
            return default
        action = values[0].strip().casefold()
        if action not in allowed:
            raise AviorMongoError(
                f"Avior.{collection} holds an unknown action {values[0]!r}; "
                f"expected one of {', '.join(allowed)}"
            )
        return action

    def _load_exclusions(self, collection: str) -> tuple[str, ...]:
        try:
            documents = list(self._db[collection].find({}, {"_id": 0, "Name": 1}))
        except PyMongoError as exc:
            raise AviorMongoError(
                f"MongoDB read failed for Avior.{collection}: {exc}"
            ) from exc

        values: list[str] = []
        for document in documents:
            if not isinstance(document, dict):
                raise AviorMongoError(
                    f"MongoDB returned an invalid document in Avior.{collection}"
                )
            value = document.get("Name")
            if not isinstance(value, str):
                raise AviorMongoError(
                    f"MongoDB returned an invalid Name value in Avior.{collection}"
                )
            values.append(value)
        return tuple(values)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._client.close()
