# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#759: una devolución física posteada conserva la valoración original.

La recepción original deja una capa histórica. La devolución aprobada debe
agregar capas compensatorias y movimientos de Stock Ledger/GL sin reescribir
la capa original ni su valoración por libro.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.compras.services import _persist_purchase_reversal_relation
from cacao_accounting.contabilidad.cancellation_service import active_cancellation_dependencies
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    cancel_document,
    post_delivery_note,
    post_purchase_receipt,
    submit_document,
)
from cacao_accounting.database import (
    Accounts,
    ARAPLedgerEntry,
    Book,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    Entity,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseCreditNoteAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger

ITEM_CODE = "ART01"
WAREHOUSE_CODE = "BOD01"
UOM_CODE = "UND"
SUPPLIER_CODE = "PRV001"


def _seed_bridge_and_warehouse_account(entorno) -> None:
    """Ensure the purchase bridge and warehouse inventory accounts are mapped."""
    defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    bridge_account = database.session.execute(
        database.select(Accounts).filter_by(entity="cacao", code="2103")
    ).scalar_one_or_none()
    if bridge_account is None:
        bridge_account = Accounts(
            entity="cacao",
            code="2103",
            name="Puente de compras",
            classification="liability",
            account_type="bridge",
        )
        database.session.add(bridge_account)
        database.session.flush()
    inventory_account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
    defaults.bridge_account_id = bridge_account.id
    mapping = database.session.execute(
        database.select(WarehouseCompanyAccount).filter_by(warehouse_code=WAREHOUSE_CODE, company="cacao")
    ).scalar_one_or_none()
    if mapping is None:
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=WAREHOUSE_CODE,
                company="cacao",
                inventory_account_id=inventory_account.id,
            )
        )
    else:
        mapping.inventory_account_id = inventory_account.id
    database.session.commit()


def _receipt(*, is_return: bool, reversal_of: str | None, qty: str, amount: str) -> PurchaseReceipt:
    """Persist one approved purchase receipt or physical return."""
    supplier = database.session.execute(database.select(Party).filter_by(code=SUPPLIER_CODE)).scalar_one()
    item = database.session.execute(database.select(Item).filter_by(code=ITEM_CODE)).scalar_one()
    uom = database.session.execute(database.select(UOM).filter_by(code=UOM_CODE)).scalar_one()
    warehouse = database.session.execute(
        database.select(Warehouse).filter_by(code=WAREHOUSE_CODE, company="cacao")
    ).scalar_one()
    suffix = uuid4().hex[:8]
    receipt = PurchaseReceipt(
        company="cacao",
        posting_date=date(2026, 5, 10) if not is_return else date(2026, 5, 20),
        docstatus=1,
        document_no=f"{'PRT' if is_return else 'PRC'}-{suffix}",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        is_return=is_return,
        reversal_of=reversal_of,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal(amount),
        base_total=Decimal(amount),
        grand_total=Decimal(amount),
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add(
        PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item.code,
            item_name=item.name,
            qty=Decimal(qty),
            qty_in_base_uom=Decimal(qty),
            uom=uom.code,
            rate=Decimal("10"),
            amount=Decimal(amount),
            base_amount=Decimal(amount),
            warehouse=warehouse.code,
        )
    )
    database.session.commit()
    return receipt


def _post(receipt: PurchaseReceipt, actor: User) -> None:
    """Post a receipt or return through the authorized service scope."""
    with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
        post_purchase_receipt(receipt)
    database.session.commit()


def test_recepcion_sin_cuenta_puente_no_crea_evidencia_aunque_no_sea_requerida(entorno_contable_aislado):
    """El ajuste de matching no puede permitir inventario posteado sin GL."""
    with entorno_contable_aislado.app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.bridge_account_id = None
        database.session.add(PurchaseMatchingConfig(company="cacao", bridge_account_required=False))
        database.session.commit()

        receipt = _receipt(is_return=False, reversal_of=None, qty="2", amount="20")
        receipt.docstatus = 0
        database.session.commit()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            with pytest.raises(PostingError, match="cuenta puente"):
                submit_document(receipt)
        database.session.rollback()

        assert database.session.get(PurchaseReceipt, receipt.id).docstatus == 0

        assert (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
            == []
        )
        assert (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
            == []
        )
        assert (
            database.session.execute(
                database.select(GLEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
            == []
        )


def test_recepcion_con_cuenta_puente_valida_se_postea_con_configuracion_opcional(entorno_contable_aislado):
    """Una cuenta puente mapeada mantiene el GL aunque matching no la exija."""
    with entorno_contable_aislado.app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        database.session.add(PurchaseMatchingConfig(company="cacao", bridge_account_required=False))
        database.session.commit()
        receipt = _receipt(is_return=False, reversal_of=None, qty="2", amount="20")
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

        _post(receipt, actor)
        assert (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        )
        assert (
            database.session.execute(
                database.select(GLEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        )


def _layer_snapshot(layer: StockValuationLayer) -> dict[str, object]:
    """Capture the historical layer values that must remain unchanged."""
    return {
        "qty": layer.qty,
        "rate": layer.rate,
        "stock_value_difference": layer.stock_value_difference,
        "remaining_qty": layer.remaining_qty,
        "remaining_stock_value": layer.remaining_stock_value,
        "source_layer_id": layer.source_layer_id,
        "voucher_id": layer.voucher_id,
    }


def test_posted_purchase_return_preserves_layer_and_reconciles_ledgers(entorno_contable_aislado):
    """A posted physical return adds compensating evidence and keeps history intact."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

        original = _receipt(is_return=False, reversal_of=None, qty="10", amount="100")
        _post(original, actor)

        original_layer = database.session.execute(
            database.select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=original.id, qty=10)
        ).scalar_one()
        original_layer_values = _layer_snapshot(original_layer)
        original_movement = database.session.execute(
            database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=original.id)
        ).scalar_one()
        original_movement_values = {
            "qty_change": original_movement.qty_change,
            "qty_after_transaction": original_movement.qty_after_transaction,
            "valuation_rate": original_movement.valuation_rate,
            "stock_value_difference": original_movement.stock_value_difference,
            "stock_value": original_movement.stock_value,
            "is_cancelled": original_movement.is_cancelled,
            "voucher_id": original_movement.voucher_id,
        }
        original_book_values = (
            database.session.execute(
                database.select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=original_movement.id)
            )
            .scalars()
            .all()
        )
        original_book_snapshots = {
            row.id: {
                "book_amount": row.book_amount,
                "exchange_rate": row.exchange_rate,
                "ledger_id": row.ledger_id,
            }
            for row in original_book_values
        }
        original_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=original.id)).scalars().all()
        assert original_gl
        assert sum(entry.debit for entry in original_gl) == sum(entry.credit for entry in original_gl)
        original_gl_snapshots = {
            entry.id: {
                "account_id": entry.account_id,
                "ledger_id": entry.ledger_id,
                "debit": entry.debit,
                "credit": entry.credit,
            }
            for entry in original_gl
        }

        returned = _receipt(
            is_return=True,
            reversal_of=original.id,
            qty="4",
            amount="40",
        )
        _post(returned, actor)

        database.session.expire_all()
        preserved_layer = database.session.get(StockValuationLayer, original_layer.id)
        assert preserved_layer is not None
        assert _layer_snapshot(preserved_layer) == original_layer_values

        return_layers = (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=returned.id)
            )
            .scalars()
            .all()
        )
        assert len(return_layers) == 1
        return_layer = return_layers[0]
        assert return_layer.qty == Decimal("-4")
        assert return_layer.rate == Decimal("10")
        assert return_layer.stock_value_difference == Decimal("-40")
        assert return_layer.source_layer_id == original_layer.id

        return_movement = database.session.execute(
            database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=returned.id)
        ).scalar_one()
        assert return_movement.qty_change == Decimal("-4")
        assert return_movement.stock_value_difference == Decimal("-40")

        original_movement_after = database.session.get(StockLedgerEntry, original_movement.id)
        assert original_movement_after is not None
        assert {
            "qty_change": original_movement_after.qty_change,
            "qty_after_transaction": original_movement_after.qty_after_transaction,
            "valuation_rate": original_movement_after.valuation_rate,
            "stock_value_difference": original_movement_after.stock_value_difference,
            "stock_value": original_movement_after.stock_value,
            "is_cancelled": original_movement_after.is_cancelled,
            "voucher_id": original_movement_after.voucher_id,
        } == original_movement_values

        for row_id, snapshot in original_book_snapshots.items():
            row = database.session.get(StockLedgerBookEntry, row_id)
            assert row is not None
            assert row.book_amount == snapshot["book_amount"]
            assert row.exchange_rate == snapshot["exchange_rate"]
            assert row.ledger_id == snapshot["ledger_id"]

        for entry_id, snapshot in original_gl_snapshots.items():
            entry = database.session.get(GLEntry, entry_id)
            assert entry is not None
            assert entry.account_id == snapshot["account_id"]
            assert entry.ledger_id == snapshot["ledger_id"]
            assert entry.debit == snapshot["debit"]
            assert entry.credit == snapshot["credit"]

        active_books = (
            database.session.execute(database.select(Book).filter_by(entity="cacao", status="activo")).scalars().all()
        )
        assert len(active_books) >= 2
        active_ledger_ids = {book.id for book in active_books}

        return_book_entries = (
            database.session.execute(database.select(StockLedgerBookEntry).filter_by(stock_ledger_entry_id=return_movement.id))
            .scalars()
            .all()
        )
        assert len(return_book_entries) == len(active_books)
        assert {row.ledger_id for row in return_book_entries} == active_ledger_ids
        assert {row.book_amount for row in return_book_entries} == {Decimal("-40")}

        return_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=returned.id)).scalars().all()
        assert return_gl
        by_book: dict[str, tuple[Decimal, Decimal]] = {}
        for entry in return_gl:
            debit, credit = by_book.get(entry.ledger_id, (Decimal("0"), Decimal("0")))
            by_book[entry.ledger_id] = (debit + Decimal(entry.debit), credit + Decimal(entry.credit))
        assert set(by_book) == active_ledger_ids
        assert all(debit == credit == Decimal("40") for debit, credit in by_book.values())

        assert sum(layer.qty for layer in (preserved_layer, return_layer)) == Decimal("6")
        assert sum(layer.stock_value_difference for layer in (preserved_layer, return_layer)) == Decimal("60")


def test_cancelar_devolucion_fisica_libera_cancelacion_de_recepcion(entorno_contable_aislado):
    """A cancelled purchase return's append-only layer no longer blocks its receipt."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        original = _receipt(is_return=False, reversal_of=None, qty="10", amount="100")
        _post(original, actor)
        returned = _receipt(is_return=True, reversal_of=original.id, qty="4", amount="40")
        _post(returned, actor)

        active_dependencies = active_cancellation_dependencies(original, "purchase_receipt", original.id)
        assert [(row.kind, row.identifier) for row in active_dependencies] == [("consumo de inventario", returned.id)]

        with audit_actor(actor.id, actor.name), approved_execution(returned, actor.id):
            cancel_document(
                returned,
                reason="Anular devolución física",
                actor_user_id=actor.id,
                cancellation_date=returned.posting_date,
            )
        database.session.commit()

        assert database.session.get(PurchaseReceipt, returned.id).docstatus == 2
        historical_return_layers = (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=returned.id)
            )
            .scalars()
            .all()
        )
        assert len(historical_return_layers) == 2
        assert sum((row.qty for row in historical_return_layers), Decimal("0")) == Decimal("0")
        assert not active_cancellation_dependencies(original, "purchase_receipt", original.id)

        with audit_actor(actor.id, actor.name), approved_execution(original, actor.id):
            cancel_document(
                original,
                reason="Anular recepción tras devolución anulada",
                actor_user_id=actor.id,
                cancellation_date=original.posting_date,
            )
        database.session.commit()

        assert database.session.get(PurchaseReceipt, original.id).docstatus == 2


def test_cierre_contabilizado_bloquea_anulacion_de_recepcion(entorno_contable_aislado):
    """A posted charge closure must be reversed before its capitalized receipt."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        receipt = _receipt(is_return=False, reversal_of=None, qty="10", amount="100")
        _post(receipt, actor)
        receipt_line = database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)
        ).scalar_one()
        shipment = ImportLandedCost(
            company="cacao",
            posting_date=date(2026, 5, 10),
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
        )
        database.session.add(shipment)
        database.session.flush()
        charge = ImportLandedCostCharge(
            import_landed_cost_id=shipment.id,
            concept="Flete",
            amount=Decimal("120"),
            base_amount=Decimal("120"),
        )
        database.session.add(charge)
        database.session.flush()
        closure = ImportLandedCostChargeClosure(
            company="cacao",
            charge_id=charge.id,
            posting_date=date(2026, 5, 20),
            document_date=date(2026, 5, 20),
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            invoice_lines_snapshot="[]",
            recognized_base_amount=Decimal("120"),
            invoiced_base_amount=Decimal("120"),
            adjustment_base_amount=Decimal("0"),
            docstatus=1,
        )
        receipt.import_landed_cost_id = shipment.id
        database.session.add(closure)
        allocation = LandedCostAllocation(
            company="cacao",
            document_type="purchase_receipt",
            document_id=receipt.id,
            document_line_id=receipt_line.id,
            item_code=receipt_line.item_code,
            warehouse=WAREHOUSE_CODE,
            posting_date=receipt.posting_date,
            base_amount=Decimal("100"),
            allocated_amount=Decimal("120"),
            final_inventory_cost=Decimal("220"),
            unit_inventory_cost=Decimal("22"),
        )
        database.session.add(allocation)
        database.session.commit()

        gl_count = database.session.execute(database.select(GLEntry).filter_by(voucher_id=receipt.id)).scalars().all()
        movement_count = (
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        )
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            with pytest.raises(PostingError, match="Anule primero el cierre contabilizado"):
                cancel_document(
                    receipt,
                    reason="Recepción respaldada por cierre contabilizado",
                    actor_user_id=actor.id,
                    cancellation_date=receipt.posting_date,
                )
        database.session.rollback()

        assert database.session.get(PurchaseReceipt, receipt.id).docstatus == 1
        preserved_allocation = database.session.get(LandedCostAllocation, allocation.id)
        assert preserved_allocation is not None
        assert preserved_allocation.allocated_amount == Decimal("120")
        assert len(database.session.execute(database.select(GLEntry).filter_by(voucher_id=receipt.id)).scalars().all()) == len(
            gl_count
        )
        assert len(
            database.session.execute(
                database.select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        ) == len(movement_count)


def test_nota_fisica_activa_bloquea_anulacion_de_devolucion(entorno_contable_aislado):
    """A posted physical credit note must be cancelled before its return receipt."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        matching = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company="cacao")
        ).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(company="cacao", require_purchase_order=False)
            database.session.add(matching)
        else:
            matching.require_purchase_order = False
        database.session.commit()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        supplier = database.session.execute(database.select(Party).filter_by(code=SUPPLIER_CODE)).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code=ITEM_CODE)).scalar_one()
        uom = database.session.execute(database.select(UOM).filter_by(code=UOM_CODE)).scalar_one()
        expense = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()

        original_receipt = _receipt(is_return=False, reversal_of=None, qty="10", amount="100")
        _post(original_receipt, actor)
        source_invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 10),
            document_no=f"PI-RETURN-{uuid4().hex[:8]}",
            document_type="purchase_invoice",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_receipt_id=original_receipt.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(source_invoice)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=source_invoice.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom=uom.code,
                rate=Decimal("10"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                expense_account_id=expense.id,
                warehouse=WAREHOUSE_CODE,
            )
        )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(source_invoice, actor.id):
            submit_document(source_invoice)
        database.session.commit()

        returned = _receipt(is_return=True, reversal_of=original_receipt.id, qty="4", amount="40")
        _post(returned, actor)
        credit_note = PurchaseInvoice(
            company="cacao",
            posting_date=returned.posting_date,
            document_no=f"CN-RETURN-{uuid4().hex[:8]}",
            document_type="purchase_credit_note",
            credit_note_type="physical_return",
            is_return=True,
            reversal_of=source_invoice.id,
            purchase_receipt_id=returned.id,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(credit_note)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=credit_note.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("4"),
                qty_in_base_uom=Decimal("4"),
                uom=uom.code,
                rate=Decimal("10"),
                amount=Decimal("40"),
                base_amount=Decimal("40"),
                expense_account_id=expense.id,
                warehouse=WAREHOUSE_CODE,
            )
        )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(credit_note, actor.id):
            submit_document(credit_note)
        _persist_purchase_reversal_relation(credit_note)
        database.session.commit()

        assert ARAPLedgerEntry.document_balance("purchase_invoice", str(source_invoice.id)) == Decimal("100.0000")
        assert ARAPLedgerEntry.document_balance("purchase_credit_note", str(credit_note.id)) == Decimal("-40.0000")
        assert compute_outstanding_amount(source_invoice, signed=True) == Decimal("60.0000")
        assert compute_outstanding_amount(credit_note, signed=True) == Decimal("0")
        aging = get_aging_report(
            AgingFilters(company="cacao", party_type="supplier", party_id=supplier.id, as_of_date=date.today())
        )
        aging_balances = {row.source_id: row.values["outstanding_amount"] for row in aging.rows}
        assert aging_balances == {str(source_invoice.id): Decimal("60.0000")}
        subledger = get_ar_ap_subledger(
            SubledgerFilters(company="cacao", party_type="supplier", party_id=supplier.id, as_of_date=date.today())
        )
        subledger_balances = {row.source_id: row.values["outstanding_amount"] for row in subledger.rows}
        assert subledger_balances == {str(source_invoice.id): Decimal("60.0000"), str(credit_note.id): Decimal("0")}
        assert sum(subledger_balances.values(), Decimal("0")) == aging.totals["total"]

        allocation = database.session.execute(
            database.select(PurchaseCreditNoteAllocation).filter_by(allocation_type="physical_return", status="active")
        ).scalar_one()
        ap_before = (
            database.session.execute(database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id == credit_note.id))
            .scalars()
            .all()
        )
        gl_before = database.session.execute(database.select(GLEntry).filter_by(voucher_id=credit_note.id)).scalars().all()
        assert ap_before and gl_before
        dependencies = active_cancellation_dependencies(returned, "purchase_receipt", returned.id)
        assert [(row.kind, row.identifier) for row in dependencies] == [
            ("nota de crédito física activa", credit_note.document_no)
        ]

        with audit_actor(actor.id, actor.name), approved_execution(returned, actor.id):
            with pytest.raises(PostingError, match="nota de crédito física activa"):
                cancel_document(
                    returned,
                    reason="La nota de crédito sigue activa",
                    actor_user_id=actor.id,
                    cancellation_date=returned.posting_date,
                )
        database.session.rollback()
        database.session.expire_all()
        assert database.session.get(PurchaseReceipt, returned.id).docstatus == 1
        assert database.session.get(PurchaseInvoice, credit_note.id).docstatus == 1
        assert database.session.get(PurchaseCreditNoteAllocation, allocation.id).status == "active"
        assert len(
            database.session.execute(database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id == credit_note.id))
            .scalars()
            .all()
        ) == len(ap_before)
        unchanged_gl = database.session.execute(database.select(GLEntry).filter_by(voucher_id=credit_note.id)).scalars().all()
        assert len(unchanged_gl) == len(gl_before)

        with audit_actor(actor.id, actor.name), approved_execution(credit_note, actor.id):
            cancel_document(
                credit_note,
                reason="Anular primero nota física",
                actor_user_id=actor.id,
                cancellation_date=credit_note.posting_date,
            )
        database.session.commit()
        assert database.session.get(PurchaseInvoice, credit_note.id).docstatus == 2
        assert database.session.get(PurchaseCreditNoteAllocation, allocation.id).status == "cancelled"
        assert compute_outstanding_amount(source_invoice, signed=True) == Decimal("100.0000")
        credit_note_ap_after = (
            database.session.execute(database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id == credit_note.id))
            .scalars()
            .all()
        )
        assert len(credit_note_ap_after) > len(ap_before)
        assert {row.posting_date for row in credit_note_ap_after} == {credit_note.posting_date}
        assert sum((row.document_amount for row in credit_note_ap_after), Decimal("0")) == Decimal("0")

        with audit_actor(actor.id, actor.name), approved_execution(returned, actor.id):
            cancel_document(
                returned,
                reason="Anular devolución tras nota física",
                actor_user_id=actor.id,
                cancellation_date=returned.posting_date,
            )
        database.session.commit()
        assert database.session.get(PurchaseReceipt, returned.id).docstatus == 2


def test_cancelar_nota_de_entrega_libera_cancelacion_de_recepcion(entorno_contable_aislado):
    """A cancelled delivery's append-only layer no longer blocks its receipt."""
    app = entorno_contable_aislado.app
    with app.app_context():
        _seed_bridge_and_warehouse_account(entorno_contable_aislado)
        database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one().valuation_method = "fifo"
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        cogs_account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        defaults.default_cogs = cogs_account.id
        database.session.commit()
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

        original = _receipt(is_return=False, reversal_of=None, qty="10", amount="100")
        _post(original, actor)
        note = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 25),
            document_no=f"DN-CANCEL-{uuid4().hex[:8]}",
            customer_name="Cliente de cancelación",
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(note)
        database.session.flush()
        database.session.add(
            DeliveryNoteItem(
                delivery_note_id=note.id,
                item_code=ITEM_CODE,
                item_name="Artículo de prueba",
                qty=Decimal("4"),
                qty_in_base_uom=Decimal("4"),
                uom=UOM_CODE,
                rate=Decimal("10"),
                amount=Decimal("40"),
                warehouse=WAREHOUSE_CODE,
            )
        )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            post_delivery_note(note)
        database.session.commit()

        source_layer = database.session.execute(
            database.select(StockValuationLayer).filter_by(voucher_type="purchase_receipt", voucher_id=original.id, qty=10)
        ).scalar_one()
        consumed_layer = database.session.execute(
            database.select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=note.id, qty=-4)
        ).scalar_one()
        assert consumed_layer.source_layer_id == source_layer.id

        active_dependencies = active_cancellation_dependencies(original, "purchase_receipt", original.id)
        assert [(row.kind, row.identifier) for row in active_dependencies] == [("consumo de inventario", note.id)]

        with audit_actor(actor.id, actor.name), approved_execution(note, actor.id):
            cancel_document(
                note,
                reason="Anular nota de entrega",
                actor_user_id=actor.id,
                cancellation_date=note.posting_date,
            )
        database.session.commit()

        assert database.session.get(DeliveryNote, note.id).docstatus == 2
        historical_note_layers = (
            database.session.execute(
                database.select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=note.id)
            )
            .scalars()
            .all()
        )
        assert len(historical_note_layers) == 2
        assert sum((row.qty for row in historical_note_layers), Decimal("0")) == Decimal("0")
        assert active_cancellation_dependencies(original, "purchase_receipt", original.id) == []

        with audit_actor(actor.id, actor.name), approved_execution(original, actor.id):
            cancel_document(
                original,
                reason="Anular recepción tras entrega anulada",
                actor_user_id=actor.id,
                cancellation_date=original.posting_date,
            )
        database.session.commit()

        assert database.session.get(PurchaseReceipt, original.id).docstatus == 2


def test_recepcion_toma_el_lock_de_valuacion_antes_de_la_evidencia(entorno_contable_aislado, monkeypatch):
    """#2374: la recepción adquiere el lock de valuación antes de crear SLE/SVL."""
    from cacao_accounting.contabilidad import posting_service

    env = entorno_contable_aislado
    with env.app.app_context():
        _seed_bridge_and_warehouse_account(env)
        receipt = _receipt(is_return=False, reversal_of=None, qty="2", amount="20")
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        calls: list[str] = []
        original_method = posting_service._valuation_method_for_company
        original_ledger = posting_service._create_stock_ledger_for_document_type

        def spy_method(company):
            calls.append("method")
            return original_method(company)

        def spy_ledger(*args, **kwargs):
            calls.append("ledger")
            return original_ledger(*args, **kwargs)

        monkeypatch.setattr(posting_service, "_valuation_method_for_company", spy_method)
        monkeypatch.setattr(posting_service, "_create_stock_ledger_for_document_type", spy_ledger)
        _post(receipt, actor)

        assert calls[:2] == ["method", "ledger"]
        assert database.session.execute(database.select(StockLedgerEntry).filter_by(voucher_id=receipt.id)).scalars().all()
