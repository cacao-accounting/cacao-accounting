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
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.compras.services import _validate_supplier_quotation_supplier
from cacao_accounting.database import (
    DocumentRelation,
    Item,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    UOM,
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


def test_cotizacion_desde_rfq_rechaza_otro_proveedor() -> None:
    """El vínculo directo RFQ → cotización conserva el proveedor del origen."""
    source = SimpleNamespace(supplier_id="PROV-A")

    with pytest.raises(DocumentFlowError, match="mismo proveedor"):
        _validate_supplier_quotation_supplier(source, "PROV-B")

    _validate_supplier_quotation_supplier(source, "PROV-A")
    _validate_supplier_quotation_supplier(SimpleNamespace(supplier_id=None), "PROV-B")
