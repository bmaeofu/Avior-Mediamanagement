from __future__ import annotations

import pytest
from pymongo.errors import PyMongoError

from dvbviewer_timer.avior import AviorMongoError, AviorMongoRepository


class FakeCollection:
    def __init__(self, documents, error: Exception | None = None) -> None:
        self.documents = documents
        self.error = error
        self.calls: list[tuple[dict, dict]] = []

    def find(self, query, projection):
        self.calls.append((query, projection))
        if self.error is not None:
            raise self.error
        return list(self.documents)


class FakeDatabase:
    def __init__(self, collections: dict[str, FakeCollection]) -> None:
        self.collections = collections

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections[name]


class FakeMongoClient:
    def __init__(self, database: FakeDatabase) -> None:
        self.database = database
        self.requested: list[str] = []
        self.closed = False

    def __getitem__(self, name: str) -> FakeDatabase:
        self.requested.append(name)
        return self.database

    def close(self) -> None:
        self.closed = True


def repository(collections: dict[str, FakeCollection]):
    client = FakeMongoClient(FakeDatabase(collections))
    repo = AviorMongoRepository("mongodb://ignored:27017", client=client)
    return repo, client


def test_reads_name_field_from_both_avior_collections() -> None:
    repo, client = repository({
        "name_exclude": FakeCollection([{"Name": "FSK 12"}, {"Name": "Filmnacht"}]),
        "sub_exclude": FakeCollection([{"Name": "Spielfilm"}, {"Name": "Trailer"}]),
    })

    assert repo.get_filename_exclusions() == (
        ("FSK 12", "Filmnacht"),
        ("Spielfilm", "Trailer"),
    )
    assert client.requested == ["Avior"]


def test_reads_only_the_name_field_and_preserves_collection_order() -> None:
    name_collection = FakeCollection([{"Name": "B"}, {"Name": "A"}])
    subtitle_collection = FakeCollection([{"Name": "Z"}])
    repo, _ = repository({
        "name_exclude": name_collection,
        "sub_exclude": subtitle_collection,
    })

    repo.get_filename_exclusions()

    assert name_collection.calls == [({}, {"_id": 0, "Name": 1})]
    assert subtitle_collection.calls == [({}, {"_id": 0, "Name": 1})]


@pytest.mark.parametrize("document", [{"Name": 3}, {}])
def test_invalid_name_value_fails_closed(document: dict) -> None:
    repo, _ = repository({
        "name_exclude": FakeCollection([document]),
        "sub_exclude": FakeCollection([]),
    })

    with pytest.raises(AviorMongoError, match="invalid Name"):
        repo.get_filename_exclusions()


def test_mongo_failure_fails_closed() -> None:
    repo, _ = repository({
        "name_exclude": FakeCollection([], error=PyMongoError("mongo down")),
        "sub_exclude": FakeCollection([]),
    })

    with pytest.raises(AviorMongoError, match="MongoDB"):
        repo.get_filename_exclusions()


def test_close_releases_the_mongo_client() -> None:
    repo, client = repository({
        "name_exclude": FakeCollection([]),
        "sub_exclude": FakeCollection([]),
    })

    repo.close()

    assert client.closed is True
