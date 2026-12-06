# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: S2P invoices for services post AP and expense without stock."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.database import (
    Accounts,
    ARAPLedgerEntry,
    ARAPLedgerBookEntry,
    CompanyDefaultAccount,
    CompanyParty,
    Book,
    Currency,
    ExchangeRate,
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


def _post_service_invoice(
    client, suffix: str, seed: dict[str, object], line_amounts: list[str] | None = None, *, submit: bool = True
) -> str:
    """Create and optionally post a direct service invoice through HTTP."""
    supplier_invoice_no = f"SVC-INV-{suffix}"
    data: dict[str, object] = {
        "company": "cacao",
        "supplier_id": seed["supplier_id"],
        "supplier_invoice_no": supplier_invoice_no,
        "posting_date": "2026-05-20",
        "transaction_currency": "NIO",
        "document_type": "purchase_invoice",
    }
    if line_amounts is None:
        line_amounts = ["125"]
        quantities = ["2"]
    else:
        quantities = ["1"] * len(line_amounts)
    for index, (amount, quantity) in enumerate(zip(line_amounts, quantities)):
        data.update(
            {
                f"item_code_{index}": seed["service_code"],
                f"item_name_{index}": seed["service_name"],
                f"qty_{index}": quantity,
                f"uom_{index}": "UND",
                f"rate_{index}": amount,
            }
        )
    response = client.post(
        "/buying/purchase-invoice/new",
        data=data,
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Factura de compra creada correctamente." in response.get_data(as_text=True)

    with client.application.app_context():
        invoice = database.session.execute(
            select(PurchaseInvoice).filter_by(supplier_invoice_no=supplier_invoice_no)
        ).scalar_one()
        invoice_id = str(invoice.id)
    if not submit:
        return invoice_id
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    with client.application.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        response_text = response.get_data(as_text=True)
        error = response_text.split('<div class="alert alert-danger mb-0" role="alert">')[-1].split("</div>")[0]
        assert invoice is not None and invoice.docstatus == 1, error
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


def _configure_usd_books_and_rate(app, book_ids: tuple[str, ...]) -> None:
    """Set both active ledgers to USD and persist the invoice-date NIO/USD rate."""
    with app.app_context():
        if database.session.execute(select(Currency).filter_by(code="USD")).scalar_one_or_none() is None:
            database.session.add(Currency(code="USD", name="Dólar", decimals=2, active=True))
        books = database.session.scalars(select(Book).where(Book.id.in_(book_ids))).all()
        assert len(books) == len(book_ids)
        for book in books:
            book.currency = "USD"

        rate_date = date(2026, 5, 20)
        rate = database.session.execute(
            select(ExchangeRate).filter_by(origin="USD", destination="NIO", date=rate_date)
        ).scalar_one_or_none()
        if rate is None:
            database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.5"), date=rate_date))
        else:
            rate.rate = Decimal("36.5")
        database.session.commit()


def _assert_foreign_book_invoice_posted(app, invoice_id: str, book_ids: tuple[str, ...]) -> None:
    """Check historical conversion and exact AP/expense equality in USD books."""
    with app.app_context():
        entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
        ).all()
        assert len(entries) == 2 * len(book_ids)
        for book_id in book_ids:
            book_entries = [entry for entry in entries if entry.ledger_id == book_id]
            assert len(book_entries) == 2
            expense = next(entry for entry in book_entries if entry.account_code == "5201")
            payable = next(entry for entry in book_entries if entry.account_code == "2101")
            assert expense.debit == Decimal("6.85")
            assert payable.credit == Decimal("6.85")
            assert expense.debit == payable.credit
            assert expense.company_currency == payable.company_currency == "USD"
            assert expense.exchange_rate == payable.exchange_rate == Decimal("0.027397260")


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_factura_nio_con_tasa_historica_se_postea_en_libros_usd(request, environment_fixture, desktop_mode):
    """Post an NIO purchase invoice through HTTP when each active book uses USD."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(environment, suffix, desktop_mode)
    book_ids = tuple(seed["book_ids"])
    _configure_usd_books_and_rate(app, book_ids)

    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed)

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice.transaction_currency == "NIO"
        assert invoice.base_currency == "NIO"
        assert invoice.exchange_rate == Decimal("1")
    _assert_foreign_book_invoice_posted(app, invoice_id, book_ids)


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_factura_multilinea_cuantiza_en_usd_y_registra_residuo_real(request, environment_fixture, desktop_mode):
    """A real HTTP invoice posts a cent residual to the rounding account per book."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(env, suffix, desktop_mode)
    book_ids = tuple(seed["book_ids"])
    _configure_usd_books_and_rate(app, book_ids)

    amounts = ["968.33"] * 10 + ["977.33", "959.38"]
    with app.app_context():
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        rounding_account = Accounts(
            entity="cacao",
            code=f"RND{suffix[:6]}",
            name="Cuenta de redondeo",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding_account)
        database.session.flush()
        defaults.default_rounding_account_id = rounding_account.id
        database.session.add(
            ExchangeRate(
                origin="NIO",
                destination="USD",
                rate=Decimal("0.027304276"),
                date=date(2026, 5, 20),
            )
        )
        database.session.commit()

    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed, amounts)

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 1
        assert invoice.grand_total == Decimal("11620.01")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("11620.01")
        entries = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
        ).all()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        for book_id in book_ids:
            rows = [entry for entry in entries if entry.ledger_id == book_id]
            assert sum((entry.debit or Decimal("0") for entry in rows), Decimal("0")) == sum(
                (entry.credit or Decimal("0") for entry in rows), Decimal("0")
            )
            expense_total = sum((entry.debit or Decimal("0") for entry in rows if entry.account_code == "5201"), Decimal("0"))
            payable_total = sum((entry.credit or Decimal("0") for entry in rows if entry.account_code == "2101"), Decimal("0"))
            payable_rows = [entry for entry in rows if entry.account_code == "2101" and entry.credit]
            ap_book_rows = database.session.scalars(
                select(ARAPLedgerBookEntry)
                .join(ARAPLedgerEntry)
                .filter(
                    ARAPLedgerEntry.document_id == invoice_id,
                    ARAPLedgerBookEntry.ledger_id == book_id,
                )
            ).all()
            rounding_rows = [entry for entry in rows if entry.account_id == defaults.default_rounding_account_id]
            assert expense_total == Decimal("317.29")
            assert payable_total == Decimal("317.28")
            assert len(payable_rows) == len(ap_book_rows) == 1
            assert ap_book_rows[0].gl_entry_id == payable_rows[0].id
            assert ap_book_rows[0].credit == payable_rows[0].credit == Decimal("317.28")
            assert len(rounding_rows) == 1
            assert rounding_rows[0].credit == Decimal("0.01")

    cancelled = client.post(
        f"/buying/purchase-invoice/{invoice_id}/cancel",
        data={"reason": "Prueba de reversión del redondeo"},
        follow_redirects=True,
    )
    assert cancelled.status_code == 200
    assert "Factura de compra cancelada con reverso contable." in cancelled.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 2
        rows = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
        ).all()
        for book_id in book_ids:
            book_rows = [entry for entry in rows if entry.ledger_id == book_id]
            assert len(book_rows) % 2 == 0
            assert all(entry.is_cancelled for entry in book_rows if not entry.is_reversal)
            for account_id in {entry.account_id for entry in book_rows}:
                account_rows = [entry for entry in book_rows if entry.account_id == account_id]
                assert (
                    sum(
                        ((entry.debit or Decimal("0")) - (entry.credit or Decimal("0")) for entry in account_rows),
                        Decimal("0"),
                    )
                    == 0
                )


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
def test_residuo_monetario_sin_cuenta_de_redondeo_no_deja_evidencia_parcial(request, environment_fixture, desktop_mode):
    """A missing rounding account blocks atomically when final quantization leaves a residue."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(env, suffix, desktop_mode)
    book_ids = tuple(seed["book_ids"])
    _configure_usd_books_and_rate(app, book_ids)
    amounts = ["968.33"] * 10 + ["977.33", "959.38"]

    with app.app_context():
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = None
        database.session.add(
            ExchangeRate(
                origin="NIO",
                destination="USD",
                rate=Decimal("0.027304276"),
                date=date(2026, 5, 20),
            )
        )
        database.session.commit()

    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed, amounts, submit=False)
    response = client.post(f"/buying/purchase-invoice/{invoice_id}/submit", follow_redirects=True)
    assert response.status_code == 200
    assert "Configure la cuenta de redondeo" in response.get_data(as_text=True)

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None and invoice.docstatus == 0
        assert (
            database.session.execute(
                select(GLEntry.id).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id)
            ).first()
            is None
        )


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite-diagnostic", "cloud-postgresql"],
)
@pytest.mark.parametrize(("decimals", "expected"), [(0, "123"), (2, "123.46"), (3, "123.457"), (8, "123.45678910")])
def test_libro_multimoneda_publica_gl_y_ap_con_precision_de_su_moneda(
    request, environment_fixture, desktop_mode, decimals: int, expected: str
):
    """The authenticated S2P route quantizes GL and AP book values per target currency."""
    env = request.getfixturevalue(environment_fixture)
    app = env.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(env, suffix, desktop_mode)
    book_ids = tuple(seed["book_ids"])
    currency_code = f"D{decimals}X"
    exchange_rate = Decimal("1.234567891")
    with app.app_context():
        target_book = database.session.get(Book, book_ids[1])
        assert target_book is not None
        database.session.add(Currency(code=currency_code, name=f"Moneda {decimals} decimales", decimals=decimals, active=True))
        database.session.flush()
        target_book.currency = currency_code
        database.session.add(
            ExchangeRate(
                origin="NIO",
                destination=currency_code,
                rate=exchange_rate,
                date=date(2026, 5, 20),
            )
        )
        database.session.commit()

    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed, ["100"])
    expected_amount = Decimal(expected)

    with app.app_context():
        rows = database.session.scalars(
            select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice_id, ledger_id=book_ids[1])
        ).all()
        assert len(rows) == 2
        assert next(entry for entry in rows if entry.account_code == "5201").debit == expected_amount
        payable = next(entry for entry in rows if entry.account_code == "2101")
        assert payable.credit == expected_amount
        book_subledger = database.session.scalars(
            select(ARAPLedgerBookEntry)
            .join(ARAPLedgerEntry)
            .filter(ARAPLedgerEntry.document_id == invoice_id, ARAPLedgerBookEntry.ledger_id == book_ids[1])
        ).one()
        assert book_subledger.credit == payable.credit == expected_amount


@pytest.mark.parametrize("desktop_mode", [True, False], ids=["desktop", "cloud-sqlite"])
def test_factura_de_servicio_se_postea_a_gasto_y_ap_sin_stock(entorno_contable_aislado, desktop_mode):
    """The real purchase HTTP routes post a non-stock service invoice."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    seed = _configure_service_purchase(entorno_contable_aislado, suffix, desktop_mode)
    client = _authenticated_client(app, str(seed["user_id"]), int(seed["auth_version"]))
    invoice_id = _post_service_invoice(client, suffix, seed)
    _assert_service_invoice_posted(app, invoice_id, seed["book_ids"])
