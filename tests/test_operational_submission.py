"""Confirmación operativa contra un borrador real del core."""

import pytest
from flask_login import login_user

from cacao_accounting.compras.services import create_purchase_request_draft_via_mcp
from cacao_accounting.database import AccountingPeriod, AuditTrail, CacaoConfig, Item, PurchaseRequest, User, database
from cacao_accounting.document_flow.operational_submission import submit_operational_draft


@pytest.mark.parametrize("revoked", [True, False])
@pytest.mark.parametrize("scenario", ["entorno_contable_aislado", "entorno_contable_postgresql"])
def test_purchase_request_authorization_and_audit(request, scenario, revoked):
    """Revocar durante la validación conserva el borrador sin un evento de aprobación."""
    app = request.getfixturevalue(scenario).app
    app.config["MODO_ESCRITORIO"] = False
    with app.test_request_context("/mcp", method="POST"):
        session = database.session
        admin = session.query(User).filter_by(user="admin").one()
        admin.mcp_autoapproval_consent = True
        admin.classification = "admin"
        flag = session.query(CacaoConfig).filter_by(key="approval_engine_enabled_cacao").first()
        if flag is None:
            flag = CacaoConfig(key="approval_engine_enabled_cacao")
            session.add(flag)
        flag.value = "0"
        session.query(Item).filter_by(code="ART01").one().is_purchase_item = True
        session.commit()
        login_user(admin)
        date = session.query(AccountingPeriod).filter_by(entity="cacao").first().start
        payload = {
            "company_id": "cacao",
            "posting_date": date.isoformat(),
            "transaction_currency": "NIO",
            "lines": [{"item_code": "ART01", "qty": 3, "uom": "UND"}],
        }
        identifier = create_purchase_request_draft_via_mcp(payload, idempotency_key="pr-submit-test")["id"]
        checks = []

        def recheck():
            checks.append(True)
            if revoked and len(checks) == 2:
                raise PermissionError("revoked")

        def confirm():
            return submit_operational_draft("purchase_request", identifier, "cacao", recheck=recheck)

        if revoked:
            with pytest.raises(PermissionError, match="revoked"):
                confirm()
            session.rollback()
        else:
            assert confirm()["docstatus"] == 1
            session.commit()
        assert len(checks) == 2
        assert session.get(PurchaseRequest, identifier).docstatus == int(not revoked)
        events = session.query(AuditTrail).filter_by(document_id=identifier, mcp_autoapprove=True).all()
        assert len(events) == int(not revoked)
        if events:
            assert events[0].mcp_transaction and events[0].actor_user_id == admin.id


@pytest.mark.parametrize("invalid", ["", "unknown", "flase"])
def test_uncertain_policy_is_not_explicit_consent(app, invalid):
    """Una configuración dañada no permite delegar una aprobación."""
    from cacao_accounting.approval_policy import four_eyes_explicitly_disabled

    with app.app_context():
        database.session.add(CacaoConfig(key="approval_engine_enabled_unverified", value=invalid))
        try:
            database.session.flush()
            assert not four_eyes_explicitly_disabled("unverified")
        finally:
            database.session.rollback()


def test_enabling_review_invalidates_prior_delegations(app, authenticated_client, monkeypatch):
    """Un ciclo de revisión entre dos solicitudes invalida activaciones previas."""
    from cacao_accounting.setup.repository import get_setup_value

    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    client = authenticated_client("admin")
    payload = {"action": "save_global", "company": "cacao"}
    with app.app_context():
        before = get_setup_value("approval_delegation_epoch_cacao")
    for enabled in (True, False):
        data = {**payload, "enabled": "on", "require_different_approver": "on"} if enabled else payload
        assert client.post("/settings/approval-matrix?company=cacao", data=data).status_code == 302
    with app.app_context():
        assert get_setup_value("approval_engine_enabled_cacao") == "0"
        epoch = get_setup_value("approval_delegation_epoch_cacao")
        assert epoch and epoch != before
