# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2774: crédito posterior del transportista sobre un cargo capitalizado.

La nota de crédito parcial se registra contra la factura del flete usando los
flujos existentes: AP neto, inventario intacto y contrapartida en la cuenta
de gasto del ítem de servicio (no en variaciones ni caja).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, select

from test_import_landed_cost_invoice_flow_2686 import _crear_flujo, _partial_receipt_for_landed_item

from cacao_accounting.document_flow.payment import compute_outstanding_amount
from cacao_accounting.accounting_engine.document_builders import (
    _company_defaults,
    _party_account_id,
)
from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure
from cacao_accounting.contabilidad.posting_service import post_purchase_receipt
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    ItemAccount,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrderItem,
    Party,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    Warehouse,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA_RECEPCION = date(2026, 5, 15)
FECHA_NOTA = date(2026, 5, 20)
FECHA_CIERRE = date(2026, 5, 25)


def _flujo_flete_capitalizado(
    env,
    *,
    freight_amount: Decimal = Decimal("200"),
    invoice_amount: Decimal = Decimal("200"),
    post_invoice: bool = True,
) -> dict[str, str]:
    """Post a 10x100 receipt with freight capitalized in the layer and its invoice."""
    from cacao_accounting.approval_engine import approved_execution
    from cacao_accounting.contabilidad.posting_service import submit_document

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

        for row in (landed_item, order_item):
            row.qty = Decimal("10")
            row.rate = Decimal("100")
            row.amount = Decimal("1000")
            if hasattr(row, "qty_in_base_uom"):
                row.qty_in_base_uom = Decimal("10")
            if hasattr(row, "base_rate"):
                row.base_rate = Decimal("100")
            if hasattr(row, "base_amount"):
                row.base_amount = Decimal("1000")
        landed_relation = database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed.id,
            )
        ).scalar_one()
        landed_relation.qty = Decimal("10")
        landed_relation.qty_in_base_uom = Decimal("10")
        landed_relation.rate = Decimal("100")
        landed_relation.amount = Decimal("1000")
        charge.amount = charge.base_amount = freight_amount
        invoice_item.rate = invoice_item.amount = invoice_amount
        invoice_item.base_rate = invoice_item.base_amount = invoice_amount
        database.session.commit()

        receipt, receipt_item = _partial_receipt_for_landed_item(
            landed,
            landed_item,
            supplier,
            warehouse,
            FECHA_RECEPCION,
            Decimal("10"),
            Decimal("1000"),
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
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("1000"),
                relation_type="receipt",
                status="active",
            )
        )
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            post_purchase_receipt(receipt)
        database.session.commit()
        if post_invoice:
            with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
                submit_document(invoice)
            database.session.commit()
        return {
            **ids,
            "receipt_id": receipt.id,
            "receipt_item_id": receipt_item.id,
            "actor_id": actor.id,
            "actor_name": actor.name,
            "item_code": landed_item.item_code,
        }


def _admin_client(env, ids: dict[str, str]):
    """Return an authenticated admin test client."""
    from flask import g

    g.pop("_login_user", None)
    with env.app.app_context():
        admin = database.session.get(User, ids["actor_id"])
        admin_id, auth_version = str(admin.id), admin.auth_version
    client = env.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _credit_note_form(ids: dict[str, str], *, supplier_id: str, amount: Decimal, number: str) -> dict[str, str]:
    """Build the purchase credit-note form payload for the freight invoice."""
    return {
        "company": "cacao",
        "supplier_id": supplier_id,
        "supplier_invoice_no": number,
        "posting_date": FECHA_NOTA.isoformat(),
        "document_type": "purchase_credit_note",
        "credit_note_type": "commercial_adjustment",
        "from_invoice": ids["invoice_id"],
        "transaction_currency": "NIO",
        "item_code_0": ids["service_code"],
        "item_name_0": "Servicio de flete",
        "description_0": "Crédito del transportista",
        "qty_0": "1",
        "uom_0": "UND",
        "rate_0": str(amount),
        "amount_0": str(amount),
        "source_type_0": "purchase_invoice",
        "source_id_0": ids["invoice_id"],
        "source_item_id_0": ids["invoice_item_id"],
    }


def _create_and_post_credit_note(
    env,
    ids: dict[str, str],
    *,
    amount: Decimal = Decimal("50"),
    supplier_id: str | None = None,
    number: str | None = None,
) -> PurchaseInvoice:
    """Create and approve a credit note through its HTTP routes."""
    client = _admin_client(env, ids)
    with env.app.app_context():
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        supplier_id = supplier_id or str(source.supplier_id)
        number = number or f"CN-2774-{uuid4().hex[:8]}"
    form = _credit_note_form(ids, supplier_id=supplier_id, amount=amount, number=number)
    created = client.post("/buying/purchase-invoice/new", data=form, follow_redirects=True)
    assert created.status_code == 200
    with env.app.app_context():
        note = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=number)).scalar_one()
        note_id = note.id
    submitted = client.post(f"/buying/purchase-invoice/{note_id}/submit")
    assert submitted.status_code == 302
    with env.app.app_context():
        saved_note = database.session.get(PurchaseInvoice, note_id)
        assert saved_note is not None
        assert saved_note.docstatus == 1
        return saved_note


def _stock_totals(item_code: str) -> tuple[Decimal, Decimal]:
    """Return total quantity and value across warehouse bins for one item."""
    qty, value = database.session.execute(
        select(func.coalesce(func.sum(StockBin.actual_qty), 0), func.coalesce(func.sum(StockBin.stock_value), 0)).where(
            StockBin.company == "cacao", StockBin.item_code == item_code
        )
    ).one()
    return Decimal(str(qty)), Decimal(str(value))


def _layer_state() -> list[tuple]:
    """Snapshot valuation layers to prove the credit note does not rewrite them."""
    return [
        (str(row.id), Decimal(str(row.qty)), Decimal(str(row.stock_value_difference)), Decimal(str(row.remaining_stock_value)))
        for row in database.session.execute(select(StockValuationLayer).order_by(StockValuationLayer.id)).scalars()
    ]


def _net_by_book_for_account(account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account across all GL entries per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def test_nota_de_credito_de_flete_hidrata_sus_lineas_desde_la_factura_aprobada(entorno_contable_aislado):
    """The approved freight invoice line is available for the credit note form."""
    env = entorno_contable_aislado
    ids = _flujo_flete_capitalizado(env)
    with env.app.app_context():
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        source_id = source.id
    client = _admin_client(env, ids)

    page = client.get(f"/buying/purchase-invoice/new?document_type=purchase_credit_note&from_invoice={source_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "source_type=purchase_invoice" in html
    assert f"source_id={source_id}" in html

    api = client.get(
        "/api/document-flow/pending-lines"
        "?source_type=purchase_invoice&target_type=purchase_invoice"
        f"&source_id={source_id}&company=cacao"
    )
    assert api.status_code == 200
    payload = api.get_json()
    assert len(payload["items"]) == 1
    line = payload["items"][0]
    assert line["source_type"] == "purchase_invoice"
    assert line["source_id"] == source_id
    assert line["source_item_id"] == ids["invoice_item_id"]
    assert line["item_code"] == ids["service_code"]
    assert Decimal(str(line["rate"])) == Decimal("200")
    assert Decimal(str(line["pending_qty"])) == Decimal("1")

    alias = client.get(f"/buying/purchase-invoice/credit-note/new?from_invoice={source_id}")
    assert alias.status_code == 302
    assert f"from_invoice={source_id}" in alias.headers["Location"]
    forwarded = client.get(alias.headers["Location"])
    assert forwarded.status_code == 200
    assert "source_type=purchase_invoice" in forwarded.get_data(as_text=True)


def test_nota_credito_parcial_afecta_ap_y_gasto_sin_tocar_inventario(entorno_contable_aislado):
    """A C$50 credit leaves AP at C$150, inventory at C$1,200 and credits service expense."""
    env = entorno_contable_aislado
    ids = _flujo_flete_capitalizado(env)
    with env.app.app_context():
        service_expense = Accounts(
            entity="cacao",
            code=f"SEX{uuid4().hex[:8].upper()}",
            name="Gasto del servicio de flete",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        variance = Accounts(
            entity="cacao",
            code=f"VAR{uuid4().hex[:8].upper()}",
            name="Variaciones de liquidación",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add_all([service_expense, variance])
        database.session.flush()
        database.session.add(
            ItemAccount(item_code=ids["service_code"], company="cacao", expense_account_id=service_expense.id)
        )
        defaults = _company_defaults("cacao")
        defaults.purchase_settlement_variance_account_id = variance.id
        database.session.commit()
        stock_before = _stock_totals(ids["item_code"])
        layers_before = _layer_state()
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        payable_id = _party_account_id(str(source.supplier_id), "cacao", receivable=False)
        variance_id = variance.id
        service_expense_id = service_expense.id

    note = _create_and_post_credit_note(env, ids, amount=Decimal("50"))
    with env.app.app_context():
        note = database.session.get(PurchaseInvoice, note.id)
        note_item = database.session.execute(select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=note.id)).scalar_one()
        assert note.document_type == "purchase_credit_note"
        assert note.credit_note_type == "commercial_adjustment"
        assert note.reversal_of == ids["invoice_id"]
        assert note.import_landed_cost_id == ids["landed_cost_id"]
        assert note_item.import_landed_cost_charge_id == ids["charge_id"]
        assert note.total == Decimal("50.00")
        assert note_item.item_code == ids["service_code"]

        entries = list(database.session.execute(select(GLEntry).filter_by(voucher_id=note.id)).scalars())
        assert entries
        by_book: dict[str, dict[str, Decimal]] = {}
        for entry in entries:
            row = by_book.setdefault(str(entry.ledger_id), {})
            row[str(entry.account_id)] = row.get(str(entry.account_id), Decimal("0")) + (
                Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))
            )
        assert by_book
        for balances in by_book.values():
            assert balances == {payable_id: Decimal("50"), service_expense_id: Decimal("-50")}
            assert variance_id not in balances
            assert ids["inventory_account_id"] not in balances
            assert ids["pending_account_id"] not in balances

        assert set(_net_by_book_for_account(service_expense_id).values()) == {Decimal("-50")}
        assert _stock_totals(ids["item_code"]) == stock_before == (Decimal("10"), Decimal("1200"))
        assert _layer_state() == layers_before
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=note.id)).scalars().all() == []
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert compute_outstanding_amount(source, signed=True) == Decimal("150")
        supplier_total = database.session.execute(
            select(func.coalesce(func.sum(ARAPLedgerEntry.document_amount), 0)).where(
                ARAPLedgerEntry.party_id == source.supplier_id
            )
        ).scalar_one()
        assert Decimal(str(supplier_total)) == Decimal("150")
        assert set(_net_by_book_for_account(ids["pending_account_id"]).values()) == {Decimal("0")}
        assert (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_id == note.id,
                    GLEntry.account_id.in_([ids["inventory_account_id"], ids["pending_account_id"], variance_id]),
                )
            )
            .scalars()
            .all()
            == []
        )


def test_cierre_incluye_la_nota_y_no_duplica_el_ajuste_de_gasto(entorno_contable_aislado):
    """The closure snapshot shows net invoiced 150 without posting a second expense credit."""
    env = entorno_contable_aislado
    ids = _flujo_flete_capitalizado(env)
    with env.app.app_context():
        service_expense = Accounts(
            entity="cacao",
            code=f"SEX{uuid4().hex[:8].upper()}",
            name="Gasto del servicio de flete",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(service_expense)
        database.session.flush()
        database.session.add(
            ItemAccount(item_code=ids["service_code"], company="cacao", expense_account_id=service_expense.id)
        )
        database.session.commit()
        service_expense_id = str(service_expense.id)
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        supplier_id = str(source.supplier_id)
        stock_before = _stock_totals(ids["item_code"])
        pending_before = _net_by_book_for_account(ids["pending_account_id"])
        assert pending_before and all(value == Decimal("0") for value in pending_before.values())
        database.session.commit()

    note = _create_and_post_credit_note(env, ids, amount=Decimal("50"))
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], FECHA_CIERRE)
        assert closure.recognized_base_amount == Decimal("200")
        assert closure.invoiced_base_amount == Decimal("150")
        assert closure.adjustment_base_amount == Decimal("0")
        import json

        snapshot = json.loads(closure.invoice_lines_snapshot)
        assert len(snapshot) == 2
        credit_rows = [row for row in snapshot if row.get("is_credit_note")]
        assert len(credit_rows) == 1
        assert credit_rows[0]["invoice_id"] == note.id
        assert Decimal(str(credit_rows[0]["base_amount"])) == Decimal("-50")
        assert sum((Decimal(str(row["base_amount"])) for row in snapshot), Decimal("0")) == Decimal("150")

        post_charge_closure(closure)
        database.session.commit()

        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all() == []
        assert _net_by_book_for_account(ids["pending_account_id"]) == pending_before
        assert _stock_totals(ids["item_code"]) == stock_before
        assert set(_net_by_book_for_account(service_expense_id).values()) == {Decimal("-50")}
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert compute_outstanding_amount(source, signed=True) == Decimal("150")
        assert _admin_client(env, ids).get(f"/buying/import-landed-cost/{ids['landed_cost_id']}").status_code == 200
        assert supplier_id == str(source.supplier_id)


def test_nota_credito_rechaza_tercero_ajeno_y_reintento_no_duplica(entorno_contable_aislado):
    """A note from another supplier is rejected and a repeated submit has no GL effect."""
    env = entorno_contable_aislado
    ids = _flujo_flete_capitalizado(env)
    with env.app.app_context():
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        other_supplier = database.session.execute(
            select(Party).where(Party.code == "PRV001", Party.id != source.supplier_id)
        ).scalar_one()
        supplier_id = str(source.supplier_id)
        other_supplier_id = str(other_supplier.id)
    client = _admin_client(env, ids)
    marker = f"CN-AJENO-{uuid4().hex[:8]}"
    rejected = client.post(
        "/buying/purchase-invoice/new",
        data=_credit_note_form(ids, supplier_id=other_supplier_id, amount=Decimal("50"), number=marker),
        follow_redirects=True,
    )
    assert rejected.status_code == 200
    assert "no pertenece al mismo proveedor" in rejected.get_data(as_text=True)
    with env.app.app_context():
        assert (
            database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no=marker)).scalar_one_or_none()
            is None
        )

    note = _create_and_post_credit_note(env, ids, amount=Decimal("50"), supplier_id=supplier_id)
    with env.app.app_context():
        gl_count = len(database.session.execute(select(GLEntry).filter_by(voucher_id=note.id)).scalars().all())
        stock_before = _stock_totals(ids["item_code"])
    repeated = client.post(f"/buying/purchase-invoice/{note.id}/submit")
    assert repeated.status_code == 400
    with env.app.app_context():
        assert len(database.session.execute(select(GLEntry).filter_by(voucher_id=note.id)).scalars().all()) == gl_count
        assert _stock_totals(ids["item_code"]) == stock_before
        assert database.session.get(PurchaseInvoice, note.id).docstatus == 1


def test_anular_nota_de_credito_restaura_ap_y_gasto_sin_tocar_inventario(entorno_contable_aislado):
    """Cancelling the note reverses only its GL and leaves inventory untouched."""
    env = entorno_contable_aislado
    ids = _flujo_flete_capitalizado(env)
    with env.app.app_context():
        service_expense = Accounts(
            entity="cacao",
            code=f"SEX{uuid4().hex[:8].upper()}",
            name="Gasto del servicio de flete",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(service_expense)
        database.session.flush()
        database.session.add(
            ItemAccount(item_code=ids["service_code"], company="cacao", expense_account_id=service_expense.id)
        )
        database.session.commit()
        service_expense_id = str(service_expense.id)
        stock_before = _stock_totals(ids["item_code"])

    note = _create_and_post_credit_note(env, ids, amount=Decimal("50"))
    client = _admin_client(env, ids)
    cancelled = client.post(
        f"/buying/purchase-invoice/{note.id}/cancel",
        data={"reason": "Crédito anulado por el transportista"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    with env.app.app_context():
        assert database.session.get(PurchaseInvoice, note.id).docstatus == 2
        source = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert compute_outstanding_amount(source, signed=True) == Decimal("200")
        assert compute_outstanding_amount(database.session.get(PurchaseInvoice, note.id), signed=True) == Decimal("0")
        assert _stock_totals(ids["item_code"]) == stock_before == (Decimal("10"), Decimal("1200"))
        assert set(_net_by_book_for_account(service_expense_id).values()) == {Decimal("0")}
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=note.id)).scalars().all() == []
        supplier_total = database.session.execute(
            select(func.coalesce(func.sum(ARAPLedgerEntry.document_amount), 0)).where(
                ARAPLedgerEntry.party_id == source.supplier_id
            )
        ).scalar_one()
        assert Decimal(str(supplier_total)) == Decimal("200")
