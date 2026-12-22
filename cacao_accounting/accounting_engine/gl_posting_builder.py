# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Convert accounting-engine proformas into persisted GL entries."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any, cast

from cacao_accounting.accounting_engine.common.context import CalculationContext, JournalEntryProforma
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_decimals
from cacao_accounting.contabilidad.posting import (
    GLEntryParams,
    PostingError,
    _add_entries,
    _create_gl_entry,
    _document_contexts,
    _lookup_exchange_rate,
)
from cacao_accounting.contabilidad.posting_service import (
    ROUNDING_REFERENCE,
    LedgerContext,
    create_book_currency_rounding_entry,
    resolve_rounding_account_id,
    rounding_difference_bound,
)
from cacao_accounting.database import (
    Accounts,
    BankAccount,
    GLEntry,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.numbers import quantize_exchange_rate, quantize_money


from cacao_accounting.i18n import _


def post_proforma_to_gl(
    *,
    document: Any,
    context: CalculationContext,
    proforma: JournalEntryProforma,
    ledger_code: str | None = None,
) -> list[GLEntry]:
    """Persist a balanced pro-forma as real `GLEntry` rows."""
    if not proforma.lines:
        return []
    if not proforma.is_balanced:
        raise PostingError(_("El asiento pro-forma no balancea y no puede contabilizarse."))  # type: ignore[misc]
    entries: list[GLEntry] = []
    for ledger_context in _document_contexts(document, ledger_code=ledger_code):  # type: ignore[misc]
        ledger_proforma = _proforma_for_ledger(document, context, proforma, ledger_context)
        persistence_context = _persistence_context(context, ledger_context)
        ledger_entries: list[GLEntry] = []
        for line in ledger_proforma.lines:
            entry = _gl_entry_from_line(document, context, persistence_context, ledger_proforma, line)
            if entry is None:
                continue
            ledger_entries.append(entry)
        ledger_entries.extend(_rounding_entries_if_needed(ledger_entries, ledger_proforma, context, persistence_context))
        entries.extend(ledger_entries)
    return _add_entries(entries)  # type: ignore[misc]


def _rounding_entries_if_needed(
    entries: list[GLEntry],
    proforma: JournalEntryProforma,
    context: CalculationContext,
    ledger_context: LedgerContext,
) -> list[GLEntry]:
    """Balance only residuals introduced by final destination-currency rounding."""
    debit = sum((Decimal(entry.debit or 0) for entry in entries), Decimal("0"))
    credit = sum((Decimal(entry.credit or 0) for entry in entries), Decimal("0"))
    difference = debit - credit
    if difference == 0:
        return []

    source_difference = sum((line.debit - line.credit for line in proforma.lines), Decimal("0"))
    try:
        source_difference_at_book_precision = quantize_money(
            source_difference,
            currency_decimals(ledger_context.company_currency),
        )
    except CurrencyPrecisionError as exc:
        raise PostingError(_("La moneda de destino requiere precisión decimal configurada.")) from exc
    if source_difference_at_book_precision != 0:
        raise PostingError(_("El asiento pro-forma no balancea antes de cuantizarlo."))  # type: ignore[misc]

    quantized_line_count = sum(1 for line in proforma.lines if line.debit or line.credit)
    if abs(difference) > rounding_difference_bound(ledger_context.company_currency, quantized_line_count):
        raise PostingError(_("La diferencia del asiento excede el residuo explicable por redondeo."))  # type: ignore[misc]

    rounding_account_id = context.references.custom_references.get("default_rounding_account_id")
    if not rounding_account_id:
        rounding_account_id = resolve_rounding_account_id(context.company_id)
    if not rounding_account_id:
        raise PostingError(_("Configure la cuenta de redondeo antes de contabilizar este documento."))  # type: ignore[misc]

    return [
        create_book_currency_rounding_entry(
            ledger_context,
            str(rounding_account_id),
            difference,
            remarks=_("Ajuste de redondeo"),
        )
    ]


def _persistence_context(context: CalculationContext, ledger_context: LedgerContext) -> LedgerContext:
    """Pick the persistence context for a foreign-currency ledger."""
    if ledger_context.company_currency != context.company_currency:
        return cast(LedgerContext, replace(ledger_context, document_base_currency=ledger_context.company_currency))
    return ledger_context


def _quantized_exchange_rate(rate: Decimal) -> Decimal:
    """Ajusta una tasa a la escala 9 de su columna como error de dominio."""
    try:
        return quantize_exchange_rate(rate)
    except ValueError as exc:
        raise PostingError(str(exc)) from exc


def _single_sided_book_amounts(line: Any, book_decimals: int) -> tuple[Decimal, Decimal]:
    """Resuelve una línea del proforma a un único lado en moneda del libro.

    Una línea con débito y crédito simultáneos se registra por su neto:
    prevalece el lado mayor por la diferencia (0,04 débito y 0,03 crédito deja
    0,01 débito). El neto se valora con la tasa de la línea porque
    ``amount_company_currency`` representa un solo lado. Si el importe se
    cuantiza a cero en la moneda del libro, la línea no tiene representación
    contable y se devuelve ``(0, 0)``.
    """
    source_debit = Decimal(line.debit or Decimal("0"))
    source_credit = Decimal(line.credit or Decimal("0"))
    book_amount = Decimal(line.amount_company_currency or 0)
    if source_debit > 0 and source_credit > 0:
        net = source_debit - source_credit
        book_net = quantize_money(abs(net) * Decimal(line.exchange_rate_used or Decimal("1")), book_decimals)
        if book_net == 0:
            return Decimal("0"), Decimal("0")
        return (book_net, Decimal("0")) if net > 0 else (Decimal("0"), book_net)
    if not book_amount:
        book_amount = source_debit or source_credit
    amount = quantize_money(book_amount, book_decimals)
    if amount == 0:
        return Decimal("0"), Decimal("0")
    return (amount, Decimal("0")) if source_debit else (Decimal("0"), amount)


def _gl_entry_from_line(
    document: Any,
    context: CalculationContext,
    persistence_context: LedgerContext,
    proforma: JournalEntryProforma,
    line: Any,
) -> GLEntry | None:
    """Build one GLEntry from a pro-forma line.

    Netea las líneas de dos lados y devuelve ``None`` cuando el importe del
    libro se cuantiza a cero: la línea no tiene representación en la moneda
    funcional y no debe persistirse.
    """
    account_id = str(line.account_id or "").strip()
    if not account_id:
        raise PostingError(_("Falta una cuenta contable requerida para contabilizar el asiento."))  # type: ignore[misc]
    if line.is_rounding_difference:
        _validate_rounding_account(account_id, context.company_id)
    source_currency = str(line.transaction_currency or context.currency)
    book_currency = str(persistence_context.company_currency or "")
    try:
        source_decimals = currency_decimals(source_currency)
        book_decimals = currency_decimals(book_currency)
    except CurrencyPrecisionError as exc:
        raise PostingError(_("La moneda del documento o del libro requiere precisión decimal configurada.")) from exc
    transaction_amount = quantize_money(Decimal(line.amount_transaction_currency), source_decimals)
    debit, credit = _single_sided_book_amounts(line, book_decimals)
    if debit == 0 and credit == 0:
        return None
    line_context = cast(
        LedgerContext,
        replace(persistence_context, transaction_currency=source_currency),
    )
    entry = _create_gl_entry(  # type: ignore[misc]
        context=line_context,
        params=GLEntryParams(
            account_id=account_id,
            debit=debit,
            credit=credit,
            debit_in_account_currency=transaction_amount if debit > 0 else None,
            credit_in_account_currency=transaction_amount if credit > 0 else None,
            exchange_rate=(
                _quantized_exchange_rate(Decimal(line.exchange_rate_used)) if line.exchange_rate_used else Decimal("1")
            ),
            party_type=context.party_type if line.party_id else None,
            party_id=line.party_id,
            bank_account_id=line.bank_account_id or _bank_account_id_for_line(document, account_id),
            cost_center_code=line.cost_center_id,
            project_code=line.project_id,
            entry_remarks=line.description or proforma.memo,
            is_internal_fx_difference=line.is_internal_fx_difference,
            reference_type=ROUNDING_REFERENCE if line.is_rounding_difference else line.reference_type,
        ),
    )
    return entry


def _validate_rounding_account(account_id: str, company: str) -> None:
    """Require the configured rounding account to be usable for its company."""
    account = database.session.get(Accounts, account_id)
    if account is None or account.entity != company:
        raise PostingError(_("La cuenta de redondeo debe pertenecer a la compañía del documento."))  # type: ignore[misc]
    if account.group or not account.active or not account.enabled:
        raise PostingError(_("La cuenta de redondeo configurada no es una cuenta contable utilizable."))  # type: ignore[misc]


def _bank_account_id_for_line(document: Any, account_id: str) -> str | None:
    """Return the bank dimension for a payment pro-forma line, when applicable."""
    if not isinstance(document, PaymentEntry):
        return None
    for bank_account_id in (document.bank_account_id, document.target_bank_account_id):
        if not bank_account_id:
            continue
        bank_account = database.session.get(BankAccount, bank_account_id)
        if bank_account and bank_account.gl_account_id == account_id:
            return bank_account.id
    return None


def _proforma_for_ledger(
    document: Any,
    context: CalculationContext,
    proforma: JournalEntryProforma,
    ledger_context: LedgerContext,
) -> JournalEntryProforma:
    """Recalculate a pro-forma when the book uses another currency."""
    ledger_currency = ledger_context.company_currency
    if not ledger_currency or ledger_currency == context.company_currency:
        return proforma
    from cacao_accounting.accounting_engine.orchestrator.event_orchestrator import BusinessEventOrchestrator

    ledger_calculation_context = _calculation_context_for_ledger(document, context, ledger_context)
    treasury_events = {
        "internal_transfer_confirmed",
        "bank_debit_note_confirmed",
        "bank_credit_note_confirmed",
    }
    if isinstance(document, PaymentEntry) and context.event_type in treasury_events:
        from cacao_accounting.accounting_engine.document_builders import build_calculation_context

        built_context = build_calculation_context(document, functional_currency=ledger_currency)
        if built_context is None:
            raise PostingError(_("No se pudo construir el contexto contable del documento."))  # type: ignore[misc]
        ledger_calculation_context = built_context
    elif (
        isinstance(document, (PurchaseInvoice, SalesInvoice))
        and not context.references.custom_references.get("account_lines")
        and context.items
        and any(item.item_type == "inventory" and item.item_category for item in context.items)
    ):
        from cacao_accounting.accounting_engine.document_builders import build_calculation_context

        built_context = build_calculation_context(document)
        if built_context is None:
            raise PostingError(_("No se pudo construir el contexto contable del documento."))  # type: ignore[misc]
        ledger_calculation_context = built_context
        ledger_calculation_context = cast(
            CalculationContext,
            replace(
                ledger_calculation_context,
                company_currency=ledger_currency,
                exchange_rate=ledger_context.exchange_rate or Decimal("1"),
                fiscal_exchange_rate=ledger_context.exchange_rate or Decimal("1"),
                references=replace(
                    ledger_calculation_context.references,
                    custom_references={
                        **ledger_calculation_context.references.custom_references,
                        "default_rounding_account_id": context.references.custom_references.get("default_rounding_account_id"),
                    },
                ),
            ),
        )
    results = BusinessEventOrchestrator().handle_event(ledger_calculation_context)
    calculation_errors = [message for result in results.values() for message in getattr(result, "errors", [])]
    if calculation_errors:
        raise PostingError(" ".join(calculation_errors))  # type: ignore[misc]
    result = results.get("proforma")
    if not isinstance(result, JournalEntryProforma) or not _is_balanced(result):
        debit = sum((line.debit for line in result.lines), Decimal("0")) if isinstance(result, JournalEntryProforma) else 0
        credit = sum((line.credit for line in result.lines), Decimal("0")) if isinstance(result, JournalEntryProforma) else 0
        raise PostingError(  # type: ignore[misc]
            _(
                "El asiento pro-forma no balancea en la moneda funcional del libro "
                "%(ledger_currency)s: débitos %(debit)s, créditos %(credit)s."
            )
            % {"ledger_currency": ledger_currency, "debit": debit, "credit": credit}
        )
    return result


def _is_balanced(proforma: JournalEntryProforma) -> bool:
    """Require exact balance in the pro-forma ledger currency."""
    debit = sum((line.debit for line in proforma.lines), Decimal("0"))
    credit = sum((line.credit for line in proforma.lines), Decimal("0"))
    return debit == credit


def _calculation_context_for_ledger(
    document: Any,
    context: CalculationContext,
    ledger_context: LedgerContext,
) -> CalculationContext:
    """Build the calculation context for one book's functional currency."""
    ledger_currency = ledger_context.company_currency or context.company_currency
    transaction_rate = ledger_context.exchange_rate or Decimal("1")
    references = context.references
    if isinstance(document, PaymentEntry):
        open_balance = _payment_open_balance_in_ledger(document, ledger_currency, ledger_context.ledger_id)
        document_total = sum((item.net_amount for item in context.items), Decimal("0"))
        document_rate = open_balance / document_total if open_balance > 0 and document_total > 0 else transaction_rate
        custom_references = {**references.custom_references, "settlement_exchange_rate": transaction_rate}
        references = replace(references, open_balance=open_balance, custom_references=custom_references)
        transaction_rate = document_rate
    return cast(
        CalculationContext,
        replace(
            context,
            company_currency=ledger_currency,
            exchange_rate=transaction_rate,
            fiscal_exchange_rate=transaction_rate,
            references=references,
        ),
    )


def _payment_open_balance_in_ledger(
    payment: PaymentEntry,
    ledger_currency: str,
    ledger_id: str | None = None,
) -> Decimal:
    """Value referenced invoice balances at their carrying value for a book."""
    from cacao_accounting.document_flow.payment import list_active_payment_references

    references = list_active_payment_references(payment)
    fallback_currency = str(payment.base_currency or payment.transaction_currency or ledger_currency)
    valued_balance = Decimal("0")
    has_carrying_value = False
    for reference in references:
        carrying = _reference_carrying_in_ledger(reference, ledger_currency, fallback_currency, ledger_id)
        if carrying is not None:
            has_carrying_value = True
            valued_balance += carrying
            continue
        valued_balance += _reference_balance_in_ledger(reference, ledger_currency, fallback_currency)
    if not has_carrying_value:
        transaction_amount = Decimal(str(payment.received_amount or payment.paid_amount or 0))
        payment_rate = _lookup_exchange_rate(
            str(payment.transaction_currency), ledger_currency, payment.posting_date
        )  # type: ignore[misc]
        return transaction_amount * payment_rate
    return valued_balance


_CREDIT_BALANCE_DOCUMENT_TYPES = frozenset({"purchase_credit_note", "purchase_return", "sales_credit_note", "sales_return"})


def _is_credit_balance_document(document_type: str | None) -> bool:
    """Indica si el documento deja un saldo a favor del tercero.

    ``PaymentReference.reference_type`` guarda el tipo fisico (por ejemplo
    ``purchase_invoice`` también para una nota de crédito); el subtipo lógico
    vive en el documento o en ``flow_source_type`` (#2709).
    """
    if not document_type:
        return False
    from cacao_accounting.document_flow.registry import normalize_doctype

    return normalize_doctype(str(document_type)) in _CREDIT_BALANCE_DOCUMENT_TYPES


def _reference_carrying_in_ledger(
    reference: PaymentReference,
    ledger_currency: str,
    fallback_currency: str,
    ledger_id: str | None,
) -> Decimal | None:
    """Valor en libros previo a la aplicacion de una referencia en un libro.

    Devuelve ``None`` cuando no hay entradas GL que soporten el saldo; en ese
    caso el llamante usa el respaldo analitico por tasa historica. Para notas de
    crédito y devoluciones el saldo de la cuenta de tercero es a favor y se
    expone como magnitud positiva, de modo que no se interprete como una
    diferencia cambiaria (#2709).
    """
    from cacao_accounting.accounting_engine.document_builders import (
        _document_carrying_value_in_ledger,
        _party_account_id,
    )

    del ledger_currency, fallback_currency
    if not ledger_id:
        return None
    reference_type = str(reference.reference_type or "")
    if (
        "invoice" not in reference_type
        and "credit_note" not in reference_type
        and "debit_note" not in reference_type
        and reference_type != "sales_return"
    ):
        return None
    model = PurchaseInvoice if reference_type.startswith("purchase_") else SalesInvoice
    invoice = database.session.get(model, reference.reference_id)
    if invoice is None:
        return None
    receivable = not reference_type.startswith("purchase_")
    party_account_id = _party_account_id(str(reference.party_id or ""), str(invoice.company), receivable=receivable)
    carrying = _document_carrying_value_in_ledger(
        company=str(invoice.company),
        document_type=reference_type,
        document_id=str(reference.reference_id or ""),
        exclude_payment_id=str(reference.payment_id or ""),
        party_account_id=party_account_id,
        ledger_id=str(ledger_id),
        receivable=receivable,
        include_revaluation_adjustments=True,
    )
    if carrying is None:
        return None
    logical_type = getattr(invoice, "document_type", None) or reference.flow_source_type or reference_type
    return abs(carrying) if _is_credit_balance_document(str(logical_type)) else carrying


def _reference_balance_in_ledger(
    reference: PaymentReference,
    ledger_currency: str,
    fallback_currency: str,
) -> Decimal:
    """Return one referenced invoice balance in the target book currency."""
    reference_type = str(reference.reference_type or "")
    if "invoice" not in reference_type and "credit_note" not in reference_type and "debit_note" not in reference_type:
        return Decimal("0")
    model = PurchaseInvoice if reference_type.startswith("purchase_") else SalesInvoice
    invoice = database.session.get(model, reference.reference_id)
    if invoice is None:
        return Decimal("0")
    balance = Decimal(str(reference.outstanding_amount or reference.total_amount or reference.allocated_amount or 0))
    transaction_currency = str(invoice.transaction_currency or invoice.base_currency or fallback_currency)
    rate = _lookup_exchange_rate(transaction_currency, ledger_currency, invoice.posting_date)  # type: ignore[misc]
    return balance * rate
