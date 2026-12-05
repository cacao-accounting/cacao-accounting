# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: S2P invoices for services post AP and expense without stock."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.database import (
    CompanyDefaultAccount,
    CompanyParty,
    GLEntry,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseMatchingConfig,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    database,
)


def _configure_service_purchase(env, suffix: str, desktop_mode: bool) -> dict[str, object]:
    """Configure a permitted direct service invoice and return stable identifiers."""
    app = env.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    book_ids = tuple(inspect(book).identity[0] for book in (env.book_primary, env.book_secondary))
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        link = database.session.execute(select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)).scalar_one()
        link.allow_purchase_invoice_without_order = True
        link.allow_purchase_invoice_without_receipt = True
        matching = database.session.execute(select(PurchaseMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if matching is None:
            matching = PurchaseMatchingConfig(
                company="cacao",
                matching_type="2-way",
                require_purchase_order=False,
                bridge_account_required=False,
                auto_reconcile=False,
            )
            database.session.add(matching)
        matching.require_purchase_order = False
        matching.auto_reconcile = False
        service = Item(
            code=f"SVC-{suffix}",
            name="Servicio de soporte",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            default_uom="UND",
        )
        database.session.add(service)
        database.session.commit()
        service_code, service_name = service.code, service.name
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        return {
            "book_ids": book_ids,
            "supplier_id": supplier.id,
            "service_code": service_code,
            "service_name": service_name,
            "user_id": admin.id,
            "auth_version": admin.auth_version,
        }


def _authenticated_client(app, user_id: str, auth_version: int):
    """Create a test client with an authenticated session."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _post_service_invoice(client, suffix: str, seed: dict[str, object]) -> str:
    """Create and post one direct service invoice through HTTP."""
    supplier_invoice_no = f"SVC-INV-{suffix}"
    response = client.post(
        "/buying/purchase-invoice/new",
        data={
            "company": "cacao",
            "supplier_id": seed["supplier_id"],
            "supplier_invoice_no": supplier_invoice_no,
            "posting_date": "2026-05-20",
            "transaction_currency": "NIO",
            "document_type": "purchase_invoice",
            "item_code_0": seed["service_code"],
            "item_name_0": seed["service_name"],
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "125",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Factura de compra creada correctamente." in response.get_data(as_text=True)

    with client.application.app_context():
        invoice = database.session.execute(
            select(PurchaseInvoice).filter_by(supplier_invoice_no=supplier_invoice_no)
        ).scalar_one()
        invoice_id = str(invoice.id)
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    return invoice_id


def _assert_service_invoice_posted(app, invoice_id: str, book_ids: tuple[str, ...]) -> None:
    """Check AP, GL, and inventory invariants after HTTP submission."""
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice.grand_total == Decimal("250")
        assert invoice.outstanding_amount == Decimal("250")
        assert (
            database.session.execute(
                select(StockLedgerEntry.id).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
            ).first()
            is None
        )
        assert (
            database.session.execute(
                select(StockValuationLayer.id).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
            ).first()
            is None
        )

        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
        ).all()
        assert len(entries) == 2 * len(book_ids)
        for book_id in book_ids:
            book_entries = [entry for entry in entries if entry.ledger_id == book_id]
            assert len(book_entries) == 2
            assert sum(
                (entry.debit for entry in book_entries if entry.account_id == defaults.default_expense), Decimal("0")
            ) == Decimal("250")
            assert sum(
                (entry.credit for entry in book_entries if entry.account_id == defaults.default_payable), Decimal("0")
            ) == Decimal("250")


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud-sqlite"])
def test_factura_de_servicio_se_postea_a_gasto_y_ap_sin_stock(entorno_contable_aislado, desktop_mode):
    """The real purchase HTTP routes post a non-stock service invoice."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(entorno_contable_aislado, suffix, desktop_mode)
    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed)
    _assert_service_invoice_posted(app, invoice_id, seed["book_ids"])
