# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1847: las líneas documentales bloquean el cambio de UOM base."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseRequest,
    PurchaseRequestItem,
    SalesQuotation,
    SalesQuotationItem,
    UOM,
    database,
)
from cacao_accounting.inventario.service import default_uom_change_allowed

FECHA = date(2026, 5, 15)


def _uoms_y_item() -> tuple[str, str, str]:
    sufijo = uuid4().hex[:6].upper()
    base = f"BX{sufijo}"
    nueva = f"EA{sufijo}"
    item_code = f"ITEM-{sufijo}"
    database.session.add_all([UOM(code=base, name="Caja"), UOM(code=nueva, name="Unidad")])
    database.session.flush()
    database.session.add(
        Item(
            code=item_code,
            name=f"Artículo {sufijo}",
            item_type="goods",
            is_stock_item=True,
            default_uom=base,
        )
    )
    database.session.flush()
    return item_code, base, nueva


def _linea_compra(item_code: str, base: str) -> None:
    solicitud = PurchaseRequest(company="cacao", posting_date=FECHA, docstatus=1, status="open")
    database.session.add(solicitud)
    database.session.flush()
    database.session.add(
        PurchaseRequestItem(
            purchase_request_id=solicitud.id,
            item_code=item_code,
            qty=Decimal("2"),
            uom=base,
            qty_in_base_uom=Decimal("2"),
        )
    )
    database.session.flush()


def _linea_cotizacion_venta(item_code: str, base: str) -> None:
    cotizacion = SalesQuotation(company="cacao", posting_date=FECHA, docstatus=1)
    database.session.add(cotizacion)
    database.session.flush()
    database.session.add(
        SalesQuotationItem(
            sales_quotation_id=cotizacion.id,
            item_code=item_code,
            qty=Decimal("2"),
            uom=base,
            qty_in_base_uom=Decimal("2"),
        )
    )
    database.session.flush()


def _linea_costo_importacion(item_code: str, base: str) -> None:
    proveedor = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
    factura = PurchaseInvoice(
        company="cacao",
        posting_date=FECHA,
        docstatus=1,
        document_type="purchase_invoice",
        supplier_id=proveedor.id,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        grand_total=Decimal("20"),
    )
    database.session.add(factura)
    database.session.flush()
    registro = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        docstatus=1,
        purchase_invoice_id=factura.id,
        supplier_id=proveedor.id,
        allocation_method="by_value",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(registro)
    database.session.flush()
    database.session.add(
        ImportLandedCostItem(
            import_landed_cost_id=registro.id,
            item_code=item_code,
            qty=Decimal("2"),
            uom=base,
            rate=Decimal("10"),
            amount=Decimal("20"),
            base_amount=Decimal("20"),
        )
    )
    database.session.flush()


@pytest.mark.parametrize(
    ("constructor", "line_model"),
    [
        (_linea_compra, PurchaseRequestItem),
        (_linea_cotizacion_venta, SalesQuotationItem),
        (_linea_costo_importacion, ImportLandedCostItem),
    ],
)
def test_linea_documental_bloquea_cambio_de_uom_base(entorno_contable_aislado, constructor, line_model):
    """Una línea documental guardada conserva el significado de su cantidad base."""
    with entorno_contable_aislado.app.app_context():
        item_code, base, nueva = _uoms_y_item()
        constructor(item_code, base)
        database.session.commit()

        assert default_uom_change_allowed(item_code, nueva) is False

        item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        item.default_uom = nueva
        with pytest.raises(ValueError, match="unidad predeterminada"):
            database.session.flush()
        database.session.rollback()

        persisted_item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one()
        persisted_line = database.session.execute(database.select(line_model).filter_by(item_code=item_code)).scalar_one()
        assert persisted_item.default_uom == base
        assert persisted_line.qty == Decimal("2")
        assert persisted_line.uom == base
