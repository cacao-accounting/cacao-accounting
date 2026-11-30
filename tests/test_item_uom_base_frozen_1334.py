# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1334: una línea histórica impide cambiar la UOM base del artículo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    Item,
    Party,
    PurchaseQuotation,
    PurchaseQuotationItem,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    StockLedgerEntry,
    SupplierQuotation,
    SupplierQuotationItem,
    Warehouse,
    database,
)
from cacao_accounting.inventario.service import default_uom_change_allowed


def test_solicitud_de_venta_bloquea_cambio_de_uom_base(entorno_contable):
    """La solicitud guarda cantidad/UOM y debe contar como evidencia histórica."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        item = Item(
            code=f"ART-1334-{suffix}",
            name="Artículo 1334",
            item_type="goods",
            is_stock_item=True,
            default_uom="UND",
        )
        request = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            customer_id=customer.id,
            customer_name=customer.name,
        )
        database.session.add_all([item, request])
        database.session.flush()
        database.session.add(
            SalesRequestItem(
                sales_request_id=request.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
            )
        )
        database.session.commit()

        assert default_uom_change_allowed(item.code, "CAJA") is False


@pytest.mark.parametrize(
    ("header_model", "item_model", "fk_field"),
    [
        (PurchaseQuotation, PurchaseQuotationItem, "purchase_quotation_id"),
        (SupplierQuotation, SupplierQuotationItem, "supplier_quotation_id"),
        (SalesQuotation, SalesQuotationItem, "sales_quotation_id"),
    ],
)
def test_cotizaciones_historicas_bloquean_cambio_de_uom(entorno_contable, header_model, item_model, fk_field):
    """Cada tabla de cotización conserva evidencia de la UOM base usada."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        item = Item(
            code=f"ART-1334-Q-{suffix}",
            name="Artículo cotización 1334",
            item_type="goods",
            is_stock_item=True,
            default_uom="UND",
        )
        header = header_model(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
        )
        database.session.add_all([item, header])
        database.session.flush()
        database.session.add(
            item_model(
                **{fk_field: header.id},
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("20"),
            )
        )
        database.session.commit()

        assert default_uom_change_allowed(item.code, "CAJA") is False


def test_movimiento_cancelado_bloquea_cambio_de_uom(entorno_contable):
    """El ledger bajo lapida sigue siendo evidencia de la UOM historica."""
    with entorno_contable.app.app_context():
        suffix = uuid4().hex[:6]
        item = Item(
            code=f"ART-1307-{suffix}",
            name="Artículo 1307",
            item_type="goods",
            is_stock_item=True,
            default_uom="UND",
        )
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        database.session.add(item)
        database.session.flush()
        database.session.add(
            StockLedgerEntry(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                posting_date=date(2026, 5, 15),
                qty_change=Decimal("10"),
                stock_value_difference=Decimal("100"),
                voucher_type="stock_entry",
                voucher_id=f"STOCK-1307-{suffix}",
                is_cancelled=True,
            )
        )
        database.session.commit()

        assert default_uom_change_allowed(item.code, "CAJA") is False
