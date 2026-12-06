# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2063/#1017: una acción desconocida no rechaza una revisión."""

from __future__ import annotations

from cacao_accounting.database import ApprovalAction, ApprovalRequest, AuditTrail, User, database


def test_post_de_revision_con_accion_invalida_no_muta_estado_ni_auditoria(entorno_contable_aislado):
    """#1017: el endpoint rechaza el payload inválido sin crear acción de revisión."""
    application = entorno_contable_aislado.app
    with application.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        req = ApprovalRequest(
            document_type="config_change",
            document_id="sales:invalid-action",
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Approval",
            policy_snapshot={
                "requires_independent": True,
                "module": "admin",
                "preparers": [{"user_id": "preparer", "rank": 1}],
            },
            review_payload={"model": "sales"},
        )
        database.session.add(req)
        database.session.commit()
        req_id = req.id

    client = application.test_client()
    login = client.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"})
    assert login.status_code == 302

    response = client.post(
        "/me/pending-approvals",
        data={"request_id": req_id, "action": "typo"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    with application.app_context():
        persisted = database.session.get(ApprovalRequest, req_id)
        actions = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=req_id)).scalars().all()
        )
        audit_events = (
            database.session.execute(
                database.select(AuditTrail).filter_by(document_type="config_change", document_id="sales:invalid-action")
            )
            .scalars()
            .all()
        )
        assert persisted is not None and persisted.status == "Pending Approval"
        assert actions == []
        assert audit_events == []
