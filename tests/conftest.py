"""Test configuration.

The settings object refuses to build without a database URL and a secret, so
placeholders are supplied when there is no .env to read -- that keeps the
tests that need neither a database nor a network runnable anywhere, including
CI.

When a .env is present its DATABASE_URL is left alone, so the tests that do
need a database run against the development one. They clean up after
themselves and only ever touch accounts on the reserved @ovoza.test domain.
A dedicated test database would be tidier; it needs a role with CREATEDB.
"""

import os
import pathlib

HAS_ENV_FILE = pathlib.Path(".env").exists()

if not HAS_ENV_FILE:
    os.environ.setdefault(
        "DATABASE_URL", "postgresql+psycopg://ovoza:test@127.0.0.1:5432/ovoza_test"
    )

os.environ.setdefault("SECRET_KEY", "test-secret-not-used-in-production")
os.environ.setdefault("STT_API_URL", "https://stt.example.test/api")
os.environ.setdefault("STT_API_KEY", "")
