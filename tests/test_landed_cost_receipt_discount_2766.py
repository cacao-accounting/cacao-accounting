# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2766: la recepción desde costo de importación conserva el descuento de la OC."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.compras.services import _save_purchase_receipt_items
from cacao_accounting.database import (
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostItem,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    UOM,
    database,
)

FECHA = date(2026, 5, 15)


def _uom() -> str:
    return database.session.execute(select(UOM.code)).scalars().first()


def _landed_cost_from_order(
    *,
    qty: Decimal = Decimal("10"),
    rate: Decimal = Decimal("100"),
    discount_percentage: Decimal | None = None,
    discount_amount: Decimal | None = None,
) -> tuple[ImportLandedCost, ImportLandedCostItem]:
    """OC aprobada con una línea descontada y su costo de importación vinculado."""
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
    database.session.flush()
    landed_item = ImportLandedCostItem(
        import_landed_cost_id=landed.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        qty=qty,
        uom=_uom(),
        rate=rate,
        amount=gross,
    )
    database.session.add(landed_item)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_order",
            source_id=order.id,
            source_item_id=order_item.id,
            target_type="import_landed_cost",
            target_id=landed.id,
            target_item_id=landed_item.id,
            company="cacao",
            qty=qty,
            qty_in_base_uom=qty,
            uom=_uom(),
            amount=gross,
            relation_type="shipment",
            status="active",
        )
    )
    database.session.commit()
    return landed, landed_item


def _receipt_from_landed_cost(
    app, landed: ImportLandedCost, landed_item: ImportLandedCostItem, qty: str
) -> PurchaseReceiptItem:
    """Crea la recepción desde el expediente y devuelve su única línea."""
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
    )
    database.session.add(receipt)
    database.session.commit()
    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "item_name_0": "Articulo Comercial",
            "qty_0": qty,
            "uom_0": _uom(),
            "rate_0": "100",
            "warehouse_0": "BOD01",
            "source_type_0": "import_landed_cost",
            "source_id_0": str(landed.id),
            "source_item_id_0": str(landed_item.id),
        },
    ):
        _save_purchase_receipt_items(receipt.id)
    return database.session.execute(select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)).scalar_one()


def test_recepcion_desde_importacion_hereda_descuento_porcentual(entorno_contable_aislado):
    """10 × 100 con 20 % desde la OC: la recepción guarda 800 y el descuento."""
    landed, landed_item = _landed_cost_from_order(discount_percentage=Decimal("20"))

    item = _receipt_from_landed_cost(entorno_contable_aislado.app, landed, landed_item, "10")

    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("20.000000000")
    assert item.amount == Decimal("800.00")


def test_recepcion_desde_importacion_conserva_bonificacion_total(entorno_contable_aislado):
    """Una línea bonificada al 100 % conserva tarifa positiva e importe cero."""
    landed, landed_item = _landed_cost_from_order(discount_percentage=Decimal("100"))

    item = _receipt_from_landed_cost(entorno_contable_aislado.app, landed, landed_item, "10")

    assert item.rate == Decimal("100.00")
    assert item.discount_percentage == Decimal("100.000000000")
    assert item.amount == Decimal("0.00")


def test_recepcion_desde_importacion_prorratea_descuento_fijo(entorno_contable_aislado):
    """Un descuento fijo de 50 sobre 10 unidades se prorratea al recibir 5."""
    landed, landed_item = _landed_cost_from_order(discount_amount=Decimal("50"))

    item = _receipt_from_landed_cost(entorno_contable_aislado.app, landed, landed_item, "5")

    assert item.discount_amount == Decimal("25.00")
    assert item.amount == Decimal("475.00")


def test_ratio_neto_bruto_alimenta_el_prorrateo_por_valor(entorno_contable_aislado):
    """El prorrateo usa la proporción neta/bruta de cada línea recibida."""
    from types import SimpleNamespace

    from cacao_accounting.accounting_engine.document_builders import _receipt_net_ratios

    del entorno_contable_aislado
    receipt_items = [
        SimpleNamespace(id="pr-1", qty=Decimal("10"), rate=Decimal("100"), amount=Decimal("800")),
        SimpleNamespace(id="pr-2", qty=Decimal("10"), rate=Decimal("100"), amount=Decimal("0")),
    ]
    relations = [
        SimpleNamespace(source_item_id="ilc-1", target_item_id="pr-1"),
        SimpleNamespace(source_item_id="ilc-2", target_item_id="pr-2"),
    ]

    ratios = _receipt_net_ratios(relations, receipt_items)

    assert ratios == {"ilc-1": Decimal("0.8"), "ilc-2": Decimal("0")}
