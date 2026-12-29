"""Offline tests for app/rag.py: no network, no API key, no credits.

Replies are built from the Anthropic SDK's own types. tests/test_rag_live.py
checks how the real model behaves.
"""

import json

import httpx2
import pytest
from anthropic import Anthropic, DefaultHttpxClient
from anthropic.types import Message

from app.ingest import DATA_DIR, chunk_document, read_documents
from app.rag import (
    CHUNK_LIMIT,
    NOT_FOUND,
    PARTLY_COVERED,
    REPLY_SCHEMA,
    SYSTEM_PROMPT,
    FailedPassage,
    RejectedCitation,
    Statement,
    answer_question,
    read_model,
)
from app.store.base import EMBEDDING_DIMENSIONS, Chunk, Citation
from app.store.in_memory_store import InMemoryStore

FEES = "overdraft.md#overdraft-fees"
GRACE = "overdraft.md#grace-period"
FEES_TEXT = "The fee is $28 per item,\nup to $1,000. Fernhollow Bank's limit."
GRACE_TEXT = "Refunded by 11 p.m. the next day."


def vector(x, y=0.0):
    return [x, y] + [0.0] * (EMBEDDING_DIMENSIONS - 2)


class FakeEmbedder:
    def embed(self, texts):
        return [vector(1.0) for _ in texts]


class FakeClient:
    """Stands in for Anthropic: records each request, returns a set reply."""

    def __init__(self, reply=None):
        self.messages = self  # so client.messages.create() works
        self.reply = reply
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        return self.reply


def message_json(text, stop_reason="end_turn", **changes):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "test-model",
        "content": [
            {"type": "thinking", "thinking": "secret", "signature": "x"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    } | changes


def reply_text(*statements, status="answered"):
    return json.dumps({"status": status, "statements": list(statements)})


FEE = {"chunk_id": FEES, "quote": "The fee is $28 per item", "sentence": "The fee is $28."}
REFUND = {"chunk_id": GRACE, "quote": GRACE_TEXT, "sentence": "It is refunded by 11 p.m."}


@pytest.fixture
def store():
    """Two chunks. The search returns FEES first, then GRACE."""
    store = InMemoryStore()
    store.replace_chunks("overdraft.md", [
        Chunk(FEES, "overdraft.md", "Overdraft Fees", FEES_TEXT, vector(1.0)),
        Chunk(GRACE, "overdraft.md", "Grace Period", GRACE_TEXT, vector(1.0, 0.5)),
    ])
    return store


@pytest.fixture
def ask_raw(store):
    """Ask a question and get the given reply text, checked by app/rag.py."""

    def ask_raw(text, **options):
        client = FakeClient(Message.model_validate(message_json(text, **options)))
        return answer_question("What is the fee?", store, FakeEmbedder(), client, "test-model")

    return ask_raw


@pytest.fixture
def ask(ask_raw):
    return lambda *statements, **options: ask_raw(reply_text(*statements, **options))


# --- The request ---


def test_request_goes_through_the_real_sdk(store):
    """The real client, with a fake network, accepts and sends our request."""
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=message_json(reply_text(FEE)))

    client = Anthropic(
        api_key="not-a-real-key",
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(respond)),
    )
    result = answer_question(" What is the fee? ", store, FakeEmbedder(), client, "test-model")

    assert result.outcome == "answered"
    [body] = sent
    assert body["model"] == "test-model"
    assert body["system"] == SYSTEM_PROMPT
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": REPLY_SCHEMA},
    }
    [message] = body["messages"]
    assert message["content"] == (
        f'<chunk id="{FEES}" title="overdraft.md — Overdraft Fees">\n{FEES_TEXT}\n</chunk>\n\n'
        f'<chunk id="{GRACE}" title="overdraft.md — Grace Period">\n{GRACE_TEXT}\n</chunk>\n\n'
        "Question: What is the fee?"
    )


def test_sends_only_the_closest_chunks():
    store = InMemoryStore()
    store.replace_chunks("a.md", [
        Chunk(f"a.md#{n}", "a.md", str(n), f"text {n}", vector(1.0, n / 10)) for n in range(8)
    ])
    client = FakeClient(Message.model_validate(message_json(reply_text(status="not_covered"))))
    result = answer_question("Question?", store, FakeEmbedder(), client, "test-model")

    assert CHUNK_LIMIT == 5
    [request] = client.requests
    prompt = request["messages"][0]["content"]
    assert [n for n in range(8) if f'<chunk id="a.md#{n}"' in prompt] == [0, 1, 2, 3, 4]
    assert [m.item.id for m in result.matches] == [f"a.md#{n}" for n in range(5)]


def test_no_chunks_means_no_api_call():
    client = FakeClient()
    result = answer_question("Question?", InMemoryStore(), FakeEmbedder(), client, "test-model")
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.reason == "The search found no chunks"
    assert result.used_customer_data is False
    assert client.requests == []


def test_empty_question_is_an_error(store):
    client = FakeClient()
    with pytest.raises(ValueError):
        answer_question("  ", store, FakeEmbedder(), client, "test-model")
    assert client.requests == []


# --- Answers that pass ---


def test_answer_with_citations(ask):
    result = ask(FEE, REFUND)
    assert result.outcome == "answered"
    assert result.text == "The fee is $28. It is refunded by 11 p.m."
    assert result.reason == "Every statement passed our checks"
    assert result.citations == [
        Citation("overdraft.md", "Overdraft Fees"),
        Citation("overdraft.md", "Grace Period"),
    ]
    assert result.statements == [Statement(**FEE), Statement(**REFUND)]
    assert result.reply == reply_text(FEE, REFUND)
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    assert result.used_customer_data is False
    assert result.context is None


def test_repeated_citations_are_listed_once(ask):
    assert ask(FEE, FEE).citations == [Citation("overdraft.md", "Overdraft Fees")]


def test_quote_may_differ_in_spacing_and_apostrophes(ask):
    quote = "The fee is $28 per item, up to  $1,000. Fernhollow Bank’s limit."
    assert ask(FEE | {"quote": quote}).outcome == "answered"


def test_partial_answer(ask):
    result = ask(FEE, status="partly_answered")
    assert result.outcome == "answered"
    assert result.text == f"The fee is $28. {PARTLY_COVERED}"
    assert "only part" in result.reason


def test_status_may_be_capitalized(ask):
    """The docs say this model can change the capitalization of enum values."""
    assert ask(FEE, status="Answered").outcome == "answered"
    assert ask(status="Not_covered").outcome == "claude_declined"


# --- Claude declines ---


def test_claude_declines(ask):
    result = ask(status="not_covered")
    assert (result.outcome, result.text) == ("claude_declined", NOT_FOUND)
    assert result.reason == "Claude said the policies don't cover this"
    assert result.citations == []


def test_declining_with_statements_is_rejected(ask):
    result = ask(FEE, status="not_covered")
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.statements == [Statement(**FEE)]


# --- Statements our checks reject ---


@pytest.mark.parametrize(("change", "problem"), [
    ({"chunk_id": "made-up.md#fees"}, "The cited chunk wasn't in this request"),
    ({"chunk_id": GRACE, "sentence": "There is a fee."}, "The quote isn't in the cited chunk"),
    ({"quote": "The fee is $29 per item"}, "The quote isn't in the cited chunk"),
    ({"quote": ""}, "The quote isn't in the cited chunk"),
    ({"quote": "fee"}, "The quote isn't in the cited chunk"),  # real, but too short
])
def test_false_evidence_rejects_the_whole_answer(ask, change, problem):
    bad = FEE | change
    result = ask(REFUND, bad)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.reason == "A statement failed our checks"
    assert result.failed_passages == [FailedPassage(bad["sentence"], problem)]
    assert result.rejected_citations == [RejectedCitation(bad["chunk_id"], bad["quote"])]


@pytest.mark.parametrize(("sentence", "numbers"), [
    ("The fee is $35.", "35"),
    ("The fee is $2.", "2"),  # part of 28 isn't enough
    ("The limit is $1.", "1"),  # nor is part of 1,000
    ("The fee is $28.50 or 3%.", "28.50, 3"),
    ("Refunded by 11 p.m.", "11"),  # true, but from a chunk it didn't cite
    ("The fee is $1,000.", "1,000"),  # in the cited chunk, but not in the quote
])
def test_numbers_must_come_from_the_quote(ask, sentence, numbers):
    result = ask(FEE | {"sentence": sentence}, REFUND)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.failed_passages == [
        FailedPassage(sentence, f"Numbers not in the quote: {numbers}")
    ]
    assert result.rejected_citations == []  # the quote itself was real


def test_price_from_the_wrong_table_column_is_rejected():
    """The real wire fees: $30 is the branch price, not the online one."""
    [fees] = [
        chunk for chunk in chunk_document("wire-transfers.md", read_documents(DATA_DIR)["wire-transfers.md"])
        if chunk.section == "Wire Fees"
    ]
    store = InMemoryStore()
    store.replace_chunks(fees.source, [
        Chunk(fees.id, fees.source, fees.section, fees.text, vector(1.0))
    ])

    def outcome(price):
        reply = reply_text({
            "chunk_id": fees.id,
            "quote": "Outgoing domestic wire, sent online: $25.",
            "sentence": f"A domestic wire costs {price} online.",
        })
        client = FakeClient(Message.model_validate(message_json(reply)))
        return answer_question("Question?", store, FakeEmbedder(), client, "test-model").outcome

    assert outcome("$25") == "answered"
    assert outcome("$30") == "rejected"


def test_empty_sentence_is_rejected(ask):
    result = ask(FEE | {"sentence": " "})
    assert result.outcome == "rejected"
    assert result.failed_passages == [FailedPassage(" ", "The sentence is empty")]


@pytest.mark.parametrize("status", ["answered", "partly_answered"])
def test_an_answer_needs_statements(ask, status):
    result = ask(status=status)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert "no statements" in result.reason


# --- Replies that aren't usable at all ---


@pytest.mark.parametrize("text", ["", "The fee is $28.", "{}", '{"status": "answered"}', "[]"])
def test_reply_with_the_wrong_shape_is_rejected(ask_raw, text):
    result = ask_raw(text)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert "shape" in result.reason
    assert result.reply == text


def test_unknown_status_is_rejected(ask):
    result = ask(FEE, status="maybe")
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert "maybe" in result.reason


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unfinished_reply_is_rejected(ask_raw, stop_reason):
    text = reply_text(FEE)
    result = ask_raw(text, stop_reason=stop_reason)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert stop_reason in result.reason
    assert result.reply == text


def test_refusal_category_is_recorded(ask_raw):
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    result = ask_raw("", stop_reason="refusal", stop_details=details)
    assert result.reason == "Claude stopped early: refusal (cyber)"


# --- The record ---


def test_rejected_result_keeps_the_full_record(ask):
    """Nothing is dropped, and repr() hides nothing."""
    guess = {"chunk_id": "made-up.md#fees", "quote": "Most banks", "sentence": "Most banks do this."}
    result = ask(FEE, guess)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.reply == reply_text(FEE, guess)
    assert result.statements == [Statement(**FEE), Statement(**guess)]
    assert result.citations == [Citation("overdraft.md", "Overdraft Fees")]
    assert [f.sentence for f in result.failed_passages] == ["Most banks do this."]
    assert result.rejected_citations == [RejectedCitation("made-up.md#fees", "Most banks")]
    assert [m.item.id for m in result.matches] == [FEES, GRACE]
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    assert "Most banks do this." in repr(result)


# --- Settings ---


def test_model_comes_from_settings():
    assert read_model({"CLAUDE_MODEL": "some-model"}) == "some-model"


@pytest.mark.parametrize("environ", [{}, {"CLAUDE_MODEL": ""}])
def test_missing_model_setting(environ):
    with pytest.raises(KeyError, match="CLAUDE_MODEL"):
        read_model(environ)
