"""Tests for docker/setup_couchbase.py, using fakes instead of a live server."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from couchbase.exceptions import BucketDoesNotExistException, ScopeNotFoundException

SCRIPT = Path(__file__).resolve().parent.parent / "docker" / "setup_couchbase.py"
spec = importlib.util.spec_from_file_location("setup_couchbase", SCRIPT)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class FakeCollections:
    def __init__(self):
        self.scopes = {"_default": {"_default"}}
        self.creates = []
        self.scope_lag = 0  # how many create_collection calls fail first

    def get_all_scopes(self):
        return [
            SimpleNamespace(name=s, collections=[SimpleNamespace(name=c) for c in cs])
            for s, cs in self.scopes.items()
        ]

    def create_scope(self, scope):
        self.creates.append(scope)
        self.scopes[scope] = set()

    def create_collection(self, scope, collection):
        if self.scope_lag:
            self.scope_lag -= 1
            raise ScopeNotFoundException()
        self.creates.append(f"{scope}.{collection}")
        self.scopes[scope].add(collection)


class FakeBuckets:
    def __init__(self):
        self.created = []

    def get_bucket(self, name):
        for settings in self.created:
            if settings.name == name:
                return settings
        raise BucketDoesNotExistException()

    def create_bucket(self, settings):
        self.created.append(settings)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(setup, "RETRY_DELAY_SECONDS", 0)


def test_creates_full_layout_then_second_run_changes_nothing():
    manager = FakeCollections()
    setup.ensure_collections(manager)
    setup.verify(manager)
    assert {"kb.chunks", "customers.profiles", "memory.turns", "memory.facts",
            "cache.answers"} <= set(manager.creates)

    manager.creates.clear()
    setup.ensure_collections(manager)
    assert manager.creates == []


def test_fills_in_only_what_is_missing():
    manager = FakeCollections()
    manager.scopes["memory"] = {"turns"}
    setup.ensure_collections(manager)
    assert "memory" not in manager.creates
    assert "memory.turns" not in manager.creates
    assert "memory.facts" in manager.creates


def test_retries_when_new_scope_is_not_visible_yet():
    manager = FakeCollections()
    manager.scope_lag = 2
    setup.ensure_collections(manager)
    assert setup.missing_collections(manager) == []


def test_bucket_is_created_once():
    buckets = FakeBuckets()
    cluster = SimpleNamespace(buckets=lambda: buckets)
    setup.ensure_bucket(cluster, "tbank")
    setup.ensure_bucket(cluster, "tbank")
    assert len(buckets.created) == 1
    assert buckets.created[0].ram_quota_mb == 256


def test_missing_settings_are_named_without_values(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "ENV_FILE", tmp_path / "absent.env")
    for name in setup.REQUIRED_VARS:
        monkeypatch.setenv(name, "sekret")
    monkeypatch.delenv("CB_BUCKET")
    with pytest.raises(setup.SetupError) as error:
        setup.load_config()
    assert "CB_BUCKET" in str(error.value)
    assert "sekret" not in str(error.value)
