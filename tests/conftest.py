"""Fixtures that open every Store backend.

To test another backend, add it to `make_store`.

The Couchbase tests run against the bucket named by CB_TEST_BUCKET (in .env or
the environment), which they empty before every test. They are skipped if
that setting is missing or the cluster can't be reached. Don't run two of these
at the same time: they share the bucket.
"""

import os
from pathlib import Path

import pytest
from couchbase.exceptions import CouchbaseException
from dotenv import dotenv_values

from app.store.couchbase_store import CouchbaseSettings, CouchbaseStore
from app.store.in_memory_store import InMemoryStore

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def couchbase_test_store(**kwargs):
    environ = dotenv_values(ENV_FILE) | os.environ  # real environment wins
    try:
        settings = CouchbaseSettings.from_env("CB_TEST_BUCKET", environ)
    except KeyError as missing:
        pytest.skip(f"Couchbase tests need settings: {missing}")
    try:
        store = CouchbaseStore(settings, **kwargs)
    except CouchbaseException as error:
        pytest.skip(f"Couchbase not reachable ({type(error).__name__})")
    store.delete_everything_for_tests()
    return store


@pytest.fixture(params=["in-memory", "couchbase"])
def make_store(request):
    """Returns a function that opens a fresh, empty store of one backend."""
    opened = []

    def make(**kwargs):
        if request.param == "in-memory":
            store = InMemoryStore(**kwargs)
        else:
            store = couchbase_test_store(**kwargs)
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


@pytest.fixture
def store(make_store):
    return make_store()
