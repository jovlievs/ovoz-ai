"""Test configuration.

The settings object refuses to build without a database URL and a secret, so
they are supplied here. Nothing in this suite opens a connection -- SQLAlchemy
builds its engine lazily -- which keeps the tests runnable on a machine with
no database at all, including CI.
"""

import os

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://ovoza:test@127.0.0.1:5432/ovoza_test"
)
os.environ.setdefault("SECRET_KEY", "test-secret-not-used-in-production")
os.environ.setdefault("STT_API_URL", "https://stt.example.test/api")
os.environ.setdefault("STT_API_KEY", "")
