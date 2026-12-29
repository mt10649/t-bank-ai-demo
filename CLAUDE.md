# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project

**Fernhollow Bank AI demo** is a learning build: a chat assistant for a *fictional* bank. It has three parts:

1. **RAG.** Vector search over the bank's policy documents. Answers cite the source chunks they used.
2. **Per-customer agent memory.** Each customer's conversation turns and extracted facts are stored and recalled.
3. **Semantic cache.** Answers to general policy questions are cached and reused when a new question is close enough in meaning.

The user directs and reviews the work. Claude builds in small steps and explains each one.

## Stack

- **Python 3.13** in `.venv` (activate with `source .venv/bin/activate`). Dependencies are pinned in `requirements.txt`.
- **Couchbase Server Enterprise Edition 8.0.2**, running in Docker.
- **Claude** through the Anthropic API (`anthropic` SDK). The model ID comes from `.env`, not from code.
- **Embeddings**: run locally with `sentence-transformers`, model `all-MiniLM-L6-v2`, **384 dimensions**. Every vector index must use 384 dims.
- **UI**: Streamlit.
- **Tests**: pytest.

### Couchbase layout

Bucket `tbank`:

| Scope.Collection     | Purpose                                              |
|----------------------|------------------------------------------------------|
| `kb.chunks`          | Policy document chunks plus embeddings (RAG source)  |
| `customers.profiles` | Fictional customer profiles                          |
| `memory.turns`       | Per-customer conversation turns                      |
| `memory.facts`       | Per-customer facts extracted from conversations      |
| `cache.answers`      | Semantic cache of general policy answers             |

## Architecture rules

- **One storage interface.** Every database call goes through the abstract interface in `app/store/base.py`. The Couchbase implementation lives in `app/store/couchbase_store.py`. Nothing outside `app/store/` imports the Couchbase SDK or writes SQL++.
  - Exception: setup/admin scripts in `docker/` (creating buckets, scopes, collections and indexes) may use the Couchbase SDK directly. They must not read or write application data; anything the app does at runtime goes through `app/store/base.py`.
- A **Postgres + pgvector** implementation comes later. Keep the interface backend-neutral: no Couchbase-specific types, keyspace names or query strings in method signatures or return values.
- **Cache only general policy answers.** Never write an answer to `cache.answers` if it used customer profile data, memory, or anything specific to one customer. Make that decision explicit in code and cover it with a test.

## Correctness rules

- **Don't work from memory for Couchbase syntax.** Check SQL++ queries, vector index definitions (Search/FTS vector indexes and the 8.0 GSI vector indexes) and Python SDK calls against the official Couchbase **8.0** docs (docs.couchbase.com). Link the page you used in a comment or in the build log. If you can't confirm something, say so plainly; don't guess.
- **Never invent library functions or API syntax.** This covers Couchbase, Anthropic, sentence-transformers, Streamlit and pytest. Check the docs or the installed package source in `.venv` first. For the Anthropic API, use the Claude API docs.
- If the docs and the installed package version disagree, flag it to the user.

## Data and secrets

- **Fictional data only.** Don't use real customer data, real people, or Couchbase internal code or material.
- Secrets live in `.env`, which is gitignored and must **never** be committed or printed.
- `.env.example` lists every variable. It may hold non-secret defaults (such as the local connection string or bucket name) but **no secrets**: passwords and API keys stay blank. Update it whenever a new variable is added.

## Working style

- **Small steps.** Ask before big changes: new dependencies, schema or collection changes, changes to the storage interface, restructuring, or anything hard to undo.
- **Explain before moving on.** After each step, explain in plain language what you built and how it works, then add a dated entry to `docs/build-log.md` that covers what was built, why, how it works, docs consulted, and open questions.
- **Commit at the end of each session** with clear, descriptive messages. Never commit `.env`.
- Before rewriting, replacing or overwriting any working file, commit the current version first. Before any command that overwrites files, check that a backup step succeeded, and stop if it didn't.
- Write or update pytest tests alongside the code they cover.
- Everything the app does must be explainable. Every answer result records its outcome, reason, citations, rejected citations, failed passages, chunks used and token counts, and nothing is hidden or silently dropped.
- Document every live test run in `docs/build-log.md`: date, model, each question, its outcome and reason, tokens and approximate cost. For any failure, include the failed passage and what we changed in response (or why we changed nothing).
- Never change a grounding rule (citations, allow-list, prompt wording) without showing the user the evidence first and logging the change and why.

## Commands

```bash
source .venv/bin/activate
pip install -r requirements.txt
python docker/setup_couchbase.py  # create bucket, scopes, collections (safe to re-run)
python docker/create_indexes.py   # create query + Search vector indexes (safe to re-run)
CB_BUCKET=tbank_test python docker/setup_couchbase.py   # same for the test bucket
CB_BUCKET=tbank_test python docker/create_indexes.py
python -m app.ingest              # load policies, FAQ and customers; clears the answer cache (safe to re-run)
pytest                      # run tests; Couchbase cases need CB_TEST_BUCKET, else they skip
RUN_LIVE_CLAUDE_TESTS=1 pytest tests/test_rag_live.py tests/test_memory_live.py -rP   # real Claude calls: spends API credits
streamlit run streamlit_app.py   # the chat UI, on this computer only; each question spends API credits
```

Update this section as scripts are added (for example Docker startup, bucket/index setup, and document ingestion).
