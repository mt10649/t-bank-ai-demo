"""Create the query (GSI) and Search vector indexes for the Fernhollow Bank demo.

Run after setup_couchbase.py, with the virtual environment active:

    python docker/create_indexes.py                         # bucket from CB_BUCKET
    CB_BUCKET=tbank_test python docker/create_indexes.py    # the test bucket

Safe to run repeatedly: an index that already exists is left untouched, even if
its definition here has changed since. To change one, drop it first.

Docs used:
- Search vector index definition (8.0):
  https://docs.couchbase.com/server/8.0/vector-search/create-vector-search-index-rest-api.html
- Search index field options (index, store, analyzer):
  https://docs.couchbase.com/server/8.0/search/search-index-params.html
- The built-in "keyword" analyzer (one token, exact matches):
  https://docs.couchbase.com/server/8.0/search/default-analyzers-reference.html
- SDK signatures (CollectionQueryIndexManager.create_index with ignore_if_exists,
  ScopeSearchIndexManager.get_index / upsert_index, SearchIndex) were checked
  in the installed couchbase 4.7.0 package.

Why Search indexes, and why "dot_product": see docs/build-log.md, 2026-12-22.
The store indexes a unit-length copy of each embedding ("embedding_unit"), so
dot product ranks the same as cosine similarity.
"""

import os
import sys
import time
from datetime import timedelta
from pathlib import Path

from couchbase.auth import PasswordAuthenticator
from couchbase.cluster import Cluster
from couchbase.diagnostics import ServiceType
from couchbase.exceptions import (
    AuthenticationException,
    CouchbaseException,
    SearchIndexNotFoundException,
)
from couchbase.management.search import SearchIndex
from couchbase.options import ClusterOptions, WaitUntilReadyOptions
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
REQUIRED_VARS = ("CB_CONNSTR", "CB_USERNAME", "CB_PASSWORD", "CB_BUCKET")

EMBEDDING_DIMENSIONS = 384  # all-MiniLM-L6-v2; must match app/store/base.py
READY_TIMEOUT_SECONDS = 60
POLL_SECONDS = 0.5

# (scope, collection, index name, keys). Each serves one query in
# app/store/couchbase_store.py.
QUERY_INDEXES = [
    ("kb", "chunks", "idx_chunks_source", ["source"]),
    ("customers", "profiles", "idx_profiles_id", ["id"]),
    ("memory", "turns", "idx_turns_customer", ["customer_id", "created_at_ms"]),
    ("memory", "facts", "idx_facts_customer", ["customer_id"]),
    ("cache", "answers", "idx_answers_expires", ["expires_at_ms"]),
]

VECTOR_FIELD = {
    "name": "embedding_unit",
    "type": "vector",
    "dims": EMBEDDING_DIMENSIONS,
    "similarity": "dot_product",
    "index": True,
}
KEYWORD_FIELD = {"type": "text", "analyzer": "keyword", "index": True}  # exact-match filter
NUMBER_FIELD = {"type": "number", "index": True}  # range filter

# (scope, collection, index name, extra filter fields). The index names must
# match the SEARCH_INDEXES in app/store/couchbase_store.py (a test checks this).
SEARCH_INDEXES = [
    ("kb", "chunks", "chunks_vec", {}),
    ("memory", "facts", "facts_vec", {"customer_id": KEYWORD_FIELD}),
    ("cache", "answers", "answers_vec", {"expires_at_ms": NUMBER_FIELD}),
]


class SetupError(Exception):
    """A problem the user can act on. Messages must never contain secrets."""


def load_config():
    """Read connection settings from .env (real environment variables win)."""
    load_dotenv(ENV_FILE)
    missing = [name for name in REQUIRED_VARS if not os.getenv(name)]
    if missing:
        raise SetupError(f"Missing settings in .env: {', '.join(missing)}")
    return {name: os.environ[name] for name in REQUIRED_VARS}


def connect(config):
    auth = PasswordAuthenticator(config["CB_USERNAME"], config["CB_PASSWORD"])
    cluster = Cluster.connect(config["CB_CONNSTR"], ClusterOptions(auth))
    cluster.wait_until_ready(
        timedelta(seconds=READY_TIMEOUT_SECONDS),
        WaitUntilReadyOptions(
            service_types=[ServiceType.KeyValue, ServiceType.Query, ServiceType.Search]
        ),
    )
    return cluster


def search_index_params(scope, collection, filter_fields):
    """The "params" part of a Search index definition, in the shape of the 8.0
    REST example: one type mapping keyed "scope.collection", nothing dynamic."""
    fields = {"embedding_unit": VECTOR_FIELD} | filter_fields
    properties = {
        name: {
            "enabled": True,
            "dynamic": False,
            "fields": [{"name": name} | field],
        }
        for name, field in fields.items()
    }
    return {
        "doc_config": {"mode": "scope.collection.type_field", "type_field": "type"},
        "mapping": {
            "default_mapping": {"enabled": False, "dynamic": False},
            "types": {
                f"{scope}.{collection}": {
                    "enabled": True,
                    "dynamic": False,
                    "properties": properties,
                }
            },
        },
        "store": {"indexType": "scorch", "segmentVersion": 16},
    }


def ensure_query_indexes(bucket):
    for scope, collection, name, keys in QUERY_INDEXES:
        manager = bucket.scope(scope).collection(collection).query_indexes()
        existing = {index.name for index in manager.get_all_indexes()}
        if name in existing:
            print(f"[skip]   query index {name} on {scope}.{collection}")
            continue
        manager.create_index(name, keys, ignore_if_exists=True)
        print(f"[create] query index {name} on {scope}.{collection} ({', '.join(keys)})")


def ensure_search_indexes(bucket, bucket_name):
    for scope, collection, name, filter_fields in SEARCH_INDEXES:
        manager = bucket.scope(scope).search_indexes()
        try:
            manager.get_index(name)
            print(f"[skip]   search index {name} on {scope}.{collection}")
            continue
        except SearchIndexNotFoundException:
            pass
        params = search_index_params(scope, collection, filter_fields)
        manager.upsert_index(SearchIndex(name=name, source_name=bucket_name, params=params))
        print(f"[create] search index {name} on {scope}.{collection}")


def wait_for_search_indexes(bucket):
    """A new Search index refuses requests for a moment while it starts up."""
    for scope, _, name, _ in SEARCH_INDEXES:
        manager = bucket.scope(scope).search_indexes()
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while True:
            try:
                manager.get_indexed_documents_count(name)
                break
            except CouchbaseException:
                if time.monotonic() >= deadline:
                    raise SetupError(f"Search index {name} did not become ready in time")
                time.sleep(POLL_SECONDS)
    print(f"[ok]     {len(QUERY_INDEXES)} query indexes and {len(SEARCH_INDEXES)} search indexes ready")


def main():
    try:
        config = load_config()
        bucket_name = config["CB_BUCKET"]
        print(f"Creating indexes in bucket {bucket_name}...")
        cluster = connect(config)
        try:
            bucket = cluster.bucket(bucket_name)
            ensure_query_indexes(bucket)
            ensure_search_indexes(bucket, bucket_name)
            wait_for_search_indexes(bucket)
        finally:
            cluster.close()
    except SetupError as error:
        print(f"[error]  {error}", file=sys.stderr)
        return 1
    except AuthenticationException:
        print("[error]  Login refused. Check CB_USERNAME and CB_PASSWORD.", file=sys.stderr)
        return 1
    except CouchbaseException as error:
        # Type name only: full SDK errors carry connection details.
        print(
            f"[error]  Couchbase reported {type(error).__name__}. "
            "Did setup_couchbase.py run for this bucket?",
            file=sys.stderr,
        )
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
