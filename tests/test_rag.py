"""Offline tests for app/rag.py: no network, no API key, no credits.

Replies are built from the Anthropic SDK's own types. tests/test_rag_live.py
checks how the real model behaves.
"""

import json

import httpx2
import pytest
from anthropic import Anthropic, DefaultHttpxClient
from anthropic.types import Message

from app.rag import (
    CHUNK_LIMIT,
    NOT_FOUND,
    PARTLY_COVERED,
    SYSTEM_PROMPT,
    RejectedCitation,
    answer_question,
    is_substantive,
    read_model,
)
from app.store.base import EMBEDDING_DIMENSIONS, Chunk, Citation
from app.store.in_memory_store import InMemoryStore

FEES = "overdraft.md#overdraft-fees"
GRACE = "overdraft.md#grace-period"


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


def cite(id, index, **changes):
    return {
        "type": "search_result_location",
        "source": id,
        "search_result_index": index,
        "title": "Made up by the reply",
        "cited_text": "...",
        "start_block_index": 0,
        "end_block_index": 1,
    } | changes


def passage(text, *citations):
    return {"type": "text", "text": text, "citations": list(citations) or None}


def reply_json(*content, stop_reason="end_turn"):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "test-model",
        "content": list(content),
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    }


@pytest.fixture
def store():
    """Two chunks. The search returns FEES at position 0 and GRACE at 1."""
    store = InMemoryStore()
    store.replace_chunks("overdraft.md", [
        Chunk(FEES, "overdraft.md", "Overdraft Fees", "The fee is $28.", vector(1.0)),
        Chunk(GRACE, "overdraft.md", "Grace Period", "Refunded by 11 p.m.", vector(1.0, 0.5)),
    ])
    return store


@pytest.fixture
def ask(store):
    """Ask a question and get the given reply, checked by app/rag.py."""

    def ask(*content, **options):
        client = FakeClient(Message.model_validate(reply_json(*content, **options)))
        return answer_question("What is the fee?", store, FakeEmbedder(), client, "test-model")

    return ask


FEE = passage("The fee is $28.", cite(FEES, 0))
REFUND = passage("It is refunded by 11 p.m.", cite(GRACE, 1))


# --- The request ---


def test_request_goes_through_the_real_sdk(store):
    """The real client, with a fake network, accepts and sends our request."""
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=reply_json(FEE))

    client = Anthropic(
        api_key="not-a-real-key",
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(respond)),
    )
    result = answer_question(" What is the fee? ", store, FakeEmbedder(), client, "test-model")

    assert result.outcome == "answered"
    [body] = sent
    assert body["model"] == "test-model"
    assert body["system"] == SYSTEM_PROMPT
    assert body["output_config"] == {"effort": "low"}
    [message] = body["messages"]
    assert message["content"] == [
        {
            "type": "search_result",
            "source": FEES,
            "title": "overdraft.md — Overdraft Fees",
            "content": [{"type": "text", "text": "The fee is $28."}],
            "citations": {"enabled": True},
        },
        {
            "type": "search_result",
            "source": GRACE,
            "title": "overdraft.md — Grace Period",
            "content": [{"type": "text", "text": "Refunded by 11 p.m."}],
            "citations": {"enabled": True},
        },
        {"type": "text", "text": "What is the fee?"},
    ]


def test_sends_only_the_closest_chunks():
    store = InMemoryStore()
    store.replace_chunks("a.md", [
        Chunk(f"a.md#{n}", "a.md", str(n), f"text {n}", vector(1.0, n / 10)) for n in range(8)
    ])
    client = FakeClient(Message.model_validate(reply_json(passage(NOT_FOUND))))
    result = answer_question("Question?", store, FakeEmbedder(), client, "test-model")

    assert CHUNK_LIMIT == 5
    [request] = client.requests
    *results, _question = request["messages"][0]["content"]
    assert [r["source"] for r in results] == [f"a.md#{n}" for n in range(5)]
    assert [m.item.id for m in result.matches] == [f"a.md#{n}" for n in range(5)]


def test_system_prompt_contains_both_exact_sentences():
    assert NOT_FOUND in SYSTEM_PROMPT
    assert PARTLY_COVERED in SYSTEM_PROMPT


def test_no_chunks_means_no_api_call():
    client = FakeClient()
    result = answer_question("Question?", InMemoryStore(), FakeEmbedder(), client, "test-model")
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert client.requests == []


def test_empty_question_is_an_error(store):
    client = FakeClient()
    with pytest.raises(ValueError):
        answer_question("  ", store, FakeEmbedder(), client, "test-model")
    assert client.requests == []


# --- Answers that pass ---


def test_answer_with_citations(ask):
    result = ask(FEE, passage(" "), REFUND)
    assert result.outcome == "answered"
    assert result.text == "The fee is $28. It is refunded by 11 p.m."
    # From our chunks, not the title in the reply.
    assert result.citations == [
        Citation("overdraft.md", "Overdraft Fees"),
        Citation("overdraft.md", "Grace Period"),
    ]
    assert result.reason == "Every substantive passage has a valid citation"
    assert result.reply == result.text
    assert (result.input_tokens, result.output_tokens) == (100, 20)


def test_repeated_citations_are_listed_once(ask):
    result = ask(FEE, passage(" The most is $84.", cite(FEES, 0), cite(FEES, 0)))
    assert result.citations == [Citation("overdraft.md", "Overdraft Fees")]


def test_thinking_blocks_are_ignored(ask):
    result = ask({"type": "thinking", "thinking": "secret", "signature": "x"}, FEE)
    assert result.outcome == "answered"
    assert result.text == "The fee is $28."


def test_connecting_words_need_no_citation(ask):
    result = ask(passage("According to the policy, "), FEE, passage("\n- And "), REFUND)
    assert result.outcome == "answered"


def test_partial_answer(ask):
    result = ask(FEE, passage(f" {PARTLY_COVERED}"))
    assert result.outcome == "answered"
    assert result.text.endswith(PARTLY_COVERED)


# --- Claude declines ---


@pytest.mark.parametrize("text", [NOT_FOUND, f"\n{NOT_FOUND}\n", NOT_FOUND.replace("'", "’")])
def test_claude_declines(ask, text):
    result = ask(passage(text))
    assert (result.outcome, result.text) == ("claude_declined", NOT_FOUND)
    assert result.citations == []


def test_declining_and_then_guessing_is_rejected(ask):
    guess = f"{NOT_FOUND} Most banks charge about $35."
    result = ask(passage(guess))
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.failed_passages == [guess]


# --- Replies our checks reject ---


@pytest.mark.parametrize("text", [" Most banks do this.", " There is no fee.", " $35", " 28. "])
def test_one_uncited_passage_rejects_the_whole_answer(ask, text):
    result = ask(FEE, passage(text), REFUND)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.failed_passages == [text]
    assert result.reason == "A passage has no valid citation"


@pytest.mark.parametrize("bad", [
    cite("made-up.md#fees", 0),  # an id we never sent
    cite(FEES, 1),  # a real id at the wrong position
    cite(FEES, 2),  # past the end
    cite(FEES, -1),  # must not count from the end of the list
])
def test_citation_from_outside_this_request_is_rejected(ask, bad):
    result = ask(passage("The fee is $28.", bad))
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.failed_passages == ["The fee is $28."]
    assert result.rejected_citations == [
        RejectedCitation(bad["source"], bad["search_result_index"])
    ]


def test_other_kinds_of_citation_are_rejected(ask):
    result = ask(passage("The fee is $28.", {
        "type": "char_location",
        "cited_text": "...",
        "document_index": 0,
        "document_title": None,
        "start_char_index": 0,
        "end_char_index": 3,
    }))
    assert result.outcome == "rejected"
    assert result.rejected_citations == [RejectedCitation(None, None)]


def test_bad_citation_is_dropped_but_a_good_one_still_counts(ask):
    result = ask(passage("The fee is $28.", cite("made-up.md#fees", 0), cite(FEES, 0)))
    assert result.outcome == "answered"
    assert result.citations == [Citation("overdraft.md", "Overdraft Fees")]
    assert result.rejected_citations == [RejectedCitation("made-up.md#fees", 0)]


@pytest.mark.parametrize("content", [[], [passage(" ")], [passage(PARTLY_COVERED)]])
def test_reply_without_any_citation_is_rejected(ask, content):
    result = ask(*content)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unfinished_reply_is_rejected_even_with_citations(ask, stop_reason):
    result = ask(FEE, stop_reason=stop_reason)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert stop_reason in result.reason


def test_refusal_category_is_recorded(store):
    reply = reply_json(stop_reason="refusal") | {
        "stop_details": {"type": "refusal", "category": "cyber", "explanation": None}
    }
    client = FakeClient(Message.model_validate(reply))
    result = answer_question("Question?", store, FakeEmbedder(), client, "test-model")
    assert result.reason == "Claude stopped early: refusal (cyber)"


@pytest.mark.parametrize("stop_reason", ["end_turn", "max_tokens"])
def test_rejected_result_keeps_the_full_record(ask, stop_reason):
    """Nothing is dropped, and repr() hides nothing."""
    guess = " Most banks do this."
    result = ask(FEE, passage(guess, cite("made-up.md#fees", 0)), stop_reason=stop_reason)
    assert (result.outcome, result.text) == ("rejected", NOT_FOUND)
    assert result.reply == "The fee is $28. Most banks do this."
    assert result.citations == [Citation("overdraft.md", "Overdraft Fees")]
    assert result.failed_passages == [guess]
    assert result.rejected_citations == [RejectedCitation("made-up.md#fees", 0)]
    assert [m.item.id for m in result.matches] == [FEES, GRACE]
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    assert "Most banks" in repr(result)


# --- What counts as substantive ---


@pytest.mark.parametrize("text", [
    "", " ", ".\n\n", "\n- ", "**", "\n2. ", " and ", "Also, ",
    "According to Fernhollow Bank’s policy: ", f". {PARTLY_COVERED}",
])
def test_harmless_text(text):
    assert not is_substantive(text)


@pytest.mark.parametrize("text", [
    "not", " no ", "free", "28", " 5. ", "$", "%", "There is no fee.",
    "You may also ", f"{PARTLY_COVERED} It is $35.", NOT_FOUND,
])
def test_substantive_text(text):
    assert is_substantive(text)


def test_list_number_at_the_very_start_is_harmless():
    assert not is_substantive("1. ", first=True)


# --- Settings ---


def test_model_comes_from_settings():
    assert read_model({"CLAUDE_MODEL": "some-model"}) == "some-model"


@pytest.mark.parametrize("environ", [{}, {"CLAUDE_MODEL": ""}])
def test_missing_model_setting(environ):
    with pytest.raises(KeyError, match="CLAUDE_MODEL"):
        read_model(environ)
