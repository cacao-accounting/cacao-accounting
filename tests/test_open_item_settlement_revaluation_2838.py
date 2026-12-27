# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Valoración histórica con revaluación y reversión temporal de conciliaciones (#2838)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from cacao_accounting.contabilidad.arap_allocation import SettlementSelection
from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.contabilidad.arap_settlement_service import (
    OpenItemSettlementError,
    _reconciliation_status,
    cancel_open_item_settlement,
    post_open_item_settlement,
    prepare_open_item_settlement,
)
from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    AccountingPeriod,
    Book,
    ComprobanteContable,
    CompanyDefaultAccount,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    PaymentEntry,
    Party,
    PurchaseInvoice,
    SalesInvoice,
    User,
    database,
)

OPENED = date(2026, 5, 15)
REVALUED = date(2026, 5, 10)
APPLIED = date(2026, 5, 20)
ANTERIOR = date(2026, 4, 20)


def _actor_id() -> str:
    return str(database.session.execute(select(User.id).where(User.user == "admin")).scalar_one())


def _configurar_cuentas_cambiarias() -> None:
    """Crea cuentas de diferencia cambiaria y las asigna a la compañía."""
    for code, classification in (("FXGAIN2838", "income"), ("FXLOSS2838", "expense")):
        if database.session.execute(select(Accounts).filter_by(entity="cacao", code=code)).scalar_one_or_none() is None:
            database.session.add(
                Accounts(
                    entity="cacao",
                    code=code,
                    name=code,
                    classification=classification,
                    account_type=classification,
                    group=False,
                    active=True,
                    enabled=True,
                )
            )
    database.session.flush()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.exchange_gain_account_id = database.session.execute(
        select(Accounts.id).filter_by(entity="cacao", code="FXGAIN2838")
    ).scalar_one()
    defaults.exchange_loss_account_id = database.session.execute(
        select(Accounts.id).filter_by(entity="cacao", code="FXLOSS2838")
    ).scalar_one()
    database.session.add(defaults)
    database.session.flush()


def _seed_fx_apertura(ledger_type: str, document_id: str, document_type: str, *, nominal: str, book: str) -> dict:
    """Registra una apertura en USD con valor de libro NIO, GL y proyección."""
    party_code = "CLI001" if ledger_type == "AR" else "PRV001"
    party_type = "customer" if ledger_type == "AR" else "supplier"
    party_id = str(database.session.execute(select(Party.id).filter_by(code=party_code)).scalar_one())
    account_code = "1105" if ledger_type == "AR" else "2101"
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code=account_code)).scalar_one())
    monto = Decimal(nominal)
    valor_libro = Decimal(book)
    if document_type == "payment_entry":
        source = PaymentEntry(
            id=document_id,
            company="cacao",
            party_type=party_type,
            party_id=party_id,
            docstatus=1,
            posting_date=OPENED,
            payment_type="receive" if ledger_type == "AR" else "pay",
            currency="USD",
        )
    elif ledger_type == "AR":
        source = SalesInvoice(
            id=document_id,
            company="cacao",
            document_type=document_type,
            docstatus=1,
            posting_date=OPENED,
            transaction_currency="USD",
            customer_id=party_id,
        )
    else:
        source = PurchaseInvoice(
            id=document_id,
            company="cacao",
            document_type=document_type,
            docstatus=1,
            posting_date=OPENED,
            transaction_currency="USD",
            supplier_id=party_id,
        )
    database.session.add(source)
    ledger = ARAPLedgerEntry(
        company="cacao",
        ledger_type=ledger_type,
        party_type=party_type,
        party_id=party_id,
        document_type=document_type,
        document_id=document_id,
        document_no=document_id,
        economic_line_id=document_id,
        posting_date=OPENED,
        event_type="opening",
        currency="USD",
        document_amount=monto,
        voucher_type=document_type,
        voucher_id=document_id,
    )
    database.session.add(ledger)
    database.session.flush()
    signo_contable = valor_libro if ledger_type == "AR" else -valor_libro
    for libro in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
        gl_entry = GLEntry(
            company="cacao",
            ledger_id=libro.id,
            account_id=account_id,
            party_type=party_type,
            party_id=party_id,
            posting_date=OPENED,
            voucher_type=document_type,
            voucher_id=document_id,
            debit=max(signo_contable, Decimal("0")),
            credit=max(-signo_contable, Decimal("0")),
        )
        database.session.add(gl_entry)
        _add_book_entry(ledger, book=libro, amount=valor_libro, gl_entry=gl_entry)
    database.session.add(
        ARAPOpenItem(
            company="cacao",
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
            account_id=account_id,
            document_type=document_type,
            document_id=document_id,
            economic_line_id=document_id,
            posting_date=OPENED,
            currency="USD",
            original_amount=abs(monto),
            unallocated_amount=abs(monto),
            direction="debit" if monto > 0 else "credit",
            status="open",
        )
    )
    database.session.flush()
    return {
        "party_id": party_id,
        "party_type": party_type,
        "account_id": account_id,
        "document_type": document_type,
        "document_id": document_id,
    }


def _seed_revaluacion(
    ledger_type: str,
    document_type: str,
    document_id: str,
    account_id: str,
    *,
    debit: str,
    credit: str,
    at_date: date = REVALUED,
    open_amount: str = "100",
) -> None:
    """Registra una revaluación publicada con su línea GL en la cuenta de control."""
    party_code = "CLI001" if ledger_type == "AR" else "PRV001"
    party_type = "customer" if ledger_type == "AR" else "supplier"
    party_id = str(database.session.execute(select(Party.id).filter_by(code=party_code)).scalar_one())
    for libro in database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars():
        run = ExchangeRevaluation(
            company="cacao",
            posting_date=at_date,
            document_date=at_date,
            run_date=at_date,
            status="posted",
            docstatus=1,
            currency="USD",
            year=at_date.year,
            month=at_date.month,
            total_gain=Decimal("0"),
            total_loss=Decimal("0"),
            generated_journal=True,
            voucher_type="exchange_revaluation",
        )
        database.session.add(run)
        database.session.flush()
        line = GLEntry(
            company="cacao",
            ledger_id=libro.id,
            account_id=account_id,
            party_type=party_type,
            party_id=party_id,
            posting_date=at_date,
            voucher_type="exchange_revaluation",
            voucher_id=run.id,
            debit=Decimal(debit),
            credit=Decimal(credit),
        )
        database.session.add(line)
        database.session.flush()
        database.session.add(
            ExchangeRevaluationItem(
                revaluation_id=run.id,
                reference_type="document",
                reference_id=document_id,
                source_document_type=document_type,
                source_document_id=document_id,
                partner_type=party_type,
                partner_id=party_id,
                account_id=account_id,
                ledger_id=libro.id,
                original_currency_id="USD",
                ledger_currency_id=libro.currency,
                open_amount_original=Decimal(open_amount),
                closing_rate=Decimal("36"),
                journal_line_id=line.id,
            )
        )
    database.session.flush()


def _partida(document_id: str) -> ARAPOpenItem:
    return database.session.execute(select(ARAPOpenItem).where(ARAPOpenItem.document_id == document_id)).scalar_one()


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
def test_revaluacion_revertida_conserva_valor_en_cortes_anteriores(entorno_contable_aislado_o_postgresql, ledger_type):
    """La reversión posterior no borra el efecto de una revaluación al corte anterior."""
    from types import SimpleNamespace

    from cacao_accounting.contabilidad.arap_settlement_service import _historical_revaluation_value
    from cacao_accounting.internal_control_service import ledger_cancellation_scope

    with entorno_contable_aislado_o_postgresql.app.app_context():
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        invoice = _seed_fx_apertura(ledger_type, f"DATED-{ledger_type}", document_type, nominal="100", book="3500")
        _seed_revaluacion(
            ledger_type,
            document_type,
            invoice["document_id"],
            invoice["account_id"],
            debit="100" if ledger_type == "AR" else "0",
            credit="0" if ledger_type == "AR" else "100",
            at_date=OPENED,
        )
        item = SimpleNamespace(
            company="cacao",
            document_type=document_type,
            document_id=invoice["document_id"],
            account_id=invoice["account_id"],
            ledger_type=ledger_type,
        )
        revaluation_items = (
            database.session.execute(
                select(ExchangeRevaluationItem).where(ExchangeRevaluationItem.source_document_id == invoice["document_id"])
            )
            .scalars()
            .all()
        )
        for row in revaluation_items:
            run = database.session.get(ExchangeRevaluation, row.revaluation_id)
            original = database.session.get(GLEntry, row.journal_line_id)
            book = database.session.get(Book, row.ledger_id)
            assert _historical_revaluation_value(item, book, Decimal("100"), APPLIED) == Decimal("100")
            with ledger_cancellation_scope(("exchange_revaluation", str(run.id))):
                run.status = "voided"
                original.is_cancelled = True
                database.session.add(
                    GLEntry(
                        company="cacao",
                        ledger_id=book.id,
                        account_id=invoice["account_id"],
                        posting_date=date(2026, 5, 25),
                        voucher_type="exchange_revaluation",
                        voucher_id=run.id,
                        debit=original.credit,
                        credit=original.debit,
                        is_reversal=True,
                        reversal_of=original.id,
                    )
                )
                database.session.flush()
            assert _historical_revaluation_value(item, book, Decimal("100"), APPLIED) == Decimal("100")
            assert _historical_revaluation_value(item, book, Decimal("100"), date(2026, 5, 25)) == Decimal("0")


def _conciliar(
    party_type: str,
    party_id: str,
    invoice_item: str,
    counterpart_item: str,
    nominal: str,
    key: str,
    *,
    at_date: date = APPLIED,
) -> str:
    """Prepara y contabiliza una compensación 1:1.

    ``nominal`` es el importe en la moneda original (USD); el servicio espera el
    monto en la moneda de aplicación (NIO) a la tasa vigente del cargo.
    """
    monto_aplicacion = Decimal(nominal) * Decimal("36.5")
    selections = (
        SettlementSelection(invoice_item, monto_aplicacion),
        SettlementSelection(counterpart_item, monto_aplicacion),
    )
    reconciliation, _created = prepare_open_item_settlement(
        company="cacao",
        party_type=party_type,
        party_id=party_id,
        application_currency="NIO",
        at_date=at_date,
        period_id="P2026-05",
        selections=selections,
        application_key=key,
        source_module="sales",
        actor_id=_actor_id(),
    )
    post_open_item_settlement(str(reconciliation.id), actor_id=_actor_id())
    return str(reconciliation.id)


def _montos_aplicados(document_id: str) -> list[Decimal]:
    """Montos de libro de las aplicaciones de settlement de un documento, en orden."""
    rows = database.session.execute(
        select(ARAPLedgerBookEntry.book_amount)
        .join(ARAPLedgerEntry, ARAPLedgerEntry.id == ARAPLedgerBookEntry.ledger_entry_id)
        .where(
            ARAPLedgerEntry.document_id == document_id,
            ARAPLedgerEntry.event_type == "allocation",
            ARAPLedgerEntry.voucher_type == "arap_settlement",
        )
        .order_by(ARAPLedgerEntry.posting_date, ARAPLedgerEntry.id, ARAPLedgerBookEntry.ledger_id)
    ).scalars()
    return [Decimal(str(row)) for row in rows]


def _proyeccion(document_id: str) -> Decimal:
    return _partida(document_id).unallocated_amount


def _reversiones(document_id: str) -> int:
    return len(
        database.session.execute(
            select(ARAPLedgerEntry.id).where(
                ARAPLedgerEntry.document_id == document_id,
                ARAPLedgerEntry.voucher_type == "arap_settlement",
                ARAPLedgerEntry.is_reversal.is_(True),
            )
        )
        .scalars()
        .all()
    )


@pytest.mark.parametrize(
    ("ledger_type", "debito", "credito", "esperado"),
    [
        ("AR", "100", "0", ["-1800", "-1800"]),
        ("AR", "0", "100", ["-1700", "-1700"]),
        ("AP", "0", "100", ["-1800", "-1800"]),
        ("AP", "100", "0", ["-1700", "-1700"]),
    ],
)
def test_descargas_sucesivas_no_recontar_la_revaluacion(
    entorno_contable_aislado_o_postgresql, ledger_type, debito, credito, esperado
):
    """Tras una revaluación y una aplicación previa, el pendiente se descarga a su valor correcto.

    Oráculo de QA (OPA-45): factura USD 100 reconocida por NIO 3,500 con una
    revaluación vigente y un primer cobro de USD 50; el segundo cobro de USD 50
    debe descargar la mitad restante del valor revaluado, sin prorratear otra
    vez el componente ya consumido por la primera aplicación.
    """
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura(
            ledger_type,
            f"REVAL-INV-{ledger_type}",
            "sales_invoice" if ledger_type == "AR" else "purchase_invoice",
            nominal="100",
            book="3500",
        )
        counterpart = _seed_fx_apertura(ledger_type, f"REVAL-PAY-{ledger_type}", "payment_entry", nominal="-100", book="3600")
        _seed_revaluacion(
            ledger_type,
            invoice["document_type"],
            invoice["document_id"],
            invoice["account_id"],
            debit=debito,
            credit=credito,
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            f"reval-first-{ledger_type}",
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            f"reval-second-{ledger_type}",
        )
        assert _montos_aplicados(invoice["document_id"]) == [Decimal(value) for value in esperado for _ in range(2)]
        assert _montos_aplicados(counterpart["document_id"]) == [Decimal("1800") for _ in range(4)]
        assert _proyeccion(invoice["document_id"]) == Decimal("0")
        assert _proyeccion(counterpart["document_id"]) == Decimal("0")


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
def test_no_revertir_revaluacion_con_aplicacion_dependiente(entorno_contable_aislado_o_postgresql, ledger_type):
    """Una aplicación activa impide revertir la revaluación que la valoró."""
    from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationError, ExchangeRevaluationService

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        invoice = _seed_fx_apertura(ledger_type, f"BLOCK-INV-{ledger_type}", document_type, nominal="100", book="3500")
        payment = _seed_fx_apertura(ledger_type, f"BLOCK-PAY-{ledger_type}", "payment_entry", nominal="-100", book="3600")
        _seed_revaluacion(
            ledger_type,
            document_type,
            invoice["document_id"],
            invoice["account_id"],
            debit="100" if ledger_type == "AR" else "0",
            credit="0" if ledger_type == "AR" else "100",
            at_date=OPENED,
        )
        settlement_id = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(payment["document_id"]).id),
            "50",
            f"block-{ledger_type}",
        )
        row = (
            database.session.execute(
                select(ExchangeRevaluationItem).where(ExchangeRevaluationItem.source_document_id == invoice["document_id"])
            )
            .scalars()
            .first()
        )
        run = database.session.get(ExchangeRevaluation, row.revaluation_id)
        original = database.session.get(GLEntry, row.journal_line_id)
        before = _proyeccion(invoice["document_id"])
        service = ExchangeRevaluationService()
        with pytest.raises(ExchangeRevaluationError, match="aplicaciones dependientes"):
            service.void(run_id=str(run.id), user_id=_actor_id(), reversal_date=date(2026, 5, 25), commit=False)
        assert run.status == "posted"
        assert not original.is_cancelled
        assert _proyeccion(invoice["document_id"]) == before
        cancel_open_item_settlement(settlement_id, actor_id=_actor_id(), reason="Corrección", cancellation_date=APPLIED)
        service._validate_revaluation_applications(run, date(2026, 5, 25))


def test_no_liquidar_partida_con_revaluacion_historica_revertida_y_dependencias(entorno_contable_aislado_o_postgresql):
    """Una reversión histórica inconsistente se detecta antes de liquidar."""
    from types import SimpleNamespace

    from cacao_accounting.contabilidad.arap_allocation import list_settlement_candidates
    from cacao_accounting.contabilidad.arap_settlement_service import _historical_book_value
    from cacao_accounting.contabilidad.exchange_revaluation_service import ExchangeRevaluationError
    from cacao_accounting.internal_control_service import ledger_cancellation_scope

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", "OLD-FX-INV", "sales_invoice", nominal="100", book="3500")
        payment = _seed_fx_apertura("AR", "OLD-FX-PAY", "payment_entry", nominal="-100", book="3600")
        _seed_revaluacion("AR", "sales_invoice", invoice["document_id"], invoice["account_id"], debit="100", credit="0")
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(payment["document_id"]).id),
            "50",
            "old-fx",
        )
        row = (
            database.session.execute(
                select(ExchangeRevaluationItem).where(ExchangeRevaluationItem.source_document_id == invoice["document_id"])
            )
            .scalars()
            .first()
        )
        run = database.session.get(ExchangeRevaluation, row.revaluation_id)
        original = database.session.get(GLEntry, row.journal_line_id)
        with ledger_cancellation_scope(("exchange_revaluation", str(run.id))):
            run.status = "voided"
            original.is_cancelled = True
            database.session.add(
                GLEntry(
                    company="cacao",
                    ledger_id=row.ledger_id,
                    account_id=invoice["account_id"],
                    posting_date=date(2026, 5, 25),
                    voucher_type="exchange_revaluation",
                    voucher_id=run.id,
                    debit=original.credit,
                    credit=original.debit,
                    is_reversal=True,
                    reversal_of=original.id,
                )
            )
            database.session.flush()
        candidates = list_settlement_candidates(
            company="cacao",
            party_type="customer",
            party_id=invoice["party_id"],
            application_currency="NIO",
            at_date=date(2026, 5, 26),
        )
        candidate = next(candidate for candidate in candidates if candidate.item.document_id == invoice["document_id"])
        with pytest.raises(ExchangeRevaluationError, match="aplicaciones dependientes"):
            _historical_book_value(
                SimpleNamespace(candidate=candidate, original_amount=Decimal("50")), database.session.get(Book, row.ledger_id)
            )


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
@pytest.mark.parametrize("periodo_posterior", [False, True])
def test_desaplicar_pago_revierte_fx_historico_por_libro(
    entorno_contable_aislado_o_postgresql, ledger_type, periodo_posterior
):
    """La desaplicación agrega la contrapartida exacta del FX de la factura elegida."""
    from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        PaymentUnapplicationError,
        unapply_payment_reference,
    )
    from cacao_accounting.database import PaymentReference
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        invoice = _seed_fx_apertura(ledger_type, f"UNFX-INV-{ledger_type}", document_type, nominal="100", book="3500")
        payment_info = _seed_fx_apertura(ledger_type, f"UNFX-PAY-{ledger_type}", "payment_entry", nominal="-100", book="3600")
        database.session.execute(
            update(PaymentEntry).where(PaymentEntry.id == payment_info["document_id"]).values(paid_amount=100)
        )
        database.session.expire_all()
        payment = database.session.get(PaymentEntry, payment_info["document_id"])
        document = database.session.get(SalesInvoice if ledger_type == "AR" else PurchaseInvoice, invoice["document_id"])
        reference = PaymentReference(
            payment_id=payment.id,
            reference_type=document_type,
            flow_source_type=document_type,
            reference_id=document.id,
            allocated_amount=Decimal("50"),
            payment_amount=Decimal("50"),
        )
        with payment_reconciliation_transition(payment):
            database.session.add(reference)
            database.session.flush()
            create_document_relation(
                source_type=document_type,
                source_id=document.id,
                source_item_id=None,
                target_type="payment_entry",
                target_id=payment.id,
                target_item_id=reference.id,
                qty=Decimal("1"),
                rate=Decimal("50"),
                amount=Decimal("50"),
            )
        post_payment_application_ar_ap(
            payment,
            document,
            document_amount=Decimal("50"),
            payment_amount=Decimal("50"),
            allocation_date=APPLIED,
            reference_type=document_type,
        )
        fx_before = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_id == payment.id,
                    GLEntry.reference_type == "realized_exchange",
                    GLEntry.is_reversal.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert fx_before
        for invalid_date in (date(2026, 5, 19), date(2026, 5, 21)):
            with pytest.raises(PaymentUnapplicationError):
                unapply_payment_reference(
                    str(reference.id),
                    company="cacao",
                    party_type=payment.party_type,
                    effective_date=invalid_date,
                    actor_id=_actor_id(),
                    reason="Aplicación equivocada",
                )
            assert _proyeccion(invoice["document_id"]) == Decimal("50")
            assert _proyeccion(payment_info["document_id"]) == Decimal("50")
        fecha_reversion = APPLIED
        if periodo_posterior:
            database.session.add(
                AccountingPeriod(
                    id="P2026-06",
                    entity="cacao",
                    fiscal_year_id="FY2026",
                    name="Junio 2026",
                    start=date(2026, 6, 1),
                    end=date(2026, 6, 30),
                    enabled=True,
                    is_closed=False,
                )
            )
            database.session.get(AccountingPeriod, "P2026-05").is_closed = True
            database.session.flush()
            fecha_reversion = date(2026, 6, 1)
        unapply_payment_reference(
            str(reference.id),
            company="cacao",
            party_type=payment.party_type,
            effective_date=fecha_reversion,
            actor_id=_actor_id(),
            reason="Aplicación equivocada",
        )
        fx_after = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.voucher_type == "payment_unapplication",
                    GLEntry.voucher_id == reference.id,
                    GLEntry.is_reversal.is_(True),
                )
            )
            .scalars()
            .all()
        )
        assert {row.reversal_of for row in fx_after} == {row.id for row in fx_before}
        for reversal in fx_after:
            original = next(row for row in fx_before if row.id == reversal.reversal_of)
            assert reversal.ledger_id == original.ledger_id
            assert reversal.debit == original.credit and reversal.credit == original.debit
            assert original.is_cancelled
        from cacao_accounting.cancellation_scope import effective_gl_scope

        visible_at_application = set(
            database.session.execute(
                select(GLEntry.id).where(GLEntry.id.in_([row.id for row in fx_before]), *effective_gl_scope(APPLIED))
            ).scalars()
        )
        if periodo_posterior:
            assert visible_at_application == {row.id for row in fx_before}
        else:
            assert not visible_at_application
        resultado = reconcile_arap_to_gl(
            company="cacao", party_type=payment.party_type, party_id=payment.party_id, as_of_date=fecha_reversion
        )
        assert resultado.is_balanced, resultado.message
        if periodo_posterior:
            historico = reconcile_arap_to_gl(
                company="cacao", party_type=payment.party_type, party_id=payment.party_id, as_of_date=APPLIED
            )
            assert historico.is_balanced, historico.message
        assert _proyeccion(invoice["document_id"]) == Decimal("100")
        assert _proyeccion(payment_info["document_id"]) == Decimal("100")


def test_desaplicacion_rechaza_fx_historico_sin_referencia(entorno_contable_aislado_o_postgresql):
    """No se crean reversas si el FX agregado no identifica la factura."""
    from cacao_accounting.contabilidad.arap_ledger_service import post_payment_application_ar_ap
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        PaymentUnapplicationError,
        unapply_payment_reference,
    )
    from cacao_accounting.database import DocumentRelation, PaymentReference
    from cacao_accounting.document_flow.service import create_document_relation
    from cacao_accounting.internal_control_service import payment_reconciliation_transition

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", "UNTRACEABLE-INV", "sales_invoice", nominal="100", book="3500")
        payment_info = _seed_fx_apertura("AR", "UNTRACEABLE-PAY", "payment_entry", nominal="-100", book="3600")
        database.session.execute(
            update(PaymentEntry).where(PaymentEntry.id == payment_info["document_id"]).values(paid_amount=100)
        )
        database.session.expire_all()
        payment = database.session.get(PaymentEntry, payment_info["document_id"])
        document = database.session.get(SalesInvoice, invoice["document_id"])
        reference = PaymentReference(
            payment_id=payment.id,
            reference_type="sales_invoice",
            flow_source_type="sales_invoice",
            reference_id=document.id,
            allocated_amount=Decimal("50"),
            payment_amount=Decimal("50"),
        )
        with payment_reconciliation_transition(payment):
            database.session.add(reference)
            database.session.flush()
            relation = create_document_relation(
                source_type="sales_invoice",
                source_id=document.id,
                source_item_id=None,
                target_type="payment_entry",
                target_id=payment.id,
                target_item_id=reference.id,
                qty=Decimal("1"),
                rate=Decimal("50"),
                amount=Decimal("50"),
            )
        post_payment_application_ar_ap(
            payment,
            document,
            document_amount=Decimal("50"),
            payment_amount=Decimal("50"),
            allocation_date=APPLIED,
            reference_type="sales_invoice",
        )
        # Representa un asiento histórico agregado sin identificador de factura.
        database.session.execute(
            update(GLEntry)
            .where(GLEntry.voucher_id == payment.id, GLEntry.reference_type == "realized_exchange")
            .values(reference_name=None)
        )
        database.session.expire_all()
        before = (_proyeccion(invoice["document_id"]), _proyeccion(payment_info["document_id"]))
        with pytest.raises(PaymentUnapplicationError, match="efecto cambiario"):
            unapply_payment_reference(
                str(reference.id),
                company="cacao",
                party_type="customer",
                effective_date=APPLIED,
                actor_id=_actor_id(),
                reason="Corrección",
            )
        assert (_proyeccion(invoice["document_id"]), _proyeccion(payment_info["document_id"])) == before
        assert database.session.get(DocumentRelation, relation.id).status == "active"
        assert not database.session.execute(
            select(ARAPLedgerEntry.id).where(
                ARAPLedgerEntry.voucher_type == "payment_unapplication", ARAPLedgerEntry.voucher_id == reference.id
            )
        ).first()


@pytest.mark.parametrize("ledger_type", ["AR", "AP"])
def test_desaplicar_conciliacion_uno_a_uno_revierte_fx_exacto(entorno_contable_aislado_o_postgresql, ledger_type):
    """Una conciliación 1:1 revierte su comprobante completo sin recalcular FX."""
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_PAIR_REFERENCE
    from cacao_accounting.contabilidad.payment_unapplication_service import prepare_payment_unapplication
    from cacao_accounting.database import ReconciliationItem

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        document_type = "sales_invoice" if ledger_type == "AR" else "purchase_invoice"
        invoice = _seed_fx_apertura(ledger_type, f"PAIRFX-INV-{ledger_type}", document_type, nominal="100", book="3500")
        payment = _seed_fx_apertura(ledger_type, f"PAIRFX-PAY-{ledger_type}", "payment_entry", nominal="-100", book="3600")
        original_id = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(payment["document_id"]).id),
            "100",
            f"pair-fx-{ledger_type}",
        )
        pair = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == original_id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
            )
        ).scalar_one()
        original_fx = (
            database.session.execute(
                select(GLEntry).where(GLEntry.reference_name == original_id, GLEntry.is_reversal.is_(False))
            )
            .scalars()
            .all()
        )
        assert original_fx
        request = prepare_payment_unapplication(
            str(pair.id),
            company="cacao",
            party_type=invoice["party_type"],
            effective_date=APPLIED,
            actor_id=_actor_id(),
            reason="Factura equivocada",
            source_module="sales" if ledger_type == "AR" else "purchases",
            kind="pair",
        )
        post_open_item_settlement(str(request.id), actor_id=_actor_id())
        reversals = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.reversal_of.in_([entry.id for entry in original_fx]), GLEntry.is_reversal.is_(True)
                )
            )
            .scalars()
            .all()
        )
        assert {row.reversal_of for row in reversals} == {row.id for row in original_fx}
        assert _proyeccion(invoice["document_id"]) == Decimal("100")
        assert _proyeccion(payment["document_id"]) == Decimal("100")


def test_desaplicar_parcial_con_fx_agrupado_falla_sin_mutar(entorno_contable_aislado_o_postgresql):
    """No se inventa la parte de FX de una conciliación histórica 1:N."""
    from cacao_accounting.contabilidad.arap_settlement_service import SETTLEMENT_PAIR_REFERENCE
    from cacao_accounting.contabilidad.payment_unapplication_service import (
        PaymentUnapplicationError,
        prepare_payment_unapplication,
    )
    from cacao_accounting.database import ReconciliationItem

    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice_a = _seed_fx_apertura("AR", "GROUPFX-A", "sales_invoice", nominal="50", book="1750")
        invoice_b = _seed_fx_apertura("AR", "GROUPFX-B", "sales_invoice", nominal="50", book="1750")
        payment = _seed_fx_apertura("AR", "GROUPFX-P", "payment_entry", nominal="-100", book="3600")
        actor = _actor_id()
        settlement, _created = prepare_open_item_settlement(
            company="cacao",
            party_type="customer",
            party_id=invoice_a["party_id"],
            application_currency="USD",
            at_date=APPLIED,
            period_id="P2026-05",
            application_key="group-fx-test",
            source_module="sales",
            actor_id=actor,
            selections=(
                SettlementSelection(str(_partida(invoice_a["document_id"]).id), Decimal("50")),
                SettlementSelection(str(_partida(invoice_b["document_id"]).id), Decimal("50")),
                SettlementSelection(str(_partida(payment["document_id"]).id), Decimal("100")),
            ),
        )
        post_open_item_settlement(str(settlement.id), actor_id=actor)
        pair = database.session.execute(
            select(ReconciliationItem).where(
                ReconciliationItem.reconciliation_id == settlement.id,
                ReconciliationItem.reference_type == SETTLEMENT_PAIR_REFERENCE,
                (ReconciliationItem.source_id == _partida(invoice_a["document_id"]).id)
                | (ReconciliationItem.target_id == _partida(invoice_a["document_id"]).id),
            )
        ).scalar_one()
        request = prepare_payment_unapplication(
            str(pair.id),
            company="cacao",
            party_type="customer",
            effective_date=APPLIED,
            actor_id=actor,
            reason="Factura equivocada",
            source_module="sales",
            kind="pair",
        )
        with pytest.raises(PaymentUnapplicationError, match="evidencia contable por factura"):
            post_open_item_settlement(str(request.id), actor_id=actor)
        assert _proyeccion(invoice_a["document_id"]) == Decimal("0")
        assert _proyeccion(invoice_b["document_id"]) == Decimal("0")
        assert _proyeccion(payment["document_id"]) == Decimal("0")
        assert _reconciliation_status(str(settlement.id)) == "reconciled"


@pytest.mark.parametrize(
    ("ledger_type", "debito", "credito"),
    [("AR", "100", "0"), ("AP", "0", "100")],
)
def test_revaluacion_posterior_a_aplicacion_parcial_usa_el_saldo_abierto_actual(
    entorno_contable_aislado_o_postgresql, ledger_type, debito, credito
):
    """Una revaluación del remanente se valora sobre su saldo abierto real (OPA-45).

    La apertura y la primera aplicación nacen del ledger de posting; no se
    siembra `account_id` artificialmente en `ARAPLedgerBookEntry`.
    """
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura(
            ledger_type,
            f"POST-REVAL-INV-{ledger_type}",
            "sales_invoice" if ledger_type == "AR" else "purchase_invoice",
            nominal="100",
            book="3500",
        )
        counterpart = _seed_fx_apertura(
            ledger_type,
            f"POST-REVAL-PAY-{ledger_type}",
            "payment_entry",
            nominal="-100",
            book="3600",
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            f"post-reval-first-{ledger_type}",
        )
        _seed_revaluacion(
            ledger_type,
            invoice["document_type"],
            invoice["document_id"],
            invoice["account_id"],
            debit=debito,
            credit=credito,
            at_date=date(2026, 5, 22),
            open_amount="50",
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            f"post-reval-second-{ledger_type}",
            at_date=date(2026, 5, 25),
        )
        assert _montos_aplicados(invoice["document_id"]) == [
            Decimal("-1750"),
            Decimal("-1750"),
            Decimal("-1850"),
            Decimal("-1850"),
        ]
        assert _montos_aplicados(counterpart["document_id"]) == [Decimal("1800")] * 4
        assert _proyeccion(invoice["document_id"]) == Decimal("0")
        assert _proyeccion(counterpart["document_id"]) == Decimal("0")


def test_liquidacion_total_revaluada_no_genera_comprobante_espurio(entorno_contable_aislado_o_postgresql):
    """Con valores de libro iguales y misma cuenta, la liquidación total no crea GL adicional."""
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", "NOSPURIOUS-INV", "sales_invoice", nominal="100", book="3500")
        counterpart = _seed_fx_apertura("AR", "NOSPURIOUS-PAY", "payment_entry", nominal="-100", book="3600")
        _seed_revaluacion(
            "AR", invoice["document_type"], invoice["document_id"], invoice["account_id"], debit="100", credit="0"
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            "nospurious-first",
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            "nospurious-second",
        )
        journals = database.session.execute(
            select(ComprobanteContable).where(ComprobanteContable.voucher_type == "advance_settlement")
        ).scalars()
        assert list(journals) == []
        resultado = reconcile_arap_to_gl(company="cacao", as_of_date=APPLIED)
        assert resultado.is_balanced, resultado.message


def test_reversion_restaura_el_pendiente_revaluado(entorno_contable_aislado_o_postgresql):
    """Revertir la segunda aplicación conserva la primera y restaura el valor descargado."""
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", "REVALREVERT-INV", "sales_invoice", nominal="100", book="3500")
        counterpart = _seed_fx_apertura("AR", "REVALREVERT-PAY", "payment_entry", nominal="-100", book="3600")
        _seed_revaluacion(
            "AR", invoice["document_type"], invoice["document_id"], invoice["account_id"], debit="100", credit="0"
        )
        _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            "revalrevert-first",
        )
        second_id = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "50",
            "revalrevert-second",
        )
        cancel_open_item_settlement(
            second_id,
            actor_id=_actor_id(),
            reason="Corrección de la segunda aplicación",
            cancellation_date=APPLIED,
        )
        assert _reversiones(invoice["document_id"]) == 1
        assert _reversiones(counterpart["document_id"]) == 1
        assert _montos_aplicados(invoice["document_id"]) == [Decimal("-1800") for _ in range(4)]
        assert _proyeccion(invoice["document_id"]) == Decimal("50")
        assert _proyeccion(counterpart["document_id"]) == Decimal("50")


@pytest.mark.parametrize("con_gl", [False, True])
def test_reversion_no_puede_preceder_a_la_conciliacion(entorno_contable_aislado_o_postgresql, con_gl):
    """Una fecha de reversión anterior a la conciliación se rechaza sin mutar evidencia."""
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", f"TEMPORAL-INV-{int(con_gl)}", "sales_invoice", nominal="100", book="100")
        counterpart = _seed_fx_apertura("AR", f"TEMPORAL-PAY-{int(con_gl)}", "payment_entry", nominal="-100", book="100")
        if con_gl:
            alt_account = Accounts(
                entity="cacao",
                code="1198",
                name="Cobrar alternas",
                classification="asset",
                account_type="receivable",
                currency="NIO",
                group=False,
                active=True,
                enabled=True,
            )
            database.session.add(alt_account)
            database.session.flush()
            payment_opening = database.session.execute(
                select(ARAPLedgerEntry).where(
                    ARAPLedgerEntry.document_type == "payment_entry",
                    ARAPLedgerEntry.document_id == counterpart["document_id"],
                    ARAPLedgerEntry.event_type == "opening",
                )
            ).scalar_one()
            payment_opening.account_id = str(alt_account.id)
            database.session.execute(
                update(ARAPLedgerBookEntry)
                .where(ARAPLedgerBookEntry.ledger_entry_id == payment_opening.id)
                .values(account_id=str(alt_account.id))
            )
            database.session.execute(
                update(GLEntry)
                .where(GLEntry.voucher_id == counterpart["document_id"])
                .values(account_id=str(alt_account.id), account_code=alt_account.code)
            )
            database.session.execute(
                update(ARAPOpenItem)
                .where(ARAPOpenItem.document_id == counterpart["document_id"])
                .values(account_id=str(alt_account.id))
            )
            database.session.flush()
        reconciliation_id = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "40",
            f"temporal-{int(con_gl)}",
        )
        database.session.add(
            AccountingPeriod(
                id="P2026-04",
                entity="cacao",
                fiscal_year_id="FY2026",
                name="Abril 2026",
                start=date(2026, 4, 1),
                end=date(2026, 4, 30),
                enabled=True,
                is_closed=False,
            )
        )
        database.session.flush()
        reversiones_antes = _reversiones(invoice["document_id"])
        with pytest.raises(OpenItemSettlementError, match="anterior"):
            cancel_open_item_settlement(
                reconciliation_id,
                actor_id=_actor_id(),
                reason="Reversión retroactiva inválida",
                cancellation_date=ANTERIOR,
            )
        assert _reconciliation_status(reconciliation_id) == "reconciled"
        assert _reversiones(invoice["document_id"]) == reversiones_antes
        assert _proyeccion(invoice["document_id"]) == Decimal("60")
        assert _proyeccion(counterpart["document_id"]) == Decimal("60")


def test_aprobacion_rechaza_reversion_anterior_sin_cambiar_evidencia(entorno_contable_aislado, monkeypatch):
    """La aprobación efectiva respeta la fecha de la conciliación y revierte su transacción al fallar."""
    from flask_login import login_user

    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.database import ApprovalMatrix, CacaoConfig, Reconciliation, UserCompanyAccess

    app = entorno_contable_aislado.app
    monkeypatch.setitem(app.config, "MODO_ESCRITORIO", False)
    with app.app_context():
        invoice = _seed_fx_apertura("AR", "APPROVAL-TIME-INV", "sales_invoice", nominal="100", book="100")
        payment = _seed_fx_apertura("AR", "APPROVAL-TIME-PAY", "payment_entry", nominal="-100", book="100")
        identifier = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(payment["document_id"]).id),
            "40",
            "approval-time",
        )
        actor = database.session.get(User, _actor_id())
        database.session.add_all(
            [
                CacaoConfig(key="approval_engine_enabled_cacao", value="true"),
                ApprovalMatrix(
                    company_id="cacao",
                    document_type="arap_settlement",
                    user_id=actor.id,
                    min_amount=Decimal("0"),
                    approval_level=1,
                    enabled=True,
                ),
            ]
        )
        if (
            database.session.execute(
                select(UserCompanyAccess.id).where(
                    UserCompanyAccess.user_id == actor.id, UserCompanyAccess.company_code == "cacao"
                )
            ).scalar_one_or_none()
            is None
        ):
            database.session.add(UserCompanyAccess(user_id=actor.id, company_code="cacao"))
        database.session.flush()
        settlement = database.session.get(Reconciliation, identifier)
        with app.test_request_context("/"):
            login_user(actor, force=True)
            approval = ApprovalEngine.request_cancellation(
                settlement, reason="Fecha inválida", cancellation_date=ANTERIOR, actor=actor
            )
            assert approval is not None
            database.session.commit()
            with pytest.raises(OpenItemSettlementError, match="anterior"):
                ApprovalEngine.approve(settlement, actor, request=approval)
            database.session.rollback()
            assert approval.status == "Pending Cancellation"
        assert _reconciliation_status(identifier) == "reconciled"
        assert _reversiones(invoice["document_id"]) == 0
        assert _proyeccion(invoice["document_id"]) == Decimal("60")
        assert _proyeccion(payment["document_id"]) == Decimal("60")


def test_anulacion_del_mismo_periodo_exige_la_fecha_original(entorno_contable_aislado_o_postgresql):
    """La anulación dentro del período de la conciliación conserva su regla histórica."""
    with entorno_contable_aislado_o_postgresql.app.app_context():
        _configurar_cuentas_cambiarias()
        invoice = _seed_fx_apertura("AR", "MISMOPERIODO-INV", "sales_invoice", nominal="100", book="100")
        counterpart = _seed_fx_apertura("AR", "MISMOPERIODO-PAY", "payment_entry", nominal="-100", book="100")
        reconciliation_id = _conciliar(
            invoice["party_type"],
            invoice["party_id"],
            str(_partida(invoice["document_id"]).id),
            str(_partida(counterpart["document_id"]).id),
            "40",
            "mismo-periodo",
        )
        with pytest.raises(OpenItemSettlementError, match="fecha original"):
            cancel_open_item_settlement(
                reconciliation_id,
                actor_id=_actor_id(),
                reason="Anulación con fecha distinta",
                cancellation_date=date(2026, 5, 21),
            )
        assert _reconciliation_status(reconciliation_id) == "reconciled"
