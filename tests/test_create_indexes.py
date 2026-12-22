"""Checks for docker/create_indexes.py that need no server."""

import importlib.util
from pathlib import Path

from app.store.base import EMBEDDING_DIMENSIONS
from app.store.couchbase_store import COLLECTIONS, SEARCH_INDEXES

SCRIPT = Path(__file__).resolve().parent.parent / "docker" / "create_indexes.py"
spec = importlib.util.spec_from_file_location("create_indexes", SCRIPT)
indexes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(indexes)


def test_search_index_names_match_the_store():
    in_script = {(scope, coll): name for scope, coll, name, _ in indexes.SEARCH_INDEXES}
    in_store = {COLLECTIONS[key]: name for key, name in SEARCH_INDEXES.items()}
    assert in_script == in_store


def test_vector_fields_use_384_dimensions_and_dot_product():
    assert indexes.EMBEDDING_DIMENSIONS == EMBEDDING_DIMENSIONS
    for scope, coll, _, filters in indexes.SEARCH_INDEXES:
        params = indexes.search_index_params(scope, coll, filters)
        mapping = params["mapping"]["types"][f"{scope}.{coll}"]["properties"]
        [vector] = mapping["embedding_unit"]["fields"]
        assert vector["dims"] == EMBEDDING_DIMENSIONS
        assert vector["similarity"] == "dot_product"
        assert set(mapping) == {"embedding_unit", *filters}


def test_fact_index_can_filter_by_customer_and_answer_index_by_expiry():
    filters = {name: f for _, _, name, f in indexes.SEARCH_INDEXES}
    assert filters["facts_vec"]["customer_id"]["analyzer"] == "keyword"
    assert filters["answers_vec"]["expires_at_ms"]["type"] == "number"
