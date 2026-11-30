# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1569: el neteo valora el anticipo en su propia moneda."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.contabilidad import default_accounts
from cacao_accounting.database import Book, PaymentEntry, database
from cacao_accounting.document_flow import payment as payment_module


def test_neteo_forwarda_el_importe_en_moneda_del_pago(monkeypatch):
    """_maybe_settle entrega a GL el importe del anticipo, no el de la factura."""
    captured = {}

    def _fake_post(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(payment_module, "_post_advance_settlement_journal", _fake_post)
    monkeypatch.setattr(
        default_accounts,
        "get_company_default_accounts",
        lambda company: SimpleNamespace(
            apply_advances_automatically=True,
            default_payable="PAYABLE",
            default_receivable="RECEIVABLE",
            supplier_advance_account_id="SUPPLIER-ADV",
            customer_advance_account_id="CUSTOMER-ADV",
            exchange_gain_account_id="GAIN",
            exchange_loss_account_id="LOSS",
        ),
    )

    payment_module._maybe_settle_advance_against_invoice(
        SimpleNamespace(id="PAY-1"),
        SimpleNamespace(company="cacao"),
        "sales_invoice",
        Decimal("100"),
        date(2026, 5, 15),
        payment_amount=Decimal("2.7397"),
    )

    assert captured["amount"] == Decimal("100")
    assert captured["payment_amount"] == Decimal("2.7397")


def test_valor_en_libros_del_anticipo_usa_su_moneda(entorno_contable):
    """10 USD al cambio 36 se valoran en 360 NIO, no 12.960 NIO."""
    with entorno_contable.app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao", currency="NIO")).scalars().first()
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            payment_type="receive",
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
            received_amount=Decimal("10"),
            paid_amount=Decimal("10"),
        )
        database.session.add(payment)
        database.session.flush()

        value = payment_module._allocated_carrying_value(
            payment,
            "account-without-gl",
            "cacao",
            book,
            Decimal("10"),
            date(2026, 5, 15),
        )

    assert value == Decimal("360")
