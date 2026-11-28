# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2300: exposición O2C a partir de líneas reales y flujo de aprobación."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import ApprovalEngine, approved_execution
from cacao_accounting.contabilidad.posting_service import submit_document
from cacao_accounting.database import (
    ApprovalMatrix,
    ApprovalRequest,
    CacaoConfig,
    CompanyParty,
    DocumentRelation,
    Item,
    Modules,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    User,
    UserCompanyAccess,
    database,
)
from cacao_accounting.document_flow import create_document_relation
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import _approved_customer_order_exposure

FECHA = date(2026, 5, 15)

# #2362: en modo escritorio el motor de aprobaciones no crea ApprovalRequest,
# así que el flujo aprobado es exclusivo de Cloud. El job full no define la
# variable y conserva la cobertura de aprobación, posting y exposición.
pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El flujo de aprobación por ApprovalEngine es una función de Cloud.",
)


@pytest.fixture
def flujo_exposicion_real(entorno_contable_aislado):
    """Crea y aprueba orden y factura con líneas reales en una base aislada."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:8]
    item_code = f"EXP-REAL-{sufijo}"
    with app.app_context():
        cliente = Party(code=f"EXP-CLI-{sufijo}", name="Cliente flujo real", is_customer=True, is_active=True)
        database.session.add(cliente)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=cliente.id, is_active=True))
        item = Item(
            code=item_code,
            name="Servicio exposición",
            item_type="service",
            is_stock_item=False,
            is_sale_item=True,
            default_uom="UND",
        )
        database.session.add(item)
        database.session.flush()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            document_no=f"SO-EXP-REAL-{sufijo}",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("300"),
            grand_total=Decimal("300"),
            base_total=Decimal("300"),
            status="open",
        )
        database.session.add(orden)
        database.session.flush()
        orden_linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code=item_code,
            item_name=item.name,
            qty=Decimal("3"),
            qty_in_base_uom=Decimal("3"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("300"),
            base_amount=Decimal("300"),
        )
        database.session.add(orden_linea)
        database.session.flush()
        modulo = database.session.execute(database.select(Modules).filter_by(module="sales")).scalar_one_or_none()
        if modulo is None:
            database.session.add(Modules(module="sales", default=False, enabled=True))
        else:
            modulo.enabled = True
        requester = User(
            id=f"req-{sufijo}",
            user=f"req_{sufijo}",
            name="Solicitante",
            password=b"x",
            classification="user",
            active=True,
            company="cacao",
        )
        database.session.add(requester)
        database.session.flush()
        database.session.add(UserCompanyAccess(user_id=requester.id, company_code="cacao"))
        database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
        database.session.add(
            ApprovalMatrix(
                company_id="cacao",
                document_type="sales_order",
                user_id=actor.id,
                min_amount=Decimal("0"),
                max_amount=None,
                approval_level=1,
                enabled=True,
            )
        )
        database.session.flush()
        solicitud = ApprovalEngine.request_approval(orden, actor=requester)
        assert solicitud is not None
        ApprovalEngine.approve(orden, actor, request=solicitud)
        database.session.commit()
        assert orden.docstatus == 1

        factura = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            document_no=f"SI-EXP-REAL-{sufijo}",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            document_type="sales_invoice",
            is_return=False,
            total=Decimal("100"),
            grand_total=Decimal("100"),
            base_total=Decimal("100"),
        )
        database.session.add(factura)
        database.session.flush()
        from cacao_accounting.database import Accounts

        income_account_id = database.session.execute(
            database.select(Accounts.id).filter_by(entity="cacao", code="4101")
        ).scalar_one()
        factura_linea = SalesInvoiceItem(
            sales_invoice_id=factura.id,
            item_code=item_code,
            item_name=item.name,
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            income_account_id=income_account_id,
        )
        database.session.add(factura_linea)
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(factura, actor.id):
            submit_document(factura)
        database.session.commit()

        exposicion_antes = _approved_customer_order_exposure("cacao", cliente.id)
        create_document_relation(
            source_type="sales_order",
            source_id=orden.id,
            source_item_id=orden_linea.id,
            target_type="sales_invoice",
            target_id=factura.id,
            target_item_id=factura_linea.id,
            qty=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.commit()
        ids = {
            "cliente": cliente.id,
            "orden": orden.id,
            "factura": factura.id,
            "orden_linea": orden_linea.id,
            "factura_linea": factura_linea.id,
            "item": item_code,
            "exposicion_antes": exposicion_antes,
            "exposicion_despues": _approved_customer_order_exposure("cacao", cliente.id),
        }

    yield ids


def test_exposicion_usa_lineas_reales_aprobadas(entorno_contable_aislado, flujo_exposicion_real):
    """La relación real descuenta la exposición después del posting."""
    ids = flujo_exposicion_real
    app = entorno_contable_aislado.app
    with app.app_context():
        assert ids["exposicion_antes"] == Decimal("300")
        assert ids["exposicion_despues"] == Decimal("200")
        assert _approved_customer_order_exposure("cacao", ids["cliente"]) == Decimal("200")
        orden = database.session.get(SalesOrder, ids["orden"])
        assert orden.docstatus == 1
        solicitud = database.session.execute(
            database.select(ApprovalRequest).filter_by(document_id=ids["orden"], document_type="sales_order")
        ).scalar_one()
        assert solicitud.status == "Approved"
        relacion = database.session.execute(
            database.select(DocumentRelation).filter_by(
                target_type="sales_invoice",
                target_id=ids["factura"],
                source_item_id=ids["orden_linea"],
                target_item_id=ids["factura_linea"],
                status="active",
            )
        ).scalar_one()
        assert relacion.source_type == "sales_order"
        assert relacion.source_id == ids["orden"]
