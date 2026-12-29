"""Offline tests of the chat page and app/explain.py: a fake Claude, a fake
embedder and the in-memory store, driven by Streamlit's own test tool.

https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest
"""

import json
from pathlib import Path

import httpx2
import pytest
import streamlit as st
from anthropic import APIConnectionError
from streamlit import config
from streamlit.testing.v1 import AppTest

from app.explain import cost, cost_text, sentence_checks, usage_text
from app.rag import CUSTOMER_NOT_FOUND, CUSTOMER_SAID, NOT_FOUND, SYSTEM_PROMPT
from app.store.in_memory_store import InMemoryStore
from test_memory import (
    BALANCE,
    DECLINE,
    DEVONS,
    FEE,
    MARIAS,
    FakeClient,
    FakeEmbedder,
    answer,
    chat,
    facts,
    fill,
)

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "streamlit_app.py"
MODEL = "claude-haiku-5-5"
API_DOWN = APIConnectionError(request=httpx2.Request("POST", "https://example.invalid"))
COTTAGE = {
    "chunk_id": "fact-1",
    "quote": "The customer wants to buy a lake cottage.",
    "sentence": "You want to buy a lake cottage.",
}


@pytest.fixture
def store():
    return fill(InMemoryStore())


@pytest.fixture
def open_page(store, monkeypatch):
    """Open the page with these Claude replies. Returns the page and the client."""

    def open_page(*replies, customer=None):
        client = FakeClient(*replies)
        monkeypatch.setattr("app.store.open_store", lambda: store)
        monkeypatch.setattr("app.embeddings.Embedder", FakeEmbedder)
        monkeypatch.setattr("anthropic.Anthropic", lambda: client)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
        monkeypatch.setenv("CLAUDE_MODEL", MODEL)
        st.cache_resource.clear()
        page = AppTest.from_file(str(APP), default_timeout=15).run()
        assert not page.exception
        if customer:
            pick(page, customer)
        return page, client

    yield open_page
    st.cache_resource.clear()


def pick(page, customer):
    page.selectbox(key="who").set_value(customer).run()
    assert not page.exception


def ask(page, question):
    page.chat_input[0].set_value(question).run()
    assert not page.exception


def end_chat(page):
    page.button[0].click().run()
    assert not page.exception


def shown(block):
    """All the text drawn in one part of the page."""
    kinds = ("title", "caption", "markdown", "text", "code", "error")
    return "\n".join(str(element.value) for kind in kinds for element in block.get(kind))


def bubble(page):
    """The latest answer: what is outside its panel, and the panel's tabs."""
    message = page.chat_message[-1]
    [panel] = message.expander
    tabs = {tab.label: shown(tab) for tab in panel.tabs}
    inside = shown(panel).splitlines()
    outside = shown(message).splitlines()
    for line in inside:
        outside.remove(line)
    return "\n".join(outside), tabs


# --- Customers stay apart on the page ---


def test_the_page_opens_signed_out(open_page):
    page, client = open_page()
    assert page.selectbox(key="who").value == "signed-out"
    assert page.selectbox(key="who").options == ["Not signed in", "Devon Pike", "Maria Alvarez"]
    assert not page.button  # nothing to end, as nothing is remembered
    assert client.requests == []


def test_switching_customer_leaves_nothing_behind(open_page):
    page, client = open_page(answer(BALANCE, COTTAGE), DECLINE, customer="maria")
    ask(page, "What is my balance?")
    assert all(text in shown(page) for text in MARIAS)
    pick(page, "devon")
    assert not any(text in shown(page) for text in MARIAS)
    ask(page, "What did the last customer ask?")
    assert not any(text in shown(page) for text in MARIAS)
    assert not any(text in client.last_prompt for text in MARIAS)


def test_switching_back_continues_the_chat(open_page):
    page, _ = open_page(answer(BALANCE), customer="maria")
    ask(page, "What is my balance?")
    pick(page, "devon")
    pick(page, "maria")
    assert "What is my balance?" in shown(page)
    assert page.chat_message[-1].expander


def test_signed_out_sends_and_saves_no_customer_data(open_page, store):
    page, client = open_page(DECLINE, answer(FEE), customer="maria")
    ask(page, "Hello from Maria")
    pick(page, "signed-out")
    ask(page, "What is the fee?")
    request = client.requests[-1]
    assert request["system"] == SYSTEM_PROMPT
    assert not any(text in json.dumps(request, default=str) for text in MARIAS + DEVONS)
    assert not any(text in shown(page.main) for text in MARIAS + DEVONS)
    _, tabs = bubble(page)
    assert "Customer data sent to Claude: no" in tabs["Result"]
    assert tabs["Memory used"] == "None. No customer data was sent."
    assert "What is the fee?" not in [t.text for t in store.recent_turns("maria", limit=10)]


# --- Answers and their sources ---


def test_an_answer_shows_its_sources(open_page):
    page, _ = open_page(answer(FEE, BALANCE, COTTAGE), customer="maria")
    ask(page, "Tell me everything")
    outside, _ = bubble(page)
    assert outside.splitlines() == [
        "Sources",
        "The fee is $28. Your 12-month CD has a balance of $20,000. "
        f"{CUSTOMER_SAID}You want to buy a lake cottage.",
        "overdraft.md, Overdraft Fees",
        "Your profile, Products and balances",
        "What you told us, Fact saved on 2026-11-30",
    ]


def test_the_panel_keeps_claudes_wording(open_page):
    page, _ = open_page(
        answer(COTTAGE | {"sentence": "You told us you want to buy a lake cottage."}), customer="maria"
    )
    ask(page, "What do I want?")
    outside, tabs = bubble(page)
    assert f"{CUSTOMER_SAID}You want to buy a lake cottage." in outside
    assert "told us you" not in outside
    assert "Sentence: You told us you want to buy a lake cottage." in tabs["Sentences"]
    assert "You told us you want" in tabs["Raw reply"]


def test_a_rejected_draft_appears_only_in_the_panel(open_page):
    page, _ = open_page(answer(BALANCE, FEE | {"sentence": "The fee is $99."}), customer="maria")
    ask(page, "What is the fee?")
    outside, tabs = bubble(page)
    assert outside == CUSTOMER_NOT_FOUND  # and no sources
    assert "Outcome: rejected" in tabs["Result"]
    assert "Failed: Numbers not in the quote: 99" in tabs["Sentences"]
    assert "Check: Passed" in tabs["Sentences"]
    assert "$99" in tabs["Raw reply"]
    assert "never shown to customers" in tabs["Raw reply"]


def test_a_declined_answer_shows_no_sources(open_page):
    page, _ = open_page(DECLINE)
    ask(page, "Can I buy Bitcoin?")
    outside, tabs = bubble(page)
    assert outside == NOT_FOUND
    assert "Outcome: claude_declined" in tabs["Result"]
    assert tabs["Sentences"] == "Claude wrote no sentences."


# --- The panel holds the whole record ---


def test_the_panel_shows_everything(open_page):
    made_up = {"chunk_id": "made-up.md#a", "quote": "Most banks do", "sentence": "Banks do this."}
    reply = answer(FEE, COTTAGE, made_up)
    page, _ = open_page(reply, customer="maria")
    ask(page, "What is the fee?")
    _, tabs = bubble(page)
    assert tabs["Result"].splitlines() == [
        "Outcome: rejected",
        "Reason: A statement failed our checks",
        "Customer data sent to Claude: yes",
        "Usage: 100 tokens in, 20 out, about $0.0000 (claude-haiku-5-5)",
    ]
    for text in ("Sentence: The fee is $28.", "Quote: The fee is $28 per item",
                 "Source: overdraft.md, Overdraft Fees [overdraft.md#overdraft-fees]",
                 f"With the label our code adds: {CUSTOMER_SAID}You want", "Source: not in this request [made-up.md#a]",
                 "Failed: The cited chunk wasn't in this request",
                 "Rejected citation: [made-up.md#a] Most banks do"):
        assert text in tabs["Sentences"]
    assert "1.000  overdraft.md#overdraft-fees\n\nThe fee is $28 per item." in tabs["Policy chunks"]
    for text in ("12-month CD: the current balance is $20,000.",
                 "[fact-1] The customer wants to buy a lake cottage.",
                 'From: "I want to buy a lake cottage" (2026-11-30)',
                 "Customer [message-1]: I want to buy a lake cottage",
                 "Assistant (can't be cited): Noted for Maria Alvarez"):
        assert text in tabs["Memory used"]
    assert reply.content[0].text in tabs["Raw reply"]


@pytest.mark.parametrize("statements", [
    [FEE, BALANCE, COTTAGE],
    [FEE, FEE | {"sentence": "The fee is $99."}],
    [FEE | {"quote": "made up quote"}, FEE],  # same sentence, only the first is bad
    [FEE | {"chunk_id": "nowhere"}, FEE | {"sentence": " "}],
])
def test_the_panel_agrees_with_the_real_checks(store, statements):
    result = chat(store, FakeClient(answer(*statements))).ask("Question?")
    failed = [(c.sentence, "; ".join(c.problems)) for c in sentence_checks(result) if c.problems]
    assert failed == [(f.sentence, f.problem) for f in result.failed_passages]
    assert len(sentence_checks(result)) == len(statements)


# --- Text is shown exactly as written ---


def test_messages_are_never_read_as_markdown(open_page):
    message = "Is it $5 or $6$? **bold** <b>html</b> [link](http://example.com)"
    page, _ = open_page(DECLINE)
    ask(page, message)
    assert page.chat_message[0].text[0].value == message
    assert not any("$" in m.value or "example.com" in m.value for m in page.markdown)


def test_long_numbers_are_not_shown_sent_or_saved(open_page, store):
    for customer in ("signed-out", "maria"):
        page, client = open_page(DECLINE, customer=customer)
        ask(page, "My card is 4111 1111 1111 1111")
        assert "4111" not in shown(page)
        assert "4111" not in json.dumps(client.requests, default=str)
    assert "4111" not in repr(store.recent_turns("maria", limit=10))


# --- Saved messages and facts ---


def test_earlier_messages_come_back_but_panels_do_not(open_page):
    page, _ = open_page(answer(BALANCE), customer="maria")
    ask(page, "What is my balance?")
    page, client = open_page(customer="maria")  # a new browser session
    assert "Earlier messages" in shown(page)
    assert "What is my balance?" in shown(page)
    assert not page.expander
    assert client.requests == []


def test_facts_are_saved_only_by_the_button(open_page, store):
    said = "I am retiring in May"
    reply = facts((said, "The customer is retiring in May."), ("made up words", "The customer has a boat."))
    page, client = open_page(DECLINE, reply, customer="maria")
    assert page.button[0].disabled
    ask(page, said)
    pick(page, "devon")
    pick(page, "maria")
    assert len(client.requests) == 1  # switching calls nothing
    assert not page.button[0].disabled
    end_chat(page)
    assert "saved: 1 saved, 1 rejected" in shown(page)
    assert f'Saved: The customer is retiring in May.\nFrom: "{said}"' in shown(page)
    assert "Why: The quote isn't in the customer's messages" in shown(page)
    assert page.button[0].disabled  # nothing new to save
    assert len(client.requests) == 2
    assert len(store.search_facts("maria", FakeEmbedder().embed([""])[0], limit=10)) == 2


# --- Tokens and cost ---


def test_totals_cover_every_customer_and_the_facts_call(open_page):
    page, _ = open_page(DECLINE, facts(), DECLINE, customer="maria")
    ask(page, "Hello there")
    end_chat(page)
    pick(page, "devon")
    ask(page, "Hello there")
    assert "300 tokens in, 60 out\nabout $0.0001" in shown(page.sidebar)


def test_cost():
    assert cost(MODEL, 1_000, 100) == pytest.approx(0.00015)
    assert usage_text(MODEL, 2_000, 200) == "2,000 tokens in, 200 out, about $0.0003 (claude-haiku-5-5)"
    assert cost("some-other-model", 1_000, 100) is None
    assert cost(MODEL, 100_001, 100) is None  # long prompts cost more
    assert cost_text(None) == "cost unknown"


# --- When something is unavailable ---


def test_a_claude_error_is_a_short_message_and_keeps_the_question(open_page, store):
    page, _ = open_page(API_DOWN, answer(BALANCE), customer="maria")
    ask(page, "What is my balance?")
    assert [e.value for e in page.error] == [
        "Claude couldn't answer just now. Please try again in a moment."
    ]
    assert store.recent_turns("maria", limit=1)[0].text == "What is my balance?"
    ask(page, "What is my balance?")  # and the page still works
    assert "$20,000" in page.chat_message[-1].text[0].value


def test_a_failed_facts_call_can_be_retried(open_page):
    page, _ = open_page(DECLINE, API_DOWN, facts(), customer="maria")
    ask(page, "Hello there")
    end_chat(page)
    assert "No facts were saved." in page.error[0].value
    end_chat(page)
    assert "nothing_to_save" in shown(page)


def test_other_errors_show_no_details(open_page, caplog):
    page, _ = open_page(RuntimeError("secret detail"), customer="maria")
    ask(page, "Hello there")
    assert "Something went wrong" in page.error[0].value
    assert "secret detail" not in shown(page) + caplog.text


def test_no_database_is_a_short_message(monkeypatch):
    def fail():
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.store.open_store", fail)
    st.cache_resource.clear()
    page = AppTest.from_file(str(APP), default_timeout=15).run()
    assert not page.exception
    assert "Couchbase" in page.error[0].value
    assert "secret detail" not in shown(page)


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "CLAUDE_MODEL"])
def test_a_missing_setting_is_named(store, monkeypatch, name):
    monkeypatch.setattr("app.store.open_store", lambda: store)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("CLAUDE_MODEL", MODEL)
    monkeypatch.setenv(name, "")
    st.cache_resource.clear()
    page = AppTest.from_file(str(APP), default_timeout=15).run()
    assert name in page.error[0].value
    assert "not-a-real-key" not in shown(page)


# --- Settings ---


def test_only_this_computer_can_reach_the_app():
    import tomllib

    settings = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())
    assert settings["server"]["address"] == "localhost"
    assert settings["browser"]["gatherUsageStats"] is False
    assert {"server.address", "browser.gatherUsageStats"} <= set(config.get_config_options())
