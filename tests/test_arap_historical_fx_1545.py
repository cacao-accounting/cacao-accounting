# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1545: la aplicación posterior conserva la valoración histórica AR/AP.

La factura se libera a su tasa de apertura, el pago consume su propia
valoración y la diferencia se reconoce como ganancia o pérdida cambiaria
realizada en GL por libro.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
from cacao_accounting.contabilidad.posting_service import PostingError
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


@dataclass(frozen=True)
class _DocumentScope:
    """Document and party dimensions for one open item."""

    document: object
    document_type: str
    party_id: str
    posting_date: date
    ledger_type: str = "AR"
    party_type: str = "customer"


@dataclass(frozen=True)
class _BookValuation:
    """Transaction and functional-currency values for one opening."""

    ledger_id: str
    document_amount: Decimal
    book_amount: Decimal
    rate: Decimal


@dataclass(frozen=True)
class _Opening:
    """Document identity and valuation facts used to seed one open item."""

    scope: _DocumentScope
    valuation: _BookValuation
    direction: str
    account_id: str


@dataclass(frozen=True)
class _ControlDimensions:
    """Party and account-code dimensions for a control posting."""

    party_type: str = "customer"
    party_code: str = "CLI001"
    account_code: str = "1105"


@dataclass(frozen=True)
class _ControlPosting:
    """Control-account GL entry facts for one source document."""

    book_id: str
    control_id: str
    document: object
    amount: Decimal
    debit: bool
    voucher_type: str
    dimensions: _ControlDimensions = _ControlDimensions()


def _apertura(opening: _Opening) -> ARAPLedgerEntry:
    """Registra la apertura documental y su valoración por libro."""
    scope = opening.scope
    valuation = opening.valuation
    movement = ARAPLedgerEntry(
        company="cacao",
        ledger_type=scope.ledger_type,
        party_type=scope.party_type,
        party_id=scope.party_id,
        document_type=scope.document_type,
        document_id=str(scope.document.id),
        document_no=str(scope.document.id),
        posting_date=scope.posting_date,
        event_type="opening",
        currency="USD",
        document_amount=valuation.document_amount,
        economic_line_id=str(scope.document.id),
    )
    database.session.add(movement)
    database.session.flush()
    database.session.add(
        ARAPLedgerBookEntry(
            ledger_entry_id=movement.id,
            ledger_id=valuation.ledger_id,
            posting_date=scope.posting_date,
            document_currency="USD",
            book_currency="NIO",
            document_amount=valuation.document_amount,
            book_amount=valuation.book_amount,
            exchange_rate=valuation.rate,
            debit=valuation.book_amount if valuation.book_amount > 0 else Decimal("0"),
            credit=-valuation.book_amount if valuation.book_amount < 0 else Decimal("0"),
        )
    )
    database.session.add(
        ARAPOpenItem(
            company="cacao",
            ledger_type=scope.ledger_type,
            party_type=scope.party_type,
            party_id=scope.party_id,
            account_id=opening.account_id,
            document_type=scope.document_type,
            document_id=str(scope.document.id),
            document_no=str(scope.document.id),
            economic_line_id=str(scope.document.id),
            posting_date=scope.posting_date,
            currency="USD",
            original_amount=abs(valuation.document_amount),
            unallocated_amount=abs(valuation.document_amount),
            direction=opening.direction,
        )
    )
    database.session.flush()
    return movement


def _gl_control(posting: _ControlPosting) -> None:
    """Registra la línea GL de la cuenta de control del tercero."""
    dimensions = posting.dimensions
    party_id = database.session.execute(select(Party.id).filter_by(code=dimensions.party_code)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=posting.book_id,
            account_id=posting.control_id,
            account_code=dimensions.account_code,
            posting_date=FECHA_FACTURA if posting.debit else FECHA_PAGO,
            debit=posting.amount if posting.debit else Decimal("0"),
            credit=Decimal("0") if posting.debit else posting.amount,
            company_currency="NIO",
            account_currency="NIO",
            exchange_rate=Decimal("1"),
            voucher_type=posting.voucher_type,
            voucher_id=str(posting.document.id),
            party_type=dimensions.party_type,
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
    gain_id, _ = _configurar_cuentas_cambiarias()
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
        _Opening(
            scope=_DocumentScope(invoice, "sales_invoice", customer_id, FECHA_FACTURA),
            valuation=_BookValuation(book_id, Decimal("100"), Decimal("3600"), Decimal("36")),
            direction="debit",
            account_id=control_id,
        )
    )
    _apertura(
        _Opening(
            scope=_DocumentScope(payment, "payment_entry", customer_id, FECHA_PAGO),
            valuation=_BookValuation(book_id, Decimal("-100"), Decimal("-3700"), Decimal("37")),
            direction="credit",
            account_id=control_id,
        )
    )
    _gl_control(_ControlPosting(book_id, control_id, invoice, Decimal("3600"), True, "sales_invoice"))
    _gl_control(_ControlPosting(book_id, control_id, payment, Decimal("3700"), False, "payment_entry"))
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


def _assert_application_unchanged(invoice: SalesInvoice, payment: PaymentEntry) -> None:
    """Require a rejected allocation to preserve both open balances and ledgers."""
    expected_open = {
        ("sales_invoice", str(invoice.id)): Decimal("100"),
        ("payment_entry", str(payment.id)): Decimal("100"),
    }
    document_ids = [document_id for _, document_id in expected_open]
    allocations = (
        database.session.execute(
            select(ARAPLedgerEntry).where(
                ARAPLedgerEntry.document_id.in_(document_ids),
                ARAPLedgerEntry.event_type == "allocation",
            )
        )
        .scalars()
        .all()
    )
    assert not allocations
    open_items = (
        database.session.execute(select(ARAPOpenItem).where(ARAPOpenItem.document_id.in_(document_ids))).scalars().all()
    )
    assert {(item.document_type, str(item.document_id)): item.unallocated_amount for item in open_items} == expected_open
    assert ARAPLedgerEntry.document_balance("sales_invoice", str(invoice.id), as_of_date=FECHA_APLICACION) == Decimal("100")
    assert ARAPLedgerEntry.document_balance("payment_entry", str(payment.id), as_of_date=FECHA_APLICACION) == Decimal("-100")
    assert not _fx_entries()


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
        assert len(fx_entries) == 2
        assert {(entry.account_id, entry.debit, entry.credit) for entry in fx_entries} == {
            (control_id, Decimal("100"), Decimal("0")),
            (gain_id, Decimal("0"), Decimal("100")),
        }
        assert reconcile_arap_to_gl(company="cacao", as_of_date=FECHA_APLICACION).is_balanced is True


def test_aplicacion_parcial_conserva_saldos_y_diferencia(entorno_contable_aislado):
    """Aplicar 40 deja 60 de valoración neta y reconoce 40 de diferencia."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, book_id, control_id, gain_id = _escenario()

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
        assert len(fx_entries) == 2
        assert {(entry.account_id, entry.debit, entry.credit) for entry in fx_entries} == {
            (control_id, Decimal("40"), Decimal("0")),
            (gain_id, Decimal("0"), Decimal("40")),
        }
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
        first_payment_rows = len(_book_rows(book_id, payment, "allocation"))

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
        assert len(_book_rows(book_id, payment, "allocation")) == first_payment_rows == 1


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


def test_realized_fx_rows_are_recorded_on_payment_voucher(entorno_contable_aislado):
    """Realized FX evidence is associated with the payment that produced it."""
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
        realized_fx = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_type == "payment_entry",
                    GLEntry.voucher_id == str(payment.id),
                    GLEntry.reference_type == "realized_exchange",
                )
            )
            .scalars()
            .all()
        )
        assert len(realized_fx) == 2
        assert {(entry.account_id, entry.debit, entry.credit) for entry in realized_fx} == {
            (_control_id, Decimal("100"), Decimal("0")),
            (_gain_id, Decimal("0"), Decimal("100")),
        }


def test_falta_de_tasa_bloquea_la_aplicacion(entorno_contable_aislado):
    """Sin tasa histórica ni de aplicación no se registra la asignación."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment = _escenario_sin_tasas()
        database.session.commit()

        with pytest.raises(PostingError):
            post_payment_application_ar_ap(
                payment,
                invoice,
                document_amount=Decimal("100"),
                payment_amount=Decimal("100"),
                allocation_date=FECHA_APLICACION,
            )
        database.session.rollback()
        _assert_application_unchanged(invoice, payment)


def test_espejo_ap_reconoce_la_perdida_realizada(entorno_contable_aislado):
    """En compras, pagar 3,700 un pasivo de 3,600 deja una pérdida de 100."""
    with entorno_contable_aislado.app.app_context():
        _, loss_id = _configurar_cuentas_cambiarias()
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
            _Opening(
                scope=_DocumentScope(
                    invoice,
                    "purchase_invoice",
                    str(supplier.id),
                    FECHA_FACTURA,
                    ledger_type="AP",
                    party_type="supplier",
                ),
                valuation=_BookValuation(book_id, Decimal("100"), Decimal("3600"), Decimal("36")),
                direction="debit",
                account_id=control.id,
            )
        )
        _apertura(
            _Opening(
                scope=_DocumentScope(
                    payment,
                    "payment_entry",
                    str(supplier.id),
                    FECHA_PAGO,
                    ledger_type="AP",
                    party_type="supplier",
                ),
                valuation=_BookValuation(book_id, Decimal("-100"), Decimal("-3700"), Decimal("37")),
                direction="credit",
                account_id=control.id,
            )
        )
        _gl_control(
            _ControlPosting(
                book_id,
                control.id,
                invoice,
                Decimal("3600"),
                debit=False,
                voucher_type="purchase_invoice",
                dimensions=_ControlDimensions("supplier", "PRV001", "2101"),
            )
        )
        _gl_control(
            _ControlPosting(
                book_id,
                control.id,
                payment,
                Decimal("3700"),
                debit=True,
                voucher_type="payment_entry",
                dimensions=_ControlDimensions("supplier", "PRV001", "2101"),
            )
        )
        database.session.flush()
        database.session.commit()

        post_payment_application_ar_ap(
            payment,
            invoice,
            document_amount=Decimal("100"),
            payment_amount=Decimal("100"),
            allocation_date=FECHA_APLICACION,
        )
        database.session.commit()

        fx_entries = _fx_entries()
        assert len(fx_entries) == 2
        assert {(entry.account_id, entry.debit, entry.credit) for entry in fx_entries} == {
            (control.id, Decimal("0"), Decimal("100")),
            (loss_id, Decimal("100"), Decimal("0")),
        }
        assert reconcile_arap_to_gl(company="cacao", as_of_date=FECHA_APLICACION).is_balanced is True


def test_falta_de_cuenta_cambiaria_bloquea_la_aplicacion(entorno_contable_aislado):
    """Sin cuenta de ganancia realizada no se inventa el asiento de diferencia."""
    with entorno_contable_aislado.app.app_context():
        invoice, payment, _book_id, _control_id, _gain_id = _escenario()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.exchange_gain_account_id = None
        database.session.flush()
        database.session.commit()

        with pytest.raises(ValueError, match="ganancia cambiaria realizada"):
            post_payment_application_ar_ap(
                payment,
                invoice,
                document_amount=Decimal("100"),
                payment_amount=Decimal("100"),
                allocation_date=FECHA_APLICACION,
            )
        database.session.rollback()
        _assert_application_unchanged(invoice, payment)
