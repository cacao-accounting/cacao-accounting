# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1726: capitalizar landed cost deja evidencia en el Stock Ledger.

El ajuste de valor actualizaba el bin y creaba una capa de valoración, pero no
registraba ``StockLedgerEntry``; la reconstrucción de bins y la conciliación de
inventario —que suman el Stock Ledger— perdían el costo capitalizado. La
anulación también debe dejar la contrapartida en el subledger.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import func, select

from cacao_accounting.contabilidad.posting_service import (
    _cancel_landed_cost_valuations,
    _persist_single_allocation,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    ImportLandedCost,
    Item,
    Party,
    PurchaseInvoice,
    StockBin,
    StockLedgerBookEntry,
    StockLedgerEntry,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)

FECHA = date(2026, 5, 20)


def _escenario(app) -> dict:
    with app.app_context():
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        bodega = database.session.execute(select(Warehouse).limit(1)).scalar_one()
        proveedor = database.session.execute(select(Party).limit(1)).scalar_one()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no="PI-1726",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(factura)
        database.session.flush()
        documento = ImportLandedCost(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_type="import_landed_cost",
            allocation_method="by_value",
            purchase_invoice_id=factura.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
        )
        database.session.add(documento)
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item.code,
                warehouse=bodega.code,
                actual_qty=Decimal("10"),
                stock_value=Decimal("100"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.flush()
        cuenta_inventario = database.session.execute(
            select(Accounts).filter_by(entity="cacao", code="1109")
        ).scalar_one_or_none()
        if cuenta_inventario is not None:
            database.session.add(
                WarehouseCompanyAccount(
                    warehouse_code=bodega.code,
                    company="cacao",
                    inventory_account_id=cuenta_inventario.id,
                    is_active=True,
                )
            )
        semilla = StockLedgerEntry(
            posting_date=FECHA,
            item_code=item.code,
            warehouse=bodega.code,
            company="cacao",
            qty_change=Decimal("10"),
            qty_after_transaction=Decimal("10"),
            valuation_rate=Decimal("10"),
            stock_value_difference=Decimal("100"),
            stock_value=Decimal("100"),
            voucher_type="purchase_receipt",
            voucher_id="SEED-1726",
        )
        database.session.add(semilla)
        database.session.flush()
        for libro in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
            database.session.add(
                StockLedgerBookEntry(
                    stock_ledger_entry_id=semilla.id,
                    ledger_id=libro.id,
                    posting_date=FECHA,
                    book_currency=libro.currency,
                    book_amount=Decimal("100"),
                    exchange_rate=Decimal("1"),
                )
            )
        database.session.commit()
        return {
            "item": SimpleNamespace(id=item.id, item_code=item.code, warehouse=bodega.code),
            "documento": documento.id,
            "bodega": bodega.code,
            "item_code": item.code,
        }


def _saldo_ledger(app, item_code: str, bodega: str) -> Decimal:
    with app.app_context():
        return database.session.execute(
            select(func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                StockLedgerEntry.item_code == item_code, StockLedgerEntry.warehouse == bodega
            )
        ).scalar_one()


def _ajuste_landed(app, datos: dict) -> None:
    with app.app_context():
        documento = database.session.get(ImportLandedCost, datos["documento"])
        allocation = SimpleNamespace(item_line_id=datos["item"].id, allocated_total=Decimal("10"))
        _persist_single_allocation(
            document=documento,
            allocation=allocation,
            items_by_line_id={str(datos["item"].id): datos["item"]},
            create_valuation_adjustment=True,
        )
        database.session.commit()


def test_el_ajuste_de_landed_cost_se_registra_en_el_ledger(entorno_contable_aislado):
    """El bin, el Stock Ledger y los libros conservan el mismo valor."""
    app = entorno_contable_aislado.app
    datos = _escenario(app)
    _ajuste_landed(app, datos)

    with app.app_context():
        bin_row = database.session.execute(
            select(StockBin).filter_by(item_code=datos["item_code"], warehouse=datos["bodega"])
        ).scalar_one()
        assert bin_row.stock_value == Decimal("110")
        movimientos = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.item_code == datos["item_code"],
                    StockLedgerEntry.warehouse == datos["bodega"],
                    StockLedgerEntry.qty_change == Decimal("0"),
                )
            )
            .scalars()
            .all()
        )
        assert len(movimientos) == 1
        ajuste = movimientos[0]
        assert ajuste.stock_value_difference == Decimal("10")
        assert ajuste.voucher_type == "import_landed_cost"
        libros = (
            database.session.execute(
                select(StockLedgerBookEntry).where(StockLedgerBookEntry.stock_ledger_entry_id == ajuste.id)
            )
            .scalars()
            .all()
        )
        assert libros
        assert {libro.book_amount for libro in libros} == {Decimal("10")}
    assert _saldo_ledger(app, datos["item_code"], datos["bodega"]) == Decimal("110")


def test_la_anulacion_deja_la_contrapartida_en_el_ledger(entorno_contable_aislado):
    """Anular el costo devuelve bin y subledger al valor previo."""
    app = entorno_contable_aislado.app
    datos = _escenario(app)
    _ajuste_landed(app, datos)

    with app.app_context():
        documento = database.session.get(ImportLandedCost, datos["documento"])
        _cancel_landed_cost_valuations(
            documento,
            company="cacao",
            voucher_type="import_landed_cost",
            voucher_id=datos["documento"],
        )
        database.session.commit()

        bin_row = database.session.execute(
            select(StockBin).filter_by(item_code=datos["item_code"], warehouse=datos["bodega"])
        ).scalar_one()
        assert bin_row.stock_value == Decimal("100")
        contrapartidas = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.item_code == datos["item_code"],
                    StockLedgerEntry.qty_change == Decimal("0"),
                    StockLedgerEntry.stock_value_difference == Decimal("-10"),
                )
            )
            .scalars()
            .all()
        )
        assert len(contrapartidas) == 1
        libros = (
            database.session.execute(
                select(StockLedgerBookEntry).where(StockLedgerBookEntry.stock_ledger_entry_id == contrapartidas[0].id)
            )
            .scalars()
            .all()
        )
        assert libros
        assert {libro.book_amount for libro in libros} == {Decimal("-10")}
    assert _saldo_ledger(app, datos["item_code"], datos["bodega"]) == Decimal("100")
