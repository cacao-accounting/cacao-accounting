# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2076: un rechazo es terminal y no admite acciones posteriores."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalAction,
    ApprovalRequest,
    CacaoConfig,
    GLEntry,
    Party,
    SalesInvoice,
    User,
    database,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El motor de aprobaciones no aplica en modo escritorio.",
)


def _solicitud(app):
    """Create a persisted draft invoice and its pending approval request."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        config = database.session.execute(
            database.select(CacaoConfig).filter_by(key="approval_engine_enabled_cacao")
        ).scalar_one_or_none()
        if config is None:
            database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
        else:
            config.value = "true"
        documento = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            document_no=f"REJ-{suffix}",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("10"),
            total=Decimal("10"),
            outstanding_amount=Decimal("10"),
        )
        database.session.add(documento)
        database.session.flush()
        solicitud = ApprovalRequest(
            document_type="sales_invoice",
            document_id=documento.id,
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Approval",
        )
        database.session.add(solicitud)
        database.session.commit()
        return documento.id, solicitud.id, admin.id


def test_un_segundo_rechazo_observa_la_solicitud_ya_rechazada(app, entorno_contable):
    """La segunda operación falla y no registra una acción duplicada."""
    del entorno_contable
    documento_id, solicitud_id, admin_id = _solicitud(app)

    with app.app_context():
        documento = database.session.get(SalesInvoice, documento_id)
        admin_user = database.session.get(User, admin_id)
        assert documento is not None and admin_user is not None
        ApprovalEngine.reject(documento, admin_user, "Primer rechazo")
        database.session.commit()
        first = database.session.get(ApprovalRequest, solicitud_id)
        assert first is not None and first.status == "Rejected"

        with pytest.raises(ValueError, match="No existe ninguna solicitud|no está pendiente"):
            ApprovalEngine.reject(documento, admin_user, "Segundo rechazo")

        assert database.session.get(ApprovalRequest, solicitud_id).status == "Rejected"
        acciones = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=solicitud_id))
            .scalars()
            .all()
        )
        assert len(acciones) == 1
        assert acciones[0].comments == "Primer rechazo"


def test_un_rechazo_no_revive_al_aprobar(app, entorno_contable):
    """Aprobar tras un rechazo no crea solicitud ni publica el documento."""
    del entorno_contable
    documento_id, solicitud_id, admin_id = _solicitud(app)

    with app.app_context():
        documento = database.session.get(SalesInvoice, documento_id)
        admin_user = database.session.get(User, admin_id)
        assert documento is not None and admin_user is not None
        ApprovalEngine.reject(documento, admin_user, "Rechazo confirmado")
        database.session.commit()

        with pytest.raises(ValueError, match="fue rechazada"):
            ApprovalEngine.approve(documento, admin_user, "Aprobación tardía")

        solicitudes = (
            database.session.execute(database.select(ApprovalRequest).where(ApprovalRequest.document_id == documento.id))
            .scalars()
            .all()
        )
        assert [item.id for item in solicitudes] == [solicitud_id]
        assert solicitudes[0].status == "Rejected"
        acciones = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=solicitud_id))
            .scalars()
            .all()
        )
        assert len(acciones) == 1
        assert acciones[0].action == "reject"
        persisted_invoice = database.session.get(SalesInvoice, documento.id)
        assert persisted_invoice is not None and persisted_invoice.docstatus == 0
        assert database.session.execute(database.select(GLEntry).filter_by(voucher_id=documento.id)).scalars().all() == []
