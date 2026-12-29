"""A Store backed by Couchbase Server 8.0.

Layout: bucket (CB_BUCKET) with kb.chunks, customers.profiles, memory.turns,
memory.facts and cache.answers. Indexes come from docker/create_indexes.py.

How it works:
- Plain reads and writes by id use the key-value API.
- Lists and deletes use SQL++ with REQUEST_PLUS, so they see every earlier write.
- Similarity searches use Search vector indexes. Each indexes a unit-length
  copy of the embedding ("embedding_unit") with dot_product similarity, which
  ranks the same as cosine. The returned score is then recomputed as exact
  cosine from the stored original embedding.
- Search indexes update a moment after a write. To see its own writes, the
  store keeps the mutation tokens of every write per collection and passes
  them as consistent_with. The server only honours them when the search uses
  the fully qualified index name (bucket.scope.index), so searches go through
  cluster.search(). See docs/build-log.md, 2026-12-22.
- Deletes remove documents one key at a time, because a SQL++ DELETE returns
  no mutation tokens.

Docs used:
- Python SDK SQL++ queries (named parameters, REQUEST_PLUS):
  https://docs.couchbase.com/python-sdk/current/howtos/n1ql-queries-with-sdk.html
- Python SDK vector search (VectorQuery, VectorSearch, SearchRequest):
  https://docs.couchbase.com/python-sdk/current/howtos/vector-searching-with-sdk.html
- Search consistency vectors (ctl.consistency):
  https://docs.couchbase.com/server/8.0/search/search-request-params.html
- Document expiration (8.0):
  https://docs.couchbase.com/server/8.0/learn/data/expiration.html
- Signatures were checked in the installed couchbase 4.7.0 package.
"""

import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from couchbase.auth import PasswordAuthenticator
from couchbase.cluster import Cluster
from couchbase.diagnostics import ServiceType
from couchbase.exceptions import DocumentNotFoundException
from couchbase.mutation_state import MutationState
from couchbase.n1ql import QueryScanConsistency
from couchbase.options import (
    ClusterOptions,
    QueryOptions,
    SearchOptions,
    WaitUntilReadyOptions,
)
from couchbase.search import NumericRangeQuery, SearchQuery, SearchRequest, TermQuery
from couchbase.vector_search import VectorQuery, VectorSearch

from app.store.base import (
    CachedAnswer,
    Chunk,
    Citation,
    Customer,
    Fact,
    Match,
    Store,
    Turn,
    check_embedding,
    check_limit,
)
from app.store.vectors import cosine_similarity, unit_vector

READY_TIMEOUT = timedelta(seconds=30)

# collection key -> (scope, collection)
COLLECTIONS = {
    "chunks": ("kb", "chunks"),
    "profiles": ("customers", "profiles"),
    "turns": ("memory", "turns"),
    "facts": ("memory", "facts"),
    "answers": ("cache", "answers"),
}

# collection key -> Search index name; must match docker/create_indexes.py.
SEARCH_INDEXES = {"chunks": "chunks_vec", "facts": "facts_vec", "answers": "answers_vec"}

# find_answer looks at a few candidates, so that one which expires between the
# search and the check below cannot hide a valid answer behind it.
ANSWER_CANDIDATES = 5

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class CouchbaseSettings:
    connstr: str
    username: str
    password: str = field(repr=False)
    bucket: str

    @classmethod
    def from_env(
        cls,
        bucket_variable: str = "CB_BUCKET",
        environ: Mapping[str, str | None] = os.environ,
    ) -> "CouchbaseSettings":
        """Read settings from environment variables (load .env first), or
        from another mapping of the same names.

        Raises KeyError naming the first missing variable, never a value.
        """
        names = ("CB_CONNSTR", "CB_USERNAME", "CB_PASSWORD", bucket_variable)
        values = [environ.get(name) for name in names]
        for name, value in zip(names, values):
            if not value:
                raise KeyError(f"Missing setting {name}")
        return cls(*values)


def to_ms(moment: datetime) -> int:
    """Whole milliseconds since 1970, rounded down. Exact integer maths."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def to_datetime(text: str) -> datetime:
    return datetime.fromisoformat(text)


class CouchbaseStore(Store):
    def __init__(
        self,
        settings: CouchbaseSettings,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._now = now  # replaceable so tests can move time forward
        self._bucket_name = settings.bucket
        self._cluster = Cluster.connect(
            settings.connstr,
            ClusterOptions(PasswordAuthenticator(settings.username, settings.password)),
        )
        try:
            self._cluster.wait_until_ready(
                READY_TIMEOUT,
                WaitUntilReadyOptions(
                    service_types=[ServiceType.KeyValue, ServiceType.Query, ServiceType.Search]
                ),
            )
        except Exception:
            self._cluster.close()
            raise
        bucket = self._cluster.bucket(settings.bucket)
        self._scopes = {key: bucket.scope(scope) for key, (scope, _) in COLLECTIONS.items()}
        self._collections = {
            key: bucket.scope(scope).collection(name)
            for key, (scope, name) in COLLECTIONS.items()
        }
        # Tokens of this store's writes, per collection. Kept apart so a search
        # only waits for writes to the collection its index covers.
        self._written: dict[str, MutationState] = {}

    # --- Helpers ---

    def _save(self, key: str, doc_id: str, doc: dict[str, Any], **options: Any) -> None:
        result = self._collections[key].upsert(doc_id, doc, **options)
        self._written.setdefault(key, MutationState()).add_results(result)

    def _remove(self, key: str, doc_ids: list[str]) -> None:
        for doc_id in doc_ids:
            try:
                result = self._collections[key].remove(doc_id)
            except DocumentNotFoundException:
                continue  # already gone, perhaps expired
            self._written.setdefault(key, MutationState()).add_results(result)

    def _get(self, key: str, doc_id: str) -> dict[str, Any] | None:
        try:
            return self._collections[key].get(doc_id).content_as[dict]
        except DocumentNotFoundException:
            return None

    def _query(self, key: str, statement: str, **params: Any) -> list[Any]:
        """Run SQL++ in the collection's scope, after every earlier write."""
        result = self._scopes[key].query(
            statement,
            QueryOptions(
                named_parameters=params,
                scan_consistency=QueryScanConsistency.REQUEST_PLUS,
            ),
        )
        return list(result.rows())

    def _vector_search(
        self,
        key: str,
        embedding: list[float],
        k: int,
        prefilter: SearchQuery | None = None,
    ) -> list[dict[str, Any]]:
        """Return up to k documents whose embedding is closest, as stored."""
        check_embedding(embedding)
        query = VectorQuery.create(
            "embedding_unit", unit_vector(embedding), num_candidates=k, prefilter=prefilter
        )
        request = SearchRequest.create(VectorSearch.from_vector_query(query))
        options = SearchOptions(limit=k)
        if key in self._written:
            options = SearchOptions(limit=k, consistent_with=self._written[key])
        scope, _ = COLLECTIONS[key]
        index = f"{self._bucket_name}.{scope}.{SEARCH_INDEXES[key]}"
        ids = [row.id for row in self._cluster.search(index, request, options).rows()]
        # The index can still list a document another process just deleted.
        return [doc for doc in (self._get(key, doc_id) for doc_id in ids) if doc is not None]

    @staticmethod
    def _rank[T: (Chunk, Fact, CachedAnswer)](
        items: list[T], embedding: list[float], limit: int
    ) -> list[Match[T]]:
        """Exact cosine scores, best first: the index's scores are approximate."""
        matches = [Match(item, cosine_similarity(item.embedding, embedding)) for item in items]
        matches.sort(key=lambda match: match.score, reverse=True)
        return matches[:limit]

    # --- Policy documents ---

    def replace_chunks(self, source: str, chunks: list[Chunk]) -> None:
        if any(chunk.source != source for chunk in chunks):
            raise ValueError(f"Every chunk must have source {source!r}")
        for chunk in chunks:
            self._save("chunks", chunk.id, {
                "id": chunk.id,
                "source": chunk.source,
                "section": chunk.section,
                "text": chunk.text,
                "embedding": chunk.embedding,
                "embedding_unit": unit_vector(chunk.embedding),
            })
        kept = {chunk.id for chunk in chunks}
        old = self._query(
            "chunks",
            "SELECT RAW META(c).id FROM chunks AS c WHERE c.source = $source",
            source=source,
        )
        self._remove("chunks", [doc_id for doc_id in old if doc_id not in kept])

    def search_chunks(self, embedding: list[float], limit: int) -> list[Match[Chunk]]:
        check_limit(limit)
        docs = self._vector_search("chunks", embedding, limit)
        chunks = [
            Chunk(d["id"], d["source"], d["section"], d["text"], d["embedding"]) for d in docs
        ]
        return self._rank(chunks, embedding, limit)

    # --- Customers ---

    def save_customer(self, customer: Customer) -> None:
        self._save("profiles", customer.id, {
            "id": customer.id,
            "name": customer.name,
            "products": customer.products,
        })

    @staticmethod
    def _customer(doc: dict[str, Any]) -> Customer:
        return Customer(doc["id"], doc["name"], doc["products"])

    def get_customer(self, customer_id: str) -> Customer | None:
        doc = self._get("profiles", customer_id)
        return self._customer(doc) if doc else None

    def list_customers(self) -> list[Customer]:
        docs = self._query(
            "profiles",
            "SELECT RAW p FROM profiles AS p WHERE p.id IS NOT MISSING ORDER BY p.id",
        )
        return [self._customer(doc) for doc in docs]

    # --- Memory ---

    def add_turn(self, turn: Turn) -> None:
        self._save("turns", turn.id, {
            "id": turn.id,
            "customer_id": turn.customer_id,
            "role": turn.role,
            "text": turn.text,
            "created_at": turn.created_at.isoformat(),
            "created_at_ms": to_ms(turn.created_at),
        })

    def recent_turns(self, customer_id: str, limit: int) -> list[Turn]:
        check_limit(limit)
        docs = self._query(
            "turns",
            "SELECT RAW t FROM turns AS t WHERE t.customer_id = $customer_id "
            "ORDER BY t.created_at_ms DESC LIMIT $limit",
            customer_id=customer_id,
            limit=limit,
        )
        return [
            Turn(d["id"], d["customer_id"], d["role"], d["text"], to_datetime(d["created_at"]))
            for d in reversed(docs)
        ]

    def save_fact(self, fact: Fact) -> None:
        self._save("facts", fact.id, {
            "id": fact.id,
            "customer_id": fact.customer_id,
            "text": fact.text,
            "source_quote": fact.source_quote,
            "embedding": fact.embedding,
            "embedding_unit": unit_vector(fact.embedding),
            "created_at": fact.created_at.isoformat(),
        })

    def search_facts(
        self, customer_id: str, embedding: list[float], limit: int
    ) -> list[Match[Fact]]:
        check_limit(limit)
        # The filter runs inside the search, before the nearest are chosen.
        only_this_customer = TermQuery(customer_id, field="customer_id")
        docs = self._vector_search("facts", embedding, limit, prefilter=only_this_customer)
        facts = [
            Fact(
                d["id"], d["customer_id"], d["text"], d["source_quote"],
                d["embedding"], to_datetime(d["created_at"]),
            )
            for d in docs
            if d["customer_id"] == customer_id  # belt and braces
        ]
        return self._rank(facts, embedding, limit)

    def delete_memory(self, customer_id: str) -> None:
        for key, alias in (("turns", "t"), ("facts", "f")):
            ids = self._query(
                key,
                f"SELECT RAW META({alias}).id FROM {key} AS {alias} "
                f"WHERE {alias}.customer_id = $customer_id",
                customer_id=customer_id,
            )
            self._remove(key, ids)

    # --- Semantic cache ---

    def save_answer(self, answer: CachedAnswer) -> None:
        # Document expiry only tidies up; find_answer checks expires_at itself.
        # It counts from the server's real clock, so use real time here, not
        # self._now. The SDK drops fractions of a second and treats 0 as
        # "never expire", so round up and keep at least 1 second.
        remaining = (answer.expires_at - datetime.now(UTC)).total_seconds()
        expiry = timedelta(seconds=max(1, math.ceil(remaining)))
        self._save("answers", answer.id, {
            "id": answer.id,
            "question": answer.question,
            "answer": answer.answer,
            "citations": [{"source": c.source, "section": c.section} for c in answer.citations],
            "embedding": answer.embedding,
            "embedding_unit": unit_vector(answer.embedding),
            "created_at": answer.created_at.isoformat(),
            "expires_at": answer.expires_at.isoformat(),
            "expires_at_ms": to_ms(answer.expires_at),
        }, expiry=expiry)

    def find_answer(
        self, embedding: list[float], min_similarity: float
    ) -> Match[CachedAnswer] | None:
        now = self._now()
        # 1. Inside the search: skip answers that expired before this
        #    millisecond, so an expired answer can't take a valid one's place.
        not_expired = NumericRangeQuery(min=to_ms(now), inclusive_min=True, field="expires_at_ms")
        docs = self._vector_search("answers", embedding, ANSWER_CANDIDATES, prefilter=not_expired)
        # 2. Exact check on every candidate, which also covers the rest of
        #    that millisecond. Expiry is never left to the database alone.
        answers = [
            CachedAnswer(
                d["id"],
                d["question"],
                d["answer"],
                [Citation(c["source"], c["section"]) for c in d["citations"]],
                d["embedding"],
                to_datetime(d["created_at"]),
                to_datetime(d["expires_at"]),
            )
            for d in docs
        ]
        valid = [a for a in answers if a.expires_at > now]
        best = self._rank(valid, embedding, limit=1)
        return best[0] if best and best[0].score >= min_similarity else None

    def clear_answers(self) -> None:
        ids = self._query(
            "answers",
            "SELECT RAW META(a).id FROM answers AS a WHERE a.expires_at_ms IS NOT MISSING",
        )
        self._remove("answers", ids)

    # --- Tests only ---

    def delete_everything_for_tests(self) -> None:
        """Empty every collection. Refuses unless the bucket name ends in _test."""
        if not self._bucket_name.endswith("_test"):
            raise RuntimeError(
                f"Refusing to empty bucket {self._bucket_name!r}: only *_test buckets"
            )
        where = {
            "chunks": "source", "profiles": "id", "turns": "customer_id",
            "facts": "customer_id", "answers": "expires_at_ms",
        }
        for key, field_name in where.items():
            _, name = COLLECTIONS[key]
            ids = self._query(
                key, f"SELECT RAW META(d).id FROM {name} AS d WHERE d.{field_name} IS NOT MISSING"
            )
            self._remove(key, ids)

    # --- Connection ---

    def close(self) -> None:
        self._cluster.close()
