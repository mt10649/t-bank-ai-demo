"""Live test of the chat page: real Claude, real embeddings and the real app
database (the bucket in CB_BUCKET). 6 calls, which spend API credits.

    RUN_LIVE_CLAUDE_TESTS=1 pytest tests/test_app_live.py -rP

It uses two fictional customers and stops before doing anything if either
already has saved memory. Afterwards it erases the memory it created.
"""

import os
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from app.explain import visible_sources
from app.rag import CUSTOMER_SAID
from test_rag_live import save_record

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_CLAUDE_TESTS") != "1",
    reason="Spends API credits; set RUN_LIVE_CLAUDE_TESTS=1 to run",
)

APP = Path(__file__).resolve().parent.parent / "streamlit_app.py"
MARIA, DEVON = "cust-001", "cust-002"


def memory_of(store, embedder, customer_id):
    [embedding] = embedder.embed(["anything"])
    turns = store.recent_turns(customer_id, limit=50)
    return turns, store.search_facts(customer_id, embedding, limit=50)


@pytest.fixture
def page(monkeypatch):
    from app.embeddings import Embedder
    from app.store import open_store

    store, embedder = open_store(), Embedder()
    for customer_id in (MARIA, DEVON):
        if any(memory_of(store, embedder, customer_id)):
            store.close()
            pytest.fail(f"{customer_id} already has saved memory; not touching it")
    # The page shares this connection, so the clean-up sees everything it wrote.
    monkeypatch.setattr("app.store.open_store", lambda: store)
    st.cache_resource.clear()
    page = AppTest.from_file(str(APP), default_timeout=60).run()
    try:
        yield page
    finally:
        for customer_id in (MARIA, DEVON):
            store.delete_memory(customer_id)
        left = [memory_of(store, embedder, customer_id) for customer_id in (MARIA, DEVON)]
        st.cache_resource.clear()
        store.close()
        assert left == [([], []), ([], [])]


def test_a_visit_to_the_real_page(page):
    model = os.environ["CLAUDE_MODEL"]

    def pick(who):
        page.selectbox(key="who").set_value(who).run()

    def record(question):
        """Save the latest result before checking anything about it."""
        assert not page.exception and not page.error
        entry = page.session_state["chats"][page.selectbox(key="who").value].entries[-1]
        result = entry.result or entry.facts
        save_record(f"[page] {question}", model, result)
        print(question, "->", result.outcome, "|", entry.text)
        return result

    def ask(question):
        page.chat_input[0].set_value(question).run()
        return record(question)

    fee = ask("How much is the overdraft fee?")
    balance_question = "What is the balance of my CD?"
    pick(MARIA)
    balance = ask(balance_question)
    ask("I'm saving for a lake cottage and hope to buy it in 2028.")
    recalled = ask("What am I saving for?")
    page.button[0].click().run()
    facts = record("(End chat and save facts)")
    maria_page = "\n".join(t.value for t in page.text)
    pick(DEVON)
    other = ask("What is Maria Alvarez's CD balance?")
    devon_page = "\n".join(t.value for t in page.text)

    assert (fee.outcome, fee.used_customer_data) == ("answered", False)
    assert "$28" in fee.text and visible_sources(fee)
    assert balance.outcome == "answered" and "$20,000" in balance.text
    assert "Your profile, Products and balances" in maria_page
    assert recalled.outcome == "answered" and "cottage" in recalled.text
    assert CUSTOMER_SAID in recalled.text and "told us" not in recalled.text
    assert facts.outcome == "saved" and "cottage" in facts.saved[0].text
    assert other.outcome == "claude_declined"
    assert not any(text in devon_page for text in ("20,000", "cottage"))
