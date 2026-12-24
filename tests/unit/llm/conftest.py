import pytest

from muse.utils.llm_config import clear_llm_clients


@pytest.fixture(autouse=True)
def _fresh_llm_state():
    """Clients, failure counts, health cache and request gates are process-wide."""
    clear_llm_clients()
    yield
    clear_llm_clients()
