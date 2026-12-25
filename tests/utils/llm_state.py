"""Fixture for tests that build or use LLM clients; a folder's conftest imports it."""

import pytest

from muse.utils.llm_config import clear_llm_clients


@pytest.fixture(autouse=True)
def fresh_llm_state():
    """Clients, failure counts, health cache and request gates are process-wide."""
    clear_llm_clients()
    yield
    clear_llm_clients()
