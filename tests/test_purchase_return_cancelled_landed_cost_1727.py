# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1727: la devolución de compra ignora landed cost anulados.

`_purchase_return_landed_cost_per_unit()` sumaba todas las allocations de los
costos de importación vinculados a la factura, aunque el costo estuviera
anulado (`docstatus=2`). Tras la anulación la capa y el bin ya se revirtieron,
pero el cálculo de devolución seguía cargando ese importe.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.accounting_engine.document_builders import _return_commercial_value
from cacao_accounting.contabilidad.posting_service import (
    _purchase_return_bridge_split,
    _purchase_return_commercial_unit_rate,
    _purchase_return_cost,
    _purchase_return_landed_cost_per_unit,
)
from cacao_accounting.database import (
    ImportLandedCost,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockValuationLayer,
    database,
)

FECHA = date(2026, 5, 20)


def _escenario(app, *, docstatus: int) -> dict[str, str]:
    """Recepción de 10 unidades con una allocation de landed cost por 10."""
    with app.app_context():
        sufijo = uuid4().hex[:6].upper()
        proveedor = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        recepcion = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"PR-1727-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(recepcion)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=recepcion.id,
                item_code="ART01",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.flush()
        linea_recepcion = database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=recepcion.id)
        ).scalar_one()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"PI-1727-{sufijo}",
            purchase_receipt_id=recepcion.id,
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(factura)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=factura.id,
                item_code="ART01",
                item_name="Articulo",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
        )
        landed = ImportLandedCost(
            company="cacao",
            posting_date=FECHA,
            docstatus=docstatus,
            document_no=f"LC-1727-{sufijo}",
            purchase_invoice_id=factura.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            is_reversal=False,
        )
        database.session.add(landed)
        database.session.flush()
        database.session.add(
            LandedCostAllocation(
                company="cacao",
                document_type="import_landed_cost",
                document_id=landed.id,
                document_line_id=linea_recepcion.id,
                item_code="ART01",
                warehouse="BOD01",
                posting_date=FECHA,
                base_amount=Decimal("10"),
                allocated_amount=Decimal("10"),
                final_inventory_cost=Decimal("110"),
                unit_inventory_cost=Decimal("11"),
            )
        )
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                posting_date=FECHA,
                qty=Decimal("10"),
                remaining_qty=Decimal("10"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("100"),
                remaining_stock_value=Decimal("100"),
                voucher_type="purchase_receipt",
                voucher_id=recepcion.id,
            )
        )
        devolucion = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            is_return=True,
            reversal_of=recepcion.id,
            document_no=f"PR-RET-1727-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(devolucion)
        database.session.commit()
        return {"recepcion": recepcion.id, "devolucion": devolucion.id}


def test_el_landed_cost_anulado_no_se_carga_en_la_devolucion(app, entorno_contable):
    """Dos unidades devueltas cuestan 20, no 22, cuando el costo fue anulado."""
    del entorno_contable
    ids = _escenario(app, docstatus=2)
    with app.app_context():
        recepcion = database.session.get(PurchaseReceipt, ids["recepcion"])
        devolucion = database.session.get(PurchaseReceipt, ids["devolucion"])
        linea = SimpleNamespace(item_code="ART01", qty=Decimal("2"), uom="UND")
        documento = SimpleNamespace(company="cacao")

        assert _purchase_return_landed_cost_per_unit(documento, linea, "BOD01", recepcion) == Decimal("0")
        costo, _ = _purchase_return_cost(devolucion, linea, "BOD01", Decimal("2"))
        assert costo == Decimal("20.0000")


def test_el_landed_cost_vigente_se_carga_en_la_devolucion(app, entorno_contable):
    """Con el costo aprobado el prorrateo histórico sigue aplicando."""
    del entorno_contable
    ids = _escenario(app, docstatus=1)
    with app.app_context():
        recepcion = database.session.get(PurchaseReceipt, ids["recepcion"])
        devolucion = database.session.get(PurchaseReceipt, ids["devolucion"])
        linea = SimpleNamespace(item_code="ART01", qty=Decimal("2"), uom="UND")
        documento = SimpleNamespace(company="cacao")

        assert _purchase_return_landed_cost_per_unit(documento, linea, "BOD01", recepcion) == Decimal("1")
        costo, _ = _purchase_return_cost(devolucion, linea, "BOD01", Decimal("2"))
        assert costo == Decimal("22.0000")


def test_division_entre_puente_y_gasto_usa_el_valor_comercial(app, entorno_contable):
    """La devolución de 2 unidades cuesta 22: 20 a puente y 2 a flete no recuperado."""
    del entorno_contable
    ids = _escenario(app, docstatus=1)
    with app.app_context():
        recepcion = database.session.get(PurchaseReceipt, ids["recepcion"])
        devolucion = database.session.get(PurchaseReceipt, ids["devolucion"])
        linea = SimpleNamespace(item_code="ART01", qty=Decimal("2"), qty_in_base_uom=Decimal("2"), uom="UND")

        commercial_rate = _purchase_return_commercial_unit_rate(linea, recepcion)
        costo, _ = _purchase_return_cost(devolucion, linea, "BOD01", Decimal("2"))
        bridge, expense = _purchase_return_bridge_split(costo, commercial_rate * linea.qty_in_base_uom)

        assert commercial_rate == Decimal("10")
        assert _return_commercial_value(devolucion, linea) == Decimal("20")
        assert costo == Decimal("22.0000")
        assert (bridge, expense) == (Decimal("20.0000"), Decimal("2.0000"))
