"""Contract tests run against a live service: BASE_URL=http://host:port pytest tests/contract."""
import pytest

import contract_api as api


@pytest.fixture(autouse=True)
def fresh_service():
    api.reset()
