"""Deployment checks that do not depend on a hosted service."""
import pytest
from fastapi import HTTPException

from api.database import create_db_engine
from api.services.connectors import resolve_connector


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_hosted_database_selects_installed_driver(scheme):
    engine = create_db_engine(f"{scheme}://localhost/leadlock")
    try:
        assert engine.dialect.driver == "psycopg2"
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["zoho_live", "generic_webhook"])
def test_local_actions_host_rejects_external_connectors(monkeypatch, mode):
    monkeypatch.setenv("LEADLOCK_LOCAL_ACTIONS_ONLY", "1")
    with pytest.raises(HTTPException) as exc:
        resolve_connector(mode, tenant_id="test")
    assert exc.value.status_code == 403
    assert resolve_connector("standalone_csv") is not None
    assert resolve_connector("zoho_sandbox", tenant_id="test") is not None
