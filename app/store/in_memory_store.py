"""A Store that keeps everything in Python dictionaries.

For tests and experiments: data disappears when the program ends, and searches
compare against every item instead of using an index.
"""

import math
from collections.abc import Callable, Iterable
from copy import deepcopy
from datetime import UTC, datetime

from app.store.base import (
    CachedAnswer,
    Chunk,
    Customer,
    Fact,
    Match,
    Store,
    Turn,
    check_embedding,
    check_limit,
)


def cosine_similarity(a: list[float], b: list[float]) -> float:
    lengths = math.hypot(*a) * math.hypot(*b)
    return math.sumprod(a, b) / lengths if lengths else 0.0


def rank[T: (Chunk, Fact, CachedAnswer)](
    items: Iterable[T], embedding: list[float], limit: int
) -> list[Match[T]]:
    check_embedding(embedding)
    check_limit(limit)
    matches = [Match(item, cosine_similarity(item.embedding, embedding)) for item in items]
    matches.sort(key=lambda match: match.score, reverse=True)
    return deepcopy(matches[:limit])


class InMemoryStore(Store):
    """Copies items on the way in and out, as a real database would."""

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now  # replaceable so tests can move time forward
        self._chunks: dict[str, Chunk] = {}
        self._customers: dict[str, Customer] = {}
        self._turns: dict[str, Turn] = {}
        self._facts: dict[str, Fact] = {}
        self._answers: dict[str, CachedAnswer] = {}

    def replace_chunks(self, source: str, chunks: list[Chunk]) -> None:
        if any(chunk.source != source for chunk in chunks):
            raise ValueError(f"Every chunk must have source {source!r}")
        kept = {id: chunk for id, chunk in self._chunks.items() if chunk.source != source}
        self._chunks = kept | {chunk.id: deepcopy(chunk) for chunk in chunks}

    def search_chunks(self, embedding: list[float], limit: int) -> list[Match[Chunk]]:
        return rank(self._chunks.values(), embedding, limit)

    def save_customer(self, customer: Customer) -> None:
        self._customers[customer.id] = deepcopy(customer)

    def get_customer(self, customer_id: str) -> Customer | None:
        return deepcopy(self._customers.get(customer_id))

    def list_customers(self) -> list[Customer]:
        return deepcopy(sorted(self._customers.values(), key=lambda c: c.id))

    def add_turn(self, turn: Turn) -> None:
        self._turns[turn.id] = deepcopy(turn)

    def recent_turns(self, customer_id: str, limit: int) -> list[Turn]:
        check_limit(limit)
        turns = [t for t in self._turns.values() if t.customer_id == customer_id]
        turns.sort(key=lambda t: t.created_at)
        return deepcopy(turns[-limit:])

    def save_fact(self, fact: Fact) -> None:
        self._facts[fact.id] = deepcopy(fact)

    def search_facts(
        self, customer_id: str, embedding: list[float], limit: int
    ) -> list[Match[Fact]]:
        facts = (f for f in self._facts.values() if f.customer_id == customer_id)
        return rank(facts, embedding, limit)

    def delete_memory(self, customer_id: str) -> None:
        self._turns = {i: t for i, t in self._turns.items() if t.customer_id != customer_id}
        self._facts = {i: f for i, f in self._facts.items() if f.customer_id != customer_id}

    def save_answer(self, answer: CachedAnswer) -> None:
        self._answers[answer.id] = deepcopy(answer)

    def find_answer(
        self, embedding: list[float], min_similarity: float
    ) -> Match[CachedAnswer] | None:
        # Drop expired answers before ranking, so one can't hide a valid match.
        now = self._now()
        self._answers = {i: a for i, a in self._answers.items() if a.expires_at > now}
        best = rank(self._answers.values(), embedding, limit=1)
        return best[0] if best and best[0].score >= min_similarity else None

    def clear_answers(self) -> None:
        self._answers.clear()

    def close(self) -> None:
        pass
