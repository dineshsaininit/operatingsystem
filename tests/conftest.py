"""Point every test at a throwaway SQLite file, never the real database.

This runs before any app module is imported, and the fixtures in the tests wipe
the database, so a set environment variable here beats the one in .env.
"""
import os
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["ADMIN_USERNAME"] = "boss"
os.environ["ADMIN_PASSWORD"] = "boss-password"
