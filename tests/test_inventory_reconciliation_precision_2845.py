# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2845: fractional receipt cost remains reconciled across inventory ledgers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Callable
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.compras.purchase_reconciliation_service import allocate_purchase_invoice_receipt_lines
from cacao_accounting.contabilidad.posting_service import post_delivery_note, post_purchase_invoice, post_purchase_receipt
from cacao_accounting.database import (
    Accounts,
    Book,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    Entity,
    GLEntry,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.numbers import quantize_scale
from cacao_accounting.reportes.services import (
    KardexFilters,
    OperationalReportFilters,
    ReconciliationFilters,
    get_inventory_existence,
    get_inventory_valuation,
    get_reconciliation_matrix,
)

COMPANY = "cacao"
RECEIPT_DATE = date(2026, 5, 15)
DELIVERY_DATE = date(2026, 5, 16)
REPORT_DATE = date(2026, 5, 31)
RECEIPT_QTY = Decimal("3")
RECEIPT_TOTAL = Decimal("4.10")
DELIVERY_QTY = Decimal("1")
EXPECTED_REMAINING = Decimal("2.73")


def _configure_usd_scenario() -> SimpleNamespace:
    """Configure the isolated company and inventory accounts in USD."""
    company = database.session.execute(select(Entity).where(Entity.code == COMPANY)).scalar_one()
    company.currency = "USD"
    books = database.session.execute(select(Book).where(Book.entity == COMPANY)).scalars().all()
    primary_book = next(book for book in books if book.is_primary)
    for book in books:
        book.currency = "USD"

    accounts = {
        account.code: account
        for account in database.session.execute(select(Accounts).where(Accounts.entity == COMPANY)).scalars()
    }
    inventory_account = accounts["1109"]
    for account_code in ("1109", "5101", "2101"):
        account = accounts[account_code]
        account.currency = "USD"
        account.active = True
        account.enabled = True
        account.group = False

    bridge = accounts.get("2103")
    if bridge is None:
        bridge = Accounts(
            entity=COMPANY,
            code="2103",
            name="Puente de compras precisión",
            classification="liability",
            account_type="bridge",
            currency="USD",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(bridge)
        database.session.flush()
    defaults = database.session.execute(
        select(CompanyDefaultAccount).where(CompanyDefaultAccount.company == COMPANY)
    ).scalar_one()
    defaults.bridge_account_id = bridge.id

    matching = database.session.execute(
        select(PurchaseMatchingConfig).where(PurchaseMatchingConfig.company == COMPANY)
    ).scalar_one_or_none()
    if matching is None:
        matching = PurchaseMatchingConfig(company=COMPANY, matching_type="3-way", auto_reconcile=False)
        database.session.add(matching)
    else:
        matching.matching_type = "3-way"
        matching.auto_reconcile = False

    warehouse = database.session.execute(
        select(Warehouse).where(Warehouse.company == COMPANY, Warehouse.code == "BOD01")
    ).scalar_one()
    mapping = database.session.execute(
        select(WarehouseCompanyAccount).where(
            WarehouseCompanyAccount.company == COMPANY,
            WarehouseCompanyAccount.warehouse_code == warehouse.code,
        )
    ).scalar_one_or_none()
    if mapping is None:
        mapping = WarehouseCompanyAccount(
            company=COMPANY, warehouse_code=warehouse.code, inventory_account_id=inventory_account.id
        )
        database.session.add(mapping)
    else:
        mapping.inventory_account_id = inventory_account.id

    return SimpleNamespace(primary_book=primary_book, inventory_account=inventory_account, warehouse=warehouse)


def _load_scenario_parties() -> SimpleNamespace:
    """Load the supplier, customer, unit and actor seeded for accounting tests."""
    return SimpleNamespace(
        supplier=database.session.execute(select(Party).where(Party.code == "PRV001")).scalar_one(),
        customer=database.session.execute(select(Party).where(Party.code == "CLI001")).scalar_one(),
        uom=database.session.execute(select(UOM).where(UOM.code == "UND")).scalar_one(),
        actor=database.session.execute(select(User).where(User.user == "admin")).scalar_one(),
    )


def _create_inventory_item(uom: UOM, suffix: str) -> Item:
    """Create the stock item used by the precision scenario."""
    item = Item(
        code=f"PREC-2845-{suffix}",
        name="Artículo de costo fraccionario",
        item_type="goods",
        is_stock_item=True,
        default_uom=uom.code,
    )
    database.session.add(item)
    database.session.flush()
    return item


def _create_receipt(scenario: SimpleNamespace, parties: SimpleNamespace, item: Item, suffix: str) -> PurchaseReceipt:
    """Create and persist a posted receipt input with the explicit USD total."""
    unit_rate = quantize_scale(RECEIPT_TOTAL / RECEIPT_QTY, 8)
    receipt = PurchaseReceipt(
        company=COMPANY,
        supplier_id=parties.supplier.id,
        supplier_name=parties.supplier.name,
        document_no=f"PR-PREC-2845-{suffix}",
        posting_date=RECEIPT_DATE,
        docstatus=1,
        transaction_currency="USD",
        base_currency="USD",
        exchange_rate=Decimal("1"),
        total=RECEIPT_TOTAL,
        base_total=RECEIPT_TOTAL,
        grand_total=RECEIPT_TOTAL,
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add(
        PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=item.code,
            item_name=item.name,
            qty=RECEIPT_QTY,
            qty_in_base_uom=RECEIPT_QTY,
            uom=parties.uom.code,
            rate=unit_rate,
            amount=RECEIPT_TOTAL,
            base_amount=RECEIPT_TOTAL,
            warehouse=scenario.warehouse.code,
        )
    )
    database.session.commit()
    return receipt


def _create_invoice(scenario: SimpleNamespace, parties: SimpleNamespace, item: Item, receipt: PurchaseReceipt, suffix: str):
    """Create the complete supplier invoice linked to the receipt."""
    unit_rate = quantize_scale(RECEIPT_TOTAL / RECEIPT_QTY, 8)
    invoice = PurchaseInvoice(
        company=COMPANY,
        supplier_id=parties.supplier.id,
        supplier_name=parties.supplier.name,
        supplier_invoice_no=f"PI-PREC-2845-{suffix}",
        document_no=f"PI-PREC-2845-{suffix}",
        document_type="purchase_invoice",
        purchase_receipt_id=receipt.id,
        posting_date=RECEIPT_DATE,
        docstatus=1,
        transaction_currency="USD",
        base_currency="USD",
        exchange_rate=Decimal("1"),
        total=RECEIPT_TOTAL,
        base_total=RECEIPT_TOTAL,
        grand_total=RECEIPT_TOTAL,
        base_grand_total=RECEIPT_TOTAL,
        outstanding_amount=RECEIPT_TOTAL,
        base_outstanding_amount=RECEIPT_TOTAL,
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=RECEIPT_QTY,
            qty_in_base_uom=RECEIPT_QTY,
            uom=parties.uom.code,
            rate=unit_rate,
            amount=RECEIPT_TOTAL,
            base_rate=unit_rate,
            base_amount=RECEIPT_TOTAL,
            warehouse=scenario.warehouse.code,
        )
    )
    database.session.commit()
    return invoice


def _create_delivery(scenario: SimpleNamespace, parties: SimpleNamespace, item: Item, suffix: str) -> DeliveryNote:
    """Create an approved delivery of one unit from the received stock."""
    unit_rate = quantize_scale(RECEIPT_TOTAL / RECEIPT_QTY, 8)
    delivery = DeliveryNote(
        company=COMPANY,
        customer_id=parties.customer.id,
        customer_name=parties.customer.name,
        document_no=f"DN-PREC-2845-{suffix}",
        posting_date=DELIVERY_DATE,
        docstatus=1,
        transaction_currency="USD",
        base_currency="USD",
        exchange_rate=Decimal("1"),
    )
    database.session.add(delivery)
    database.session.flush()
    database.session.add(
        DeliveryNoteItem(
            delivery_note_id=delivery.id,
            item_code=item.code,
            item_name=item.name,
            qty=DELIVERY_QTY,
            qty_in_base_uom=DELIVERY_QTY,
            uom=parties.uom.code,
            rate=unit_rate,
            amount=unit_rate,
            warehouse=scenario.warehouse.code,
        )
    )
    database.session.commit()
    return delivery


def _post_document(document: Any, actor: User, posting: Callable[[Any], object]) -> None:
    """Post one document through its real accounting service and actor context."""
    with audit_actor(actor.id, actor.name), approved_execution(document, actor.id):
        posting(document)
    database.session.commit()


def _read_reconciliation_values(scenario: SimpleNamespace, item: Item) -> SimpleNamespace:
    """Read the inventory and GRNI totals through their production report services."""
    inventory_gl = database.session.execute(
        select(func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.company == COMPANY,
            GLEntry.ledger_id == scenario.primary_book.id,
            GLEntry.account_id == scenario.inventory_account.id,
            GLEntry.is_cancelled.is_(False),
            GLEntry.posting_date <= REPORT_DATE,
        )
    ).scalar_one()
    stock_bin = database.session.execute(
        select(StockBin).where(
            StockBin.company == COMPANY,
            StockBin.item_code == item.code,
            StockBin.warehouse == scenario.warehouse.code,
        )
    ).scalar_one()
    valuation = get_inventory_valuation(
        OperationalReportFilters(company=COMPANY, item_code=item.code, warehouse=scenario.warehouse.code, date_to=REPORT_DATE)
    )
    stock_ledger = get_inventory_existence(
        KardexFilters(company=COMPANY, item_code=item.code, warehouse=scenario.warehouse.code, date_to=REPORT_DATE)
    )
    reconciliation = get_reconciliation_matrix(
        ReconciliationFilters(company=COMPANY, ledger=scenario.primary_book.code, as_of_date=REPORT_DATE)
    )
    rows = {str(row.values["area"]): row.values for row in reconciliation.rows}
    return SimpleNamespace(
        quantity=stock_bin.actual_qty,
        bin_value=stock_bin.stock_value,
        valuation_value=valuation.totals["remaining_stock_value"],
        stock_ledger_value=stock_ledger.totals["stock_value"],
        inventory_gl=Decimal(str(inventory_gl)),
        inventory_difference=rows["Inventory"]["difference"],
        inventory_status=rows["Inventory"]["status"],
        grni_difference=rows["GRNI/AP 3-way"]["difference"],
        grni_status=rows["GRNI/AP 3-way"]["status"],
    )


@pytest.mark.database
def test_fractional_receipt_invoice_and_delivery_reconcile_all_inventory_layers(entorno_contable_aislado_o_postgresql):
    """A 4.10 USD receipt for three units leaves USD 2.73 after one is delivered."""
    env = entorno_contable_aislado_o_postgresql
    suffix = uuid4().hex[:8].upper()

    with env.app.app_context():
        scenario = _configure_usd_scenario()
        parties = _load_scenario_parties()
        item = _create_inventory_item(parties.uom, suffix)
        receipt = _create_receipt(scenario, parties, item, suffix)
        _post_document(receipt, parties.actor, post_purchase_receipt)
        invoice = _create_invoice(scenario, parties, item, receipt, suffix)
        _post_document(invoice, parties.actor, post_purchase_invoice)
        allocate_purchase_invoice_receipt_lines(str(receipt.id), str(invoice.id))
        database.session.commit()
        delivery = _create_delivery(scenario, parties, item, suffix)
        _post_document(delivery, parties.actor, post_delivery_note)
        values = _read_reconciliation_values(scenario, item)

    assert values.quantity == Decimal("2")
    assert values.bin_value == EXPECTED_REMAINING
    assert values.valuation_value == EXPECTED_REMAINING
    assert values.stock_ledger_value == EXPECTED_REMAINING
    assert values.inventory_gl == EXPECTED_REMAINING
    assert values.inventory_difference == Decimal("0")
    assert values.inventory_status == "reconciled"
    assert values.grni_difference == Decimal("0")
    assert values.grni_status == "reconciled"
