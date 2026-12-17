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
