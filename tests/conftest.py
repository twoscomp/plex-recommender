import pytest


@pytest.fixture
def chicago_tz(monkeypatch):
    """Run under TZ=America/Chicago, as the engine container does (serve's slots are wall-clock times
    under the process TZ), so schedule tests pass on any host, including one set to UTC."""
    import time
    monkeypatch.setenv("TZ", "America/Chicago")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()
