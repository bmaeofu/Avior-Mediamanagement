from __future__ import annotations

import pytest
from pymongo.errors import PyMongoError

from avior_mediamanagement.avior import AviorMongoError, AviorMongoRepository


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


def test_reads_the_duplicate_policy_from_avior() -> None:
    """Strip patterns and the two quality actions drive the timer decision."""
    repo, _client = repository({
        "duplicate_strip_patterns": FakeCollection(
            [{"Name": r"terra\s*x\s*-\s*"}, {"Name": r"\s+logmatchmodule.*$"}]
        ),
        "lower_quality_action": FakeCollection([{"Name": "keep"}]),
        "higher_quality_action": FakeCollection([{"Name": " Keep "}]),
    })

    policy = repo.get_duplicate_policy()

    assert policy.strip_patterns == (r"terra\s*x\s*-\s*", r"\s+logmatchmodule.*$")
    assert policy.lower_quality_action == "keep"
    assert policy.higher_quality_action == "keep"


def test_an_empty_action_collection_keeps_avior_go_s_default() -> None:
    repo, _client = repository({
        "duplicate_strip_patterns": FakeCollection([]),
        "lower_quality_action": FakeCollection([]),
        "higher_quality_action": FakeCollection([]),
    })

    policy = repo.get_duplicate_policy()

    assert policy.lower_quality_action == "discard"
    assert policy.higher_quality_action == "replace"


def test_an_unknown_quality_action_is_rejected() -> None:
    """Silently treating a typo as discard would drop recordings."""
    repo, _client = repository({
        "duplicate_strip_patterns": FakeCollection([]),
        "lower_quality_action": FakeCollection([{"Name": "overwrite"}]),
        "higher_quality_action": FakeCollection([{"Name": "keep"}]),
    })

    with pytest.raises(AviorMongoError):
        repo.get_duplicate_policy()


def test_discard_is_not_a_valid_higher_quality_action() -> None:
    """A better recording is never discarded: only replace or keep exist."""
    repo, _client = repository({
        "duplicate_strip_patterns": FakeCollection([]),
        "lower_quality_action": FakeCollection([{"Name": "discard"}]),
        "higher_quality_action": FakeCollection([{"Name": "discard"}]),
    })

    with pytest.raises(AviorMongoError, match="higher_quality_action"):
        repo.get_duplicate_policy()


def test_replace_is_not_a_valid_lower_quality_action() -> None:
    """A worse recording is discarded or kept, never used to replace the copy."""
    repo, _client = repository({
        "duplicate_strip_patterns": FakeCollection([]),
        "lower_quality_action": FakeCollection([{"Name": "replace"}]),
        "higher_quality_action": FakeCollection([{"Name": "replace"}]),
    })

    with pytest.raises(AviorMongoError, match="lower_quality_action"):
        repo.get_duplicate_policy()
