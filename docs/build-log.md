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

## 2026-12-22: Test bucket, and a Search consistency experiment

**What:** Created the `tbank_test` bucket (same scopes and collections as `tbank`) by running `CB_BUCKET=tbank_test python docker/setup_couchbase.py`. Then ran a throwaway experiment, kept outside the repo, to see whether a Search vector query can be made to see a document written just before it. Also changed `CLAUDE.md`: `.env.example` may hold non-secret defaults but no secrets.

**Why:** The plan for `couchbase_store.py` uses Search Vector indexes for chunks, facts and cached answers. The shared tests write a document and immediately search for it, so the plan relied on `SearchOptions(consistent_with=MutationState(...))` to make the search wait for its own writes.

**How it works / result:** A temporary Search index on `tbank_test.cache.answers` (vector field `embedding_unit`, 384 dims, `dot_product`, plus a number field). For each consistency mode, the experiment wrote 20 fresh documents, searched for each one immediately, and waited for it to be indexed before the next trial:

| Query | No option | `consistent_with` | `REQUEST_PLUS` |
|---|---|---|---|
| Plain (numeric range) | 6/20 | 5/20 | 0/20 |
| Vector | 2/20 | 6/20 | 6/20 |

All queries returned in about 2 ms, so no mode made the server wait. The installed SDK does forward the mutation state as `scan_vectors` (`couchbase/protocol/classic/_search.py:314`). The effect is the same for plain and vector queries, so it isn't specific to vectors. Documents became searchable within about 0–0.5 s. For unit vectors, the returned `dot_product` score was the raw dot product (1.0 identical, 0.0 orthogonal).

**Docs consulted:**
- [Choose the right vector index](https://docs.couchbase.com/server/8.0/vector-index/use-vector-indexes.html), [vector index best practices](https://docs.couchbase.com/server/8.0/vector-index/vector-index-best-practices.html) (training and the minimum vector count), [create a Search vector index with REST](https://docs.couchbase.com/server/8.0/vector-search/create-vector-search-index-rest-api.html)
- [Python SDK vector search](https://docs.couchbase.com/python-sdk/current/howtos/vector-searching-with-sdk.html), [expiration (8.0)](https://docs.couchbase.com/server/8.0/learn/data/expiration.html)
- Installed SDK 4.7.0 source for `SearchIndex`, `VectorQuery.create(prefilter=...)`, `SearchOptions(consistent_with=...)` and `UpsertOptions(expiry=timedelta)`.

**Follow-up: the index name in the consistency vectors.** The [Search request params page](https://docs.couchbase.com/server/8.0/search/search-request-params.html) shows `ctl.consistency.vectors` keyed by index name, but doesn't say which form of the name. Requests sent with `curl` to the scoped endpoint (`POST :8094/api/bucket/tbank_test/scope/cache/index/<name>/query`, from the [simple Search REST page](https://docs.couchbase.com/server/8.0/search/simple-search-rest-api.html)), 10 fresh documents each:

| `at_plus` vectors keyed by | Plain | Vector |
|---|---|---|
| (no `ctl`) | 3/10 | 4/10 |
| short name `probe_answers_vec` | 4/10 | 4/10 |
| full name `tbank_test.cache.probe_answers_vec` | **10/10** | **10/10** |

With the full name, the server waited (about 60 ms longer). With the short name, it silently ignored the vectors, with no error. Through the SDK, `scope.search("<short name>", ..., consistent_with=...)` behaved like the short-name case (3/10 and 0/10). `cluster.search("tbank_test.cache.<name>", ..., consistent_with=...)` got 10/10 for plain and vector queries, with no warnings.

**Conclusion:** consistency works when the vectors are keyed by the full `bucket.scope.index` name. It looks like the SDK's scoped `search()` keys them by the short name. That's inferred from the matching results: the bytes the SDK sends weren't captured.

**Open questions:**
- ~~Why does the server ignore `consistent_with` and `REQUEST_PLUS` here?~~ **Resolved:** the consistency vectors must be keyed by the full index name (`bucket.scope.index`). The store will call `cluster.search()` with that name. (`REQUEST_PLUS` wasn't retested with the full name.)
- Is the scoped-search behaviour an SDK bug worth reporting? Not checked against Couchbase's issue tracker.
- ~~The pre-filter check (an expired answer must not hide a valid one) wasn't confirmed.~~ **Resolved** in the next entry: `test_expired_answer_does_not_hide_a_valid_one` passes against Couchbase.
- `"similarity": "cosine"` may be supported for Search vector fields from 7.6.4 on. This was seen in a summary of [Search index params](https://docs.couchbase.com/server/8.0/search/search-index-params.html), not in quoted text. We use the approved `dot_product` + unit-vector workaround.

## 2026-12-22: Couchbase store and indexes

**What:**
- `app/store/couchbase_store.py`: `CouchbaseStore`, the Couchbase version of the `Store` interface, and `CouchbaseSettings`, which reads the connection settings.
- `docker/create_indexes.py`: creates five query (GSI) indexes and three Search vector indexes. Safe to re-run.
- `app/store/vectors.py`: the cosine helper, moved out of the in-memory store, plus `unit_vector`.
- `tests/test_store.py` now runs every shared test against both backends. The expiry-clock test now covers Couchbase too.
- New offline tests: `tests/test_vectors.py`, and `tests/test_create_indexes.py`, which checks that the script and the store agree on index names, 384 dimensions and `dot_product`.
- One sentence in `base.py`: searches see the store's own earlier writes, and writes made elsewhere may take a moment to appear.

**Why:** This is the real database behind the interface. The shared tests prove it behaves the same as the in-memory version.

**How it works:**
- **Reads and writes by id** use key-value calls.
- **Lists** (`list_customers`, `recent_turns`) use SQL++ with `REQUEST_PLUS`, so a query sees every earlier write.
- **Similarity searches** go through Search vector indexes: `chunks_vec`, `facts_vec` and `answers_vec`.
  - Each index covers a unit-length copy of the embedding (`embedding_unit`) and uses `dot_product`, which ranks the same as cosine.
  - The documents are then fetched by id, and the score is recomputed as exact cosine from the original `embedding`.
- **Seeing its own writes:** the store keeps the mutation tokens of its writes, per collection. It passes them as `consistent_with` to `cluster.search("bucket.scope.index", ...)`, because the scoped call is ignored (see the previous entry).
- **Deletes** (`replace_chunks`, `delete_memory`, `clear_answers`) find ids with SQL++ and then remove each document by key, because SQL++ `DELETE` returns no mutation tokens.
- **Customer isolation:** facts are pre-filtered inside the search on `customer_id` (a `keyword` field, so only exact matches), and checked again in Python.
- **Cache expiry:**
  1. A pre-filter inside the search skips answers with `expires_at_ms` before the current millisecond, so an expired answer can't take a valid one's place.
  2. Python checks `expires_at > now` on every candidate. It looks at 5 candidates, not 1.
  3. Document expiry is set as well, but only to tidy up. It is rounded up to at least 1 second, because the SDK drops fractions of a second and treats 0 as "never expire" (`couchbase/common/_transforms.py`).
- **Test bucket:** the Couchbase tests use `CB_TEST_BUCKET` and empty it before each test. `delete_everything_for_tests()` refuses any bucket whose name doesn't end in `_test`.
- **All-zero embeddings** are rejected with `ValueError`, because they have no direction to search by.

**Checked:**
- The full suite passes: 46 tests, both backends.
- The Couchbase store tests passed 20 times in a row.
- **Control run:** with `consistent_with` stripped out by a throwaway plugin, 5–7 of the 15 Couchbase tests failed on each of 5 runs. So the tests do catch a broken consistency setup.
- `create_indexes.py` ran twice on `tbank_test`. The first run created everything; the second skipped everything.

**Docs consulted:**
- [Python SDK SQL++](https://docs.couchbase.com/python-sdk/current/howtos/n1ql-queries-with-sdk.html), [Python SDK vector search](https://docs.couchbase.com/python-sdk/current/howtos/vector-searching-with-sdk.html)
- [Search request params (consistency)](https://docs.couchbase.com/server/8.0/search/search-request-params.html), [Search index params](https://docs.couchbase.com/server/8.0/search/search-index-params.html), [default analyzers (`keyword`)](https://docs.couchbase.com/server/8.0/search/default-analyzers-reference.html), [create a Search vector index with REST](https://docs.couchbase.com/server/8.0/vector-search/create-vector-search-index-rest-api.html), [expiration](https://docs.couchbase.com/server/8.0/learn/data/expiration.html)
- Installed SDK 4.7.0 source for `Collection.upsert`/`remove`/`get`, `CollectionQueryIndexManager.create_index(ignore_if_exists=...)`, `ScopeSearchIndexManager`, `TermQuery`, `NumericRangeQuery`, `MutationState` and expiry conversion.

**Open questions:**
- `LIMIT $limit` with a named parameter works (the tests pass), but I didn't find it on a docs page.
- ~~The main `tbank` bucket still needs its indexes.~~ **Done:** `python docker/create_indexes.py` created all 8 in `tbank`.
- `create_indexes.py` never changes an existing index. To change a definition, drop the index first.

## 2026-12-22: Ingestion (policies, FAQ, customers)

**What:**
- `app/ingest.py` (`python -m app.ingest`): chunks the policies and FAQ, embeds them, saves chunks and customers, then clears the answer cache.
- `app/embeddings.py`: an `Embedder` around all-MiniLM-L6-v2.
- `open_store()` in `app/store/__init__.py`, which opens the database named in `.env`.
- Tests in `tests/test_ingest.py`.

**Why:** RAG needs the policy text in the store, with embeddings, and the memory features need the customers.

**How it works:**
- **Sections:** each `##` section becomes one chunk. Its `source` is the file name and its `section` is the heading, which together make the citation. The fictional-data notice and the `#` title aren't stored as chunk text.
- **Size cap:** a section over 150 words is split at paragraph breaks, then sentence ends, then words. The parts keep the heading and get ids ending `-2`, `-3`.
- **Ids** are stable, for example `overdraft.md#grace-period`. A re-run overwrites the same chunks, and `replace_chunks` drops any that no longer exist.
- **What gets embedded:** "Title — Heading" followed by the text. The stored `text` is the plain section body. FAQ chunks keep their `Source:` line.
- **Order of work:** everything is read, chunked and embedded before the first write. A bad file or a model failure leaves the store untouched (tested).
- **Database access:** ingest uses only `Store` methods. `open_store()` imports Couchbase inside the function, so importing `app.store` doesn't load the SDK.

**Checked:**
- The model's own `sentence_bert_config.json` says `max_seq_length: 256` word pieces, and the loaded model reports 256 and 384 dimensions.
- The longest real chunk, CD "Early Withdrawal Penalties", is 164 word pieces including the title and heading, so nothing is cut off.
- 67 tests pass, on both backends.
- `python -m app.ingest` against `tbank` loaded 8 files, 58 chunks (no splits) and 6 customers. A second run left exactly 58 chunks.
- A sample search, "What does it cost if I take money out of my CD early?", returned the matching FAQ entry first (0.668). CD "Partial Withdrawals" came second (0.563).

**Docs consulted:** the installed sentence-transformers 6.3.0 source (`SentenceTransformer.encode`, `get_embedding_dimension`, `max_seq_length`), and the model's downloaded config.

**Open questions:**
- **Leftovers:** chunks of a policy file deleted entirely, and customers removed from `customers.json`, stay in the store. The `Store` interface can't list sources. Accepted for now; a `list_sources()` method would fix it.
- **Policy section ranking:** in the sample search, the policy section "Early Withdrawal Penalties" wasn't in the top 3, behind the FAQ and "Partial Withdrawals". Worth watching once RAG answers are built.
- **Hugging Face check:** each model load checks the Hugging Face Hub without a token, and prints a warning. `HF_HUB_OFFLINE=1` could stop that once the model is cached.
