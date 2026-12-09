import pytest

from backend import response_cache


@pytest.fixture(autouse=True)
def _no_shared_response_cache(monkeypatch):
    """Tests reuse URLs with different mocked data; a response cached by one
    test must not answer the next. tests/test_burst_queue.py turns it on."""
    response_cache.clear()
    monkeypatch.setattr(response_cache, "RESPONSE_CACHE_TTL_S", 0)
    yield
    response_cache.clear()
