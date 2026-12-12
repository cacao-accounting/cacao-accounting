# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1704: el anticipo creado en banca persiste, recarga y se aplica después."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.posting_service import submit_document
from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPLedgerBookEntry,
    ARAPOpenItem,
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyParty,
    CompanyDefaultAccount,
    ComprobanteContable,
    Currency,
    DocumentRelation,
    Entity,
    ExchangeRate,
    GLEntry,
    Item,
    Party,
    PaymentEntry,
    PaymentExternalReference,
    PaymentReference,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseMatchingConfig,
    TaxRule,
    UOM,
    User,
    WithholdingCertificate,
    database,
)
from cacao_accounting.document_flow.payment import apply_advance_to_invoice
from cacao_accounting.internal_control_service import audit_actor


def _crear_cuenta_anticipo() -> str:
    """Garantiza una cuenta de anticipo a proveedores para la compañía."""
    cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1201")).scalar_one_or_none()
    if cuenta is None:
        cuenta = Accounts(
            entity="cacao",
            code="1201",
            name="Anticipos a proveedores",
            classification="asset",
            account_type="supplier_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.flush()
    return cuenta.id


def _preparar(
    app,
    *,
    invoice_currency: str = "NIO",
    invoice_amount: Decimal = Decimal("25"),
    invoice_exchange_rate: Decimal = Decimal("1"),
) -> dict[str, str]:
    """Crea banco, cuenta bancaria y factura posteada para el anticipo."""
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        supplier_company = database.session.execute(
            database.select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one()
        supplier_company.allow_purchase_invoice_without_order = True
        supplier_company.allow_purchase_invoice_without_receipt = True
        matching = database.session.execute(
            database.select(PurchaseMatchingConfig).filter_by(company="cacao")
        ).scalar_one_or_none()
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
        matching.bridge_account_required = False
        matching.auto_reconcile = False
        banco = Bank(name=f"Banco anticipo {uuid4().hex[:6]}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        banco_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        cuenta_bancaria = BankAccount(
            company="cacao",
            bank_id=banco.id,
            account_name="Cuenta anticipo",
            account_no=f"ANT-{uuid4().hex[:6]}",
            currency="NIO",
            gl_account_id=banco_gl.id,
            is_active=True,
        )
        database.session.add(cuenta_bancaria)
        database.session.flush()
        anticipo_id = _crear_cuenta_anticipo()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        previous_advance = defaults.supplier_advance_account_id
        previous_auto_apply = defaults.apply_advances_automatically
        previous_exchange_loss = defaults.exchange_loss_account_id
        defaults.supplier_advance_account_id = anticipo_id
        defaults.apply_advances_automatically = True
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        item = Item(
            code=f"ADV-SVC-{uuid4().hex[:8]}",
            name="Servicio para anticipo",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            default_uom="UND",
        )
        database.session.add(item)
        database.session.flush()
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        expense = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        if invoice_currency != "NIO":
            currency = database.session.execute(
                database.select(Currency).filter_by(code=invoice_currency)
            ).scalar_one_or_none()
            if currency is None:
                database.session.add(Currency(code=invoice_currency, name=invoice_currency, decimals=2, active=True))
            invoice_rate = database.session.execute(
                database.select(ExchangeRate).filter_by(
                    origin=invoice_currency,
                    destination="NIO",
                    date=date(2026, 5, 15),
                )
            ).scalar_one_or_none()
            if invoice_rate is None:
                database.session.add(
                    ExchangeRate(
                        origin=invoice_currency,
                        destination="NIO",
                        date=date(2026, 5, 15),
                        rate=invoice_exchange_rate,
                    )
                )
            else:
                invoice_rate.rate = invoice_exchange_rate
            payment_rate = database.session.execute(
                database.select(ExchangeRate).filter_by(
                    origin=invoice_currency,
                    destination="NIO",
                    date=date(2026, 5, 20),
                )
            ).scalar_one_or_none()
            if payment_rate is None:
                database.session.add(
                    ExchangeRate(
                        origin=invoice_currency,
                        destination="NIO",
                        date=date(2026, 5, 20),
                        rate=Decimal("37"),
                    )
                )
            else:
                payment_rate.rate = Decimal("37")
            inverse_payment_rate = database.session.execute(
                database.select(ExchangeRate).filter_by(
                    origin="NIO",
                    destination=invoice_currency,
                    date=date(2026, 5, 20),
                )
            ).scalar_one_or_none()
            inverse_rate_value = (Decimal("1") / Decimal("37")).quantize(Decimal("0.000000001"))
            if inverse_payment_rate is None:
                database.session.add(
                    ExchangeRate(
                        origin="NIO",
                        destination=invoice_currency,
                        date=date(2026, 5, 20),
                        rate=inverse_rate_value,
                    )
                )
            else:
                inverse_payment_rate.rate = inverse_rate_value
            defaults.exchange_loss_account_id = expense.id
            database.session.flush()
        factura = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_no=f"PI-1704-{uuid4().hex[:6]}",
            document_type="purchase_invoice",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            transaction_currency=invoice_currency,
            base_currency="NIO",
            exchange_rate=invoice_exchange_rate,
            total=invoice_amount,
            base_total=invoice_amount * invoice_exchange_rate,
            grand_total=invoice_amount,
            base_grand_total=invoice_amount * invoice_exchange_rate,
            outstanding_amount=invoice_amount,
            base_outstanding_amount=invoice_amount * invoice_exchange_rate,
        )
        database.session.add(factura)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=factura.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom=uom.code,
                rate=invoice_amount,
                amount=invoice_amount,
                base_amount=invoice_amount * invoice_exchange_rate,
                expense_account_id=expense.id,
            )
        )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(factura, actor.id):
            submit_document(factura)
        database.session.commit()
        return {
            "banco": cuenta_bancaria.id,
            "factura": factura.id,
            "proveedor": supplier.id,
            "advance_account": anticipo_id,
            "previous_advance": previous_advance,
            "previous_auto_apply": previous_auto_apply,
            "previous_exchange_loss": previous_exchange_loss,
            "exchange_loss_account": str(expense.id),
        }


def _pagar(
    client,
    ids: dict[str, str],
    *,
    advance: bool | None,
    amount: str,
    options: dict[str, Any] | None = None,
) -> str:
    """Envía el formulario de pago por la ruta real."""
    overrides = options or {}
    payload: dict[str, str | bool | list[dict[str, str]]] = {
        "payment_type": overrides.get("payment_type", "pay"),
        "company": "cacao",
        "bank_account_id": overrides.get("bank_account_id", ids["banco"]),
        "mode_of_payment": overrides.get("mode_of_payment", "transfer"),
        "posting_date": overrides.get("posting_date", "2026-05-15"),
        "paid_amount": amount,
        "currency": overrides.get("currency", "NIO"),
        "party_type": overrides.get("party_type", "supplier"),
        "party_id": overrides.get("party_id") or ids["proveedor"],
        "lines": overrides.get("lines") or [],
    }
    if advance is not None:
        payload["advance_mode"] = advance
    if overrides.get("tax_lines") is not None:
        payload["tax_lines"] = overrides["tax_lines"]
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None, response.headers["Location"]
    return match.group(1)


def _aprobar(client, payment_id: str) -> Any:
    """Aprueba y contabiliza el pago recién creado por la ruta HTTP."""
    response = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert response.status_code == 302
    return response


def _cancelar(client, payment_id: str) -> None:
    """Cancela el anticipo contabilizado por la ruta HTTP."""
    response = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Prueba de cancelación de anticipo", "cancellation_date": "2026-05-15"},
        follow_redirects=False,
    )
    assert response.status_code == 302


def _cliente_autenticado(app):
    """Build an authenticated client for the active isolated database."""
    with app.app_context():
        actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        actor_id, auth_version = str(actor.id), actor.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": actor_id, "_auth_version": auth_version, "_fresh": True})
    return client


def _assert_payment_reference(payment_id: str, invoice_id: str) -> None:
    """Checks the booked payment's NIO settlement against its USD invoice allocation."""
    reference = database.session.execute(
        database.select(PaymentReference).filter_by(payment_id=payment_id, reference_id=invoice_id)
    ).scalar_one()
    assert reference.allocated_amount == Decimal("100")
    assert reference.payment_amount == Decimal("3700")
    assert reference.payment_currency == "NIO"
    assert reference.payment_exchange_rate == Decimal("37")


def test_pago_ap_usd_desde_banco_nio_registra_perdida_realizada_en_todos_los_libros(
    entorno_contable_sqlite_persistente,
):
    """El pago público conserva AP histórico y registra banco y pérdida por libro."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    ids = _preparar(
        app,
        invoice_currency="USD",
        invoice_amount=Decimal("100"),
        invoice_exchange_rate=Decimal("36"),
    )
    client = _cliente_autenticado(app)
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="3700",
            options={
                "posting_date": "2026-05-20",
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "100",
                        "payment_exchange_rate": "37",
                    }
                ],
            },
        )
        submit_response = _aprobar(client, payment_id)

        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            invoice = database.session.get(PurchaseInvoice, ids["factura"])
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            payable_id = str(defaults.default_payable)
            books = database.session.execute(
                database.select(Book.id, Book.currency).where(Book.entity == "cacao", Book.status == "activo")
            ).all()
            with client.session_transaction() as session:
                flashes = session.get("_flashes", [])
            assert payment is not None and payment.docstatus == 1, (submit_response.headers.get("Location"), flashes)
            assert invoice is not None and invoice.outstanding_amount == Decimal("0")
            assert ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"]) == Decimal("0")
            assert payment.is_advance is False
            _assert_payment_reference(payment_id, ids["factura"])

            rows = (
                database.session.execute(
                    database.select(GLEntry).where(
                        GLEntry.voucher_type == "payment_entry",
                        GLEntry.voucher_id == payment_id,
                        GLEntry.is_cancelled.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            assert {row.ledger_id for row in rows} == {book_id for book_id, _ in books}
            for book_id, book_currency in books:
                book_rows = [row for row in rows if row.ledger_id == book_id]
                assert sum((row.debit for row in book_rows), Decimal("0")) == sum(
                    (row.credit for row in book_rows), Decimal("0")
                )
                bank_gl_id = database.session.get(BankAccount, ids["banco"]).gl_account_id
                expected_lines = (
                    {
                        (payable_id, Decimal("3600.00"), Decimal("0.00")),
                        (ids["exchange_loss_account"], Decimal("100.00"), Decimal("0.00")),
                        (bank_gl_id, Decimal("0.00"), Decimal("3700.00")),
                    }
                    if book_currency == "NIO"
                    else {
                        (payable_id, Decimal("100.00"), Decimal("0.00")),
                        (bank_gl_id, Decimal("0.00"), Decimal("100.00")),
                    }
                )
                assert {(row.account_id, row.debit, row.credit) for row in book_rows} == expected_lines
                payable_line = next(row for row in book_rows if row.account_id == payable_id)
                assert payable_line.account_currency == "USD"
                assert payable_line.debit_in_account_currency == Decimal("100.00")
                assert payable_line.company_currency == book_currency
                assert payable_line.exchange_rate == (Decimal("36") if book_currency == "NIO" else Decimal("1"))
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()


def test_pago_usd_sin_tasa_al_contabilizar_no_crea_gl_ni_arap(entorno_contable_aislado):
    """A missing book conversion rejects submit atomically and leaves the draft open."""
    app = entorno_contable_aislado.app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    try:
        with app.app_context():
            usd = database.session.execute(database.select(Currency).filter_by(code="USD")).scalar_one_or_none()
            if usd is None:
                usd = Currency(code="USD", name="US Dollar", decimals=2, active=True)
                database.session.add(usd)
            bank_gl = Accounts(
                entity="cacao",
                code=f"BANK-2592-{uuid4().hex[:8]}",
                name="Banco USD para control de tasa",
                classification="asset",
                account_type="bank",
                currency="USD",
                group=False,
                active=True,
                enabled=True,
            )
            bank = Bank(name=f"Banco USD {uuid4().hex[:8]}", is_active=True)
            database.session.add_all([bank_gl, bank])
            database.session.flush()
            bank_account = BankAccount(
                company="cacao",
                bank_id=bank.id,
                account_name="Cuenta USD control tasa",
                account_no=f"USD-{uuid4().hex[:8]}",
                currency="USD",
                gl_account_id=bank_gl.id,
                is_active=True,
            )
            rate = database.session.execute(
                database.select(ExchangeRate).filter_by(
                    origin="USD",
                    destination="NIO",
                    date=date(2026, 5, 20),
                )
            ).scalar_one_or_none()
            if rate is None:
                rate = ExchangeRate(
                    origin="USD",
                    destination="NIO",
                    date=date(2026, 5, 20),
                    rate=Decimal("37"),
                )
                database.session.add(rate)
            else:
                rate.rate = Decimal("37")
            database.session.add(bank_account)
            database.session.commit()
            bank_account_id = str(bank_account.id)

        payment_id = _pagar(
            client,
            ids,
            advance=True,
            amount="10",
            options={
                "bank_account_id": bank_account_id,
                "currency": "USD",
                "posting_date": "2026-05-20",
            },
        )
        with app.app_context():
            database.session.execute(
                delete(ExchangeRate).where(
                    ExchangeRate.origin == "USD",
                    ExchangeRate.destination == "NIO",
                    ExchangeRate.date <= date(2026, 5, 20),
                )
            )
            database.session.execute(
                delete(ExchangeRate).where(
                    ExchangeRate.origin == "NIO",
                    ExchangeRate.destination == "USD",
                    ExchangeRate.date <= date(2026, 5, 20),
                )
            )
            draft_payment = database.session.get(PaymentEntry, payment_id)
            assert draft_payment is not None and draft_payment.docstatus == 0
            draft_payment.exchange_rate = None
            database.session.commit()

        response = _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            gl_rows = database.session.execute(
                database.select(GLEntry.id).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                )
            ).all()
            arap_rows = database.session.execute(
                database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == payment_id)
            ).all()
            with client.session_transaction() as session:
                flashes = session.get("_flashes", [])

            assert response.status_code == 302
            assert payment is not None and payment.docstatus == 0
            assert gl_rows == []
            assert arap_rows == []
            assert any(category == "danger" and "cambio" in message.lower() for category, message in flashes), flashes
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()


def _crear_caja_2590(app) -> str:
    """Crea una caja NIO para el primer pago del escenario #2590."""
    with app.app_context():
        cash_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
        cash_account = BankAccount(
            company="cacao",
            bank_id=None,
            account_kind="cash",
            account_name="Caja para prueba #2590",
            account_no=f"CAJA-{uuid4().hex[:8]}",
            currency="NIO",
            gl_account_id=cash_gl.id,
            is_active=True,
        )
        database.session.add(cash_account)
        database.session.flush()
        cash_account_id = str(cash_account.id)
        database.session.commit()
    return cash_account_id


def _verificar_pago_parcial_2590(
    app, ids: dict[str, str], payment_id: str, payment_values: tuple[Decimal, Decimal, str]
) -> None:
    """Verifies posted payment evidence, GL, and AP balances for every book."""
    amount, outstanding, account_id = payment_values
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1
        assert payment.mode_of_payment in {"cash", "transfer"}
        reference = database.session.execute(database.select(PaymentReference).filter_by(payment_id=payment_id)).scalar_one()
        assert reference.allocated_amount == amount
        assert reference.discount_amount in (None, Decimal("0"))
        assert database.session.query(WithholdingCertificate).filter_by(payment_id=payment_id).count() == 0
        assert ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"]) == outstanding

        payable = (
            database.session.execute(database.select(Accounts).filter_by(entity="cacao", account_type="payable"))
            .scalars()
            .first()
        )
        bank_account = database.session.get(BankAccount, account_id)
        assert payable is not None and bank_account is not None and bank_account.gl_account_id
        entries = database.session.execute(database.select(GLEntry).filter_by(voucher_id=payment_id)).scalars().all()
        assert entries
        for ledger_id in {entry.ledger_id for entry in entries}:
            ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
            assert sum((entry.debit for entry in ledger_entries), Decimal("0")) == sum(
                (entry.credit for entry in ledger_entries), Decimal("0")
            )
            assert sum((entry.debit for entry in ledger_entries if entry.account_id == payable.id), Decimal("0")) == amount
            assert (
                sum((entry.credit for entry in ledger_entries if entry.account_id == bank_account.gl_account_id), Decimal("0"))
                == amount
            )
        ap_entries = (
            database.session.execute(
                database.select(ARAPLedgerBookEntry)
                .join(ARAPLedgerEntry)
                .where(
                    ARAPLedgerEntry.document_id == payment_id,
                    ARAPLedgerEntry.document_type == "payment_entry",
                )
            )
            .scalars()
            .all()
        )
        assert ap_entries
        assert {entry.ledger_id for entry in ap_entries} == {entry.ledger_id for entry in entries}


def test_pago_parcial_exceso_y_cierre_de_factura_2590(entorno_contable_sqlite_persistente):
    """El exceso se rechaza y una factura cerrada deja de precargarse."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    ids = _preparar(app, invoice_amount=Decimal("1000"))
    client = _cliente_autenticado(app)
    try:
        cash_account_id = _crear_caja_2590(app)

        first_payment = _pagar(
            client,
            ids,
            advance=None,
            amount="350",
            options={
                "bank_account_id": cash_account_id,
                "mode_of_payment": "cash",
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "350",
                        "payment_exchange_rate": "1",
                    }
                ],
            },
        )
        _aprobar(client, first_payment)
        _verificar_pago_parcial_2590(app, ids, first_payment, (Decimal("350"), Decimal("650"), cash_account_id))
        with app.app_context():
            database.session.remove()
            invoice = database.session.get(PurchaseInvoice, ids["factura"])
            assert invoice is not None and invoice.outstanding_amount == Decimal("650")

        excessive_payload = {
            "payment_type": "pay",
            "company": "cacao",
            "bank_account_id": ids["banco"],
            "posting_date": "2026-05-15",
            "paid_amount": "650.01",
            "currency": "NIO",
            "mode_of_payment": "transfer",
            "party_type": "supplier",
            "party_id": ids["proveedor"],
            "lines": [
                {
                    "reference_type": "purchase_invoice",
                    "reference_id": ids["factura"],
                    "allocated_amount": "650.01",
                    "payment_exchange_rate": "1",
                }
            ],
        }
        with app.app_context():
            payment_counts_before = (
                database.session.query(PaymentEntry).count(),
                database.session.query(PaymentReference).count(),
            )
            gl_count_before = database.session.query(GLEntry).count()
            ap_balance_before = ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"])
        response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(excessive_payload)})
        assert response.status_code == 200
        assert "no puede ser mayor al saldo pendiente" in response.get_data(as_text=True).lower()
        with app.app_context():
            assert database.session.get(PurchaseInvoice, ids["factura"]).outstanding_amount == Decimal("650")
            assert (
                database.session.query(PaymentEntry).count(),
                database.session.query(PaymentReference).count(),
            ) == payment_counts_before
            assert database.session.query(GLEntry).count() == gl_count_before
            assert ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"]) == ap_balance_before

        second_payment = _pagar(
            client,
            ids,
            advance=None,
            amount="650",
            options={
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "650",
                        "payment_exchange_rate": "1",
                    }
                ]
            },
        )
        _aprobar(client, second_payment)
        _verificar_pago_parcial_2590(app, ids, second_payment, (Decimal("650"), Decimal("0"), ids["banco"]))
        with app.app_context():
            database.session.remove()
            invoice = database.session.get(PurchaseInvoice, ids["factura"])
            assert invoice is not None and invoice.outstanding_amount == Decimal("0")

        response = client.get(f"/cash_management/payment/new?from_purchase_invoice={ids['factura']}")
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert ids["factura"] not in page
        assert "PI-1704-" not in page
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()


def test_referencia_externa_append_only_con_controles_activos_2591(entorno_contable_aislado):
    """Agrega/corrige referencia externa sin alterar un pago publicado."""
    app = entorno_contable_aislado.app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    previous_desktop = app.config.get("MODO_ESCRITORIO")
    previous_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="25",
            options={
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "25",
                        "payment_exchange_rate": "1",
                    }
                ]
            },
        )
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            invoice = database.session.get(PurchaseInvoice, ids["factura"])
            assert payment is not None and payment.docstatus == 1
            assert invoice is not None and invoice.outstanding_amount == Decimal("0")
            payment_state = (payment.paid_amount, payment.reference_no, payment.docstatus)
            financial_state = (
                tuple(
                    database.session.execute(
                        database.select(GLEntry.id).where(
                            GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id
                        )
                    ).scalars()
                ),
                tuple(
                    database.session.execute(
                        database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == payment_id)
                    ).scalars()
                ),
                tuple(
                    database.session.execute(
                        database.select(PaymentReference.id).where(PaymentReference.payment_id == payment_id)
                    ).scalars()
                ),
            )

        for reference in ("TRF-2591-A", "TRF-2591-B"):
            response = client.post(
                f"/cash_management/payment/{payment_id}/external-reference",
                data={"external_reference": reference},
            )
            assert response.status_code == 302

        detail = client.get(f"/cash_management/payment/{payment_id}")
        assert "TRF-2591-B" in detail.get_data(as_text=True)
        with app.app_context():
            payment = database.session.get(PaymentEntry, payment_id)
            invoice = database.session.get(PurchaseInvoice, ids["factura"])
            versions = (
                database.session.execute(
                    database.select(PaymentExternalReference)
                    .where(PaymentExternalReference.payment_id == payment_id)
                    .order_by(PaymentExternalReference.version)
                )
                .scalars()
                .all()
            )
            assert payment is not None and (payment.paid_amount, payment.reference_no, payment.docstatus) == payment_state
            assert invoice is not None and invoice.outstanding_amount == Decimal("0")
            assert (
                tuple(
                    database.session.execute(
                        database.select(GLEntry.id).where(
                            GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id
                        )
                    ).scalars()
                ),
                tuple(
                    database.session.execute(
                        database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id == payment_id)
                    ).scalars()
                ),
                tuple(
                    database.session.execute(
                        database.select(PaymentReference.id).where(PaymentReference.payment_id == payment_id)
                    ).scalars()
                ),
            ) == financial_state
            assert [(row.version, row.external_reference) for row in versions] == [
                (1, "TRF-2591-A"),
                (2, "TRF-2591-B"),
            ]
            assert all(row.created_by for row in versions)
    finally:
        if previous_desktop is None:
            app.config.pop("MODO_ESCRITORIO", None)
        else:
            app.config["MODO_ESCRITORIO"] = previous_desktop
        if previous_controls is None:
            app.config.pop("INTERNAL_CONTROLS_ENFORCE", None)
        else:
            app.config["INTERNAL_CONTROLS_ENFORCE"] = previous_controls
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()


def _crear_regla_retencion_tax(app) -> tuple[str, str]:
    """Crea una regla de pago y su cuenta pasivo de tipo tax."""
    with app.app_context():
        tax_account = Accounts(
            entity="cacao",
            code=f"TAX-PAY-{uuid4().hex[:6]}",
            name="Pasivo fiscal de prueba",
            classification="liability",
            account_type="tax",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(tax_account)
        database.session.flush()
        rule = TaxRule(
            company="cacao",
            name=f"Retención pago {uuid4().hex[:6]}",
            concept="withholding",
            applies_to="purchase",
            tax_type="withholding",
            recognition_event="payment_confirmed",
            rate=Decimal("10"),
            account_id=tax_account.id,
            is_active=True,
        )
        database.session.add(rule)
        database.session.commit()
        return str(tax_account.id), str(rule.id)


def _previsualizar_retencion(client, ids: dict[str, str], base_amount: Decimal, rule_id: str) -> list[dict[str, Any]]:
    """Obtiene las líneas calculadas por el endpoint fiscal usado por el formulario."""
    response = client.post(
        "/api/fiscal/preview",
        json={
            "document_type": "payment_entry",
            "payment_type": "pay",
            "company": "cacao",
            "posting_date": "2026-05-15",
            "currency": "NIO",
            "party_type": "supplier",
            "party_id": ids["proveedor"],
            "lines": [
                {
                    "uid": "PAYMENT-REF",
                    "item_code": "PAYMENT",
                    "item_name": "Payment",
                    "qty": "1",
                    "rate": str(base_amount),
                    "amount": str(base_amount),
                }
            ],
            "tax_lines": [],
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    result = response.get_json()
    assert result is not None and result["errors"] == []
    tax_lines = result["tax_lines"]
    assert len(tax_lines) == 1
    assert tax_lines[0]["source_rule_id"] == rule_id
    assert Decimal(tax_lines[0]["base_amount"]) == base_amount
    return tax_lines


def _registrar_pago_con_retencion(client, ids: dict[str, str], amounts: tuple[Decimal, Decimal], rule_id: str) -> str:
    """Crea y aprueba un pago con la retención retornada por preview."""
    base_amount, withholding_amount = amounts
    tax_lines = _previsualizar_retencion(client, ids, base_amount, rule_id)
    assert Decimal(tax_lines[0]["amount"]) == withholding_amount
    payment_id = _pagar(
        client,
        ids,
        advance=None,
        amount=str(base_amount - withholding_amount),
        options={
            "lines": [
                {
                    "reference_type": "purchase_invoice",
                    "reference_id": ids["factura"],
                    "allocated_amount": str(base_amount),
                    "payment_exchange_rate": "1",
                }
            ],
            "tax_lines": tax_lines,
        },
    )
    _aprobar(client, payment_id)
    return payment_id


def _sumar_asiento_por_libro(payment_entries, bank_gl_account_id: str) -> tuple[dict, dict[str, Decimal]]:
    """Calcula balance y crédito bancario por cada libro activo."""
    grouped: dict[str, tuple[Decimal, Decimal]] = {}
    bank_by_ledger: dict[str, Decimal] = {}
    for entry in payment_entries:
        ledger_id = str(entry.ledger_id)
        debit, credit = grouped.get(ledger_id, (Decimal("0"), Decimal("0")))
        grouped[ledger_id] = (debit + entry.debit, credit + entry.credit)
        if entry.account_id == bank_gl_account_id:
            bank_by_ledger[ledger_id] = bank_by_ledger.get(ledger_id, Decimal("0")) + (entry.credit - entry.debit)
    return grouped, bank_by_ledger


def _verificar_asiento_retencion(
    app, payment_id: str, tax_account_id: str, base_amount: Decimal, withholding_amount: Decimal
) -> None:
    """Comprueba pasivo fiscal, AP bruto y balance por libro."""
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None
        bank_account = database.session.get(BankAccount, payment.bank_account_id)
        assert bank_account is not None and bank_account.gl_account_id
        payment_entries = (
            database.session.execute(
                database.select(GLEntry).where(GLEntry.voucher_type == "payment_entry", GLEntry.voucher_id == payment_id)
            )
            .scalars()
            .all()
        )
        tax_lines = [entry for entry in payment_entries if entry.account_id == tax_account_id]
        payable_ids = set(
            database.session.execute(database.select(Accounts.id).filter_by(entity="cacao", account_type="payable")).scalars()
        )
        payable_total = sum(
            (entry.debit - entry.credit for entry in payment_entries if entry.account_id in payable_ids), Decimal("0")
        )
        grouped, bank_by_ledger = _sumar_asiento_por_libro(payment_entries, bank_account.gl_account_id)
        assert tax_lines and all(entry.credit == withholding_amount for entry in tax_lines)
        assert all(entry.debit == Decimal("0") for entry in tax_lines)
        assert payable_total == base_amount * len(grouped)
        assert bank_by_ledger and all(amount == base_amount - withholding_amount for amount in bank_by_ledger.values())
        assert grouped and all(debit == credit for debit, credit in grouped.values())

    from cacao_accounting.contabilidad.default_accounts import validate_gl_account_usage

    with pytest.raises(ValueError, match="no puede afectarse desde bank_transaction"):
        validate_gl_account_usage(tax_account_id, "bank_transaction")


def _verificar_pago_retencion_publicado(
    app, ids: dict[str, str], payment_id: str, tax_account_id: str, amounts: tuple[Decimal, Decimal]
) -> None:
    """Comprueba saldo liquidado, certificado y asiento del pago."""
    base_amount, withholding_amount = amounts
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(PurchaseInvoice, ids["factura"])
        certificate = database.session.execute(
            database.select(WithholdingCertificate).filter_by(payment_id=payment_id)
        ).scalar_one_or_none()
        assert payment is not None and payment.docstatus == 1
        assert invoice is not None and invoice.outstanding_amount == Decimal("0")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice.id) == Decimal("0")
        assert certificate is not None and certificate.docstatus == 1 and certificate.status == "issued"
        assert certificate.gross_amount == base_amount
        assert certificate.withheld_amount == withholding_amount
        assert certificate.cash_amount == base_amount - withholding_amount
        certificate_lines = json.loads(certificate.lines_json)
        assert any(line["account_id"] == tax_account_id for line in certificate_lines)
    _verificar_asiento_retencion(app, payment_id, tax_account_id, base_amount, withholding_amount)


def _anular_pago_retencion(client, payment_id: str) -> None:
    """Cancela el pago por la ruta pública dentro del período original."""
    response = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Anular retención de prueba", "cancellation_date": "2026-05-15"},
    )
    assert response.status_code == 302


def _verificar_retorno_de_saldo_por_anulacion(app, ids: dict[str, str], payment_id: str, base_amount: Decimal) -> None:
    """Comprueba que anular devuelve el saldo y cancela el certificado."""
    with app.app_context():
        database.session.remove()
        invoice = database.session.get(PurchaseInvoice, ids["factura"])
        certificate = database.session.execute(
            database.select(WithholdingCertificate).filter_by(payment_id=payment_id)
        ).scalar_one()
        assert invoice is not None and invoice.outstanding_amount == base_amount
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice.id) == base_amount
        assert certificate.docstatus == 2 and certificate.status == "cancelled"


@pytest.mark.parametrize(
    ("invoice_amount", "withholding_amount"),
    [(Decimal("25"), Decimal("2.50")), (Decimal("1000"), Decimal("100"))],
    ids=["monto-de-regresion", "cert-18-05"],
)
def test_retencion_usa_pasivo_tax_al_contabilizar_pago_2589(
    entorno_contable_sqlite_persistente, invoice_amount: Decimal, withholding_amount: Decimal
):
    """La retención de preview, contabilización y reversión coincide."""
    app = entorno_contable_sqlite_persistente.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    ids = _preparar(app, invoice_amount=invoice_amount)
    client = _cliente_autenticado(app)
    try:
        tax_account_id, rule_id = _crear_regla_retencion_tax(app)
        amounts = (invoice_amount, withholding_amount)
        payment_id = _registrar_pago_con_retencion(client, ids, amounts, rule_id)
        _verificar_pago_retencion_publicado(app, ids, payment_id, tax_account_id, amounts)
        _anular_pago_retencion(client, payment_id)
        _verificar_retorno_de_saldo_por_anulacion(app, ids, payment_id, invoice_amount)

        replacement_id = _registrar_pago_con_retencion(client, ids, amounts, rule_id)
        _verificar_pago_retencion_publicado(app, ids, replacement_id, tax_account_id, amounts)
        with app.app_context():
            certificates = (
                database.session.execute(
                    database.select(WithholdingCertificate).where(
                        WithholdingCertificate.payment_id.in_([payment_id, replacement_id])
                    )
                )
                .scalars()
                .all()
            )
            assert len(certificates) == 2
            assert sum(certificate.status == "issued" for certificate in certificates) == 1
            assert sum(certificate.status == "cancelled" for certificate in certificates) == 1
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_anticipo_creado_en_banca_persiste_recarga_y_se_aplica(request, environment_fixture):
    """The HTTP advance lifecycle preserves document and ledger balances."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=True,
            amount="25",
        )
        with app.app_context():
            database.session.remove()
            recargado = database.session.get(PaymentEntry, payment_id)
            assert recargado is not None
            assert recargado.is_advance is True
            assert recargado.unallocated_amount == Decimal("25")
            assert recargado.docstatus == 0

        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            aprobado = database.session.get(PaymentEntry, payment_id)
            assert aprobado is not None
            assert aprobado.docstatus == 1
            assert aprobado.is_advance is True
            actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()

            with audit_actor(actor.id, actor.name), approved_execution(aprobado, actor.id):
                referencia = apply_advance_to_invoice(
                    payment_id,
                    ids["factura"],
                    Decimal("25"),
                    date(2026, 5, 15),
                )
            database.session.commit()
            assert referencia.payment_id == payment_id
            assert referencia.reference_id == ids["factura"]
            assert referencia.allocated_amount == Decimal("25")
            assert referencia.payment_amount == Decimal("25")
            assert referencia.payment_exchange_rate == Decimal("1")
            # Factura de 25 NIO menos aplicación de 25 NIO = saldo cero.
            assert referencia.outstanding_amount == Decimal("25")
            assert referencia.outstanding_amount_after == Decimal("0")
            assert database.session.get(PaymentReference, referencia.id) is not None
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert factura is not None
            assert factura.outstanding_amount == Decimal("0")

            original_arap_ids = set(
                database.session.scalars(
                    database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id.in_([payment_id, ids["factura"]]))
                ).all()
            )
            original_gl_ids = set(
                database.session.scalars(
                    database.select(GLEntry.id).where(GLEntry.voucher_id.in_([payment_id, ids["factura"]]))
                ).all()
            )
            assert original_arap_ids
            assert original_gl_ids
            settlement_relation = database.session.execute(
                database.select(DocumentRelation).filter_by(
                    source_type="payment_entry",
                    source_id=payment_id,
                    target_type="journal_entry",
                    relation_type="advance_settlement",
                    status="active",
                )
            ).scalar_one()
            settlement = database.session.get(ComprobanteContable, settlement_relation.target_id)
            assert settlement is not None and settlement.status == "submitted"
            original_settlement_gl = database.session.scalars(
                database.select(GLEntry).filter_by(voucher_type="journal_entry", voucher_id=settlement.id)
            ).all()
            original_settlement_ids = {entry.id for entry in original_settlement_gl}
            assert original_settlement_ids

        _cancelar(client, payment_id)
        with app.app_context():
            database.session.remove()
            pago_cancelado = database.session.get(PaymentEntry, payment_id)
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert pago_cancelado is not None and pago_cancelado.docstatus == 2
            assert factura is not None and factura.outstanding_amount == Decimal("25")
            assert ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"]) == Decimal("25")
            assert ARAPLedgerEntry.document_balance("payment_entry", payment_id) == Decimal("0")
            from cacao_accounting.reportes.services import SubledgerFilters, get_ar_ap_subledger

            report = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            assert next(row for row in report.rows if row.source_id == payment_id).values["outstanding_amount"] == Decimal("0")
            assert next(row for row in report.rows if row.source_id == ids["factura"]).values["outstanding_amount"] == Decimal(
                "25"
            )
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates

            candidates = payment_reconciliation_candidates(
                company="cacao", party_type="supplier", party_id=ids["proveedor"], currency="NIO"
            )
            assert candidates["payments"] == []

            current_arap = database.session.scalars(
                database.select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id.in_([payment_id, ids["factura"]]))
            ).all()
            current_gl = database.session.scalars(
                database.select(GLEntry).where(GLEntry.voucher_id.in_([payment_id, ids["factura"]]))
            ).all()
            assert original_arap_ids <= {entry.id for entry in current_arap}
            assert original_gl_ids <= {entry.id for entry in current_gl}
            assert len(current_arap) > len(original_arap_ids)
            assert len(current_gl) > len(original_gl_ids)
            assert all(entry.is_reversal or entry.is_cancelled for entry in current_gl if entry.id not in original_gl_ids)
            cancelled_settlement = database.session.get(ComprobanteContable, settlement.id)
            assert cancelled_settlement is not None and cancelled_settlement.status == "cancelled"
            cancelled_relation = database.session.execute(
                database.select(DocumentRelation).filter_by(
                    source_type="payment_entry",
                    source_id=payment_id,
                    target_type="journal_entry",
                    target_id=settlement.id,
                    relation_type="advance_settlement",
                )
            ).scalar_one()
            assert cancelled_relation.status == "reverted"
            current_settlement_gl = database.session.scalars(
                database.select(GLEntry).filter_by(voucher_type="journal_entry", voucher_id=settlement.id)
            ).all()
            assert original_settlement_ids <= {entry.id for entry in current_settlement_gl}
            assert len(current_settlement_gl) == 2 * len(original_settlement_ids)
            original_settlement_after_cancel = [
                entry for entry in current_settlement_gl if entry.id in original_settlement_ids
            ]
            assert all(entry.is_cancelled for entry in original_settlement_after_cancel)
            settlement_reversals = [entry for entry in current_settlement_gl if entry.id not in original_settlement_ids]
            assert all(entry.is_reversal for entry in settlement_reversals)
            settlement_ledger_ids = {entry.ledger_id for entry in original_settlement_gl}
            assert {entry.ledger_id for entry in settlement_reversals} == settlement_ledger_ids
            for ledger_id in settlement_ledger_ids:
                ledger_rows = [entry for entry in settlement_reversals if entry.ledger_id == ledger_id]
                assert sum((entry.debit for entry in ledger_rows), Decimal("0")) == sum(
                    (entry.credit for entry in ledger_rows), Decimal("0")
                )
            active_advance_gl = database.session.scalars(
                database.select(GLEntry).filter_by(
                    company="cacao",
                    account_id=ids["advance_account"],
                    is_cancelled=False,
                )
            ).all()
            active_advance_ledger_ids = {entry.ledger_id for entry in active_advance_gl}
            assert active_advance_ledger_ids == settlement_ledger_ids
            for ledger_id in active_advance_ledger_ids:
                balance = sum(
                    (entry.debit - entry.credit for entry in active_advance_gl if entry.ledger_id == ledger_id),
                    Decimal("0"),
                )
                assert balance == Decimal("0")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_excedente_parcial_de_pago_permanece_abierto_y_reportado(request, environment_fixture):
    """An amount above its invoice allocation remains an open advance candidate."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="30",
            options={
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "10",
                    }
                ]
            },
        )
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None and payment.is_advance is True
            assert payment.unallocated_amount == Decimal("20")
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates
            from cacao_accounting.reportes.services import SubledgerFilters, get_ar_ap_subledger

            report = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            rows = {row.source_id: row.values for row in report.rows}
            assert rows[payment_id]["original_amount"] == Decimal("-30")
            assert rows[payment_id]["paid_amount"] == Decimal("-10")
            assert rows[payment_id]["outstanding_amount"] == Decimal("-20")
            assert rows[ids["factura"]]["outstanding_amount"] == Decimal("15")
            candidates = payment_reconciliation_candidates(
                company="cacao", party_type="supplier", party_id=ids["proveedor"], currency="NIO"
            )
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidates["payments"]] == [
                (payment_id, "20.00000000")
            ]
            invoice_candidate = next(row for row in candidates["documents"] if row["reference_id"] == ids["factura"])
            assert Decimal(invoice_candidate["pending_amount"]) == Decimal("15")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_pago_totalmente_asignado_no_se_clasifica_como_anticipo(request, environment_fixture):
    """A fully allocated payment remains an ordinary payment, not an advance."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="10",
            options={
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "10",
                    }
                ]
            },
        )
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None
            assert payment.is_advance is False
            assert payment.unallocated_amount == Decimal("0")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_pago_sin_asignacion_se_clasifica_y_aplica_como_anticipo(request, environment_fixture):
    """Un pago sin asignación queda como anticipo reportable y luego se aplica."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(client, ids, advance=None, amount="10")
        with app.app_context():
            database.session.remove()
            recargado = database.session.get(PaymentEntry, payment_id)
            assert recargado is not None
            assert recargado.is_advance is True
            assert recargado.unallocated_amount == Decimal("10")

        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates
            from cacao_accounting.reportes.services import (
                AgingFilters,
                SubledgerFilters,
                get_aging_report,
                get_ar_ap_subledger,
            )

            subledger = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            payment_row = next(row for row in subledger.rows if row.source_id == payment_id)
            assert payment_row.values["outstanding_amount"] == Decimal("-10")
            aging = get_aging_report(
                AgingFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            aging_row = next(row for row in aging.rows if row.source_id == payment_id)
            assert aging_row.values["outstanding_amount"] == Decimal("-10")
            candidates = payment_reconciliation_candidates(
                company="cacao",
                party_type="supplier",
                party_id=ids["proveedor"],
                currency="NIO",
            )
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidates["payments"]] == [
                (payment_id, "10.00000000")
            ]
            assert any(row["reference_id"] == ids["factura"] for row in candidates["documents"])
            response = client.get(
                "/api/document-flow/payment-reconciliation-candidates",
                query_string={
                    "company": "cacao",
                    "party_type": "supplier",
                    "party_id": ids["proveedor"],
                    "currency": "NIO",
                },
            )
            assert response.status_code == 200
            assert response.get_json()["payments"][0]["payment_id"] == payment_id
            assert response.get_json()["payments"][0]["unallocated_amount"] == "10.00000000"

            actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
            with (
                audit_actor(actor.id, actor.name),
                approved_execution(database.session.get(PaymentEntry, payment_id), actor.id),
            ):
                reference = apply_advance_to_invoice(payment_id, ids["factura"], Decimal("10"), date(2026, 5, 20))
            assert reference.payment_id == payment_id
            assert reference.reference_id == ids["factura"]
            assert reference.allocated_amount == Decimal("10")
            assert ARAPLedgerEntry.document_balance("payment_entry", payment_id) == Decimal("0")
            historical = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            assert next(row for row in historical.rows if row.source_id == payment_id).values["outstanding_amount"] == Decimal(
                "-10"
            )
            current = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 20),
                )
            )
            assert next(row for row in current.rows if row.source_id == payment_id).values["outstanding_amount"] == Decimal(
                "0"
            )
            factura = database.session.get(PurchaseInvoice, ids["factura"])
            assert factura is not None
            assert factura.outstanding_amount == Decimal("15")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_cobro_sin_asignacion_se_reporta_como_anticipo_ar(request, environment_fixture):
    """An unassigned customer receipt appears as signed AR and a reconciliation candidate."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        customer_id = str(customer.id)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="20",
            options={"payment_type": "receive", "party_type": "customer", "party_id": customer_id},
        )
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None and payment.is_advance is True
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates
            from cacao_accounting.reportes.services import (
                AgingFilters,
                SubledgerFilters,
                get_aging_report,
                get_ar_ap_subledger,
            )

            filters = SubledgerFilters(
                company="cacao", party_type="customer", party_id=customer_id, as_of_date=date(2026, 5, 15)
            )
            subledger = get_ar_ap_subledger(filters)
            payment_row = next(row for row in subledger.rows if row.source_id == payment_id)
            assert payment_row.values["outstanding_amount"] == Decimal("-20")
            aging = get_aging_report(
                AgingFilters(company="cacao", party_type="customer", party_id=customer_id, as_of_date=date(2026, 5, 15))
            )
            aging_row = next(row for row in aging.rows if row.source_id == payment_id)
            assert aging_row.values["outstanding_amount"] == Decimal("-20")
            candidates = payment_reconciliation_candidates(
                company="cacao", party_type="customer", party_id=customer_id, currency="NIO"
            )
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidates["payments"]] == [
                (payment_id, "20.00000000")
            ]
            ar_entries = database.session.scalars(
                database.select(ARAPLedgerEntry).filter_by(document_id=payment_id, ledger_type="AR")
            ).all()
            gl_entries = database.session.scalars(database.select(GLEntry).filter_by(voucher_id=payment_id)).all()
            assert ar_entries and sum((Decimal(str(entry.document_amount)) for entry in ar_entries), Decimal("0")) == Decimal(
                "-20.00000000"
            )
            assert gl_entries
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


def _asegurar_tasa_usd(rate_date: date, rate: Decimal) -> None:
    """Garantiza la tasa directa e inversa USD/NIO para la fecha indicada."""
    for origin, destination, value in (
        ("USD", "NIO", rate),
        ("NIO", "USD", (Decimal("1") / rate).quantize(Decimal("0.000000001"))),
    ):
        existing = database.session.execute(
            database.select(ExchangeRate).filter_by(origin=origin, destination=destination, date=rate_date)
        ).scalar_one_or_none()
        if existing is None:
            database.session.add(ExchangeRate(origin=origin, destination=destination, date=rate_date, rate=value))
        else:
            existing.rate = value


def _crear_banco_en_moneda(currency: str) -> str:
    """Crea una cuenta GL y su cuenta bancaria en la moneda indicada."""
    suffix = uuid4().hex[:8]
    cuenta_gl = Accounts(
        entity="cacao",
        code=f"BANK-{currency}-{suffix}",
        name=f"Banco {currency} {suffix}",
        classification="asset",
        account_type="bank",
        currency=currency,
        group=False,
        active=True,
        enabled=True,
    )
    banco = Bank(name=f"Banco {currency} {suffix}", is_active=True)
    database.session.add_all([cuenta_gl, banco])
    database.session.flush()
    cuenta_bancaria = BankAccount(
        company="cacao",
        bank_id=banco.id,
        account_name=f"Cuenta {currency}",
        account_no=f"{currency}-{suffix}",
        currency=currency,
        gl_account_id=cuenta_gl.id,
        is_active=True,
    )
    database.session.add(cuenta_bancaria)
    database.session.commit()
    return str(cuenta_bancaria.id)


def _libros_activos_cacao() -> dict[str, str]:
    """Devuelve el identificador y la moneda de cada libro activo de la compañía."""
    books = database.session.scalars(database.select(Book).where(Book.entity == "cacao", Book.status == "activo")).all()
    return {str(book.id): str(book.currency) for book in books}


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_anticipo_usd_se_presenta_en_moneda_primaria_y_valora_cada_libro_2595(request, environment_fixture):
    """El reporte operativo consolida en la moneda primaria y cada libro conserva su valoración."""
    escenario = request.getfixturevalue(environment_fixture)
    app = escenario.app
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    libro_secundario_id = str(escenario.book_secondary.id)
    try:
        with app.app_context():
            libro_secundario = database.session.get(Book, libro_secundario_id)
            assert libro_secundario is not None
            libro_secundario.currency = "USD"
            database.session.commit()
        ids = _preparar(app, invoice_currency="USD", invoice_amount=Decimal("10"), invoice_exchange_rate=Decimal("36"))
        client = _cliente_autenticado(app)
        with app.app_context():
            _asegurar_tasa_usd(date(2026, 5, 20), Decimal("36"))
            banco_usd = _crear_banco_en_moneda("USD")

        payment_id = _pagar(
            client,
            ids,
            advance=True,
            amount="10",
            options={
                "bank_account_id": banco_usd,
                "currency": "USD",
                "posting_date": "2026-05-20",
            },
        )
        _aprobar(client, payment_id)

        with app.app_context():
            database.session.remove()
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates
            from cacao_accounting.reportes.services import (
                AgingFilters,
                SubledgerFilters,
                get_aging_report,
                get_ar_ap_subledger,
            )

            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None and payment.docstatus == 1
            assert payment.is_advance is True
            assert payment.unallocated_amount == Decimal("10")
            assert payment.base_paid_amount == Decimal("360")

            filtros = SubledgerFilters(
                company="cacao",
                party_type="supplier",
                party_id=ids["proveedor"],
                as_of_date=date(2026, 5, 20),
            )
            subledger = get_ar_ap_subledger(filtros)
            payment_row = next(row for row in subledger.rows if row.source_id == payment_id)
            assert payment_row.values["transaction_currency"] == "USD"
            assert payment_row.values["currency"] == "NIO"
            assert payment_row.values["outstanding_amount"] == Decimal("-360")

            aging = get_aging_report(
                AgingFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 20),
                )
            )
            aging_row = next(row for row in aging.rows if row.source_id == payment_id)
            assert aging_row.values["outstanding_amount"] == Decimal("-360")

            candidates = payment_reconciliation_candidates(company="cacao", party_type="supplier", party_id=ids["proveedor"])
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidates["payments"]] == [
                (payment_id, "10.00000000")
            ]

            libros = _libros_activos_cacao()
            book_entries = database.session.scalars(
                database.select(ARAPLedgerBookEntry)
                .join(ARAPLedgerEntry, ARAPLedgerBookEntry.ledger_entry_id == ARAPLedgerEntry.id)
                .where(
                    ARAPLedgerEntry.document_type == "payment_entry",
                    ARAPLedgerEntry.document_id == payment_id,
                )
            ).all()
            assert {entry.ledger_id for entry in book_entries} == set(libros)
            for entry in book_entries:
                assert entry.document_currency == "USD"
                assert entry.book_currency == libros[entry.ledger_id]
                expected_rate = Decimal("36") if libros[entry.ledger_id] == "NIO" else Decimal("1")
                expected_book_amount = Decimal("360") if libros[entry.ledger_id] == "NIO" else Decimal("10")
                assert entry.exchange_rate == expected_rate
                assert abs(entry.book_amount) == expected_book_amount

            bank_account = database.session.get(BankAccount, banco_usd)
            assert bank_account is not None
            gl_rows = database.session.scalars(
                database.select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                    GLEntry.is_cancelled.is_(False),
                )
            ).all()
            assert {row.ledger_id for row in gl_rows} == set(libros)
            for book_id, book_currency in libros.items():
                book_rows = [row for row in gl_rows if row.ledger_id == book_id]
                assert sum((row.debit for row in book_rows), Decimal("0")) == sum(
                    (row.credit for row in book_rows), Decimal("0")
                )
                bank_line = next(row for row in book_rows if row.account_id == bank_account.gl_account_id)
                expected_book_amount = Decimal("360") if book_currency == "NIO" else Decimal("10")
                assert bank_line.credit == expected_book_amount

            # Aplicación posterior del anticipo USD contra la factura NIO: 37 NIO = 1 USD.
            actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
            with (
                audit_actor(actor.id, actor.name),
                approved_execution(payment, actor.id),
            ):
                reference = apply_advance_to_invoice(
                    payment_id,
                    ids["factura"],
                    Decimal("10"),
                    date(2026, 5, 20),
                )
            database.session.commit()

            assert reference.allocated_amount == Decimal("10")
            assert reference.payment_amount == Decimal("10")
            assert reference.outstanding_amount_after == Decimal("0")
            assert ARAPLedgerEntry.document_balance("payment_entry", payment_id) == Decimal("0")
            assert ARAPLedgerEntry.document_balance("purchase_invoice", ids["factura"]) == Decimal("0")

            subledger = get_ar_ap_subledger(filtros)
            assert [row.source_id for row in subledger.rows].count(payment_id) == 1
            payment_row = next(row for row in subledger.rows if row.source_id == payment_id)
            invoice_row = next(row for row in subledger.rows if row.source_id == ids["factura"])
            assert payment_row.values["outstanding_amount"] == Decimal("0")
            assert invoice_row.values["outstanding_amount"] == Decimal("0")

            aging = get_aging_report(
                AgingFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 20),
                )
            )
            aging_rows = {row.source_id: row.values["outstanding_amount"] for row in aging.rows}
            assert aging_rows.get(payment_id, Decimal("0")) == Decimal("0")
            assert aging_rows.get(ids["factura"], Decimal("0")) == Decimal("0")

            candidates = payment_reconciliation_candidates(company="cacao", party_type="supplier", party_id=ids["proveedor"])
            assert candidates["payments"] == []
            assert all(row["reference_id"] != ids["factura"] for row in candidates["documents"])

            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            payable_id = str(defaults.default_payable)
            for book_id, book_currency in libros.items():
                advance_lines = database.session.scalars(
                    database.select(GLEntry).where(
                        GLEntry.account_id == ids["advance_account"],
                        GLEntry.ledger_id == book_id,
                        GLEntry.is_cancelled.is_(False),
                    )
                ).all()
                assert sum((line.debit - line.credit for line in advance_lines), Decimal("0")) == Decimal("0")
                payable_lines = database.session.scalars(
                    database.select(GLEntry).where(
                        GLEntry.account_id == payable_id,
                        GLEntry.ledger_id == book_id,
                        GLEntry.is_cancelled.is_(False),
                    )
                ).all()
                assert sum((line.debit - line.credit for line in payable_lines), Decimal("0")) == Decimal("0")
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            libro_secundario = database.session.get(Book, libro_secundario_id)
            if libro_secundario is not None:
                libro_secundario.currency = "NIO"
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


def _crear_compania_ajena_con_anticipo() -> dict[str, str]:
    """Crea una segunda compañía con anticipo abierto, factura, libro y GL propios."""
    suffix = uuid4().hex[:6]
    company = f"b{suffix}"
    database.session.add(
        Entity(
            code=company,
            name=f"Otra {suffix}",
            company_name=f"Compañía Ajena {suffix}",
            tax_id=f"TAX-{suffix}",
            currency="NIO",
            enabled=True,
        )
    )
    database.session.flush()
    libro = Book(
        entity=company,
        code=f"B{suffix}",
        name=f"Libro ajeno {suffix}",
        status="activo",
        is_primary=True,
        currency="NIO",
    )
    cuenta = Accounts(
        entity=company,
        code=f"1102{suffix}",
        name=f"Banco ajeno {suffix}",
        classification="asset",
        account_type="bank",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    tercero = Party(code=f"PRV-{suffix}", name=f"Proveedor Ajeno {suffix}", is_supplier=True, is_active=True)
    database.session.add_all([libro, cuenta, tercero])
    database.session.flush()
    database.session.add(CompanyParty(company=company, party_id=tercero.id, is_active=True))
    pago = PaymentEntry(
        company=company,
        payment_type="pay",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        party_type="supplier",
        party_id=tercero.id,
        party_name=tercero.name,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        paid_amount=Decimal("50"),
        base_paid_amount=Decimal("50"),
        exchange_rate=Decimal("1"),
        document_no=f"PAY-AJENO-{suffix}",
        is_advance=True,
        unallocated_amount=Decimal("50"),
    )
    database.session.add(pago)
    database.session.flush()
    database.session.add(
        ARAPLedgerEntry(
            company=company,
            ledger_type="AP",
            party_type="supplier",
            party_id=tercero.id,
            document_type="payment_entry",
            document_id=pago.id,
            document_no=pago.document_no,
            posting_date=date(2026, 5, 15),
            event_type="opening",
            currency="NIO",
            document_amount=Decimal("-50"),
        )
    )
    database.session.add_all(
        [
            GLEntry(
                company=company,
                ledger_id=libro.id,
                account_id=cuenta.id,
                posting_date=date(2026, 5, 15),
                debit=Decimal("50"),
                credit=Decimal("0"),
                voucher_type="payment_entry",
                voucher_id=pago.id,
                party_type="supplier",
                party_id=tercero.id,
            ),
            GLEntry(
                company=company,
                ledger_id=libro.id,
                account_id=cuenta.id,
                posting_date=date(2026, 5, 15),
                debit=Decimal("0"),
                credit=Decimal("50"),
                voucher_type="payment_entry",
                voucher_id=pago.id,
                party_type="supplier",
                party_id=tercero.id,
            ),
        ]
    )
    factura = PurchaseInvoice(
        company=company,
        posting_date=date(2026, 5, 15),
        document_no=f"PI-AJENA-{suffix}",
        document_type="purchase_invoice",
        supplier_id=tercero.id,
        supplier_name=tercero.name,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal("100"),
        base_total=Decimal("100"),
        grand_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
        base_outstanding_amount=Decimal("100"),
        docstatus=1,
    )
    database.session.add(factura)
    database.session.commit()
    return {
        "company": company,
        "payment": str(pago.id),
        "party": str(tercero.id),
        "invoice": str(factura.id),
        "book": str(libro.id),
        "gl_account": str(cuenta.id),
    }


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_aislamiento_de_compania_en_subledger_aging_candidatos_y_gl_2595(request, environment_fixture):
    """Los reportes, candidatos y GL de una compañía no exponen datos de otra."""
    escenario = request.getfixturevalue(environment_fixture)
    app = escenario.app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = False
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        pago_cacao = _pagar(client, ids, advance=True, amount="10")
        _aprobar(client, pago_cacao)
        with app.app_context():
            ajeno = _crear_compania_ajena_con_anticipo()
            database.session.remove()
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates
            from cacao_accounting.document_flow.service import DocumentFlowError
            from cacao_accounting.reportes.services import (
                AgingFilters,
                SubledgerFilters,
                get_aging_report,
                get_ar_ap_subledger,
            )

            sub_cacao = get_ar_ap_subledger(
                SubledgerFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            sub_cacao_ids = {row.source_id for row in sub_cacao.rows}
            assert pago_cacao in sub_cacao_ids
            assert ajeno["payment"] not in sub_cacao_ids

            aging_cacao = get_aging_report(
                AgingFilters(
                    company="cacao",
                    party_type="supplier",
                    party_id=ids["proveedor"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            aging_cacao_ids = {row.source_id for row in aging_cacao.rows}
            assert pago_cacao in aging_cacao_ids
            assert ajeno["payment"] not in aging_cacao_ids

            candidatos_cacao = payment_reconciliation_candidates(
                company="cacao", party_type="supplier", party_id=ids["proveedor"]
            )
            assert {row["payment_id"] for row in candidatos_cacao["payments"]} == {pago_cacao}

            sub_ajena = get_ar_ap_subledger(
                SubledgerFilters(
                    company=ajeno["company"],
                    party_type="supplier",
                    party_id=ajeno["party"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            assert {row.source_id for row in sub_ajena.rows} == {ajeno["payment"], ajeno["invoice"]}
            aging_ajena = get_aging_report(
                AgingFilters(
                    company=ajeno["company"],
                    party_type="supplier",
                    party_id=ajeno["party"],
                    as_of_date=date(2026, 5, 15),
                )
            )
            assert {row.source_id for row in aging_ajena.rows} == {ajeno["payment"], ajeno["invoice"]}

            candidatos_ajena = payment_reconciliation_candidates(
                company=ajeno["company"], party_type="supplier", party_id=ajeno["party"]
            )
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidatos_ajena["payments"]] == [
                (ajeno["payment"], "50.00000000")
            ]

            gl_cacao = database.session.scalars(database.select(GLEntry).where(GLEntry.voucher_id == pago_cacao)).all()
            gl_ajeno = database.session.scalars(database.select(GLEntry).where(GLEntry.voucher_id == ajeno["payment"])).all()
            assert gl_cacao and gl_ajeno
            assert {row.company for row in gl_cacao} == {"cacao"}
            assert {row.company for row in gl_ajeno} == {ajeno["company"]}

            pago = database.session.get(PaymentEntry, pago_cacao)
            actor = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
            with pytest.raises(DocumentFlowError) as error:
                with (
                    audit_actor(actor.id, actor.name),
                    approved_execution(pago, actor.id),
                ):
                    apply_advance_to_invoice(pago_cacao, ajeno["invoice"], Decimal("5"), date(2026, 5, 15))
            assert error.value.status_code == 409
            assert "companias distintas" in str(error.value)
            assert (
                database.session.execute(
                    database.select(PaymentReference.id).where(PaymentReference.payment_id == pago_cacao)
                ).first()
                is None
            )
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


def _crear_cuenta_anticipo_cliente() -> str:
    """Garantiza una cuenta de anticipo de clientes para la compañía."""
    cuenta = (
        database.session.execute(database.select(Accounts).filter_by(entity="cacao", account_type="customer_advance"))
        .scalars()
        .first()
    )
    if cuenta is None:
        cuenta = Accounts(
            entity="cacao",
            code="2201",
            name="Anticipos de clientes",
            classification="liability",
            account_type="customer_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.flush()
    return cuenta.id


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_anticipo_puro_conserva_tercero_y_abre_partida_ap(request, environment_fixture):
    """Un anticipo a proveedor mantiene el tercero en GL y abre partida AP."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        payment_id = _pagar(client, ids, advance=True, amount="50")
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            payment = database.session.get(PaymentEntry, payment_id)
            assert payment is not None and payment.docstatus == 1
            advance_gl = database.session.scalars(
                database.select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == payment_id,
                    GLEntry.account_id == ids["advance_account"],
                    GLEntry.is_cancelled.is_(False),
                )
            ).all()
            assert advance_gl
            assert {(row.party_type, row.party_id) for row in advance_gl} == {("supplier", ids["proveedor"])}
            open_item = database.session.execute(
                database.select(ARAPOpenItem).filter_by(document_type="payment_entry", document_id=payment_id)
            ).scalar_one()
            assert open_item.ledger_type == "AP"
            assert open_item.party_id == ids["proveedor"]
            assert open_item.account_id == ids["advance_account"]
            assert open_item.unallocated_amount == Decimal("50")
            from cacao_accounting.document_flow.payment import payment_reconciliation_candidates

            candidates = payment_reconciliation_candidates(
                company="cacao", party_type="supplier", party_id=ids["proveedor"], currency="NIO"
            )
            assert [(row["payment_id"], row["unallocated_amount"]) for row in candidates["payments"]] == [
                (payment_id, "50.00000000")
            ]
            assert [row["reference_id"] for row in candidates["documents"]] == [ids["factura"]]
            reconcile_arap_to_gl(
                company="cacao",
                as_of_date=date(2026, 5, 15),
                party_type="supplier",
                party_id=ids["proveedor"],
            )
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_pago_parcial_posterior_al_anticipo_concilia_y_aprueba(request, environment_fixture):
    """El anticipo abierto no bloquea la aprobación del pago parcial siguiente."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        advance_id = _pagar(client, ids, advance=True, amount="50")
        _aprobar(client, advance_id)
        payment_id = _pagar(
            client,
            ids,
            advance=None,
            amount="25",
            options={
                "lines": [
                    {
                        "reference_type": "purchase_invoice",
                        "reference_id": ids["factura"],
                        "allocated_amount": "25",
                    }
                ]
            },
        )
        _aprobar(client, payment_id)
        with app.app_context():
            database.session.remove()
            with client.session_transaction() as session:
                flashes = session.get("_flashes", [])
            assert not any(category == "danger" for category, _message in flashes), flashes
            assert database.session.get(PaymentEntry, payment_id).docstatus == 1
            assert database.session.get(PurchaseInvoice, ids["factura"]).outstanding_amount == Decimal("0")
            reconcile_arap_to_gl(
                company="cacao",
                as_of_date=date(2026, 5, 15),
                party_type="supplier",
                party_id=ids["proveedor"],
            )
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_anticipo_de_cliente_conserva_tercero_y_abre_partida_ar(request, environment_fixture):
    """Un cobro sin asignación conserva el tercero en GL y abre partida AR."""
    app = request.getfixturevalue(environment_fixture).app
    ids = _preparar(app)
    client = _cliente_autenticado(app)
    original_mode = app.config.get("MODO_ESCRITORIO")
    original_controls = app.config.get("INTERNAL_CONTROLS_ENFORCE")
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    try:
        with app.app_context():
            customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
            customer_id = str(customer.id)
            customer_advance_id = _crear_cuenta_anticipo_cliente()
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            previous_customer_advance = defaults.customer_advance_account_id
            defaults.customer_advance_account_id = customer_advance_id
            database.session.commit()
        try:
            payment_id = _pagar(
                client,
                ids,
                advance=None,
                amount="20",
                options={"payment_type": "receive", "party_type": "customer", "party_id": customer_id},
            )
            _aprobar(client, payment_id)
            with app.app_context():
                database.session.remove()
                payment = database.session.get(PaymentEntry, payment_id)
                assert payment is not None and payment.docstatus == 1
                advance_gl = database.session.scalars(
                    database.select(GLEntry).where(
                        GLEntry.voucher_type == "payment_entry",
                        GLEntry.voucher_id == payment_id,
                        GLEntry.account_id == customer_advance_id,
                        GLEntry.is_cancelled.is_(False),
                    )
                ).all()
                assert advance_gl
                assert {(row.party_type, row.party_id) for row in advance_gl} == {("customer", customer_id)}
                open_item = database.session.execute(
                    database.select(ARAPOpenItem).filter_by(document_type="payment_entry", document_id=payment_id)
                ).scalar_one()
                assert open_item.ledger_type == "AR"
                assert open_item.party_id == customer_id
                assert open_item.account_id == customer_advance_id
                assert open_item.unallocated_amount == Decimal("20")
                reconcile_arap_to_gl(
                    company="cacao",
                    as_of_date=date(2026, 5, 15),
                    party_type="customer",
                    party_id=customer_id,
                )
        finally:
            with app.app_context():
                defaults = database.session.execute(
                    database.select(CompanyDefaultAccount).filter_by(company="cacao")
                ).scalar_one()
                defaults.customer_advance_account_id = previous_customer_advance
                database.session.commit()
    finally:
        with app.app_context():
            defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
            defaults.supplier_advance_account_id = ids["previous_advance"]
            defaults.apply_advances_automatically = ids["previous_auto_apply"]
            defaults.exchange_loss_account_id = ids["previous_exchange_loss"]
            database.session.commit()
        app.config["MODO_ESCRITORIO"] = original_mode
        app.config["INTERNAL_CONTROLS_ENFORCE"] = original_controls
