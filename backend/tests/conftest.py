"""Test configuration: deterministic secret and no real infrastructure."""

import os

os.environ.setdefault("JWT_SECRET", "test-secret-that-is-long-enough-0123456789")
os.environ.setdefault("SEED_DEMO", "false")
os.environ.setdefault("DATABASE_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://unused:6379/0")
