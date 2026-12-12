"""Escenarios adicionales de #2333: AP, multilibro, bajas y reversas."""

# Pylint counts explicit ledger/account values in fixture builders as args.
# Keeping those values at call sites makes each accounting scenario auditable.
# pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from cacao_accounting.accounting_engine.document_builders import _document_carrying_value_in_ledger
from cacao_accounting.database import (
    Accounts,
    Book,
    DocumentRelation,
    GLEntry,
    PaymentEntry,
    PaymentReference,
    database,
)

FACTURA = "INV-2333-B"
CORTE = date(2026, 5, 31)
PAGO = date(2026, 6, 15)


def _cuenta(application, code: str, tipo: str) -> tuple[str, str]:
    """Crea cuenta de control propia del escenario y devuelve su ID."""
    with application.app_context():
        libro = database.session.execute(database.select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        cuenta = Accounts(
            entity="cacao",
            code=code,
            name=f"Cuenta {code}",
            classification="asset" if tipo == "receivable" else "liability",
            account_type=tipo,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        return libro.id, cuenta.id


def _offset(application, code: str, classification: str, account_type: str) -> str:
    """Crea y devuelve la cuenta de contrapartida de un voucher de prueba."""
    with application.app_context():
        account = Accounts(
            entity="cacao",
            code=code,
            name=f"Cuenta {code}",
            classification=classification,
            account_type=account_type,
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(account)
        database.session.commit()
        return str(account.id)


def _nuevas_lineas_gl(
    *,
    libro_id,
    cuenta_id,
    contra_id,
    debit,
    credit,
    fecha,
    voucher_type,
    voucher_id,
    cancelada=False,
    modified=None,
) -> tuple[GLEntry, GLEntry]:
    """Construye las dos líneas balanceadas de un voucher en un libro."""
    entries = tuple(
        GLEntry(
            company="cacao",
            posting_date=fecha,
            ledger_id=libro_id,
            account_id=account_id,
            debit=Decimal(debit),
            credit=Decimal(credit),
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            is_cancelled=cancelada,
        )
        for account_id, debit, credit in ((cuenta_id, debit, credit), (contra_id, credit, debit))
    )
    primary, counterpart = entries
    if modified is not None:
        primary.modified = modified
        counterpart.modified = modified
    return primary, counterpart


def _par_gl(
    application,
    *,
    libro_id,
    cuenta_id,
    contra_id,
    debit,
    credit,
    fecha,
    voucher_type,
    voucher_id,
    cancelada=False,
    modified=None,
) -> tuple[str, str]:
    """Persiste ambas líneas GL balanceadas en una misma transacción."""
    with application.app_context():
        entries = _nuevas_lineas_gl(
            libro_id=libro_id,
            cuenta_id=cuenta_id,
            contra_id=contra_id,
            debit=debit,
            credit=credit,
            fecha=fecha,
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            cancelada=cancelada,
            modified=modified,
        )
        database.session.add_all(entries)
        database.session.flush()
        entry_ids = str(entries[0].id), str(entries[1].id)
        database.session.commit()
        return entry_ids


def _pago(
    application,
    *,
    libro_id,
    cuenta_id,
    contra_id,
    fecha,
    monto,
    factura=FACTURA,
    monto_asignado=None,
    otros_libros=None,
):
    """Crea un cobro aplicado y sus pares GL en los libros seleccionados."""
    allocated = Decimal(monto_asignado if monto_asignado is not None else monto)
    amounts = [(libro_id, Decimal(monto))]
    amounts.extend((other_ledger_id, Decimal(other_amount)) for other_ledger_id, other_amount in (otros_libros or {}).items())
    with application.app_context():
        pago = PaymentEntry(
            company="cacao",
            payment_type="receive",
            posting_date=fecha,
            currency="NIO",
            exchange_rate=Decimal("5"),
            received_amount=Decimal(monto),
            base_received_amount=Decimal(monto),
            docstatus=1,
        )
        database.session.add(pago)
        database.session.flush()
        referencia = PaymentReference(
            payment_id=pago.id,
            reference_type="sales_invoice",
            reference_id=factura,
            company="cacao",
            allocated_amount=allocated,
        )
        database.session.add(referencia)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_invoice",
                source_id=factura,
                target_type="payment_entry",
                target_id=str(pago.id),
                target_item_id=str(referencia.id),
                company="cacao",
                qty=allocated,
                amount=allocated,
                relation_type="payment_allocation",
                status="active",
                created=datetime.combine(fecha, datetime.min.time(), tzinfo=timezone.utc),
            )
        )
        payment_id = str(pago.id)
        for ledger_id, ledger_amount in amounts:
            database.session.add_all(
                _nuevas_lineas_gl(
                    libro_id=ledger_id,
                    cuenta_id=cuenta_id,
                    contra_id=contra_id,
                    debit="0",
                    credit=ledger_amount,
                    fecha=fecha,
                    voucher_type="payment_entry",
                    voucher_id=payment_id,
                )
            )
        database.session.commit()
        return payment_id


def _reversar_par(application, original_ids: tuple[str, str], fecha: date) -> None:
    """Agrega las dos líneas append-only que revierten un voucher."""
    with application.app_context():
        originals = [database.session.get(GLEntry, entry_id) for entry_id in original_ids]
        assert all(entry is not None for entry in originals)
        primary, counterpart = originals
        assert primary is not None and counterpart is not None
        database.session.add_all(
            [
                GLEntry(
                    company=primary.company,
                    posting_date=fecha,
                    ledger_id=primary.ledger_id,
                    account_id=primary.account_id,
                    debit=primary.credit,
                    credit=primary.debit,
                    voucher_type=primary.voucher_type,
                    voucher_id=primary.voucher_id,
                    is_reversal=True,
                    reversal_of=primary.id,
                ),
                GLEntry(
                    company=counterpart.company,
                    posting_date=fecha,
                    ledger_id=counterpart.ledger_id,
                    account_id=counterpart.account_id,
                    debit=counterpart.credit,
                    credit=counterpart.debit,
                    voucher_type=counterpart.voucher_type,
                    voucher_id=counterpart.voucher_id,
                    is_reversal=True,
                    reversal_of=counterpart.id,
                ),
            ]
        )
        database.session.commit()


def _carrying(application, libro_id, cuenta_id, as_of_date, document_type="sales_invoice", receivable=True):
    """Valor en libros del documento en el libro y corte indicados."""
    with application.app_context():
        return _document_carrying_value_in_ledger(
            company="cacao",
            document_type=document_type,
            document_id=FACTURA,
            exclude_payment_id="",
            party_account_id=cuenta_id,
            ledger_id=libro_id,
            receivable=receivable,
            as_of_date=as_of_date,
        )


def test_ap_ignora_pago_posterior_al_corte(entorno_contable_aislado):
    """Una factura por pagar mide su saldo histórico igual que una AR."""
    application = entorno_contable_aislado.app
    libro_id, cuenta_id = _cuenta(application, "2101-2333", "payable")
    gastos_id = _offset(application, "5199-2333", "expense", "expense")
    efectivo_id = _offset(application, "1198-2333", "asset", "cash")
    _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=gastos_id,
        debit="0",
        credit="1000",
        fecha=date(2026, 5, 10),
        voucher_type="purchase_invoice",
        voucher_id=FACTURA,
    )
    with application.app_context():
        pago = PaymentEntry(company="cacao", payment_type="pay", posting_date=PAGO, currency="NIO", docstatus=1)
        database.session.add(pago)
        database.session.flush()
        referencia = PaymentReference(
            payment_id=pago.id,
            reference_type="purchase_invoice",
            reference_id=FACTURA,
            company="cacao",
            allocated_amount=Decimal("400"),
        )
        database.session.add(referencia)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_invoice",
                source_id=FACTURA,
                target_type="payment_entry",
                target_id=str(pago.id),
                target_item_id=str(referencia.id),
                company="cacao",
                qty=Decimal("400"),
                amount=Decimal("400"),
                relation_type="payment_allocation",
                status="active",
                created=datetime(2026, 6, 15, tzinfo=timezone.utc),
            )
        )
        database.session.commit()
        payment_id = str(pago.id)
    _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=efectivo_id,
        debit="400",
        credit="0",
        fecha=PAGO,
        voucher_type="payment_entry",
        voucher_id=payment_id,
    )

    assert _carrying(application, libro_id, cuenta_id, CORTE, "purchase_invoice", False) == Decimal("1000")
    assert _carrying(application, libro_id, cuenta_id, date(2026, 6, 30), "purchase_invoice", False) == Decimal("600")


def test_multilibro_conserva_su_propio_corte(entorno_contable_aislado):
    """Cada libro mide su valor con los movimientos de su propia moneda."""
    application = entorno_contable_aislado.app
    libro_id, cuenta_id = _cuenta(application, "1105-2333", "receivable")
    ventas_id = _offset(application, "4199-2333-B", "income", "income")
    efectivo_id = _offset(application, "1198-2333-B", "asset", "cash")
    with application.app_context():
        niif = database.session.execute(database.select(Book).filter_by(code="NIIF")).scalar_one()
        niif.currency = "USD"
        database.session.commit()
        niif_id = niif.id
    _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=ventas_id,
        debit="1000",
        credit="0",
        fecha=date(2026, 5, 10),
        voucher_type="sales_invoice",
        voucher_id=FACTURA,
    )
    _par_gl(
        application,
        libro_id=niif_id,
        cuenta_id=cuenta_id,
        contra_id=ventas_id,
        debit="200",
        credit="0",
        fecha=date(2026, 5, 10),
        voucher_type="sales_invoice",
        voucher_id=FACTURA,
    )
    _pago(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=efectivo_id,
        fecha=PAGO,
        monto="400",
        monto_asignado="80",
        otros_libros={niif_id: "80"},
    )

    assert _carrying(application, libro_id, cuenta_id, CORTE) == Decimal("1000")
    assert _carrying(application, niif_id, cuenta_id, CORTE) == Decimal("200")
    # 400 NIO ÷ 5 NIO/USD = 80 USD en el segundo libro.
    assert _carrying(application, libro_id, cuenta_id, date(2026, 6, 30)) == Decimal("600")
    assert _carrying(application, niif_id, cuenta_id, date(2026, 6, 30)) == Decimal("120")


def test_anulacion_posterior_no_altera_el_corte(entorno_contable_aislado):
    """Una anulación del mismo período conserva el saldo previo al corte."""
    application = entorno_contable_aislado.app
    libro_id, cuenta_id = _cuenta(application, "1105-2333-C", "receivable")
    ventas_id = _offset(application, "4199-2333-C", "income", "income")
    original_ids = _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=ventas_id,
        debit="1000",
        credit="0",
        fecha=date(2026, 7, 10),
        voucher_type="sales_invoice",
        voucher_id=FACTURA,
        cancelada=True,
        modified=datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc),
    )
    _reversar_par(application, original_ids, date(2026, 7, 15))

    assert _carrying(application, libro_id, cuenta_id, date(2026, 7, 14)) == Decimal("1000")
    assert _carrying(application, libro_id, cuenta_id, date(2026, 7, 31)) is None


def test_reversion_posterior_no_contamina_el_valor_historico(entorno_contable_aislado):
    """La partida de reversa posterior no se suma al valor del corte."""
    application = entorno_contable_aislado.app
    libro_id, cuenta_id = _cuenta(application, "1105-2333-R", "receivable")
    ventas_id = _offset(application, "4199-2333-R", "income", "income")
    original_ids = _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=ventas_id,
        debit="1000",
        credit="0",
        fecha=date(2026, 5, 10),
        voucher_type="sales_invoice",
        voucher_id=FACTURA,
        cancelada=True,
        modified=datetime(2026, 6, 20, 12, 0, tzinfo=timezone.utc),
    )
    _reversar_par(application, original_ids, date(2026, 6, 20))

    assert _carrying(application, libro_id, cuenta_id, CORTE) == Decimal("1000")
    assert _carrying(application, libro_id, cuenta_id, date(2026, 6, 30)) is None


def test_factura_sin_pagos_mantiene_su_total(entorno_contable_aislado):
    """Sin pagos, el valor en libros es el total original en cualquier corte."""
    application = entorno_contable_aislado.app
    libro_id, cuenta_id = _cuenta(application, "1105-2333-N", "receivable")
    ventas_id = _offset(application, "4199-2333-N", "income", "income")
    _par_gl(
        application,
        libro_id=libro_id,
        cuenta_id=cuenta_id,
        contra_id=ventas_id,
        debit="750",
        credit="0",
        fecha=date(2026, 5, 10),
        voucher_type="sales_invoice",
        voucher_id=FACTURA,
    )

    assert _carrying(application, libro_id, cuenta_id, CORTE) == Decimal("750")
    assert _carrying(application, libro_id, cuenta_id, date(2026, 12, 31)) == Decimal("750")
