"""The storage interface: everything the app can ask a database to do.

App code depends only on this file. Each backend (in-memory, Couchbase, later
Postgres) implements Store, and all of them must pass tests/test_store.py.

Rules shared by every backend:
- Embeddings are created by the caller. The store only receives the numbers.
- Scores are cosine similarity: higher is closer, 1.0 is the same direction.
- Saving an item whose id already exists replaces it.
- Datetimes must include a timezone.
- Searches see this store's own earlier writes; writes made elsewhere may take
  a moment to appear.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

EMBEDDING_DIMENSIONS = 384  # all-MiniLM-L6-v2


def check_embedding(embedding: list[float]) -> None:
    if len(embedding) != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"Embedding has {len(embedding)} dimensions, expected {EMBEDDING_DIMENSIONS}"
        )


def check_limit(limit: int) -> None:
    if limit < 1:
        raise ValueError("limit must be at least 1")


def check_timezone(moment: datetime) -> None:
    if moment.utcoffset() is None:
        raise ValueError("Datetime must include a timezone")


@dataclass(frozen=True)
class Chunk:
    """One section, or part of one, from a policy document."""

    id: str
    source: str  # file name, e.g. "overdraft.md"
    section: str
    text: str
    embedding: list[float]

    def __post_init__(self) -> None:
        check_embedding(self.embedding)


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    products: list[dict[str, Any]]


@dataclass(frozen=True)
class Turn:
    """One message in a customer's conversation."""

    id: str
    customer_id: str
    role: Literal["user", "assistant"]
    text: str
    created_at: datetime

    def __post_init__(self) -> None:
        check_timezone(self.created_at)


@dataclass(frozen=True)
class Fact:
    """Something worth remembering about one customer."""

    id: str
    customer_id: str
    text: str
    source_quote: str  # the customer's own words that the fact came from
    embedding: list[float]  # of the text
    created_at: datetime

    def __post_init__(self) -> None:
        check_embedding(self.embedding)
        check_timezone(self.created_at)


@dataclass(frozen=True)
class Citation:
    source: str
    section: str


@dataclass(frozen=True)
class CachedAnswer:
    """A reusable answer to a general policy question.

    Deliberately has no customer field: personal answers must never be cached.
    """

    id: str
    question: str
    answer: str
    citations: list[Citation]
    embedding: list[float]  # of the question
    created_at: datetime
    expires_at: datetime  # from this moment on, the answer must not be returned

    def __post_init__(self) -> None:
        check_embedding(self.embedding)
        check_timezone(self.created_at)
        check_timezone(self.expires_at)


@dataclass(frozen=True)
class Match[T]:
    """A search result and its cosine similarity to the query."""

    item: T
    score: float


class Store(ABC):
    # --- Policy documents ---

    @abstractmethod
    def replace_chunks(self, source: str, chunks: list[Chunk]) -> None:
        """Save a document's chunks and remove any older ones it had.

        An empty list removes the document. Raises ValueError if a chunk
        belongs to a different source. Does not clear the answer cache; call
        clear_answers() after reloading policies.
        """

    @abstractmethod
    def search_chunks(self, embedding: list[float], limit: int) -> list[Match[Chunk]]:
        """Return the closest chunks, best match first."""

    # --- Customers ---

    @abstractmethod
    def save_customer(self, customer: Customer) -> None:
        """Add or update a profile."""

    @abstractmethod
    def get_customer(self, customer_id: str) -> Customer | None:
        """Return one profile, or None if there is no such customer."""

    @abstractmethod
    def list_customers(self) -> list[Customer]:
        """Return every profile, ordered by id."""

    # --- Memory: always for exactly one customer ---

    @abstractmethod
    def add_turn(self, turn: Turn) -> None:
        """Save one conversation message."""

    @abstractmethod
    def recent_turns(self, customer_id: str, limit: int) -> list[Turn]:
        """Return the customer's latest messages, oldest first."""

    @abstractmethod
    def save_fact(self, fact: Fact) -> None:
        """Save one fact about a customer."""

    @abstractmethod
    def search_facts(
        self, customer_id: str, embedding: list[float], limit: int
    ) -> list[Match[Fact]]:
        """Return this customer's closest facts, best match first."""

    @abstractmethod
    def delete_memory(self, customer_id: str) -> None:
        """Erase the customer's turns and facts. Keeps their profile."""

    # --- Semantic cache: general policy answers only ---

    @abstractmethod
    def save_answer(self, answer: CachedAnswer) -> None:
        """Cache an answer until its expires_at.

        The caller must first confirm that the answer used no customer data.
        The store cannot tell.
        """

    @abstractmethod
    def find_answer(
        self, embedding: list[float], min_similarity: float
    ) -> Match[CachedAnswer] | None:
        """Return the closest unexpired answer scoring at least min_similarity.

        Must never return an expired answer, even if the database has not
        deleted it yet. An expired answer must not hide a valid one either.
        """

    @abstractmethod
    def clear_answers(self) -> None:
        """Empty the cache."""

    # --- Connection ---

    @abstractmethod
    def close(self) -> None:
        """Release any connections."""
