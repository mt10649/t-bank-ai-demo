"""Behaviour every Store backend must share.

To test another backend, add it to the `make_store` fixture.

The Couchbase tests run against the bucket named by CB_TEST_BUCKET (in .env or
the environment), which they empty before every test. They are skipped if
that setting is missing or the cluster can't be reached.
"""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from couchbase.exceptions import CouchbaseException
from dotenv import dotenv_values

from app.store.base import (
    EMBEDDING_DIMENSIONS,
    CachedAnswer,
    Chunk,
    Citation,
    Customer,
    Fact,
    Turn,
)
from app.store.couchbase_store import CouchbaseSettings, CouchbaseStore
from app.store.in_memory_store import InMemoryStore

NOW = datetime.now(UTC)
HOUR = timedelta(hours=1)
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


def vector(x, y=0.0):
    """A 384-dimension embedding that only uses its first two numbers."""
    return [x, y] + [0.0] * (EMBEDDING_DIMENSIONS - 2)


def chunk(id, embedding, source="overdraft.md"):
    return Chunk(id, source, "Fees", f"text of {id}", embedding)


def turn(id, customer_id="maria", minutes=0):
    return Turn(id, customer_id, "user", f"text of {id}", NOW + timedelta(minutes=minutes))


def fact(id, embedding, customer_id="maria"):
    return Fact(id, customer_id, f"text of {id}", f"quote for {id}", embedding, NOW)


def answer(id, embedding, expires_at=NOW + HOUR):
    return CachedAnswer(
        id, "Question?", "Answer.", [Citation("overdraft.md", "Fees")],
        embedding, NOW - 2 * HOUR, expires_at,
    )


# --- Policy documents ---


def test_search_chunks_returns_best_first_with_cosine_scores(store):
    store.replace_chunks(
        "overdraft.md",
        [chunk("far", vector(0, 1)), chunk("same", vector(2, 0)), chunk("near", vector(3, 4))],
    )
    matches = store.search_chunks(vector(1, 0), limit=2)
    assert [m.item.id for m in matches] == ["same", "near"]
    assert [m.score for m in matches] == pytest.approx([1.0, 0.6], abs=1e-4)


def test_replace_chunks_removes_only_that_documents_old_chunks(store):
    store.replace_chunks("overdraft.md", [chunk("old", vector(1))])
    store.replace_chunks("wires.md", [chunk("wire", vector(1), "wires.md")])
    store.replace_chunks("overdraft.md", [chunk("new", vector(1))])
    assert {m.item.id for m in store.search_chunks(vector(1), limit=10)} == {"new", "wire"}


def test_replace_chunks_rejects_a_chunk_from_another_document(store):
    with pytest.raises(ValueError):
        store.replace_chunks("overdraft.md", [chunk("wire", vector(1), "wires.md")])


# --- Customers ---


def test_customers_can_be_saved_updated_and_listed(store):
    assert store.get_customer("c2") is None
    store.save_customer(Customer("c2", "Devon", []))
    store.save_customer(Customer("c1", "Maria", []))
    updated = Customer("c1", "Maria", [{"type": "cd", "balance": 20000}])
    store.save_customer(updated)
    assert store.get_customer("c1") == updated
    assert [c.id for c in store.list_customers()] == ["c1", "c2"]


# --- Memory ---


def test_recent_turns_returns_latest_messages_oldest_first(store):
    for id, minutes in [("third", 3), ("first", 1), ("second", 2)]:
        store.add_turn(turn(id, minutes=minutes))
    store.add_turn(turn("other", customer_id="devon", minutes=4))
    assert [t.id for t in store.recent_turns("maria", limit=2)] == ["second", "third"]


def test_a_fact_comes_back_exactly_as_saved(store):
    saved = fact("a", vector(1))
    store.save_fact(saved)
    [match] = store.search_facts("maria", vector(1), limit=1)
    assert match.item == saved
    assert match.item.source_quote == "quote for a"


def test_search_facts_never_returns_another_customers_facts(store):
    store.save_fact(fact("maria-fact", vector(0, 1)))
    store.save_fact(fact("devon-fact", vector(1, 0), customer_id="devon"))
    matches = store.search_facts("maria", vector(1, 0), limit=10)
    assert [m.item.id for m in matches] == ["maria-fact"]


def test_delete_memory_erases_one_customer_and_keeps_the_profile(store):
    store.save_customer(Customer("maria", "Maria", []))
    for customer_id in ("maria", "devon"):
        store.add_turn(turn(f"{customer_id}-turn", customer_id))
        store.save_fact(fact(f"{customer_id}-fact", vector(1), customer_id))
    store.delete_memory("maria")
    assert store.recent_turns("maria", limit=10) == []
    assert store.search_facts("maria", vector(1), limit=10) == []
    assert store.get_customer("maria") is not None
    assert len(store.recent_turns("devon", limit=10)) == 1
    assert len(store.search_facts("devon", vector(1), limit=10)) == 1


# --- Semantic cache ---


def test_find_answer_returns_closest_answer_above_the_threshold(store):
    saved = answer("near", vector(3, 4))
    store.save_answer(saved)
    store.save_answer(answer("far", vector(0, 1)))
    match = store.find_answer(vector(1, 0), min_similarity=0.5)
    assert match.item == saved
    assert match.score == pytest.approx(0.6, abs=1e-4)
    assert store.find_answer(vector(1, 0), min_similarity=0.7) is None


def test_find_answer_never_returns_an_expired_answer(store):
    store.save_answer(answer("expired", vector(1), expires_at=NOW - HOUR))
    assert store.find_answer(vector(1), min_similarity=0.0) is None


def test_expired_answer_does_not_hide_a_valid_one(store):
    store.save_answer(answer("expired", vector(1, 0), expires_at=NOW - HOUR))
    store.save_answer(answer("valid", vector(3, 4)))
    assert store.find_answer(vector(1, 0), min_similarity=0.5).item.id == "valid"


def test_clear_answers_empties_the_cache(store):
    store.save_answer(answer("a", vector(1)))
    store.clear_answers()
    assert store.find_answer(vector(1), min_similarity=0.0) is None


def test_answer_expires_exactly_at_expires_at(make_store):
    clock = [NOW]
    store = make_store(now=lambda: clock[0])
    store.save_answer(answer("a", vector(1), expires_at=NOW + HOUR))
    clock[0] = NOW + HOUR - timedelta(seconds=1)
    assert store.find_answer(vector(1), min_similarity=0.9) is not None
    clock[0] = NOW + HOUR
    assert store.find_answer(vector(1), min_similarity=0.9) is None


# --- Input checks ---


def test_wrong_embedding_size_is_rejected(store):
    with pytest.raises(ValueError):
        chunk("short", [1.0, 2.0])
    with pytest.raises(ValueError):
        store.search_chunks([1.0, 2.0], limit=1)


def test_datetimes_without_a_timezone_are_rejected():
    with pytest.raises(ValueError):
        answer("a", vector(1), expires_at=datetime(2026, 1, 1))


def test_limit_must_be_positive(store):
    with pytest.raises(ValueError):
        store.recent_turns("maria", limit=0)


def test_changing_a_returned_item_does_not_change_the_store(store):
    store.save_customer(Customer("c1", "Maria", [{"type": "cd"}]))
    store.get_customer("c1").products.clear()
    assert store.get_customer("c1").products == [{"type": "cd"}]
