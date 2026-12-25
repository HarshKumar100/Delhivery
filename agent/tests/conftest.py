import pytest

from app.config import settings


@pytest.fixture(autouse=True)
def _set_test_phone_hash_secret(monkeypatch):
    """Ensure unit tests have a deterministic test-only PHONE_HASH_SECRET."""
    if not settings.phone_hash_secret:
        monkeypatch.setattr(settings, "phone_hash_secret", "pytest-only-test-secret-key")
