"""Tests for app/ingest.py. No model and no database: a fake embedder and the
in-memory store stand in for them."""

import hashlib
import json
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.ingest import (
    DATA_DIR,
    MAX_WORDS,
    chunk_document,
    ingest,
    parse_sections,
    read_documents,
    split_text,
    word_count,
)
from app.store.base import EMBEDDING_DIMENSIONS, CachedAnswer, Citation
from app.store.in_memory_store import InMemoryStore

DOC = """> Fictional sample data for a demo.

# Overdraft

## Overdraft Fees

The fee is $28 per item.

## Grace Period

Bring the account back to $0 by 11 p.m.

Second paragraph.
"""


class FakeEmbedder:
    """Same text, same vector; different text, (almost surely) a different one."""

    def __init__(self):
        self.calls = 0

    def embed(self, texts):
        self.calls += 1
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            vectors.append([b / 255 + 0.01 for b in digest] * 12)  # 32 * 12 = 384
        return vectors


def words(n, sentence_every=None):
    out = []
    for i in range(n):
        word = f"w{i}"
        if sentence_every and (i + 1) % sentence_every == 0:
            word += "."
        out.append(word)
    return " ".join(out)


# --- Parsing ---


def test_sections_keep_heading_and_title_and_skip_notice():
    sections = parse_sections(DOC)
    assert [s.heading for s in sections] == ["Overdraft Fees", "Grace Period"]
    assert {s.title for s in sections} == {"Overdraft"}
    assert sections[1].body == "Bring the account back to $0 by 11 p.m.\n\nSecond paragraph."
    assert all("Fictional" not in s.body and "# Overdraft" not in s.body for s in sections)


def test_text_before_the_first_section_is_kept_under_the_title():
    sections = parse_sections("# Wires\n\nIntro text.\n\n## Fees\n\nTen dollars.")
    assert [(s.heading, s.body) for s in sections] == [("Wires", "Intro text."), ("Fees", "Ten dollars.")]


def test_chunks_carry_source_section_and_stable_ids():
    chunks = chunk_document("overdraft.md", DOC)
    assert [(c.id, c.source, c.section) for c in chunks] == [
        ("overdraft.md#overdraft-fees", "overdraft.md", "Overdraft Fees"),
        ("overdraft.md#grace-period", "overdraft.md", "Grace Period"),
    ]
    assert chunk_document("overdraft.md", DOC) == chunks


def test_embedded_text_starts_with_title_and_heading_but_stored_text_does_not():
    chunk = chunk_document("overdraft.md", DOC)[0]
    assert chunk.embed_text == "Overdraft — Overdraft Fees\n\nThe fee is $28 per item."
    assert chunk.text == "The fee is $28 per item."


def test_two_sections_with_the_same_heading_are_rejected():
    with pytest.raises(ValueError):
        chunk_document("x.md", "# X\n\n## Fees\n\na\n\n## Fees\n\nb")


# --- Size cap ---


def test_short_text_is_one_part():
    assert split_text("one two three", max_words=5) == ["one two three"]


def test_long_text_splits_at_paragraphs_first():
    text = "\n\n".join([words(4), words(4), words(4)])
    parts = split_text(text, max_words=8)
    assert parts == ["\n\n".join([words(4), words(4)]), words(4)]


def test_long_paragraph_splits_at_sentence_ends():
    text = words(12, sentence_every=4)  # three 4-word sentences, no paragraph break
    parts = split_text(text, max_words=6)
    assert all(word_count(p) <= 6 for p in parts)
    assert all(p.endswith(".") for p in parts)


def test_one_huge_sentence_still_splits_between_words():
    parts = split_text(words(25), max_words=10)
    assert [word_count(p) for p in parts] == [10, 10, 5]


@pytest.mark.parametrize("max_words", [1, 3, 7, 50])
def test_splitting_loses_and_reorders_no_words(max_words):
    text = "\n\n".join([words(30, sentence_every=7), "short one.", words(9)])
    parts = split_text(text, max_words=max_words)
    assert all(word_count(p) <= max_words for p in parts)
    assert " ".join(parts).split() == text.split()


def test_split_section_parts_keep_the_heading_and_get_numbered_ids():
    doc = f"# Big\n\n## Long Section\n\n{words(25)}"
    chunks = chunk_document("big.md", doc, max_words=10)
    assert [c.id for c in chunks] == ["big.md#long-section", "big.md#long-section-2", "big.md#long-section-3"]
    assert {c.section for c in chunks} == {"Long Section"}


# --- The real data ---


def test_every_real_section_becomes_a_chunk_with_a_unique_id():
    documents = read_documents(DATA_DIR)
    assert "faq.md" in documents and "overdraft.md" in documents
    all_chunks = [c for source, text in documents.items() for c in chunk_document(source, text)]
    for source, text in documents.items():
        headings = re.findall(r"^## (.+)$", text, flags=re.MULTILINE)
        assert headings == list(dict.fromkeys(c.section for c in all_chunks if c.source == source))
    ids = [c.id for c in all_chunks]
    assert len(ids) == len(set(ids))
    assert all(word_count(c.text) <= MAX_WORDS for c in all_chunks)


def test_faq_chunks_keep_their_source_line():
    faq = chunk_document("faq.md", read_documents(DATA_DIR)["faq.md"])
    assert all("Source:" in c.text for c in faq)


# --- Ingest, end to end with the in-memory store ---


def test_ingest_loads_chunks_and_customers_and_clears_the_cache():
    store = InMemoryStore()
    now = datetime.now(UTC)
    store.save_answer(CachedAnswer(
        "old", "Q?", "A.", [Citation("overdraft.md", "Fees")],
        [1.0] * EMBEDDING_DIMENSIONS, now, now + timedelta(hours=1),
    ))
    summary = ingest(store, FakeEmbedder())

    assert summary.customers == len(json.loads((DATA_DIR / "customers.json").read_text())["customers"])
    assert store.get_customer("cust-001").name == "Maria Alvarez"
    total = sum(summary.chunks_per_source.values())
    assert len(store.search_chunks([1.0] * EMBEDDING_DIMENSIONS, limit=1000)) == total
    assert store.find_answer([1.0] * EMBEDDING_DIMENSIONS, min_similarity=0.0) is None


def test_running_ingest_twice_gives_the_same_chunks():
    store = InMemoryStore()
    query = [1.0] * EMBEDDING_DIMENSIONS
    ingest(store, FakeEmbedder())
    first = store.search_chunks(query, limit=1000)
    ingest(store, FakeEmbedder())
    assert store.search_chunks(query, limit=1000) == first


def test_a_removed_section_disappears_on_the_next_run(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    store = InMemoryStore()
    query = [1.0] * EMBEDDING_DIMENSIONS
    ingest(store, FakeEmbedder(), data)
    assert any(m.item.section == "Grace Period" for m in store.search_chunks(query, limit=1000))

    policy = data / "policies" / "overdraft.md"
    policy.write_text(re.sub(r"## Grace Period\n.*?(?=\n## )", "", policy.read_text(), flags=re.S))
    ingest(store, FakeEmbedder(), data)
    assert not any(m.item.section == "Grace Period" for m in store.search_chunks(query, limit=1000))


def test_nothing_is_written_if_embedding_fails():
    class BrokenEmbedder:
        def embed(self, texts):
            raise RuntimeError("model failed to load")

    store = InMemoryStore()
    with pytest.raises(RuntimeError):
        ingest(store, BrokenEmbedder())
    assert store.list_customers() == []


def test_a_bad_customers_file_stops_ingest_before_any_write(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(DATA_DIR, data)
    (data / "customers.json").write_text("{not json")
    store = InMemoryStore()
    with pytest.raises(ValueError):
        ingest(store, FakeEmbedder(), data)
    assert store.search_chunks([1.0] * EMBEDDING_DIMENSIONS, limit=10) == []
