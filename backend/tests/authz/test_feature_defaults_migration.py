"""The default company is created by m82 even on a brand-new installation."""

import pytest
import sqlalchemy as sa

from alembic import command
from app.authz.registration_queries import DEFAULT_COMPANY_ID
from app.feature_settings import STANDARD_FEATURES, decide, stored_values
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, rls_lab

pytestmark = pytest.mark.integration


def _company(lab: RlsLab) -> dict[str, object]:
    with lab.admin.connect() as conn:
        return conn.scalar(
            sa.text("SELECT settings FROM tenants WHERE id = :id"), {"id": DEFAULT_COMPANY_ID}
        )


def test_fresh_install_bootstrap_company_gets_standard_features() -> None:
    with rls_lab(from_base=True) as lab:
        company = _company(lab)
        assert "feature_defaults" not in company
        for key in STANDARD_FEATURES:
            assert decide(key, stored_values(company)).value is True, key


def test_upgrade_preserves_even_an_empty_existing_company_and_downgrades() -> None:
    with rls_lab(revision="i116_merge_docs_wait_indexes") as lab:
        config = alembic_config(lab.admin_url)
        before = _company(lab)
        assert "feature_defaults" not in before
        command.upgrade(config, "i117_feature_defaults")
        company = _company(lab)
        assert company == {**before, "feature_defaults": "legacy"}
        for key in STANDARD_FEATURES:
            assert decide(key, stored_values(company)).value is False, key
        command.downgrade(config, "i116_merge_docs_wait_indexes")
        assert _company(lab) == before
