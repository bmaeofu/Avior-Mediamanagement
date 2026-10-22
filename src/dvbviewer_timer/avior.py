from __future__ import annotations

from typing import Any

from pymongo import MongoClient
from pymongo.errors import PyMongoError


class AviorMongoError(RuntimeError):
    """Avior's MongoDB filename-filter collections could not be read safely."""


class AviorMongoRepository:
    """Read Avior's Mongo-backed filename exclusion lists."""

    NAME_COLLECTION = "name_exclude"
    SUBTITLE_COLLECTION = "sub_exclude"
    LOG_INCLUDE_COLLECTION = "log_include"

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
