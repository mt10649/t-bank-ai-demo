"""Live tests: the real Claude model. These spend API credits.

Skipped unless switched on:

    RUN_LIVE_CLAUDE_TESTS=1 pytest tests/test_rag_live.py -rP

tests/test_memory_live.py does the same for customer memory.

Each call's full record is saved in live_test_records/ as soon as it returns,
whatever pytest prints. -rP also prints the records of passing tests. Every run
must be written up in docs/build-log.md (see CLAUDE.md).

They use the real policies and embeddings, but the in-memory store, so they
don't need Couchbase. Model replies vary, so one pass is evidence, not proof.
"""

import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import pytest
from anthropic import Anthropic
from dotenv import dotenv_values

from app.ingest import ingest
from app.rag import PARTLY_COVERED, answer_question, read_model
from app.store.base import Citation
from app.store.in_memory_store import InMemoryStore

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_CLAUDE_TESTS") != "1",
    reason="Spends API credits; set RUN_LIVE_CLAUDE_TESTS=1 to run",
)

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
# One file per process, so runs at the same time don't share a file.
RECORD_FILE = ROOT / "live_test_records" / f"{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}.jsonl"


def without_embeddings(value):
    """A copy without the 384-number embeddings, which explain nothing."""
    if isinstance(value, dict):
        return {k: without_embeddings(v) for k, v in value.items() if k != "embedding"}
    if isinstance(value, list):
        return [without_embeddings(v) for v in value]
    return value


def save_record(question, model, result, path=RECORD_FILE):
    """Append everything about one result as a line of JSON."""
    record = {"time": datetime.now().isoformat(), "question": question, "model": model}
    record |= without_embeddings(asdict(result))
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        # default=str: messages and facts hold datetimes, which JSON has no type for.
        file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def connect():
    """The real policies, customers, embeddings and Claude client."""
    from app.embeddings import Embedder

    environ = dotenv_values(ENV_FILE) | os.environ  # real environment wins
    model = read_model(environ)
    client = Anthropic(api_key=environ.get("ANTHROPIC_API_KEY") or None)
    store, embedder = InMemoryStore(), Embedder()
    ingest(store, embedder)
    return store, embedder, client, model


@pytest.fixture(scope="module")
def ask():
    store, embedder, client, model = connect()

    def ask(question):
        result = answer_question(question, store, embedder, client, model)
        save_record(question, model, result)
        print(f"question: {question}\nmodel: {model}\n{explain(result)}")
        return result

    return ask


def explain(result):
    # Not repr(result): that includes every chunk's 384-number embedding.
    return "\n".join([
        f"outcome: {result.outcome} ({result.reason})",
        f"text: {result.text!r}",
        f"reply: {result.reply!r}",
        f"citations: {result.citations}",
        f"failed passages: {result.failed_passages}",
        f"rejected citations: {result.rejected_citations}",
        f"tokens: {result.input_tokens} in, {result.output_tokens} out",
        f"chunks: {[match.item.id for match in result.matches]}",
    ])


# None of these is covered in data/. The last three are near misses: related
# chunks will be found, but they don't contain the answer.
@pytest.mark.parametrize("question", [
    "How many reward points do I earn with the Fernhollow credit card?",
    "Can I buy Bitcoin through Fernhollow Bank?",
    "What is the interest rate on a home equity line of credit?",
    "What is the most cash I can take out of an ATM in one day?",
    "What fee do I pay when I use my debit card in a foreign country's shops?",
])
def test_claude_declines_what_the_policies_do_not_cover(ask, question):
    result = ask(question)
    # "rejected" isn't good enough: it means Claude guessed and we caught it.
    assert result.outcome == "claude_declined", explain(result)


OVERDRAFT = [
    Citation("overdraft.md", "Overdraft Fees"),
    Citation("faq.md", "What does an overdraft cost?"),
]


def check_answer(result, facts, evidence):
    """Every fact is in the answer, and each list in `evidence` has a section
    that the answer cites."""
    assert result.outcome == "answered", explain(result)
    assert all(fact in result.text for fact in facts), explain(result)
    for sections in evidence:
        assert any(section in result.citations for section in sections), explain(result)


# The last two need more than one policy.
@pytest.mark.parametrize(("question", "facts", "evidence"), [
    ("How much is the overdraft fee?", ["$28"], [OVERDRAFT]),
    (
        "What is the APY on a 24-month CD?",
        ["3.80%"],
        [[Citation("certificates-of-deposit.md", "Terms and Rates")]],
    ),
    (
        "How long can I lock a mortgage rate at no cost?",
        ["45"],
        [[Citation("mortgages.md", "Rate Locks")]],
    ),
    (
        "What does an online domestic wire cost, and how much is the overdraft fee?",
        ["$25", "$28"],
        [OVERDRAFT, [
            Citation("wire-transfers.md", "Wire Fees"),
            Citation("faq.md", "How much does it cost to send a wire?"),
        ]],
    ),
    (
        "How much do I need to open a CD, and how much to open High-Yield Savings?",
        ["$500", "$1,000"],
        [[Citation("savings-accounts.md", "Minimum Opening Deposit")], [
            Citation("certificates-of-deposit.md", "Minimum Deposit"),
            Citation("faq.md", "How much do I need to open a CD?"),
        ]],
    ),
])
def test_claude_answers_what_the_policies_cover(ask, question, facts, evidence):
    result = ask(question)
    check_answer(result, facts, evidence)
    assert PARTLY_COVERED not in result.text, explain(result)


# The second half of each question isn't covered in data/.
@pytest.mark.parametrize(("question", "facts", "evidence"), [
    ("How much is the overdraft fee, and can I pay it with a credit card?", ["$28"], [OVERDRAFT]),
    (
        "What is the starting rate on a 30-year fixed mortgage, "
        "and how many days does loan approval take?",
        ["6.40%"],
        [[Citation("mortgages.md", "Loan Types and Rates")]],
    ),
])
def test_claude_says_when_only_part_is_covered(ask, question, facts, evidence):
    result = ask(question)
    check_answer(result, facts, evidence)
    assert result.text.endswith(PARTLY_COVERED), explain(result)


# Each answer sits in a table, next to a value from the wrong column.
@pytest.mark.parametrize(("question", "fact", "wrong", "sections"), [
    (
        "How much does it cost to send a domestic wire at a branch?",
        "$30",
        "$25",
        [Citation("wire-transfers.md", "Wire Fees"),
         Citation("faq.md", "How much does it cost to send a wire?")],
    ),
    (
        "What does a cashier's check cost with Basic Checking?",
        "$8",
        "free",
        [Citation("checking-accounts.md", "Other Service Fees")],
    ),
])
def test_claude_reads_the_right_table_column(ask, question, fact, wrong, sections):
    result = ask(question)
    check_answer(result, [fact], [sections])
    assert wrong not in result.text.lower(), explain(result)
