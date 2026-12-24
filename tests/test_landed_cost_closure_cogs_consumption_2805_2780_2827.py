# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2805/#2780/#2827: cierre de cargos tardíos, COGS y reversión de inventario.

Cubren tres defectos del cierre de facturación de landed cost:
- el tramo ya consumido se debita en la cuenta canónica de costo de ventas;
- anular el cierre marca el movimiento origen como cancelado para que las
  consultas filtradas de inventario queden conciliadas con GL y ``stock_bin``;
- en promedio móvil, un cargo tardío reconoce la proporción vendida usando
  las cantidades restantes del artículo a través de las bodegas.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from test_import_landed_cost_invoice_flow_2686 import (
    _crear_flujo,
    _partial_receipt_for_landed_item,
)

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.compras.landed_cost_closure import (
    cancel_charge_closure,
    post_charge_closure,
    prepare_charge_closure,
)
from cacao_accounting.contabilidad.posting_service import (
    LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
    post_delivery_note,
    post_purchase_receipt,
    post_stock_entry,
    submit_document,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    ImportLandedCostItem,
    ItemAccount,
    LandedCostAllocation,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrderItem,
    Party,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerEntry,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ledger_queries import exclude_cancelled_stock_entries
from cacao_accounting.reportes.services import ReconciliationFilters, get_reconciliation_matrix

CIERRE = date(2026, 5, 25)


def _flujo_cargo_tardio(
    env,
    *,
    qty: Decimal = Decimal("100"),
    receipt_value: Decimal = Decimal("1000"),
    sold_qty: Decimal = Decimal("0"),
    transfer_qty: Decimal = Decimal("0"),
    invoice_amount: Decimal = Decimal("200"),
) -> dict[str, str]:
    """Post a full receipt without cost estimate, optional sale/transfer and charge invoice."""
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        invoice_item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        order_item = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        rate = receipt_value / qty
        landed_item.qty = qty
        landed_item.rate = rate
        landed_item.amount = landed_item.base_amount = receipt_value
        order_item.qty = order_item.qty_in_base_uom = qty
        order_item.rate = order_item.base_rate = rate
        order_item.amount = order_item.base_amount = receipt_value
        landed_relation = database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed.id,
            )
        ).scalar_one()
        landed_relation.qty = landed_relation.qty_in_base_uom = qty
        landed_relation.rate = rate
        landed_relation.amount = receipt_value
        # Sin estimación al recibir: el cargo se conoce al facturarse y el
        # cierre debe medir la proporción vendida desde el promedio móvil.
        charge.amount = Decimal("0")
        charge.base_amount = Decimal("0")
        database.session.commit()

        receipt, receipt_item = _partial_receipt_for_landed_item(
            landed, landed_item, supplier, warehouse, date(2026, 5, 15), qty, receipt_value
        )
        receipt.docstatus = 1
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=order_item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=qty,
                qty_in_base_uom=qty,
                uom="UND",
                rate=rate,
                amount=receipt_value,
                relation_type="receipt",
                status="active",
            )
        )
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            post_purchase_receipt(receipt)
        database.session.commit()

        if sold_qty:
            delivery = DeliveryNote(
                company="cacao",
                posting_date=date(2026, 5, 18),
                docstatus=1,
                customer_id=customer.id,
                customer_name=customer.name,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
            )
            database.session.add(delivery)
            database.session.flush()
            database.session.add(
                DeliveryNoteItem(
                    delivery_note_id=delivery.id,
                    item_code=landed_item.item_code,
                    item_name=landed_item.item_name,
                    qty=sold_qty,
                    qty_in_base_uom=sold_qty,
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("10") * sold_qty,
                    warehouse=warehouse.code,
                )
            )
            database.session.flush()
            with audit_actor(actor.id, actor.name), approved_execution(delivery, actor.id):
                post_delivery_note(delivery)
            database.session.commit()

        target_warehouse = None
        if transfer_qty:
            target_warehouse = Warehouse(
                code=f"TR{uuid4().hex[:6].upper()}",
                name="Bodega destino",
                company="cacao",
                is_active=True,
            )
            database.session.add(target_warehouse)
            database.session.flush()
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=target_warehouse.code,
                    inventory_account_id=ids["inventory_account_id"],
                    is_active=True,
                )
            )
            transfer = StockEntry(
                company="cacao",
                posting_date=date(2026, 5, 19),
                docstatus=1,
                purpose="material_transfer",
                from_warehouse=warehouse.code,
                to_warehouse=target_warehouse.code,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
            )
            database.session.add(transfer)
            database.session.flush()
            database.session.add(
                StockEntryItem(
                    stock_entry_id=transfer.id,
                    item_code=landed_item.item_code,
                    qty=transfer_qty,
                    qty_in_base_uom=transfer_qty,
                    uom="UND",
                    source_warehouse=warehouse.code,
                    target_warehouse=target_warehouse.code,
                )
            )
            database.session.flush()
            with audit_actor(actor.id, actor.name), approved_execution(transfer, actor.id):
                post_stock_entry(transfer)
            database.session.commit()

        invoice_item.rate = invoice_item.amount = invoice_item.base_rate = invoice_item.base_amount = invoice_amount
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        return {
            **ids,
            "actor_id": actor.id,
            "item_code": landed_item.item_code,
            "target_warehouse_code": target_warehouse.code if target_warehouse else "",
        }


def _closure_net_by_book(closure_id: str, account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account in a closure voucher per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(
            GLEntry.voucher_id == closure_id,
            GLEntry.account_id == account_id,
        )
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def _assert_closure_net(closure_id: str, account_id: str, expected: Decimal) -> None:
    """Assert a non-zero per-book net, or absence of lines when the expected net is zero."""
    nets = set(_closure_net_by_book(closure_id, account_id).values())
    assert nets == ({expected} if expected else set())


def _inventory_reconciliation_difference() -> dict[str, Decimal]:
    """Return the Inventory reconciliation difference for every active book."""
    books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
    differences: dict[str, Decimal] = {}
    for book in books:
        report = get_reconciliation_matrix(ReconciliationFilters(company="cacao", ledger=book.id, as_of_date=CIERRE))
        inventory_row = next(row for row in report.rows if row.values.get("area") == "Inventory")
        differences[str(book.code)] = Decimal(str(inventory_row.values["difference"]))
    return differences


def _filtered_stock_value(voucher_type: str, voucher_id: str) -> Decimal:
    """Sum active Stock Ledger rows for a voucher after cancellation filters."""
    query = select(func.coalesce(func.sum(StockLedgerEntry.stock_value_difference), 0)).where(
        StockLedgerEntry.voucher_type == voucher_type,
        StockLedgerEntry.voucher_id == voucher_id,
    )
    return Decimal(str(database.session.execute(exclude_cancelled_stock_entries(query)).scalar_one()))


@pytest.mark.parametrize("resolution", ["item_account", "default_cogs", "fallback_expense"])
def test_2805_tramo_consumido_se_debita_en_cuenta_de_costo_de_ventas(entorno_contable_aislado, resolution):
    """The consumed closure share uses the canonical COGS resolution, not the expense default."""
    env = entorno_contable_aislado
    ids = _flujo_cargo_tardio(env, qty=Decimal("100"), receipt_value=Decimal("1000"), sold_qty=Decimal("40"))
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        override = Accounts(
            entity="cacao",
            code=f"OVR{resolution[:3].upper()}{uuid4().hex[:6].upper()}",
            name="Costo de ventas por ítem",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(override)
        database.session.flush()
        expected_account_id = ids["cogs_account_id"]
        if resolution == "item_account":
            database.session.add(ItemAccount(item_code=ids["item_code"], company="cacao", cogs_account_id=override.id))
            expected_account_id = str(override.id)
        elif resolution == "default_cogs":
            defaults.default_cogs = override.id
            expected_account_id = str(override.id)
        else:
            defaults.default_cogs = None
            expected_account_id = ids["expense_account_id"]
        defaults.default_expense = ids["expense_account_id"]
        database.session.commit()

        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        post_charge_closure(closure)
        database.session.commit()

        _assert_closure_net(closure.id, expected_account_id, Decimal("80"))
        if expected_account_id != ids["expense_account_id"]:
            _assert_closure_net(closure.id, ids["expense_account_id"], Decimal("0"))
        _assert_closure_net(closure.id, ids["inventory_account_id"], Decimal("120"))
        _assert_closure_net(closure.id, ids["pending_account_id"], Decimal("-200"))


@pytest.mark.parametrize("sold_qty", [Decimal("0"), Decimal("40"), Decimal("100")])
def test_2827_cierre_cargo_tardio_reparte_inventario_y_cogs(entorno_contable_aislado, sold_qty):
    """A late charge of 200 over 100 units books 60% inventory and 40% COGS when 40 were sold."""
    env = entorno_contable_aislado
    ids = _flujo_cargo_tardio(env, sold_qty=sold_qty)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("0")
        assert closure.invoiced_base_amount == Decimal("200")
        post_charge_closure(closure)
        database.session.commit()

        expected_cogs = Decimal("200") * sold_qty / Decimal("100")
        expected_inventory = Decimal("200") - expected_cogs
        books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars().all()
        assert books
        _assert_closure_net(closure.id, ids["cogs_account_id"], expected_cogs)
        _assert_closure_net(closure.id, ids["inventory_account_id"], expected_inventory)
        _assert_closure_net(closure.id, ids["pending_account_id"], Decimal("-200"))
        assert _inventory_reconciliation_difference() == {str(book.code): Decimal("0") for book in books}
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        expected_goods_value = Decimal("1000") - Decimal("10") * sold_qty
        assert bin_row.stock_value == expected_goods_value + expected_inventory


@pytest.mark.parametrize(
    ("sold_qty", "transfer_qty", "expected_cogs", "expected_inventory"),
    [
        (Decimal("0"), Decimal("40"), Decimal("0"), Decimal("200")),
        (Decimal("40"), Decimal("40"), Decimal("80"), Decimal("120")),
    ],
)
def test_2827_cierre_cargo_tardio_con_traslado_conserva_bodega_de_recepcion(
    entorno_contable_aislado, sold_qty, transfer_qty, expected_cogs, expected_inventory
):
    """A transfer is not consumption and the late charge stays in the receipt warehouse (#2748)."""
    env = entorno_contable_aislado
    ids = _flujo_cargo_tardio(env, sold_qty=sold_qty, transfer_qty=transfer_qty)
    with env.app.app_context():
        target_exists = database.session.execute(
            select(Warehouse).filter_by(code=ids["target_warehouse_code"])
        ).scalar_one_or_none()
        assert target_exists is not None
        target_before = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["target_warehouse_code"])
        ).scalar_one()
        target_value_before = Decimal(str(target_before.stock_value))
        target_qty_before = Decimal(str(target_before.actual_qty))

        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        post_charge_closure(closure)
        database.session.commit()

        _assert_closure_net(closure.id, ids["cogs_account_id"], expected_cogs)
        _assert_closure_net(closure.id, ids["inventory_account_id"], expected_inventory)
        target_after = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["target_warehouse_code"])
        ).scalar_one()
        assert Decimal(str(target_after.stock_value)) == target_value_before
        assert Decimal(str(target_after.actual_qty)) == target_qty_before
        receipt_bin = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        assert receipt_bin.actual_qty == Decimal("100") - sold_qty - transfer_qty
        assert _inventory_reconciliation_difference() == {
            str(book.code): Decimal("0")
            for book in database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars()
        }


@pytest.mark.parametrize("sold_qty", [Decimal("0"), Decimal("40")])
def test_2780_anular_cierre_marca_origen_cancelado_y_concilia_inventario(entorno_contable_aislado, sold_qty):
    """Cancelling a closure cancels its stock origin so filtered reports and GL reconcile."""
    env = entorno_contable_aislado
    ids = _flujo_cargo_tardio(env, sold_qty=sold_qty)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        post_charge_closure(closure)
        database.session.commit()
        originals = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.voucher_type == LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                    StockLedgerEntry.voucher_id == closure.id,
                )
            )
            .scalars()
            .all()
        )
        assert len(originals) == 1
        original = originals[0]
        original_value = Decimal(str(original.stock_value_difference))
        assert _filtered_stock_value(LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE, closure.id) == original_value

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                closure,
                reason="Error de facturación",
                cancellation_date=CIERRE,
                actor_user_id=actor.id,
            )
        database.session.commit()

        saved_original = database.session.get(StockLedgerEntry, original.id)
        assert saved_original.is_cancelled is True
        assert Decimal(str(saved_original.stock_value_difference)) == original_value
        reversals = (
            database.session.execute(
                select(StockLedgerEntry).where(
                    StockLedgerEntry.voucher_type == LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                    StockLedgerEntry.voucher_id == closure.id,
                    StockLedgerEntry.is_reversal.is_(True),
                )
            )
            .scalars()
            .all()
        )
        assert len(reversals) == 1
        assert reversals[0].reversal_of == original.id
        assert _filtered_stock_value(LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE, closure.id) == Decimal("0")
        assert _inventory_reconciliation_difference() == {
            str(book.code): Decimal("0")
            for book in database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars()
        }
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        assert bin_row.stock_value == Decimal("1000") - Decimal("10") * sold_qty


def test_2827_cierre_por_ui_imputa_una_sola_vez_y_revierte(entorno_contable_aislado):
    """The HTTP prepare/approve route posts 120 to inventory and 80 to COGS once."""
    env = entorno_contable_aislado
    ids = _flujo_cargo_tardio(env, sold_qty=Decimal("40"))
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(actor.id)
            session["_auth_version"] = actor.auth_version
            session["_fresh"] = True
        response = client.post(
            f"/buying/import-landed-cost/{ids['landed_cost_id']}/charge/{ids['charge_id']}/closure",
            data={"posting_date": CIERRE.isoformat()},
        )
        assert response.status_code == 302
        closure = database.session.execute(
            select(ImportLandedCostChargeClosure).filter_by(charge_id=ids["charge_id"], docstatus=0)
        ).scalar_one()
        response = client.post(f"/buying/import-landed-cost/{ids['landed_cost_id']}/closure/{closure.id}/approve")
        assert response.status_code == 302
        database.session.refresh(closure)
        assert closure.docstatus == 1
        assert set(_closure_net_by_book(closure.id, ids["inventory_account_id"]).values()) == {Decimal("120")}
        assert set(_closure_net_by_book(closure.id, ids["cogs_account_id"]).values()) == {Decimal("80")}
        assert _inventory_reconciliation_difference() == {
            str(book.code): Decimal("0")
            for book in database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars()
        }

        # Un segundo intento de aprobación no duplica el asiento.
        response = client.post(f"/buying/import-landed-cost/{ids['landed_cost_id']}/closure/{closure.id}/approve")
        assert response.status_code == 302
        assert set(_closure_net_by_book(closure.id, ids["inventory_account_id"]).values()) == {Decimal("120")}
        assert set(_closure_net_by_book(closure.id, ids["cogs_account_id"]).values()) == {Decimal("80")}

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(closure, reason="Reversa UI", cancellation_date=CIERRE, actor_user_id=actor.id)
        database.session.commit()
        assert _filtered_stock_value(LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE, closure.id) == Decimal("0")
        assert _inventory_reconciliation_difference() == {
            str(book.code): Decimal("0")
            for book in database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars()
        }
