"""The storage package. App code uses Store (base.py) and open_store() only."""

from pathlib import Path

from app.store.base import Store

ENV_FILE = Path(__file__).resolve().parent.parent.parent / ".env"


def open_store() -> Store:
    """Connect to the database named in .env (real environment variables win).

    The Couchbase import is inside the function, so importing app.store
    doesn't load the Couchbase SDK.
    """
    from dotenv import load_dotenv

    from app.store.couchbase_store import CouchbaseSettings, CouchbaseStore

    load_dotenv(ENV_FILE)
    return CouchbaseStore(CouchbaseSettings.from_env())
