# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1496: las relaciones documentales no mezclan proveedores.

``create_document_relation`` valida compañía, flujo y líneas; también debe
exigir el mismo tercero comercial cuando origen y destino lo declaran (S2P y
O2C).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask import get_flashed_messages
from sqlalchemy import select

from flask_login import login_user

from cacao_accounting.compras.services import _create_supplier_quotation_from_request
from cacao_accounting.database import (
    CompanyParty,
    DocumentRelation,
    Item,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseQuotation,
    SupplierQuotation,
    UOM,
    User,
    database,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_document_relation


def _documentos(supplier_a: Party, supplier_b: Party) -> tuple[PurchaseOrder, PurchaseReceipt]:
    """Orden aprobada de A y recepción en borrador de B con el mismo artículo."""
    suffix = uuid4().hex[:6]
    item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
    uom = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier_a.id,
        supplier_name=supplier_a.name,
        posting_date=date(2026, 5, 10),
        docstatus=1,
        document_no=f"PO-{suffix}",
    )
    receipt = PurchaseReceipt(
        company="cacao",
        supplier_id=supplier_b.id,
        supplier_name=supplier_b.name,
        posting_date=date(2026, 5, 11),
        docstatus=0,
        document_no=f"PR-{suffix}",
    )
    database.session.add_all([order, receipt])
    database.session.flush()
    order_item = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code=item.code,
        item_name=item.name,
        qty=Decimal("5"),
        qty_in_base_uom=Decimal("5"),
        uom=uom.code,
        rate=Decimal("10"),
        amount=Decimal("50"),
    )
    receipt_item = PurchaseReceiptItem(
        purchase_receipt_id=receipt.id,
        item_code=item.code,
        item_name=item.name,
        qty=Decimal("5"),
        qty_in_base_uom=Decimal("5"),
        uom=uom.code,
        rate=Decimal("10"),
        amount=Decimal("50"),
    )
    database.session.add_all([order_item, receipt_item])
    database.session.flush()
    order_item_id = order_item.id
    receipt_item_id = receipt_item.id
    order._test_item_id = order_item_id
    receipt._test_item_id = receipt_item_id
    return order, receipt


def _crear_relacion(order: PurchaseOrder, receipt: PurchaseReceipt) -> DocumentRelation:
    """Crea la relación de línea orden → recepción."""
    return create_document_relation(
        source_type="purchase_order",
        source_id=order.id,
        source_item_id=order._test_item_id,
        target_type="purchase_receipt",
        target_id=receipt.id,
        target_item_id=receipt._test_item_id,
        qty=Decimal("5"),
        uom="UND",
    )


def _crear_respuesta_rfq(app, proveedor: Party, rfq: PurchaseQuotation) -> tuple[str | None, list[str]]:
    """Envía una respuesta real de proveedor al flujo de creación desde RFQ."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(
            "/supplier-quotation/new",
            method="POST",
            data={
                "from_rfq": rfq.id,
                "company": "cacao",
                "currency": "NIO",
                "supplier_id": proveedor.id,
                "posting_date": "2026-05-12",
                "item_code_0": "ART01",
                "item_name_0": "Artículo de prueba",
                "qty_0": "1",
                "uom_0": "UND",
                "rate_0": "10",
                "amount_0": "10",
            },
        ):
            login_user(admin)
            result = _create_supplier_quotation_from_request()
            messages = [str(message) for message in get_flashed_messages()]
            return result, messages


def test_rechaza_recepcion_de_un_proveedor_distinto(entorno_contable_aislado):
    """Una orden de A no puede relacionarse con una recepción de B."""
    with entorno_contable_aislado.app.app_context():
        supplier_a = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_b = Party(code=f"PRV-B-{uuid4().hex[:6]}", name="Proveedor B", is_supplier=True, is_active=True)
        database.session.add(supplier_b)
        database.session.flush()
        order, receipt = _documentos(supplier_a, supplier_b)

        with pytest.raises(DocumentFlowError, match="otro tercero"):
            _crear_relacion(order, receipt)

        assert database.session.execute(select(DocumentRelation)).scalars().all() == []


def test_acepta_recepcion_del_mismo_proveedor(entorno_contable_aislado):
    """El mismo proveedor conserva el flujo orden → recepción."""
    with entorno_contable_aislado.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        order, receipt = _documentos(supplier, supplier)

        relation = _crear_relacion(order, receipt)

        assert relation.source_id == order.id
        assert relation.target_id == receipt.id
        assert relation.status == "active"


def test_cotizacion_desde_rfq_rechaza_otro_proveedor(entorno_contable_aislado):
    """Una respuesta de RFQ no puede cambiar de proveedor ni persistirse."""
    app = entorno_contable_aislado.app
    with app.app_context():
        proveedor = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        otro = Party(code=f"PRV-RFQ-{uuid4().hex[:6]}", name="Proveedor RFQ", is_supplier=True, is_active=True)
        database.session.add(otro)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=otro.id, is_active=True))
        rfq = PurchaseQuotation(
            company="cacao",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            posting_date=date(2026, 5, 10),
            docstatus=1,
        )
        database.session.add(rfq)
        database.session.commit()
        rfq_id = rfq.id
        otro_id = otro.id

    resultado, mensajes = _crear_respuesta_rfq(app, otro, rfq)
    assert resultado is None
    assert any("mismo proveedor" in mensaje for mensaje in mensajes)

    with app.app_context():
        assert (
            database.session.execute(select(SupplierQuotation).filter_by(purchase_quotation_id=rfq_id)).scalars().all() == []
        )
        proveedor = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        rfq = database.session.get(PurchaseQuotation, rfq_id)
        assert rfq is not None
        resultado, mensajes = _crear_respuesta_rfq(app, proveedor, rfq)
        assert resultado is not None
        assert any("correctamente" in mensaje for mensaje in mensajes)

        respuesta = database.session.execute(select(SupplierQuotation).filter_by(purchase_quotation_id=rfq_id)).scalar_one()
        assert respuesta.supplier_id == proveedor.id
        assert respuesta.supplier_id != otro_id
