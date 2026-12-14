"""The inventory port: a registration is a row. Each test opens a real store on `tmp_path`."""

import pytest
from conftest import commit_files

from telos_experiments import inventory
from telos_experiments.tracking import TrackingStore


@pytest.fixture
def store(tmp_path) -> TrackingStore:
    return TrackingStore(tmp_path / "tracking.db")


def test_register_writes_a_row_with_the_absolute_path(store, repository_factory, monkeypatch):
    path = repository_factory("telos-core")
    monkeypatch.chdir(path.parent)
    row = inventory.register(store, "system", "telos-core", "telos-core", "test")
    assert (row.name, row.kind, row.checkout) == ("telos-core", "system", str(path))
    assert row.registered_by == "test" and row.registered_at
    assert inventory.repositories(store) == [row]
    assert inventory.repositories(store, kind="environment") == []
    assert inventory.repository(store, "telos-core") == row


def test_a_path_that_is_not_a_git_repository_is_refused_and_writes_nothing(store, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(inventory.InventoryError, match="not the root of a git repository"):
        inventory.register(store, "system", "plain", plain, "test")
    assert inventory.repositories(store) == []


def test_a_name_in_use_is_refused(store, repository_factory):
    inventory.register(store, "system", "telos-core", repository_factory("telos-core"), "test")
    with pytest.raises(inventory.InventoryError, match="already registered"):
        inventory.register(store, "system", "telos-core", repository_factory("other"), "test")
    assert len(inventory.repositories(store)) == 1


@pytest.mark.parametrize("name", ["Telos-core", "-core", "core:1", "a b"])
def test_a_name_outside_the_form_is_refused(store, repository_factory, name):
    with pytest.raises(inventory.InventoryError, match="not of the form"):
        inventory.register(store, "system", name, repository_factory("core"), "test")
    assert inventory.repositories(store) == []


def test_a_kind_that_is_not_one_of_the_two_is_refused(store, repository_factory):
    with pytest.raises(inventory.InventoryError, match="kind must be"):
        inventory.register(store, "agent", "core", repository_factory("core"), "test")


def test_commits_of_a_registered_name_are_the_checkouts(store, repository_factory):
    path = repository_factory("telos-core")
    second = commit_files(path, {"README.md": "two\n"}, "the second")
    inventory.register(store, "system", "telos-core", path, "test")
    found = inventory.commits(store, "telos-core")
    assert [c.subject for c in found] == ["the second", "first"]
    assert found[0].hash == second
    with pytest.raises(inventory.InventoryError, match="no repository 'none'"):
        inventory.commits(store, "none")
