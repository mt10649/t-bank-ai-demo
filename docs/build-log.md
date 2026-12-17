# Build log

Plain-language notes on what was built, why, and how it works. Newest entries at the bottom.

## 2026-12-16: Project guidance (CLAUDE.md)

**What:** Added `CLAUDE.md` at the repo root. Claude Code reads it automatically at the start of every session.

**Why:** It records the project's goals, stack, Couchbase layout and working rules in one place, so each session follows the same rules without restating them.

**How it works:** It's a plain Markdown file with no code. Its key rules:
- All database access goes through `app/store/base.py`, so Postgres + pgvector can be added later.
- Couchbase and library syntax must be checked against official docs, not memory.
- Data is fictional only, and secrets stay in `.env`.
- Only general policy answers are cached.

**Open questions:** None yet.

## 2026-12-17: Couchbase bucket, scopes and collections

**What:** Added `docker/setup_couchbase.py`, which creates the `tbank` bucket and the five collections (`kb.chunks`, `customers.profiles`, `memory.turns`, `memory.facts`, `cache.answers`). Tests are in `tests/test_setup_couchbase.py`.

**Why:** Anyone can rebuild the same database structure with one command instead of clicking through the web console.

**How it works:**
- Reads the connection settings from `.env`. Errors name a missing setting but never show values.
- Checks what exists, creates only what's missing, then reads the layout back to verify it. Existing items are never changed.
- Retries briefly after creating a bucket or scope, because a new one may not be usable immediately.
- Bucket settings: 256 MB, no replicas (single node), Magma storage (the 8.0 Enterprise default).
- Creates no indexes.

**Checked:** Ran twice against the local 8.0.2 container. The first run created everything; the second skipped everything.

**Docs consulted:**
- [Python SDK: provisioning cluster resources](https://docs.couchbase.com/python-sdk/current/howtos/provisioning-cluster-resources.html)
- [Python SDK API: buckets](https://docs.couchbase.com/sdk-api/couchbase-python-client/reference/couchbase/management/buckets.html) and [collections](https://docs.couchbase.com/sdk-api/couchbase-python-client/reference/couchbase/management/collections.html)
- [Server 8.0: storage engines](https://docs.couchbase.com/server/8.0/learn/buckets-memory-and-storage/storage-engines.html) and [create bucket REST API](https://docs.couchbase.com/server/8.0/rest-api/rest-bucket-create.html)
- The `storage_backend` argument and the exception import path were confirmed in the installed SDK 4.7.0, because the online pages for them didn't load. The online API reference is for 4.7.1.

**Decision:** This script imports the Couchbase SDK outside `app/store/`. `CLAUDE.md` now allows that for setup/admin scripts in `docker/`, as long as they don't read or write application data.

**Open questions:** None.

## 2026-12-17: Fictional sample data (Phase 1)

**What:** Added seven policy documents in `data/policies/`, a 15-question FAQ in `data/faq.md`, and six customers in `data/customers.json`. Checks are in `tests/test_sample_data.py`.

**Why:** RAG needs documents to search, and customer memory needs customers. Invented data lets us build both without any real bank or customer information.

**How it works:**
- Each policy is split into `##` sections, so an answer can cite a file and section, such as `certificates-of-deposit.md`, Early Withdrawal Penalties.
- Each FAQ answer names the policy section it came from.
- Customer products include details such as term, rate and balance, so personal questions have a specific answer. Maria's 12-month CD, for example, falls under the 180-day penalty.
- Every file starts with a notice that it is fictional. JSON has no comments, so `customers.json` uses a `_notice` field, and the customer list is under `customers`.
- The tests check the notices, the customers, and that every FAQ source points to a real section. They don't check that the numbers in the FAQ match the policies.

**Docs consulted:** None. This step uses no database or library APIs beyond the Python standard library.

**Open questions:** None. The bank's name was settled in the next entry.

## 2026-12-17: Renamed the fictional bank to Fernhollow Bank

**What:** Replaced "T-Bank" with "Fernhollow Bank" in the sample data, README, `CLAUDE.md` and the setup script's description.

**Why:** Real banks use the T-Bank name. A quick web search found no bank called Fernhollow Bank; it was not a trademark check.

**How it works:** Only the text changed. The Couchbase bucket (`tbank`), the GitHub repo and the project folder keep their names.

**Open questions:** None.

## 2026-12-17: Storage interface and in-memory version

**What:** Added the `Store` interface and its data types in `app/store/base.py`, an in-memory version in `app/store/in_memory_store.py`, and tests in `tests/test_store.py`. `pytest.ini` lets the tests import `app`.

**Why:** The app depends on one list of database operations, so Couchbase can later be swapped for Postgres without changing app code. The in-memory version lets us test without a database.

**How it works:**
- `Store` lists the operations for policies, customers, memory and the answer cache. A backend must implement all of them.
- The caller creates embeddings. Scores are cosine similarity, where higher is closer.
- Every memory read or delete needs a customer id, so one customer's memory can't appear in another's search.
- Each cached answer has an `expires_at` time. `find_answer` ignores an answer from that moment on, and an expired answer can't hide a valid one.
- The shared tests run against every backend listed in the `store` fixture. Couchbase and Postgres will be added there.

**Decisions:**
- Old messages are found by recency only. Facts are found by meaning.
- The whole cache is cleared when policies are reloaded. The loading script must call `clear_answers()`.
- Cache expiry is stored as `expires_at` on the answer, not passed as a duration, so every backend checks the same moment.

**Docs consulted:**
- [Manage expiration](https://docs.couchbase.com/server/current/manage/manage-expiration.html) and [view operations](https://docs.couchbase.com/server/current/learn/views/views-operation.html), seen through search summaries only. They say expired documents are removed by a background process, and can stay in a view index until then.

**Open questions:**
- Does the same delay affect SQL++ and vector indexes in 8.0? Not confirmed. The Couchbase version should filter on `expires_at` as well as using document expiry.
- How long should cached answers live? The app will decide when the cache is connected.
- The check that stops personal answers being cached is not built yet. It belongs in the app, before `save_answer` is called.
