# Fernhollow Bank AI Demo

A learning build: a chat assistant for a fictional bank. It answers policy questions using retrieval-augmented generation (RAG) over the bank's policy documents, with citations to the source text. It also keeps a separate memory for each customer, and uses a semantic cache to reuse answers to general policy questions that are close in meaning.

**All data is fictional.** This project is not affiliated with any real bank and uses no real customer data.

## Stack

- Python 3.13
- Couchbase Server Enterprise Edition 8.0.2, running in Docker
- Claude, through the Claude API
- sentence-transformers for local embeddings
- Streamlit for the chat UI

## Status

In progress. Policy answers with citations, customer memory and the chat UI are built. The semantic cache is planned and not built yet.

Built with [Claude Code](https://claude.com/claude-code).
