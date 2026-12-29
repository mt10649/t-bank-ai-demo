"""The chat page.

    streamlit run streamlit_app.py

Pick a fictional customer, or stay signed out for general policy questions.
Under each answer are its sources and a "behind the scenes" panel.

Full results live only in this browser session, because they can hold customer
details and unchecked text. Refreshing the page drops them; saved messages stay.

Text from people, policies or Claude is drawn with st.text, never st.markdown:
Markdown would read "$...$" as maths and let a message change the page.

Docs used:
- https://docs.streamlit.io/develop/api-reference/caching-and-state/st.session_state
- https://docs.streamlit.io/develop/api-reference/caching-and-state/st.cache_resource
- https://docs.streamlit.io/develop/concepts/design/buttons
"""

import logging
import os
import threading
import traceback
from dataclasses import dataclass, field

import streamlit as st
from anthropic import Anthropic, APIError

from app.context import Source, message_sources, profile_text
from app.embeddings import Embedder
from app.explain import (
    check_text,
    cost,
    cost_text,
    sentence_checks,
    usage_text,
    visible_sources,
)
from app.memory import TURN_LIMIT, Conversation, FactResult, remove_long_numbers
from app.rag import RagAnswer, answer_question, read_model
from app.store import Store, open_store
from app.store.base import Turn

SIGNED_OUT = "signed-out"
CLAUDE_DOWN = "Claude couldn't answer just now. Please try again in a moment."
SOMETHING_FAILED = "Something went wrong. Check that Couchbase is running, then try again."


# --- Shared by every browser tab ---


@dataclass(frozen=True)
class Services:
    store: Store
    embedder: Embedder
    client: Anthropic
    model: str
    lock: threading.Lock  # tabs run in separate threads, so one at a time


@st.cache_resource(show_spinner="Connecting...")
def get_services() -> Services:
    store = open_store()  # also loads .env
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise KeyError("Missing setting ANTHROPIC_API_KEY")
    return Services(store, Embedder(), Anthropic(), read_model(), threading.Lock())


def log_error(error: Exception) -> None:
    """Where it failed, in the terminal. Not the message: it may quote data."""
    where = "".join(traceback.format_tb(error.__traceback__))
    logging.getLogger("streamlit_app").error("%s\n%s", type(error).__name__, where)


# --- One chat per customer, kept in this browser session ---


@dataclass
class Entry:
    """One thing in the chat window."""

    role: str  # "user", "assistant", "facts" or "error"
    text: str = ""
    result: RagAnswer | None = None
    facts: FactResult | None = None


@dataclass
class Chat:
    conversation: Conversation | None  # None when signed out
    earlier: list[Turn] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)

    def has_unsaved_messages(self) -> bool:
        for entry in reversed(self.entries):
            if entry.role in ("user", "facts"):
                return entry.role == "user"
        return False


def open_chat(services: Services, who: str) -> Chat:
    if who == SIGNED_OUT:
        return Chat(None)
    with services.lock:
        conversation = Conversation(
            who, services.store, services.embedder, services.client, services.model
        )
        return Chat(conversation, services.store.recent_turns(who, limit=TURN_LIMIT))


def ask(services: Services, chat: Chat, question: str) -> None:
    # Show what is really sent and saved, with long numbers already removed.
    question = remove_long_numbers(question.strip())
    chat.entries.append(Entry("user", question))
    try:
        with services.lock:
            if chat.conversation is None:
                result = answer_question(
                    question, services.store, services.embedder, services.client, services.model
                )
            else:
                result = chat.conversation.ask(question)
    except Exception as error:
        log_error(error)
        text = CLAUDE_DOWN if isinstance(error, APIError) else SOMETHING_FAILED
        chat.entries.append(Entry("error", text))
    else:
        chat.entries.append(Entry("assistant", result.text, result=result))


def end_chat(services: Services, chat: Chat) -> None:
    try:
        with services.lock:
            facts = chat.conversation.end()
    except Exception as error:
        log_error(error)
        text = CLAUDE_DOWN if isinstance(error, APIError) else SOMETHING_FAILED
        chat.entries.append(Entry("error", f"No facts were saved. {text}"))
    else:
        chat.entries.append(Entry("facts", facts=facts))


# --- Drawing ---


def draw_behind_the_scenes(result: RagAnswer, model: str) -> None:
    with st.expander("Behind the scenes"):
        names = ["Result", "Sentences", "Policy chunks", "Memory used", "Raw reply"]
        summary, sentences, chunks, memory, raw = st.tabs(names)
        with summary:
            st.text(
                f"Outcome: {result.outcome}\n"
                f"Reason: {result.reason}\n"
                f"Customer data sent to Claude: {'yes' if result.used_customer_data else 'no'}\n"
                f"Usage: {usage_text(model, result.input_tokens, result.output_tokens)}"
            )
        with sentences:
            checks = sentence_checks(result)
            if not checks:
                st.text("Claude wrote no sentences.")
            for check in checks:
                st.text(check_text(check))
                st.divider()
            for rejected in result.rejected_citations:
                st.text(f"Rejected citation: [{rejected.chunk_id}] {rejected.quote}")
        with chunks:
            if not result.matches:
                st.text("No chunks were found.")
            for match in result.matches:
                st.text(f"{match.score:.3f}  {match.item.id}\n\n{match.item.text}")
                st.divider()
        with memory:
            draw_memory(result)
        with raw:
            st.caption("Unchecked, never shown to customers.")
            st.code(result.reply or "(empty)", language=None, wrap_lines=True)


def draw_memory(result: RagAnswer) -> None:
    context = result.context
    if context is None:
        st.text("None. No customer data was sent.")
        return
    st.markdown("**Profile**")
    st.text(profile_text(context.customer))
    st.markdown("**Saved facts, closest first**")
    if not context.facts:
        st.text("None.")
    for number, match in enumerate(context.facts, start=1):
        fact = match.item
        st.text(
            f"{match.score:.3f}  [fact-{number}] {fact.text}\n"
            f'From: "{fact.source_quote}" ({fact.created_at:%Y-%m-%d})'
        )
    st.markdown("**Recent messages, oldest first**")
    if not context.turns:
        st.text("None.")
    for message in message_sources(context):
        if isinstance(message, Source):
            st.text(f"Customer [{message.id}]: {message.text}")
        else:
            st.text(f"Assistant (can't be cited): {message}")


def draw_facts(facts: FactResult, model: str) -> None:
    with st.container(border=True):
        st.markdown("**Chat ended**")
        st.text(f"{facts.outcome}: {facts.reason}")
        for fact in facts.saved:
            st.text(f'Saved: {fact.text}\nFrom: "{fact.source_quote}"')
        for rejected in facts.rejected_facts:
            st.text(f'Not saved: {rejected.fact}\nFrom: "{rejected.quote}"\nWhy: {rejected.problem}')
        with st.expander("Behind the scenes"):
            st.text(usage_text(model, facts.input_tokens, facts.output_tokens))
            st.caption("Claude's raw reply. Unchecked, never shown to customers.")
            st.code(facts.reply or "(empty)", language=None, wrap_lines=True)


def draw_chat(chat: Chat, model: str) -> None:
    if chat.earlier:
        st.caption("Earlier messages")
        for turn in chat.earlier:
            with st.chat_message(turn.role):
                st.text(turn.text)
        st.caption("This chat")
    for entry in chat.entries:
        if entry.facts is not None:
            draw_facts(entry.facts, model)
        elif entry.role == "error":
            st.error(entry.text)
        else:
            with st.chat_message(entry.role):
                st.text(entry.text)
                if entry.result is not None:
                    if sources := visible_sources(entry.result):
                        st.caption("Sources")
                        st.text("\n".join(sources))
                    draw_behind_the_scenes(entry.result, model)


def draw_totals(chats: dict[str, Chat], model: str) -> None:
    calls = [e.result or e.facts for chat in chats.values() for e in chat.entries]
    used = [(c.input_tokens, c.output_tokens) for c in calls if c is not None]
    costs = [cost(model, *tokens) for tokens in used]
    total = None if None in costs else sum(costs)
    st.caption("This session, all customers")
    st.text(
        f"{sum(i for i, _ in used):,} tokens in, {sum(o for _, o in used):,} out\n"
        f"{cost_text(total)}"
    )


# --- The page ---


def main() -> None:
    st.set_page_config(page_title="Fernhollow Bank assistant", page_icon=":material/chat:")
    st.title("Fernhollow Bank assistant")
    st.caption("A demo. The bank, its policies and its customers are fictional.")

    try:
        services = get_services()
        with services.lock:
            customers = {c.id: c.name for c in services.store.list_customers()}
    except KeyError as missing:  # names a setting, never its value
        st.error(f"{missing.args[0]}. Add it to .env, then reload this page.")
        st.stop()
    except Exception as error:
        log_error(error)
        st.error(SOMETHING_FAILED)
        st.stop()

    chats: dict[str, Chat] = st.session_state.setdefault("chats", {})
    with st.sidebar:
        who = st.selectbox(
            "Customer",
            [SIGNED_OUT, *customers],
            format_func=lambda id: customers.get(id, "Not signed in"),
            key="who",
        )
    if who not in chats:
        try:
            chats[who] = open_chat(services, who)
        except Exception as error:
            log_error(error)
            st.error(SOMETHING_FAILED)
            st.stop()
    chat = chats[who]

    with st.sidebar:
        if chat.conversation is None:
            st.caption("General policy questions only. Nothing is remembered.")
        elif st.button(
            "End chat and save facts",
            disabled=not chat.has_unsaved_messages(),
            help="Asks Claude to pick out up to 3 facts worth remembering. Uses API credits.",
        ):
            with st.spinner("Looking for facts..."):
                end_chat(services, chat)
            st.rerun()
        draw_totals(chats, services.model)

    draw_chat(chat, services.model)
    question = st.chat_input("Ask about fees, rates, policies or your accounts")
    if question and question.strip():
        with st.spinner("Checking the policies..."):
            ask(services, chat, question)
        st.rerun()  # redraw with the answer and the new totals


main()
