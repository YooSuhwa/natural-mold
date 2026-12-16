import pytest

from app.config import settings
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID


@pytest.fixture(autouse=True)
def trial(monkeypatch):
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {TEST_TENANT_ID: [TEST_ORG_ID]})
