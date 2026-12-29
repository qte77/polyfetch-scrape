import pytest


@pytest.fixture(autouse=True)
def _skip_retry_sleeps(no_sleep: None) -> None:
    """Apply ``no_sleep`` to every test here: hunt() drives the real fetch() chain,
    which retries on 5xx."""
