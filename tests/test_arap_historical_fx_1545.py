# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1545: la aplicación posterior conserva la valoración histórica AR/AP.

La factura se libera a su tasa de apertura, el pago consume su propia
valoración y la diferencia se reconoce como ganancia o pérdida cambiaria
realizada en GL por libro.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
from cacao_accounting.contabilidad.posting_service import PostingError, _get_original_gl_entries
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    AccountingPeriod,
    Accounts,
    Book,
    CompanyDefaultAccount,
    ExchangeRate,
    GLEntry,
    Party,
    PaymentEntry,
    PurchaseInvoice,
    SalesInvoice,
    database,
)

FECHA_FACTURA = date(2026, 1, 1)
FECHA_PAGO = date(2026, 1, 2)
FECHA_APLICACION = date(2026, 1, 3)


def _cuenta(code: str, name: str, classification: str, account_type: str) -> Accounts:
    """Crea o recupera una cuenta hoja de la compañía."""
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none()
    if account is None:
        account = Accounts(
            entity="cacao",
            code=code,
            name=name,
            classification=classification,
            account_type=account_type,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.flush()
    return account


def _base_ids() -> tuple[str, str, str, CompanyDefaultAccount]:
    """Resuelve libro, tercero, cuenta de control y defaults dentro del contexto."""
    book = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
    customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
    control = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1105")).scalar_one()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    return book.id, customer.id, control.id, defaults


def _configurar_cuentas_cambiarias() -> tuple[str, str]:
    """Configura las cuentas realizadas de ganancia y pérdida."""
    gain = _cuenta("7701", "Ganancia cambiaria realizada", "income", "income")
    loss = _cuenta("6701", "Pérdida cambiaria realizada", "expense", "expense")
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.exchange_gain_account_id = gain.id
    defaults.exchange_loss_account_id = loss.id
    database.session.flush()
    return gain.id, loss.id


def _apertura(
    *,
    document: object,
    document_type: str,
    party_id: str,
    posting_date: date,
    amount: Decimal,
    book_id: str,
    book_amount: Decimal,
    rate: Decimal,
    direction: str,
    account_id: str,
    ledger_type: str = "AR",
    party_type: str = "customer",
) -> ARAPLedgerEntry:
    """Registra la apertura documental y su valoración por libro."""
    movement = ARAPLedgerEntry(
        company="cacao",
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=str(document.id),
        document_no=str(document.id),
        posting_date=posting_date,
        event_type="opening",
        currency="USD",
        document_amount=amount,
        economic_line_id=str(document.id),
    )
    database.session.add(movement)
    database.session.flush()
    database.session.add(
        ARAPLedgerBookEntry(
            ledger_entry_id=movement.id,
            ledger_id=book_id,
            posting_date=posting_date,
            document_currency="USD",
            book_currency="NIO",
            document_amount=amount,
            book_amount=book_amount,
            exchange_rate=rate,
            debit=book_amount if book_amount > 0 else Decimal("0"),
            credit=-book_amount if book_amount < 0 else Decimal("0"),
        )
    )
    database.session.add(
        ARAPOpenItem(
            company="cacao",
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=str(document.id),
            document_no=str(document.id),
            economic_line_id=str(document.id),
            posting_date=posting_date,
            currency="USD",
            original_amount=abs(amount),
            unallocated_amount=abs(amount),
            direction=direction,
        )
    )
    database.session.flush()
    return movement


def _gl_control(
    book_id: str,
    control_id: str,
    document: object,
    amount: Decimal,
    *,
    debit: bool,
    voucher_type: str,
    party_type: str = "customer",
    party_code: str = "CLI001",
    account_code: str = "1105",
) -> None:
    """Registra la línea GL de la cuenta de control del tercero."""
    party_id = database.session.execute(select(Party.id).filter_by(code=party_code)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=control_id,
            account_code=account_code,
            posting_date=FECHA_FACTURA if debit else FECHA_PAGO,
            debit=amount if debit else Decimal("0"),
            credit=Decimal("0") if debit else amount,
            company_currency="NIO",
            account_currency="NIO",
            exchange_rate=Decimal("1"),
            voucher_type=voucher_type,
            voucher_id=str(document.id),
            party_type=party_type,
            party_id=party_id,
        )
    )


def _asegurar_periodo_enero() -> None:
    """Garantiza el período contable que cubre la fecha de aplicación."""
    period = database.session.get(AccountingPeriod, "P2026-01")
    if period is None:
        database.session.add(
            AccountingPeriod(
                id="P2026-01",
                entity="cacao",
                fiscal_year_id="FY2026",
                name="Enero 2026",
                start=date(2026, 1, 1),
                end=date(2026, 1, 31),
                enabled=True,
                is_closed=False,
            )
        )
        database.session.flush()


def _escenario() -> tuple[SalesInvoice, PaymentEntry, str, str, str]:
    """Crea factura, pago y aperturas históricas; devuelve IDs primitivos."""
    gain_id, loss_id = _configurar_cuentas_cambiarias()
    _asegurar_periodo_enero()
    book_id, customer_id, control_id, _defaults = _base_ids()
    database.session.add(ExchangeRate(origin="USD", destination="NIO", date=FECHA_APLICACION, rate=Decimal("38")))
    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer_id,
        document_type="sales_invoice",
        is_return=False,
        posting_date=FECHA_FACTURA,
        docstatus=1,
        grand_total=Decimal("100"),
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36"),
    )
    payment = PaymentEntry(
        company="cacao",
        posting_date=FECHA_PAGO,
        docstatus=1,
        payment_type="receive",
        party_type="customer",
        party_id=customer_id,
        party_name="Cliente Principal SA",
        received_amount=Decimal("100"),
        currency="USD",
        exchange_rate=Decimal("37"),
    )
    database.session.add_all([invoice, payment])
    database.session.flush()
    _apertura(
        document=invoice,
        document_type="sales_invoice",
        party_id=customer_id,
        posting_date=FECHA_FACTURA,
        amount=Decimal("100"),
        book_id=book_id,
        book_amount=Decimal("3600"),
        rate=Decimal("36"),
        direction="debit",
        account_id=control_id,
    )
    _apertura(
        document=payment,
        document_type="payment_entry",
        party_id=customer_id,
        posting_date=FECHA_PAGO,
        amount=Decimal("-100"),
        book_id=book_id,
        book_amount=Decimal("-3700"),
        rate=Decimal("37"),
        direction="credit",
        account_id=control_id,
    )
    _gl_control(book_id, control_id, invoice, Decimal("3600"), debit=True, voucher_type="sales_invoice")
    _gl_control(book_id, control_id, payment, Decimal("3700"), debit=False, voucher_type="payment_entry")
    database.session.flush()
    return invoice, payment, book_id, control_id, gain_id


def _book_rows(book_id: str, document: object, event_type: str) -> list[ARAPLedgerBookEntry]:
    """Valoraciones por libro de los movimientos de un documento."""
    return list(
        database.session.execute(
            select(ARAPLedgerBookEntry)
            .join(ARAPLedgerEntry, ARAPLedgerBookEntry.ledger_entry_id == ARAPLedgerEntry.id)
            .where(
                ARAPLedgerEntry.document_id == str(document.id),
                ARAPLedgerEntry.event_type == event_type,
                ARAPLedgerBookEntry.ledger_id == book_id,
            )
        )
        .scalars()
        .all()
    )


def _fx_entries() -> list[GLEntry]:
    """Líneas GL del asiento de diferencia cambiaria realizada."""
    return list(
        database.session.execute(select(GLEntry).where(GLEntry.reference_type == "realized_exchange").order_by(GLEntry.id))
        .scalars()
        .all()
    )


def test_aplicacion_total_libera_valores_historicos(entorno_contable_aislado):
    """La factura sale a 36, el pago a 37 y la diferencia de 100 va a GL."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, book_id, control_id, gain_id = _escenario()

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()

        assert [row.book_amount for row in _book_rows(book_id, invoice, "allocation")] == [Decimal("-3600")]
        assert [row.book_amount for row in _book_rows(book_id, payment, "allocation")] == [Decimal("3700")]
        fx_entries = _fx_entries()
        assert any(entry.account_id == control_id and entry.debit == Decimal("100") for entry in fx_entries)
        assert any(entry.account_id == gain_id and entry.credit == Decimal("100") for entry in fx_entries)
        assert reconcile_arap_to_gl(company="cacao", as_of_date=FECHA_APLICACION).is_balanced is True


def test_aplicacion_parcial_conserva_saldos_y_diferencia(entorno_contable_aislado):
    """Aplicar 40 deja 60 de valoración neta y reconoce 40 de diferencia."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, book_id, _control_id, gain_id = _escenario()

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("40"),
            payment_amount=Decimal("40"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()

        assert [row.book_amount for row in _book_rows(book_id, invoice, "allocation")] == [Decimal("-1440")]
        assert [row.book_amount for row in _book_rows(book_id, payment, "allocation")] == [Decimal("1480")]
        fx_entries = _fx_entries()
        assert sum((entry.debit for entry in fx_entries), Decimal("0")) == Decimal("40")
        assert any(entry.account_id == gain_id and entry.credit == Decimal("40") for entry in fx_entries)
        assert reconcile_arap_to_gl(company="cacao", as_of_date=FECHA_APLICACION).is_balanced is True


def test_aplicacion_es_idempotente_y_no_duplica_gl(entorno_contable_aislado):
    """Repetir la misma aplicación no crea movimientos ni asientos extra."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, book_id, _control_id, _gain_id = _escenario()
        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("40"),
            payment_amount=Decimal("40"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()
        first_fx = len(_fx_entries())
        first_rows = len(_book_rows(book_id, invoice, "allocation"))

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("40"),
            payment_amount=Decimal("40"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()

        assert len(_fx_entries()) == first_fx == 2
        assert len(_book_rows(book_id, invoice, "allocation")) == first_rows == 1


def _escenario_sin_tasas() -> tuple[SalesInvoice, PaymentEntry]:
    """Aperturas sin valoración por libro ni tasa de aplicación."""
    _configurar_cuentas_cambiarias()
    _book_id, customer_id, control_id, _defaults = _base_ids()
    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer_id,
        document_type="sales_invoice",
        posting_date=FECHA_FACTURA,
        docstatus=1,
        grand_total=Decimal("100"),
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36"),
    )
    payment = PaymentEntry(
        company="cacao",
        posting_date=FECHA_PAGO,
        docstatus=1,
        payment_type="receive",
        party_type="customer",
        party_id=customer_id,
        received_amount=Decimal("100"),
        currency="USD",
    )
    database.session.add_all([invoice, payment])
    database.session.flush()
    for document, document_type, amount, direction in (
        (invoice, "sales_invoice", Decimal("100"), "debit"),
        (payment, "payment_entry", Decimal("-100"), "credit"),
    ):
        database.session.add(
            ARAPLedgerEntry(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=customer_id,
                document_type=document_type,
                document_id=str(document.id),
                posting_date=FECHA_FACTURA,
                event_type="opening",
                currency="USD",
                document_amount=amount,
                economic_line_id=str(document.id),
            )
        )
        database.session.flush()
        database.session.add(
            ARAPOpenItem(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=customer_id,
                account_id=control_id,
                document_type=document_type,
                document_id=str(document.id),
                economic_line_id=str(document.id),
                posting_date=FECHA_FACTURA,
                currency="USD",
                original_amount=abs(amount),
                unallocated_amount=abs(amount),
                direction=direction,
            )
        )
    database.session.flush()
    return invoice, payment


def test_las_lineas_de_diferencia_pertenecen_al_comprobante_del_pago(entorno_contable_aislado):
    """La anulación del pago incluye el asiento de diferencia en su reversión."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, _book_id, _control_id, _gain_id = _escenario()
        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.flush()

        originals = _get_original_gl_entries("cacao", "payment_entry", str(payment.id), payment)

        assert any(entry.reference_type == "realized_exchange" for entry in originals)
        assert len([entry for entry in originals if entry.reference_type == "realized_exchange"]) == 2


def test_falta_de_tasa_bloquea_la_aplicacion(entorno_contable_aislado):
    """Sin tasa histórica ni de aplicación no se registra la asignación."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment = _escenario_sin_tasas()

        with pytest.raises(PostingError):
            post_payment_application_ar_ap(
                payment,
                invoice,
                document_amount=Decimal("100"),
                payment_amount=Decimal("100"),
                allocation_date=FECHA_APLICACION,
            )
        database.session.rollback()


def test_espejo_ap_reconoce_la_perdida_realizada(entorno_contable_aislado):
    """En compras, pagar 3,700 un pasivo de 3,600 deja una pérdida de 100."""
    with entorno_contable_aislado.app.app_context():
        _gain_id, loss_id = _configurar_cuentas_cambiarias()
        _asegurar_periodo_enero()
        book_id, _customer_id, _control_id, _defaults = _base_ids()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        control = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2101")).scalar_one()
        database.session.add(ExchangeRate(origin="USD", destination="NIO", date=FECHA_APLICACION, rate=Decimal("38")))
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name="Proveedor Principal SA",
            document_type="purchase_invoice",
            posting_date=FECHA_FACTURA,
            docstatus=1,
            grand_total=Decimal("100"),
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
        )
        payment = PaymentEntry(
            company="cacao",
            posting_date=FECHA_PAGO,
            docstatus=1,
            payment_type="pay",
            party_type="supplier",
            party_id=supplier.id,
            party_name="Proveedor Principal SA",
            paid_amount=Decimal("100"),
            currency="USD",
            exchange_rate=Decimal("37"),
        )
        database.session.add_all([invoice, payment])
        database.session.flush()
        _apertura(
            document=invoice,
            document_type="purchase_invoice",
            party_id=supplier.id,
            posting_date=FECHA_FACTURA,
            amount=Decimal("100"),
            book_id=book_id,
            book_amount=Decimal("3600"),
            rate=Decimal("36"),
            direction="debit",
            account_id=control.id,
            ledger_type="AP",
            party_type="supplier",
        )
        _apertura(
            document=payment,
            document_type="payment_entry",
            party_id=supplier.id,
            posting_date=FECHA_PAGO,
            amount=Decimal("-100"),
            book_id=book_id,
            book_amount=Decimal("-3700"),
            rate=Decimal("37"),
            direction="credit",
            account_id=control.id,
            ledger_type="AP",
            party_type="supplier",
        )
        _gl_control(
            book_id,
            control.id,
            invoice,
            Decimal("3600"),
            debit=False,
            voucher_type="purchase_invoice",
            party_type="supplier",
            party_code="PRV001",
            account_code="2101",
        )
        _gl_control(
            book_id,
            control.id,
            payment,
            Decimal("3700"),
            debit=True,
            voucher_type="payment_entry",
            party_type="supplier",
            party_code="PRV001",
            account_code="2101",
        )
        database.session.flush()

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()

        fx_entries = _fx_entries()
        assert any(entry.account_id == control.id and entry.credit == Decimal("100") for entry in fx_entries)
        assert any(entry.account_id == loss_id and entry.debit == Decimal("100") for entry in fx_entries)
        assert reconcile_arap_to_gl(company="cacao", as_of_date=FECHA_APLICACION).is_balanced is True


def test_falta_de_cuenta_cambiaria_bloquea_la_aplicacion(entorno_contable_aislado):
    """Sin cuenta de ganancia realizada no se inventa el asiento de diferencia."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, _book_id, _control_id, _gain_id = _escenario()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.exchange_gain_account_id = None
        database.session.flush()

        with pytest.raises(ValueError, match="ganancia cambiaria realizada"):
            post_payment_application_ar_ap(
                payment,
                invoice,
                document_amount=Decimal("100"),
                payment_amount=Decimal("100"),
                allocation_date=FECHA_APLICACION,
            )
        database.session.rollback()
