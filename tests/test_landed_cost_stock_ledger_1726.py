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
from uuid import uuid4

from sqlalchemy import func, select

from cacao_accounting.contabilidad.posting_service import post_import_landed_cost
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    ImportLandedCost,
    Item,
    Party,
    PurchaseInvoice,
    StockBin,
    StockLedgerBookEntry,
    StockLedgerEntry,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)

FECHA = date(2026, 5, 20)


def _configurar_cuentas(bodega: Warehouse, sufijo: str) -> Accounts:
    """Configura cuentas de posting válidas y devuelve la cuenta del cargo."""
    inventario = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
    cuenta_cargo = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    # Aísla el contrato del voucher de las restricciones por tipo de cuenta.
    inventario.account_type = None
    puente = Accounts(
        entity="cacao",
        code=f"LCB{sufijo}",
        name="Puente de landed cost",
        classification="liability",
        account_type=None,
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(puente)
    database.session.flush()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.bridge_account_id = puente.id
    cuenta_bodega = database.session.execute(
        select(WarehouseCompanyAccount).filter_by(warehouse_code=bodega.code, company="cacao")
    ).scalar_one_or_none()
    if cuenta_bodega is None:
        cuenta_bodega = WarehouseCompanyAccount(
            warehouse_code=bodega.code,
            company="cacao",
            inventory_account_id=inventario.id,
            is_active=True,
        )
        database.session.add(cuenta_bodega)
    else:
        cuenta_bodega.inventory_account_id = inventario.id
        cuenta_bodega.is_active = True
    return cuenta_cargo


def _escenario(app) -> dict:
    """Crea un costo importado contabilizable sobre inventario existente."""
    sufijo = uuid4().hex[:6]
    with app.app_context():
        item = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        bodega = database.session.execute(select(Warehouse).limit(1)).scalar_one()
        proveedor = database.session.execute(select(Party).limit(1)).scalar_one()
        cuenta_cargo = _configurar_cuentas(bodega, sufijo)
        uom = database.session.execute(select(UOM).filter_by(code=item.default_uom)).scalar_one()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"PI-1726-{sufijo}",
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
            total_base_amount=Decimal("100"),
            total_charges_amount=Decimal("10"),
            total_inventory_value=Decimal("110"),
            grand_total=Decimal("110"),
        )
        database.session.add(documento)
        database.session.flush()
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
        linea = ImportLandedCostItem(
            import_landed_cost_id=documento.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal("10"),
            uom=uom.code,
            rate=Decimal("10"),
            amount=Decimal("100"),
            base_rate=Decimal("10"),
            base_amount=Decimal("100"),
            warehouse=bodega.code,
        )
        database.session.add(linea)
        database.session.add(
            ImportLandedCostCharge(
                import_landed_cost_id=documento.id,
                concept="Flete",
                charge_type="charge",
                amount=Decimal("10"),
                accounting_treatment="capitalizable_inventory_cost",
                account_id=cuenta_cargo.id,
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
            voucher_id=f"SEED-1726-{sufijo}",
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
        usuario_id = database.session.execute(select(User.id).filter_by(user="admin")).scalar_one()
        database.session.commit()
        return {
            "documento": documento.id,
            "bodega": bodega.code,
            "item_code": item.code,
            "usuario": usuario_id,
        }


def _saldo_ledger(app, item_code: str, bodega: str) -> Decimal:
    with app.app_context():
        return database.session.execute(
            select(func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
                StockLedgerEntry.company == "cacao",
                StockLedgerEntry.item_code == item_code,
                StockLedgerEntry.warehouse == bodega,
            )
        ).scalar_one()


def test_el_ajuste_de_landed_cost_se_registra_en_el_ledger(entorno_contable_aislado):
    """El posting del documento persiste el ajuste en el Stock Ledger."""
    app = entorno_contable_aislado.app
    datos = _escenario(app)

    with app.app_context():
        documento = database.session.get(ImportLandedCost, datos["documento"])
        actor = database.session.get(User, datos["usuario"])
        with audit_actor(str(actor.id), "Prueba de posting landed cost"):
            post_import_landed_cost(documento)
        database.session.commit()

        bin_row = database.session.execute(
            select(StockBin).filter_by(item_code=datos["item_code"], warehouse=datos["bodega"])
        ).scalar_one()
        assert bin_row.stock_value == Decimal("110")
        movimientos = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.company == "cacao",
                    StockLedgerEntry.item_code == datos["item_code"],
                    StockLedgerEntry.warehouse == datos["bodega"],
                    StockLedgerEntry.qty_change == Decimal("0"),
                    StockLedgerEntry.voucher_type == "import_landed_cost",
                    StockLedgerEntry.voucher_id == datos["documento"],
                )
            )
            .scalars()
            .all()
        )
        assert len(movimientos) == 1
        ajuste = movimientos[0]
        assert (
            ajuste.qty_after_transaction,
            ajuste.valuation_rate,
            ajuste.stock_value_difference,
            ajuste.stock_value,
            ajuste.is_cancelled,
            ajuste.is_reversal,
        ) == (Decimal("10"), Decimal("11"), Decimal("10"), Decimal("110"), False, False)
        libros = (
            database.session.execute(
                select(StockLedgerBookEntry).where(StockLedgerBookEntry.stock_ledger_entry_id == ajuste.id)
            )
            .scalars()
            .all()
        )
        libros_activos = database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars().all()
        assert {libro.ledger_id: (libro.book_currency, libro.book_amount, libro.exchange_rate) for libro in libros} == {
            libro.id: (libro.currency, Decimal("10"), Decimal("1")) for libro in libros_activos
        }
    assert _saldo_ledger(app, datos["item_code"], datos["bodega"]) == Decimal("110")
