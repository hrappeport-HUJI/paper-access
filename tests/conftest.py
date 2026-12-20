import pytest

from paper_access import routes, tokens


@pytest.fixture(autouse=True, scope="session")
def no_vocabulary_download():
    """Tests may use a vocabulary already on disk but never fetch one."""
    tokens._state["next_fetch"] = float("inf")
    yield


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Every test runs offline and never launches a real browser."""

    def refuse(*a, **kw):
        pytest.fail("network request in a test")

    monkeypatch.setenv("PAPER_ACCESS_NO_BROWSER", "1")
    monkeypatch.setattr(routes.requests, "Session", refuse)
