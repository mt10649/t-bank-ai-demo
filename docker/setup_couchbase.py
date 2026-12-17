"""Create the Couchbase bucket, scopes and collections for the Fernhollow Bank demo.

Run from anywhere, with the virtual environment active:

    python docker/setup_couchbase.py

Safe to run repeatedly: anything that already exists is left untouched.
Creates no indexes.

Docs used:
- Buckets, scopes and collections from the Python SDK:
  https://docs.couchbase.com/python-sdk/current/howtos/provisioning-cluster-resources.html
- Storage engines and minimum bucket memory (Server 8.0):
  https://docs.couchbase.com/server/8.0/learn/buckets-memory-and-storage/storage-engines.html
"""

import os
import sys
import time
from datetime import timedelta
from pathlib import Path

from couchbase.auth import PasswordAuthenticator
from couchbase.cluster import Cluster
from couchbase.diagnostics import ServiceType
from couchbase.exceptions import (
    AuthenticationException,
    BucketAlreadyExistsException,
    BucketDoesNotExistException,
    CollectionAlreadyExistsException,
    CouchbaseException,
    ScopeAlreadyExistsException,
    ScopeNotFoundException,
)
from couchbase.management.buckets import (
    BucketType,
    CreateBucketSettings,
    StorageBackend,
)
from couchbase.options import ClusterOptions, WaitUntilReadyOptions
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
REQUIRED_VARS = ("CB_CONNSTR", "CB_USERNAME", "CB_PASSWORD", "CB_BUCKET")

BUCKET_RAM_MB = 256
READY_TIMEOUT_SECONDS = 30
RETRY_DELAY_SECONDS = 0.5

# scope name -> collection names
LAYOUT = {
    "kb": ["chunks"],
    "customers": ["profiles"],
    "memory": ["turns", "facts"],
    "cache": ["answers"],
}


class SetupError(Exception):
    """A problem the user can act on. Messages must never contain secrets."""


def load_config():
    """Read connection settings from .env (real environment variables win)."""
    load_dotenv(ENV_FILE)
    missing = [name for name in REQUIRED_VARS if not os.getenv(name)]
    if missing:
        raise SetupError(f"Missing settings in .env: {', '.join(missing)}")
    return {name: os.environ[name] for name in REQUIRED_VARS}


def connect(config):
    auth = PasswordAuthenticator(config["CB_USERNAME"], config["CB_PASSWORD"])
    cluster = Cluster.connect(config["CB_CONNSTR"], ClusterOptions(auth))
    cluster.wait_until_ready(
        timedelta(seconds=READY_TIMEOUT_SECONDS),
        WaitUntilReadyOptions(service_types=[ServiceType.KeyValue]),
    )
    return cluster


def retry(action, retry_on):
    """Call action() until it stops raising retry_on, or the timeout passes.

    Couchbase can accept a create request slightly before the new bucket or
    scope is usable, so the next step may need a few attempts.
    """
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while True:
        try:
            return action()
        except retry_on:
            if time.monotonic() >= deadline:
                raise
            time.sleep(RETRY_DELAY_SECONDS)


def ensure_bucket(cluster, name):
    manager = cluster.buckets()
    try:
        existing = manager.get_bucket(name)
        print(f"[skip]   bucket {name} already exists ({existing.ram_quota_mb} MB)")
        return
    except BucketDoesNotExistException:
        pass

    try:
        manager.create_bucket(
            CreateBucketSettings(
                name=name,
                bucket_type=BucketType.COUCHBASE,
                ram_quota_mb=BUCKET_RAM_MB,
                num_replicas=0,  # one local node, so nowhere to put a replica
                storage_backend=StorageBackend.MAGMA,  # 8.0 EE default, made explicit
            )
        )
        print(f"[create] bucket {name} ({BUCKET_RAM_MB} MB, no replicas)")
    except BucketAlreadyExistsException:
        print(f"[skip]   bucket {name} already exists")


def list_collections(manager):
    """Return {scope name: set of collection names} as the server sees it."""
    return {
        scope.name: {collection.name for collection in scope.collections}
        for scope in manager.get_all_scopes()
    }


def ensure_collections(manager):
    # The first listing doubles as the "is the new bucket ready?" check.
    existing = retry(lambda: list_collections(manager), CouchbaseException)

    for scope, collections in LAYOUT.items():
        if scope in existing:
            print(f"[skip]   scope {scope} already exists")
        else:
            try:
                manager.create_scope(scope)
                print(f"[create] scope {scope}")
            except ScopeAlreadyExistsException:
                print(f"[skip]   scope {scope} already exists")

        for collection in collections:
            path = f"{scope}.{collection}"
            if collection in existing.get(scope, set()):
                print(f"[skip]   collection {path} already exists")
                continue
            try:
                retry(
                    lambda: manager.create_collection(scope, collection),
                    ScopeNotFoundException,
                )
                print(f"[create] collection {path}")
            except CollectionAlreadyExistsException:
                print(f"[skip]   collection {path} already exists")


def missing_collections(manager):
    existing = list_collections(manager)
    return [
        f"{scope}.{collection}"
        for scope, collections in LAYOUT.items()
        for collection in collections
        if collection not in existing.get(scope, set())
    ]


def verify(manager):
    """Re-read the layout from the server and confirm everything is there."""
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while missing := missing_collections(manager):
        if time.monotonic() >= deadline:
            raise SetupError(f"Still missing after setup: {', '.join(missing)}")
        time.sleep(RETRY_DELAY_SECONDS)
    total = sum(len(collections) for collections in LAYOUT.values())
    print(f"[ok]     verified {len(LAYOUT)} scopes and {total} collections")


def main():
    try:
        config = load_config()
        print("Connecting to Couchbase...")
        cluster = connect(config)
        try:
            bucket_name = config["CB_BUCKET"]
            ensure_bucket(cluster, bucket_name)
            manager = cluster.bucket(bucket_name).collections()
            ensure_collections(manager)
            verify(manager)
        finally:
            cluster.close()
    except SetupError as error:
        print(f"[error]  {error}", file=sys.stderr)
        return 1
    except AuthenticationException:
        print("[error]  Login refused. Check CB_USERNAME and CB_PASSWORD.", file=sys.stderr)
        return 1
    except CouchbaseException as error:
        # Type name only: full SDK errors carry connection details.
        print(
            f"[error]  Couchbase reported {type(error).__name__}. "
            "Is the container running and the cluster initialised?",
            file=sys.stderr,
        )
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
