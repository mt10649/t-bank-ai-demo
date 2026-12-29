"""Load the policy documents, FAQ and customers into the store.

    python -m app.ingest

Safe to run repeatedly:
- Chunk ids are stable, so a re-run overwrites the same chunks.
- replace_chunks() drops a file's chunks that no longer exist.
- Customers are overwritten by id.
- The answer cache is always cleared at the end, because cached answers may
  quote policies that have just changed.

Known gap: chunks of a policy file that was deleted entirely, and customers
removed from customers.json, stay in the store. The Store interface can't
list what it holds. See docs/build-log.md.

Table rows are stored as sentences, one per value, so that each one says which
row and column it came from. The policy files keep the original tables.

Everything is read, chunked and embedded before the first write, so a bad
file or a model problem leaves the store untouched.
"""

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.store.base import Chunk, Customer, Store

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# all-MiniLM-L6-v2 reads at most 256 word pieces and cuts off the rest
# (max_seq_length in the model's sentence_bert_config.json). 150 words, plus
# the title and heading added for embedding, stays well under that.
MAX_WORDS = 150


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class Section:
    title: str  # the document's "# " heading
    heading: str  # the "## " heading
    body: str


@dataclass(frozen=True)
class DraftChunk:
    """A chunk before it has an embedding."""

    id: str
    source: str
    section: str
    text: str  # stored: the section body, or part of it, with tables as sentences
    embed_text: str  # what gets embedded: title and heading, then the text


# --- Chunking ---


def parse_sections(text: str) -> list[Section]:
    """Split a Markdown document into its "## " sections.

    The opening "> " notice and the "# " title aren't section text. Any other
    text before the first "## " becomes a section headed by the title.
    """
    title = ""
    heading: str | None = None
    lines: list[str] = []
    sections: list[Section] = []

    def finish() -> None:
        body = "\n".join(lines).strip()
        if body:
            sections.append(Section(title, heading or title, body))
        lines.clear()

    for line in text.splitlines():
        if line.startswith("## "):
            finish()
            heading = line[3:].strip()
        elif line.startswith("# ") and not title and heading is None:
            title = line[2:].strip()
        elif line.startswith(">") and heading is None:
            continue  # the fictional-data notice
        else:
            lines.append(line)
    finish()
    return sections


def word_count(text: str) -> int:
    return len(text.split())


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def _words(text: str) -> list[str]:
    return text.split()


# Finer and finer ways to cut text, each with the separator that rejoins it.
SPLITTERS: list[tuple[Callable[[str], list[str]], str]] = [
    (_paragraphs, "\n\n"),
    (_sentences, " "),
    (_words, " "),
]


def split_text(text: str, max_words: int = MAX_WORDS, level: int = 0) -> list[str]:
    """Cut text into parts of at most max_words words, losing no words.

    Cuts at paragraph breaks first, then sentence ends, then between words,
    and packs neighbouring pieces back together while they fit.
    """
    if max_words < 1:
        raise ValueError("max_words must be at least 1")
    text = text.strip()
    if word_count(text) <= max_words:
        return [text]
    split, joiner = SPLITTERS[level]
    pieces: list[str] = []
    for piece in split(text):
        if word_count(piece) > max_words:
            pieces.extend(split_text(piece, max_words, level + 1))
        else:
            pieces.append(piece)
    parts: list[str] = []
    current: list[str] = []
    for piece in pieces:
        if current and word_count(joiner.join([*current, piece])) > max_words:
            parts.append(joiner.join(current))
            current = []
        current.append(piece)
    parts.append(joiner.join(current))
    return parts


# How to write each kind of table as sentences, looked up by its column headings.
# One sentence per value: a quote can then never hold a price and its neighbour
# from another column. A value that depends on a condition, such as a daily
# balance, must include it.
TABLE_SENTENCES: dict[tuple[str, ...], list[str]] = {
    ("Term", "APY"): ["A new CD with a term of {Term} pays {APY} APY."],
    ("Original term", "Penalty"): [
        "The early withdrawal penalty for a CD with an original term of {Original term} is {Penalty}.",
    ],
    ("Account", "Daily balance", "APY"): ["{Account} pays {APY} APY (daily balance: {Daily balance})."],
    ("Account", "Monthly fee"): ["The monthly fee for {Account} is {Monthly fee}."],
    ("Service", "Basic Checking", "Plus Checking"): [
        "{Service} with Basic Checking: {Basic Checking}.",
        "{Service} with Plus Checking: {Plus Checking}.",
    ],
    ("Wire type", "Online", "At a branch"): [
        "{Wire type} wire, sent online: {Online}.",
        "{Wire type} wire, sent at a branch: {At a branch}.",
    ],
    ("Wire type", "Cutoff (Eastern Time)"): [
        "{Wire type} wire cutoff: {Cutoff (Eastern Time)} Eastern Time.",
    ],
    ("Loan", "Starting interest rate"): [
        "Mortgage loan, {Loan}: the starting interest rate is {Starting interest rate}.",
    ],
    ("Property", "Minimum down payment"): [
        "{Property}: the minimum down payment is {Minimum down payment}.",
    ],
}


def _cells(line: str) -> tuple[str, ...]:
    return tuple(cell.strip() for cell in line.strip().strip("|").split("|"))


def table_sentences(lines: list[str]) -> list[str]:
    """One Markdown table as sentences. Raises ValueError if we have no wording
    for its headings, or if a row doesn't fit them."""
    headings, *rest = [_cells(line) for line in lines]
    templates = TABLE_SENTENCES.get(headings)
    if templates is None:
        raise ValueError(f"No sentences in TABLE_SENTENCES for a table with headings {headings}")
    if not rest or any(set(cell) - set("-:") for cell in rest[0]):
        raise ValueError(f"The table with headings {headings} has no |---| line")
    sentences = []
    for row in rest[1:]:
        if len(row) != len(headings) or not all(row):
            raise ValueError(f"Row {row} doesn't fit the headings {headings}")
        values = dict(zip(headings, row))
        sentences.extend(template.format_map(values) for template in templates)
    return sentences


def tables_to_sentences(text: str) -> str:
    """The same text with every Markdown table written as sentences, one a line."""
    out: list[str] = []
    table: list[str] = []
    for line in [*text.split("\n"), ""]:  # the extra line ends a final table
        if line.startswith("|"):
            table.append(line)
            continue
        if table:
            out.extend(table_sentences(table))
            table = []
        out.append(line)
    return "\n".join(out[:-1])


def slug(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def chunk_document(source: str, text: str, max_words: int = MAX_WORDS) -> list[DraftChunk]:
    """Chunks for one file. Ids look like "overdraft.md#grace-period", with
    "-2", "-3" and so on for the later parts of a split section."""
    chunks: list[DraftChunk] = []
    seen: set[str] = set()
    for section in parse_sections(text):
        base_id = f"{source}#{slug(section.heading)}"
        if base_id in seen:
            raise ValueError(f"{source} has two sections headed {section.heading!r}")
        seen.add(base_id)
        body = tables_to_sentences(section.body)
        for number, part in enumerate(split_text(body, max_words), start=1):
            chunks.append(DraftChunk(
                id=base_id if number == 1 else f"{base_id}-{number}",
                source=source,
                section=section.heading,
                text=part,
                embed_text=f"{section.title} — {section.heading}\n\n{part}",
            ))
    return chunks


# --- Loading ---


def read_documents(data_dir: Path) -> dict[str, str]:
    """{file name: text} for every policy file and the FAQ."""
    paths = sorted((data_dir / "policies").glob("*.md")) + [data_dir / "faq.md"]
    names = [path.name for path in paths]
    if len(set(names)) != len(names):
        raise ValueError("Two documents share a file name, so their citations would clash")
    return {path.name: path.read_text(encoding="utf-8") for path in paths}


def read_customers(data_dir: Path) -> list[Customer]:
    data = json.loads((data_dir / "customers.json").read_text(encoding="utf-8"))
    return [Customer(c["id"], c["name"], c["products"]) for c in data["customers"]]


@dataclass(frozen=True)
class Summary:
    chunks_per_source: dict[str, int]
    extra_chunks: int  # chunks beyond one per section, from splitting long ones
    customers: int


def ingest(store: Store, embedder: Embedder, data_dir: Path = DATA_DIR) -> Summary:
    # 1. Read, chunk and embed everything before touching the store.
    drafts = {
        source: chunk_document(source, text)
        for source, text in read_documents(data_dir).items()
    }
    customers = read_customers(data_dir)
    every_draft = [draft for chunks in drafts.values() for draft in chunks]
    vectors = embedder.embed([draft.embed_text for draft in every_draft])
    if len(vectors) != len(every_draft):
        raise ValueError(f"Got {len(vectors)} embeddings for {len(every_draft)} chunks")
    embedding_of = {draft.id: vector for draft, vector in zip(every_draft, vectors)}

    # 2. Write: one replace_chunks call per file.
    for source, chunks in drafts.items():
        store.replace_chunks(source, [
            Chunk(d.id, d.source, d.section, d.text, embedding_of[d.id]) for d in chunks
        ])
    for customer in customers:
        store.save_customer(customer)

    # 3. Cached answers may quote the old policies.
    store.clear_answers()

    sections = {(d.source, d.section) for d in every_draft}
    return Summary(
        chunks_per_source={source: len(chunks) for source, chunks in drafts.items()},
        extra_chunks=len(every_draft) - len(sections),
        customers=len(customers),
    )


def print_summary(summary: Summary) -> None:
    for source, count in summary.chunks_per_source.items():
        print(f"[chunks] {source}: {count}")
    total = sum(summary.chunks_per_source.values())
    print(
        f"[ok]     {len(summary.chunks_per_source)} files, {total} chunks "
        f"({summary.extra_chunks} extra from splitting long sections), "
        f"{summary.customers} customers, answer cache cleared"
    )


def main() -> int:
    from app.embeddings import Embedder as SentenceEmbedder
    from app.store import open_store

    try:
        store = open_store()
    except KeyError as missing:  # names the setting, never its value
        print(f"[error]  {missing}", file=sys.stderr)
        return 1
    except Exception as error:
        # Type name only: database errors can carry connection details.
        print(f"[error]  Could not open the store ({type(error).__name__})", file=sys.stderr)
        return 1
    try:
        print_summary(ingest(store, SentenceEmbedder()))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
