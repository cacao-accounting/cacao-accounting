# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1426: la asignación factura/recepción respeta la línea origen vinculada.

Cuando la recepción repite un artículo con tarifas distintas,
`_allocate_invoice_lines` elegía la primera línea por ``item_code`` e ignoraba
la relación documental guardada en la captura. La asignación podía consumir
otra línea (con distinto costo o bodega) de la que el usuario vinculó.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting import create_app
from cacao_accounting.compras.purchase_reconciliation_service import allocate_purchase_invoice_receipt_lines
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    DocumentRelation,
    Entity,
    Item,
    Modules,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseOrder,
    PurchaseReceipt,
    PurchaseReceiptItem,
    UOM,
    Warehouse,
    database,
)

pytestmark = pytest.mark.database

BODEGA_PREFIX = "BOD"


@pytest.fixture(name="repeated_item_scenario")
def repeated_item_scenario_fixture(tmp_path: Path):
    """Recepción con dos líneas del mismo artículo a tarifas 10 y 20."""
    import os

    uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if uri.startswith("sqlite"):
        uri = f"sqlite:///{tmp_path / 'allocation-1426.sqlite'}"
    elif os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    sufijo = uuid4().hex[:6].upper()
    item_code = f"ITEM-{sufijo}"
    bodega = f"{BODEGA_PREFIX}-{sufijo}"
    with app.app_context():
        database.create_all()
        if database.session.execute(select(Currency).filter_by(code="NIO")).scalar_one_or_none() is None:
            database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        if database.session.execute(select(Modules).filter_by(module="purchases")).scalar_one_or_none() is None:
            database.session.add(Modules(module="purchases", default=False, enabled=True))
        if database.session.execute(select(UOM).filter_by(code="EA")).scalar_one_or_none() is None:
            database.session.add(UOM(code="EA", name="Each", is_active=True))
        database.session.add(
            Entity(
                code=f"AL-{sufijo}",
                name="Alfa",
                company_name=f"Compañía Alfa {sufijo}",
                tax_id=f"TAX-{sufijo}",
                currency="NIO",
                enabled=True,
                status="default",
            )
        )
        database.session.flush()
        database.session.add(Item(code=item_code, name="Artículo", item_type="goods", is_stock_item=True, default_uom="EA"))
        database.session.flush()
        database.session.add(
            Warehouse(code=bodega, name="Bodega principal", company=f"AL-{sufijo}", is_group=False, is_active=True)
        )
        database.session.flush()
        proveedor = Party(code=f"SUP-{sufijo}", name="Proveedor", is_supplier=True, is_active=True)
        database.session.add(proveedor)
        database.session.flush()
        orden = PurchaseOrder(
            company=f"AL-{sufijo}",
            document_no=f"PO-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            posting_date=date(2026, 5, 1),
            docstatus=1,
            transaction_currency="NIO",
        )
        database.session.add(orden)
        database.session.flush()
        recepcion = PurchaseReceipt(
            company=f"AL-{sufijo}",
            document_no=f"PR-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            purchase_order_id=orden.id,
            posting_date=date(2026, 5, 2),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(recepcion)
        database.session.flush()
        lineas_recepcion = []
        for tarifa in (Decimal("10"), Decimal("20")):
            linea = PurchaseReceiptItem(
                purchase_receipt_id=recepcion.id,
                item_code=item_code,
                item_name="Artículo",
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="EA",
                rate=tarifa,
                amount=Decimal("5") * tarifa,
                warehouse=bodega,
            )
            database.session.add(linea)
            lineas_recepcion.append(linea)
        database.session.flush()
        factura = PurchaseInvoice(
            company=f"AL-{sufijo}",
            document_type="purchase_invoice",
            document_no=f"PI-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            supplier_invoice_no=f"FAC-{sufijo}",
            posting_date=date(2026, 5, 12),
            docstatus=1,
            purchase_order_id=orden.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(factura)
        database.session.flush()
        linea_factura = PurchaseInvoiceItem(
            purchase_invoice_id=factura.id,
            item_code=item_code,
            item_name="Artículo",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="EA",
            rate=Decimal("20"),
            amount=Decimal("100"),
        )
        database.session.add(linea_factura)
        database.session.flush()
        # Vincula la línea de factura a la segunda línea de recepción (tarifa 20),
        # como haría la captura al importar desde una recepción.
        database.session.add(
            DocumentRelation(
                source_type="purchase_receipt",
                source_id=recepcion.id,
                source_item_id=lineas_recepcion[1].id,
                target_type="purchase_invoice",
                target_id=factura.id,
                target_item_id=linea_factura.id,
                relation_type="billing",
                status="active",
                company=f"AL-{sufijo}",
                qty=Decimal("5"),
                uom="EA",
                rate=Decimal("20"),
                amount=Decimal("100"),
            )
        )
        database.session.commit()
        ids = {
            "receipt_id": recepcion.id,
            "invoice_id": factura.id,
            "invoice_item_id": linea_factura.id,
            "receipt_low_id": lineas_recepcion[0].id,
            "receipt_high_id": lineas_recepcion[1].id,
        }
    yield app, ids
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _active_receipt_item_id(invoice_item_id: str) -> str:
    """Devuelve la línea de recepción realmente asignada a la factura."""
    return database.session.execute(
        select(PurchaseInvoiceReceiptAllocation.receipt_item_id).where(
            PurchaseInvoiceReceiptAllocation.invoice_item_id == invoice_item_id,
            PurchaseInvoiceReceiptAllocation.status == "active",
        )
    ).scalar_one()


def test_la_asignacion_usa_la_linea_vinculada(repeated_item_scenario):
    """La asignación apunta a la línea de recepción enlazada, no a la primera."""
    app, ids = repeated_item_scenario
    with app.app_context():
        allocations = allocate_purchase_invoice_receipt_lines(ids["receipt_id"], ids["invoice_id"])

        assert len(allocations) == 1
        assert allocations[0].receipt_item_id == ids["receipt_high_id"]
        assert _active_receipt_item_id(ids["invoice_item_id"]) == ids["receipt_high_id"]
        registro = database.session.get(PurchaseInvoiceReceiptAllocation, allocations[0].id)
        assert Decimal(str(registro.receipt_amount)) == Decimal("100")


def test_la_linea_no_vinculada_sigue_pendiente(repeated_item_scenario):
    """La primera línea del mismo artículo no se consume por error."""
    app, ids = repeated_item_scenario
    with app.app_context():
        allocate_purchase_invoice_receipt_lines(ids["receipt_id"], ids["invoice_id"])

        consumida = (
            database.session.execute(
                select(PurchaseInvoiceReceiptAllocation.receipt_item_id).where(
                    PurchaseInvoiceReceiptAllocation.status == "active"
                )
            )
            .scalars()
            .all()
        )
        assert ids["receipt_high_id"] in consumida
        assert ids["receipt_low_id"] not in consumida
