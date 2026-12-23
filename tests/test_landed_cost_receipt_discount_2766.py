# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2766: el costo de importación conserva el valor neto del descuento comercial."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.compras.services import _save_import_landed_cost_item
from cacao_accounting.database import (
    ImportLandedCost,
    ImportLandedCostItem,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    UOM,
    database,
)
from cacao_accounting.document_flow import project_source_line

FECHA = date(2026, 5, 15)


def _uom() -> str:
    return database.session.execute(select(UOM.code)).scalars().first()


def _order_line(
    *,
    qty: Decimal = Decimal("10"),
    rate: Decimal = Decimal("100"),
    discount_percentage: Decimal | None = None,
    discount_amount: Decimal | None = None,
) -> tuple[ImportLandedCost, PurchaseOrderItem]:
    """OC aprobada con una línea descontada y su expediente de importación."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    gross = qty * rate
    net = gross - (gross * (discount_percentage or Decimal("0")) / Decimal("100"))
    if discount_amount is not None:
        net = gross - discount_amount
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
    )
    database.session.add(order)
    database.session.flush()
    order_item = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        description="Articulo Comercial",
        qty=qty,
        qty_in_base_uom=qty,
        uom=_uom(),
        rate=rate,
        amount=net,
        base_rate=rate,
        base_amount=net,
        discount_percentage=discount_percentage,
        discount_amount=discount_amount,
        warehouse="BOD01",
    )
    database.session.add(order_item)
    landed = ImportLandedCost(
        company="cacao",
        posting_date=FECHA,
        purchase_order_id=order.id,
        docstatus=1,
        allocation_method="by_value",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(landed)
    database.session.commit()
    return landed, order_item


def _save_line(landed: ImportLandedCost, order_item: PurchaseOrderItem, qty: str = "10") -> ImportLandedCostItem:
    """Guarda la línea del expediente desde el formulario hidratado de la OC."""
    _save_import_landed_cost_item(
        landed,
        {
            "item_code": "ART01",
            "item_name": "Articulo Comercial",
            "qty": qty,
            "uom": _uom(),
            "rate": "100",
            "source_type": "purchase_order",
            "source_id": str(order_item.purchase_order_id),
            "source_item_id": str(order_item.id),
        },
    )
    database.session.flush()
    return (
        database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id).order_by(ImportLandedCostItem.id.desc())
        )
        .scalars()
        .first()
    )


def test_expediente_guarda_tarifa_neta_con_descuento_porcentual(entorno_contable_aislado):
    """10 × 100 con 20 %: la línea del expediente vale 80 por unidad, no 100."""
    del entorno_contable_aislado
    landed, order_item = _order_line(discount_percentage=Decimal("20"))

    item = _save_line(landed, order_item)

    assert item.rate == Decimal("80.00000000")
    assert item.amount == Decimal("800.00000000")


def test_expediente_prorratea_descuento_fijo_por_unidad(entorno_contable_aislado):
    """Un descuento fijo de 50 sobre 10 unidades deja la unidad en 95."""
    del entorno_contable_aislado
    landed, order_item = _order_line(discount_amount=Decimal("50"))

    item = _save_line(landed, order_item)

    assert item.rate == Decimal("95.00000000")
    assert item.amount == Decimal("950.00000000")


def test_expediente_acepta_bonificacion_total(entorno_contable_aislado):
    """Una línea bonificada al 100 % conserva tarifa cero en el expediente."""
    del entorno_contable_aislado
    landed, order_item = _order_line(discount_percentage=Decimal("100"))

    item = _save_line(landed, order_item)

    assert item.rate == Decimal("0.00000000")
    assert item.amount == Decimal("0.00000000")


def test_recepcion_hidratada_desde_expediente_usa_el_neto(entorno_contable_aislado):
    """La grilla de recepción recibe la tarifa neta y el importe ya descontado."""
    del entorno_contable_aislado
    landed, order_item = _order_line(discount_percentage=Decimal("20"))
    item = _save_line(landed, order_item)

    payload = project_source_line("import_landed_cost", str(landed.id), item, "purchase_receipt")

    assert Decimal(payload["rate"]) == Decimal("80")
    assert Decimal(payload["amount"]) == Decimal("800")
