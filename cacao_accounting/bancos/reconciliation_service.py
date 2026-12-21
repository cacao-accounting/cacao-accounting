# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de conciliacion bancaria contra pagos y GL."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Sequence

from sqlalchemy import func, select
from flask_login import current_user

from cacao_accounting.database import (
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Book,
    Entity,
    GLEntry,
    PaymentEntry,
    PaymentExternalReference,
    Reconciliation,
    ReconciliationItem,
    database,
)
from cacao_accounting.control_review_service import register_review_executor
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.cancellation_scope import effective_gl_scope
from cacao_accounting.ledger_queries import primary_ledger_id
from cacao_accounting.numbers import coerce_decimal


from cacao_accounting.i18n import _

UNSUPPORTED_TARGET_TYPE_ERROR = "Tipo de destino no soportado para conciliacion bancaria."
BANK_TRANSACTION_NOT_FOUND_ERROR = "La transaccion bancaria no existe."


class BankReconciliationError(ValueError):
    """Error controlado de conciliacion bancaria."""


@dataclass(frozen=True)
class BankCandidate:
    """Candidato de conciliacion para una transaccion bancaria."""

    reference_type: str
    reference_id: str
    amount: Decimal
    posting_date: date
    reference_no: str | None
    score: int
    status: str
    document_no: str | None = None
    currency: str | None = None


@dataclass(frozen=True)
class PendingBankBookItem:
    """Partida del libro bancario aún no aplicada a una línea del extracto."""

    item_type: str
    reference: str
    posting_date: date | None
    amount: Decimal
    currency: str | None
    status: str


@dataclass(frozen=True)
class BankReconciliationMatch:
    """Linea solicitada para conciliar banco contra un documento destino."""

    bank_transaction_id: str
    target_type: str
    target_id: str
    allocated_amount: Decimal


@dataclass(frozen=True)
class BankReconciliationRequest:
    """Solicitud de conciliacion bancaria."""

    company: str
    reconciliation_date: date
    matches: list[BankReconciliationMatch]


def _decimal_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _bank_amount(transaction: BankTransaction) -> Decimal:
    deposit = _decimal_value(transaction.deposit)
    withdrawal = _decimal_value(transaction.withdrawal)
    if deposit > 0 and withdrawal > 0:
        raise BankReconciliationError(_("Una transacción bancaria no puede tener deposito y retiro simultaneos."))
    if deposit <= 0 and withdrawal <= 0:
        raise BankReconciliationError(_("La transacción bancaria requiere un monto positivo."))
    return deposit if deposit > 0 else withdrawal


def _bank_direction(transaction: BankTransaction) -> str | None:
    """Devuelve la dirección económica de una transacción bancaria."""
    if _decimal_value(transaction.deposit) > 0:
        if _decimal_value(transaction.withdrawal) > 0:
            raise BankReconciliationError(_("Una transacción bancaria no puede tener dos direcciones."))
        return "deposit"
    if _decimal_value(transaction.withdrawal) > 0:
        return "withdrawal"
    return None


def _payment_amount(payment: PaymentEntry, bank_account_id: str | None = None) -> Decimal:
    """Return the payment amount for the bank leg being reconciled."""
    if payment.payment_type in ("pay", "debit_note"):
        return _decimal_value(payment.paid_amount)
    if payment.payment_type == "internal_transfer" and bank_account_id:
        if payment.bank_account_id == bank_account_id:
            return _decimal_value(payment.paid_amount)
        if payment.target_bank_account_id == bank_account_id:
            return _decimal_value(payment.received_amount or payment.paid_amount)
    return _decimal_value(payment.received_amount or payment.paid_amount)


def _payment_base_amount(payment: PaymentEntry, bank_account_id: str | None = None) -> Decimal | None:
    """Return a functional-currency amount for the bank leg being reconciled."""
    if payment.payment_type in ("pay", "debit_note"):
        return payment.base_paid_amount
    if payment.payment_type == "internal_transfer" and bank_account_id == payment.bank_account_id:
        return payment.base_paid_amount
    return payment.base_received_amount


def _payment_direction(payment: PaymentEntry, transaction: BankTransaction) -> str | None:
    """Relaciona el tipo de pago con la dirección de la cuenta bancaria."""
    if payment.payment_type in ("pay", "debit_note"):
        return "withdrawal"
    if payment.payment_type in ("receive", "credit_note"):
        return "deposit"
    if payment.payment_type == "internal_transfer":
        if payment.bank_account_id == transaction.bank_account_id:
            return "withdrawal"
        if payment.target_bank_account_id == transaction.bank_account_id:
            return "deposit"
    return None


def _payment_belongs_to_bank(payment: PaymentEntry, bank_account_id: str) -> bool:
    """Return whether a payment touches the bank account being reconciled."""
    return bank_account_id in {payment.bank_account_id, payment.target_bank_account_id}


def _payment_leg_currency(payment: PaymentEntry, bank_account_id: str | None) -> str | None:
    """Moneda de la pierna bancaria que se concilia (#1317).

    En una transferencia interna la pierna destino se expresa en la moneda de
    la cuenta destino, no en la moneda origen del encabezado.
    """
    if payment.payment_type == "internal_transfer" and bank_account_id:
        account = database.session.get(BankAccount, bank_account_id)
        if account is not None and account.currency:
            return str(account.currency)
    return str(payment.currency) if payment.currency else None


def _gl_direction(entry: GLEntry) -> str | None:
    """Interpreta débito bancario como depósito y crédito como retiro."""
    if _decimal_value(entry.debit) > 0:
        return "deposit"
    if _decimal_value(entry.credit) > 0:
        return "withdrawal"
    return None


def _gl_amount(entry: GLEntry) -> Decimal:
    return _decimal_value(entry.debit or entry.credit)


def _lookup_exchange_rate(origin: str, destination: str, posting_date: date) -> Decimal | None:
    """Use the canonical resolver while keeping missing rates optional to candidate search."""
    from cacao_accounting.document_flow.currency_resolver import (
        CurrencyResolverError,
        MissingConversionRateError,
        resolve_conversion_rate,
    )

    try:
        return resolve_conversion_rate(origin, destination, posting_date)
    except MissingConversionRateError:
        return None
    except CurrencyResolverError as exc:
        raise BankReconciliationError(str(exc)) from exc


def _convert_gl_amount_to_bank_currency(entry: GLEntry, bank_currency: str, company_currency: str | None) -> Decimal:
    """Resolve a GL amount expressed in the bank transaction currency.

    When the GL entry currency differs from the bank currency, the amount is
    converted from the active book's currency using historical exchange rates.
    """
    book_currency = str(entry.company_currency or company_currency or "")
    entry_currency = str(entry.account_currency or book_currency)
    account_currency_amount = entry.debit_in_account_currency or entry.credit_in_account_currency
    company_amount = _gl_amount(entry)

    if entry_currency == bank_currency and account_currency_amount is not None:
        return _decimal_value(account_currency_amount)

    if bank_currency == book_currency:
        return company_amount

    if not book_currency:
        raise BankReconciliationError(_("La entrada GL no tiene moneda funcional para convertirla."))

    # ``debit``/``credit`` use the active book's currency. The entity's
    # functional currency can differ, so resolve from the persisted GL context.
    from cacao_accounting.document_flow.currency_resolver import (
        CurrencyResolverError,
        MissingConversionRateError,
        convert_currency_amount,
    )

    try:
        converted = convert_currency_amount(company_amount, book_currency, bank_currency, entry.posting_date)
    except MissingConversionRateError as exc:
        raise BankReconciliationError(
            _("No existe tipo de cambio para %(company_currency)s -> %(bank_currency)s en %(posting_date)s.")
            % {
                "company_currency": book_currency,
                "bank_currency": bank_currency,
                "posting_date": entry.posting_date,
            }
        ) from exc
    except CurrencyResolverError as exc:
        raise BankReconciliationError(str(exc)) from exc
    return quantize_currency_amount(converted, bank_currency)


def _bank_company(transaction: BankTransaction) -> str:
    bank_account = database.session.get(BankAccount, transaction.bank_account_id)
    if not bank_account:
        raise BankReconciliationError(_("La transacción bancaria no tiene cuenta bancaria valida."))
    return str(bank_account.company)


def _bank_gl_account_id(transaction: BankTransaction) -> str | None:
    bank_account = database.session.get(BankAccount, transaction.bank_account_id)
    return str(bank_account.gl_account_id) if bank_account and bank_account.gl_account_id else None


def _bank_currency(transaction: BankTransaction) -> str | None:
    """Return the currency configured for the bank account."""
    bank_account = database.session.get(BankAccount, transaction.bank_account_id)
    return str(bank_account.currency) if bank_account and bank_account.currency else None


def _company_currency(company: str) -> str | None:
    """Return the functional currency configured for a company."""
    entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
    return str(entity.currency) if entity and entity.currency else None


def _allocated_for_source(bank_transaction_id: str) -> Decimal:
    value = database.session.execute(
        select(func.coalesce(func.sum(func.coalesce(ReconciliationItem.allocated_amount, ReconciliationItem.amount)), 0))
        .filter_by(
            source_type="bank_transaction",
            source_id=bank_transaction_id,
        )
        .where(ReconciliationItem.status != "cancelled")
    ).scalar_one()
    return _decimal_value(value)


def bank_transaction_pending_amount(transaction: BankTransaction) -> Decimal:
    """Devuelve el saldo aún disponible de una transacción bancaria."""
    return max(_bank_amount(transaction) - _allocated_for_source(str(transaction.id)), Decimal("0"))


def _allocated_for_target(target_type: str, target_id: str, *, bank_account_id: str | None = None) -> Decimal:
    """Suma asignaciones activas del destino.

    Con ``bank_account_id`` se limita a la pierna bancaria indicada: un
    ``PaymentEntry`` de transferencia interna se concilia dos veces (salida
    en la cuenta origen y entrada en la destino) y cada pierna consume su
    propio importe sin descontar el pendiente de la otra.  Las partidas con
    contexto persistido se filtran por ``ReconciliationItem.bank_account_id``
    (válido aunque la transacción fuente ya no exista); las legacy sin
    contexto conservan el fallback por la transacción fuente.
    """
    query = (
        select(func.coalesce(func.sum(func.coalesce(ReconciliationItem.allocated_amount, ReconciliationItem.amount)), 0))
        .filter_by(
            target_type=target_type,
            target_id=target_id,
        )
        .where(ReconciliationItem.status != "cancelled")
    )
    if bank_account_id:
        query = query.outerjoin(
            BankTransaction,
            database.and_(
                BankTransaction.id == ReconciliationItem.source_id,
                ReconciliationItem.source_type == "bank_transaction",
            ),
        ).where(
            database.or_(
                ReconciliationItem.bank_account_id == bank_account_id,
                database.and_(
                    ReconciliationItem.bank_account_id.is_(None),
                    BankTransaction.bank_account_id == bank_account_id,
                ),
            )
        )
    return _decimal_value(database.session.execute(query).scalar_one())


def _allocation_context(transaction: BankTransaction, company: str, reconciliation_date: date) -> dict[str, Any]:
    """Resuelve el contexto contable que se persiste en cada asignacion.

    El contexto (compania, pierna bancaria, moneda, libro, direccion y tasa
    historica) hace que los saldos pendientes sigan siendo correctos aunque la
    transacción fuente desaparezca y permite rechazar mezclas de monedas sin
    depender de datos ajenos a la propia asignación.
    """
    currency = _bank_currency(transaction)
    ledger_id = primary_ledger_id(company)
    ledger = database.session.get(Book, ledger_id)
    ledger_currency = str(ledger.currency) if ledger and ledger.currency else _company_currency(company)
    exchange_rate: Decimal | None = None
    if currency and ledger_currency:
        if currency == ledger_currency:
            exchange_rate = Decimal("1")
        else:
            exchange_rate = _lookup_exchange_rate(ledger_currency, currency, reconciliation_date)
    return {
        "company": company,
        "bank_account_id": transaction.bank_account_id,
        "currency": currency,
        "ledger_id": ledger_id,
        "direction": _bank_direction(transaction),
        "exchange_rate": exchange_rate,
    }


def _validate_target_allocation_currency(
    target_type: str,
    target_id: str,
    transaction: BankTransaction,
) -> None:
    """Rechaza asignaciones históricas del destino en otra moneda bancaria.

    La moneda fiable de una asignación es la que la propia partida persiste;
    así la validación cubre también huérfanos cuya transacción fuente ya no
    existe.  Las partidas legacy sin contexto conservan el fallback por la
    transacción fuente y las irreconocibles se omiten (quedan diagnosticadas
    como partidas sin contexto).  La validación se limita a la pierna de la
    misma cuenta bancaria: en una transferencia interna cada pierna vive
    legítimamente en su propia moneda.
    """
    current_currency = _bank_currency(transaction)
    if not current_currency:
        return
    rows = database.session.execute(
        select(
            ReconciliationItem.currency,
            ReconciliationItem.source_id,
        )
        .outerjoin(
            BankTransaction,
            database.and_(
                BankTransaction.id == ReconciliationItem.source_id,
                ReconciliationItem.source_type == "bank_transaction",
            ),
        )
        .where(
            ReconciliationItem.target_type == target_type,
            ReconciliationItem.target_id == target_id,
            ReconciliationItem.status != "cancelled",
            database.or_(
                ReconciliationItem.bank_account_id == transaction.bank_account_id,
                database.and_(
                    ReconciliationItem.bank_account_id.is_(None),
                    BankTransaction.bank_account_id == transaction.bank_account_id,
                ),
            ),
        )
    ).all()
    for item_currency, source_id in rows:
        resolved = str(item_currency) if item_currency else None
        if not resolved:
            source = database.session.get(BankTransaction, source_id)
            resolved = _bank_currency(source) if source else None
        if resolved and resolved != current_currency:
            raise BankReconciliationError(
                _(
                    "El destino ya tiene asignaciones en otra moneda bancaria; "
                    "convierta o revierta la asignación anterior antes de continuar."
                )
            )


def _target_amount(target_type: str, target_id: str, transaction: BankTransaction | None = None) -> Decimal:
    """Return a target amount expressed in the bank transaction currency."""
    bank_currency = _bank_currency(transaction) if transaction else None
    company = _bank_company(transaction) if transaction else None
    company_currency = _company_currency(company) if company else None
    if target_type == "payment_entry":
        bank_account_id = transaction.bank_account_id if transaction else None
        return _target_payment_amount(target_id, bank_currency, company_currency, bank_account_id)
    if target_type == "gl_entry":
        return _target_gl_amount(target_id, bank_currency, company_currency)
    raise BankReconciliationError(UNSUPPORTED_TARGET_TYPE_ERROR)


def _target_payment_amount(
    target_id: str,
    bank_currency: str | None,
    company_currency: str | None,
    bank_account_id: str | None = None,
) -> Decimal:
    """Resolve a payment amount in the bank transaction currency."""
    payment = database.session.get(PaymentEntry, target_id)
    if not payment:
        raise BankReconciliationError(_("La entrada de pago a conciliar no existe."))
    if getattr(payment, "docstatus", 0) != 1:
        raise BankReconciliationError(_("La entrada de pago debe estar aprobada para conciliarse."))
    payment_currency = _payment_leg_currency(payment, bank_account_id) or company_currency
    if not bank_currency or payment_currency == bank_currency:
        return _payment_amount(payment, bank_account_id)
    if bank_currency != company_currency:
        raise BankReconciliationError(_("La moneda del pago no coincide con la cuenta bancaria."))
    base_amount = _payment_base_amount(payment, bank_account_id)
    if base_amount is None:
        # Pierna receptora de una transferencia interna: ``base_received_amount``
        # se limpia al crearse y el importe de la pierna ya esta expresado en la
        # moneda del banco destino (igual a la funcional en este punto).
        return _payment_amount(payment, bank_account_id)
    return _decimal_value(base_amount)


def _target_gl_amount(target_id: str, bank_currency: str | None, company_currency: str | None) -> Decimal:
    """Resolve a GL amount in the bank transaction currency.

    When the GL entry currency differs from the bank currency, the entry amount
    is converted using historical exchange rates instead of discarding it.
    """
    entry = database.session.get(GLEntry, target_id)
    if not entry:
        raise BankReconciliationError(_("La entrada GL a conciliar no existe."))
    _validate_gl_entry_eligibility(entry)
    if bank_currency:
        return _convert_gl_amount_to_bank_currency(entry, bank_currency, company_currency)
    return _gl_amount(entry)


def _validate_gl_entry_eligibility(entry: GLEntry) -> None:
    """Require an active entry from the primary ledger for bank matching."""
    if not getattr(entry, "is_reversal", False) and getattr(entry, "is_cancelled", False):
        raise BankReconciliationError(_("La entrada GL está cancelada o es una reversa."))
    effective_entry_id = database.session.execute(
        select(GLEntry.id).where(GLEntry.id == entry.id, *effective_gl_scope())
    ).scalar_one_or_none()
    if effective_entry_id is None:
        raise BankReconciliationError(_("La entrada GL está cancelada o es una reversa."))
    if hasattr(entry, "ledger_id"):
        primary_id = primary_ledger_id(str(entry.company))
        if primary_id and entry.ledger_id != primary_id:
            raise BankReconciliationError(_("La entrada GL no pertenece al libro primario."))


def _target_company(target_type: str, target_id: str) -> str:
    match target_type:
        case "payment_entry":
            payment = database.session.get(PaymentEntry, target_id)
            if not payment:
                raise BankReconciliationError(_("La entrada de pago a conciliar no existe."))
            if getattr(payment, "docstatus", 0) != 1:
                raise BankReconciliationError(_("La entrada de pago debe estar aprobada para conciliarse."))
            return str(payment.company)
        case "gl_entry":
            entry = database.session.get(GLEntry, target_id)
            if not entry:
                raise BankReconciliationError(_("La entrada GL a conciliar no existe."))
            return str(entry.company)
        case _:
            raise BankReconciliationError(UNSUPPORTED_TARGET_TYPE_ERROR)


def _candidate_score(
    *,
    bank_transaction: BankTransaction,
    amount: Decimal,
    posting_date: date,
    reference_no: str | None,
    amount_tolerance: Decimal = Decimal("0"),
) -> int:
    """Puntúa un candidato: monto dentro de tolerancia (+60), fecha exacta (+25) y referencia (+15)."""
    score = 0
    if abs(amount - _bank_amount(bank_transaction)) <= amount_tolerance:
        score += 60
    if posting_date == bank_transaction.posting_date:
        score += 25
    if reference_no and bank_transaction.reference_number and reference_no == bank_transaction.reference_number:
        score += 15
    return score


def _append_candidate(
    candidates: list[BankCandidate],
    *,
    reference_type: str,
    reference_id: str,
    amount: Decimal,
    posting_date: date,
    reference_no: str | None,
    document_no: str | None,
    currency: str | None,
    bank_transaction: BankTransaction,
    pending: Decimal,
    bank_pending: Decimal,
    amount_tolerance: Decimal = Decimal("0"),
) -> None:
    """Agrega un candidato con el score y estado derivados."""
    bank_amount = _bank_amount(bank_transaction)
    allocated_amount = min(amount, pending, bank_pending)
    within_tolerance = abs(amount - bank_amount) <= amount_tolerance
    candidates.append(
        BankCandidate(
            reference_type=reference_type,
            reference_id=reference_id,
            amount=allocated_amount,
            posting_date=posting_date,
            reference_no=reference_no,
            score=_candidate_score(
                bank_transaction=bank_transaction,
                amount=amount,
                posting_date=posting_date,
                reference_no=reference_no,
                amount_tolerance=amount_tolerance,
            ),
            status=(
                "exact" if (pending == amount and bank_pending >= min(amount, bank_amount) and within_tolerance) else "partial"
            ),
            document_no=document_no,
            currency=currency,
        )
    )


def _resolve_rule_tolerances(transaction: BankTransaction, company: str) -> tuple[int, Decimal]:
    """Resuelve las tolerancias desde las reglas activas aplicables.

    Cuando ``find_bank_reconciliation_candidates`` se invoca sin
    tolerancias explícitas (p. ej. desde el panel de conciliación o las
    sugerencias), se consultan las reglas activas para la cuenta y
    compañía de la transacción.  Se toma la ventana de días y la
    tolerancia de monto más amplias entre las reglas cuyo alcance
    (cuenta específica o toda la compañía) aplica; sin reglas aplicables
    se conservan los valores históricos (7 días, monto exacto).
    """
    rows = database.session.execute(
        select(BankMatchingRule.days_tolerance, BankMatchingRule.amount_tolerance).where(
            BankMatchingRule.company == company,
            BankMatchingRule.is_active.is_(True),
            database.or_(
                BankMatchingRule.bank_account_id == transaction.bank_account_id,
                BankMatchingRule.bank_account_id.is_(None),
            ),
        )
    ).all()
    days: int | None = None
    amount_tolerance = Decimal("0")
    for rule_days, rule_amount in rows:
        try:
            rule_day_value = int(rule_days) if rule_days is not None else 7
            if rule_day_value < 0:
                raise ValueError("negative days tolerance")
            tolerance = coerce_decimal(
                rule_amount if rule_amount is not None else 0,
                "tolerancia de monto",
                non_negative=True,
                max_fractional_digits=8,
            )
        except (TypeError, ValueError) as exc:
            raise BankReconciliationError(_("La regla de matching contiene tolerancias inválidas.")) from exc
        days = rule_day_value if days is None else max(days, rule_day_value)
        amount_tolerance = max(amount_tolerance, tolerance)
    if days is None:
        days = 7
    return days, amount_tolerance


# Límites de representación (#1688), alineados con Integer y Numeric(24, 8).
_MAX_DAYS_TOLERANCE = 3660
_MAX_AMOUNT_TOLERANCE = Decimal("9999999999999999.99999999")


def _candidate_tolerances(
    transaction: BankTransaction, company: str, days_tolerance: int | None, amount_tolerance: Decimal | None
) -> tuple[int, Decimal]:
    """Resuelve las tolerancias explícitas o las reglas activas de matching."""
    if days_tolerance is None or amount_tolerance is None:
        resolved_days, resolved_amount = _resolve_rule_tolerances(transaction, company)
        days_tolerance = resolved_days if days_tolerance is None else days_tolerance
        amount_tolerance = resolved_amount if amount_tolerance is None else amount_tolerance
    try:
        days = int(days_tolerance)
        if days < 0:
            raise ValueError("negative days tolerance")
        # #1688: acotar a rangos representables para no desbordar Integer ni
        # `timedelta`/`date` al construir la ventana de candidatos.
        if days > _MAX_DAYS_TOLERANCE:
            raise ValueError("days tolerance out of range")
        amount = coerce_decimal(
            amount_tolerance,
            "tolerancia de monto",
            non_negative=True,
            max_fractional_digits=8,
        )
        if amount > _MAX_AMOUNT_TOLERANCE:
            raise ValueError("amount tolerance out of range")
    except (TypeError, ValueError) as exc:
        raise BankReconciliationError(_("La regla de matching contiene tolerancias inválidas.")) from exc
    return days, amount


def _candidate_payment_amount(
    payment: PaymentEntry, transaction: BankTransaction, bank_currency: str | None, company_currency: str | None
) -> Decimal | None:
    """Convierte el importe del pago a la moneda del banco cuando es necesario."""
    payment_currency = _payment_leg_currency(payment, transaction.bank_account_id) or company_currency
    if bank_currency and payment_currency != bank_currency and bank_currency != company_currency:
        return None
    if not bank_currency or payment_currency == bank_currency:
        return _payment_amount(payment, transaction.bank_account_id)
    base_amount = _payment_base_amount(payment, transaction.bank_account_id)
    if base_amount is None:
        return _payment_amount(payment, transaction.bank_account_id)
    return _decimal_value(base_amount)


def _latest_external_references(payments: Sequence[PaymentEntry]) -> dict[str, str]:
    """Return the latest append-only external reference for each payment."""
    if not payments:
        return {}
    rows = database.session.execute(
        select(PaymentExternalReference.payment_id, PaymentExternalReference.external_reference)
        .where(PaymentExternalReference.payment_id.in_([payment.id for payment in payments]))
        .order_by(PaymentExternalReference.payment_id, PaymentExternalReference.version)
    ).all()
    return {str(payment_id): str(external_reference) for payment_id, external_reference in rows}


def _payment_reconciliation_candidates(
    transaction: BankTransaction,
    company: str,
    date_from: date,
    date_to: date,
    bank_currency: str | None,
    company_currency: str | None,
    amount_tolerance: Decimal,
) -> list[BankCandidate]:
    """Genera candidatos de entradas de pago compatibles con la transacción."""
    payments_query = (
        select(PaymentEntry)
        .filter_by(company=company)
        .where(PaymentEntry.posting_date >= date_from)
        .where(PaymentEntry.posting_date <= date_to)
        .where(PaymentEntry.docstatus == 1)
    )
    if database.session.get_bind().dialect.name != "sqlite":
        payments_query = payments_query.with_for_update()
    payments = database.session.execute(payments_query).scalars().all()
    external_references = _latest_external_references(payments)
    candidates: list[BankCandidate] = []
    bank_pending = bank_transaction_pending_amount(transaction)
    for payment in payments:
        if not _payment_belongs_to_bank(payment, transaction.bank_account_id):
            continue
        if _payment_direction(payment, transaction) != _bank_direction(transaction):
            continue
        payment_amount = _candidate_payment_amount(payment, transaction, bank_currency, company_currency)
        if payment_amount is None:
            continue
        pending = payment_amount - _allocated_for_target(
            "payment_entry", payment.id, bank_account_id=transaction.bank_account_id
        )
        if pending <= 0:
            continue
        _append_candidate(
            candidates,
            reference_type="payment_entry",
            reference_id=payment.id,
            amount=payment_amount,
            posting_date=payment.posting_date,
            reference_no=external_references.get(str(payment.id)) or payment.reference_no,
            document_no=payment.document_no,
            currency=bank_currency or company_currency,
            bank_transaction=transaction,
            pending=pending,
            bank_pending=bank_pending,
            amount_tolerance=amount_tolerance,
        )
    return candidates


def _bank_gl_entries(transaction: BankTransaction, company: str, date_from: date, date_to: date) -> Sequence[GLEntry]:
    """Carga las entradas GL de la cuenta bancaria para la ventana de fechas."""
    bank_gl_account_id = _bank_gl_account_id(transaction)
    if not bank_gl_account_id:
        return []
    gl_entries_query = select(GLEntry).filter_by(company=company, account_id=bank_gl_account_id)
    gl_entries_query = gl_entries_query.where(*effective_gl_scope(date_to))
    ledger_id = primary_ledger_id(company)
    if ledger_id:
        gl_entries_query = gl_entries_query.where(GLEntry.ledger_id == ledger_id)
    gl_entries_query = gl_entries_query.where(GLEntry.posting_date >= date_from).where(GLEntry.posting_date <= date_to)
    if database.session.get_bind().dialect.name != "sqlite":
        gl_entries_query = gl_entries_query.with_for_update()
    return database.session.execute(gl_entries_query).scalars().all()


def _gl_reconciliation_candidates(
    transaction: BankTransaction,
    company: str,
    date_from: date,
    date_to: date,
    bank_currency: str | None,
    company_currency: str | None,
    amount_tolerance: Decimal,
) -> list[BankCandidate]:
    """Genera candidatos GL compatibles con la transacción bancaria."""
    candidates: list[BankCandidate] = []
    bank_pending = bank_transaction_pending_amount(transaction)
    for entry in _bank_gl_entries(transaction, company, date_from, date_to):
        if _is_active_payment_gl_mirror(entry, transaction.bank_account_id):
            continue
        if entry.bank_account_id and entry.bank_account_id != transaction.bank_account_id:
            continue
        if _gl_direction(entry) != _bank_direction(transaction):
            continue
        try:
            entry_amount = (
                _convert_gl_amount_to_bank_currency(entry, bank_currency, company_currency)
                if bank_currency
                else _gl_amount(entry)
            )
        except BankReconciliationError:
            continue
        pending = entry_amount - _allocated_for_target("gl_entry", entry.id)
        if pending <= 0:
            continue
        _append_candidate(
            candidates,
            reference_type="gl_entry",
            reference_id=entry.id,
            amount=entry_amount,
            posting_date=entry.posting_date,
            reference_no=entry.document_no,
            document_no=entry.document_no,
            currency=bank_currency or company_currency,
            bank_transaction=transaction,
            pending=pending,
            bank_pending=bank_pending,
            amount_tolerance=amount_tolerance,
        )
    return candidates


def pending_bank_book_items(
    company: str,
    *,
    as_of_date: date | None = None,
    bank_account_id: str | None = None,
) -> list[PendingBankBookItem]:
    """Lista pagos y partidas GL del banco con importe aún no conciliado."""
    accounts_query = select(BankAccount).where(BankAccount.company == company)
    if bank_account_id:
        accounts_query = accounts_query.where(BankAccount.id == bank_account_id)
    accounts = database.session.execute(accounts_query.order_by(BankAccount.account_name)).scalars().all()
    pair_usage: Counter[tuple[str, str]] = Counter(
        (str(account.gl_account_id), str(account.currency or "")) for account in accounts if account.gl_account_id
    )
    ledger_id = primary_ledger_id(company)
    items: list[PendingBankBookItem] = []
    for account in accounts:
        items.extend(_pending_payment_items(account, company, as_of_date))
        items.extend(_pending_gl_items(account, company, as_of_date, pair_usage, ledger_id))
    return sorted(items, key=lambda item: (item.posting_date or date.min, item.reference, item.item_type))


def _pending_payment_items(account: BankAccount, company: str, as_of_date: date | None) -> list[PendingBankBookItem]:
    """Partidas pendientes de pagos posteados sobre la cuenta."""
    query = select(PaymentEntry).where(
        PaymentEntry.company == company,
        PaymentEntry.docstatus == 1,
        database.or_(
            PaymentEntry.bank_account_id == account.id,
            PaymentEntry.target_bank_account_id == account.id,
        ),
    )
    if as_of_date is not None:
        query = query.where(PaymentEntry.posting_date <= as_of_date)
    items: list[PendingBankBookItem] = []
    for payment in database.session.execute(query.order_by(PaymentEntry.posting_date)).scalars():
        amount = _payment_amount(payment, account.id)
        pending = amount - _allocated_for_target("payment_entry", payment.id, bank_account_id=account.id)
        if pending <= 0:
            continue
        items.append(
            PendingBankBookItem(
                item_type="payment_entry",
                reference=str(payment.document_no or payment.id),
                posting_date=payment.posting_date,
                amount=pending,
                currency=_payment_leg_currency(payment, account.id) or account.currency,
                status=str(payment.payment_type or "posted"),
            )
        )
    return items


def _pending_gl_items(
    account: BankAccount,
    company: str,
    as_of_date: date | None,
    pair_usage: Counter[tuple[str, str]],
    ledger_id: str | None,
) -> list[PendingBankBookItem]:
    """Partidas GL del banco sin espejo de pago y con importe no conciliado."""
    if not account.gl_account_id:
        return []
    query = select(GLEntry).where(GLEntry.company == company, GLEntry.account_id == account.gl_account_id)
    query = query.where(*effective_gl_scope(as_of_date))
    if ledger_id:
        query = query.where(GLEntry.ledger_id == ledger_id)
    if as_of_date is not None:
        query = query.where(GLEntry.posting_date <= as_of_date)
    items: list[PendingBankBookItem] = []
    for entry in database.session.execute(query.order_by(GLEntry.posting_date)).scalars():
        if _is_active_payment_gl_mirror(entry, account.id):
            continue
        if entry.bank_account_id and entry.bank_account_id != account.id:
            continue
        if not entry.bank_account_id and pair_usage[(str(account.gl_account_id), str(account.currency or ""))] != 1:
            continue
        amount = _gl_amount(entry)
        pending = amount - _allocated_for_target("gl_entry", entry.id)
        if pending <= 0:
            continue
        items.append(
            PendingBankBookItem(
                item_type="gl_entry",
                reference=str(entry.document_no or entry.voucher_id or entry.id),
                posting_date=entry.posting_date,
                amount=pending,
                currency=entry.account_currency or account.currency,
                status="pending",
            )
        )
    return items


def find_bank_reconciliation_candidates(
    bank_transaction_id: str,
    *,
    lock: bool = False,
    days_tolerance: int | None = None,
    amount_tolerance: Decimal | None = None,
) -> list[BankCandidate]:
    """Busca pagos y GL bancario candidatos para una transaccion bancaria.

    Los parámetros ``days_tolerance`` y ``amount_tolerance`` amplían
    respectivamente la ventana de fechas y el rango de montos aceptables.
    Sin valores explícitos se resuelven desde las reglas de matching
    activas aplicables a la cuenta/compañía, de modo que las tolerancias
    configuradas afectan realmente al motor de candidatos y al scoring.
    """
    transaction = database.session.get(BankTransaction, bank_transaction_id, with_for_update=lock)
    if not transaction:
        raise BankReconciliationError(BANK_TRANSACTION_NOT_FOUND_ERROR)
    company = _bank_company(transaction)
    amount = _bank_amount(transaction)
    if amount <= 0:
        raise BankReconciliationError(_("La transacción bancaria no tiene monto conciliable."))

    days_tolerance, amount_tolerance = _candidate_tolerances(transaction, company, days_tolerance, amount_tolerance)

    date_from = transaction.posting_date - timedelta(days=max(0, days_tolerance))
    date_to = transaction.posting_date + timedelta(days=max(0, days_tolerance))
    bank_currency = _bank_currency(transaction)
    company_currency = _company_currency(company)
    candidates = _payment_reconciliation_candidates(
        transaction, company, date_from, date_to, bank_currency, company_currency, amount_tolerance
    )
    candidates.extend(
        _gl_reconciliation_candidates(
            transaction, company, date_from, date_to, bank_currency, company_currency, amount_tolerance
        )
    )
    return sorted(candidates, key=lambda candidate: candidate.score, reverse=True)


def _update_reconciled_transactions(source_totals: dict[str, Decimal], matches: list[Any]) -> None:
    """Mark bank transactions as reconciled and populate payment_entry_id."""
    from cacao_accounting.internal_control_service import bank_reconciliation_transition

    for bank_transaction_id in source_totals:
        bank_transaction = database.session.get(BankTransaction, bank_transaction_id, with_for_update=True)
        if bank_transaction is not None:
            with bank_reconciliation_transition(bank_transaction):
                if _allocated_for_source(bank_transaction_id) >= _bank_amount(bank_transaction):
                    bank_transaction.is_reconciled = True
                _populate_payment_entry_id(bank_transaction, bank_transaction_id, matches)
                database.session.flush()


def _populate_payment_entry_id(bank_transaction: BankTransaction | None, bank_transaction_id: str, matches: list[Any]) -> None:
    """Set payment_entry_id when a bank transaction is reconciled against a payment."""
    if bank_transaction is None or bank_transaction.payment_entry_id:
        return
    for match in matches:
        if match.bank_transaction_id == bank_transaction_id and match.target_type == "payment_entry":
            bank_transaction.payment_entry_id = match.target_id
            break


def _log_reconciliation_events(request: BankReconciliationRequest, reconciliation: Any) -> None:
    """Registra en AuditTrail cada movimiento conciliado por el flujo manual."""
    from cacao_accounting.audit_trail_service import log_task_event

    for match in request.matches:
        transaction = database.session.get(BankTransaction, match.bank_transaction_id)
        if transaction is None:
            continue
        total = _bank_amount(transaction)
        fully_reconciled = total > 0 and _allocated_for_source(str(transaction.id)) >= total
        action = "reconciled" if fully_reconciled else "partially_reconciled"
        comment = _(
            "Conciliación bancaria aplicada contra %(target_type)s %(target_id)s "
            "por %(amount)s (conciliación %(reconciliation_id)s)."
        ) % {
            "target_type": match.target_type,
            "target_id": match.target_id,
            "amount": match.allocated_amount,
            "reconciliation_id": reconciliation.id,
        }
        log_task_event(transaction, action, comment)


def reconcile_bank_items(
    request: BankReconciliationRequest,
    *,
    actor_id: str | None = None,
    differences: list | None = None,
    audit_event: bool = True,
) -> Any:
    """Crea una conciliacion bancaria parcial o total."""
    if not request.matches:
        raise BankReconciliationError(_("La conciliación bancaria requiere al menos una linea."))

    from cacao_accounting.document_identifiers import IdentifierConfigurationError, validate_accounting_period

    try:
        validate_accounting_period(request.company, request.reconciliation_date)
    except IdentifierConfigurationError as exc:
        raise BankReconciliationError(str(exc)) from exc

    _lock_request_transactions(request)
    from cacao_accounting.control_review_service import require_review

    actor_id = actor_id or getattr(current_user, "id", None)

    payload = {
        "date": request.reconciliation_date.isoformat(),
        "matches": [
            {
                "bank_transaction_id": match.bank_transaction_id,
                "target_type": match.target_type,
                "target_id": match.target_id,
                "allocated_amount": str(match.allocated_amount),
            }
            for match in request.matches
        ],
        "differences": [[identifier, str(amount)] for identifier, amount in differences or []],
    }
    try:
        pending = require_review(
            "bank_reconciliation",
            min(match.bank_transaction_id for match in request.matches),
            request.company,
            actor_id,
            payload,
        )
    except ValueError as exc:
        raise BankReconciliationError(str(exc)) from exc
    if pending is not None:
        return pending
    if existing := _matching_reconciliation_replay(request):
        return existing

    reconciliation = Reconciliation(
        company=request.company,
        recon_date=request.reconciliation_date,
        recon_type="bank",
        created_by=actor_id,
    )
    database.session.add(reconciliation)
    database.session.flush()

    source_totals: dict[str, Decimal] = {}
    target_totals: dict[tuple[str, str, str | None], Decimal] = {}
    existing_source_allocations: dict[str, Decimal] = {}
    existing_target_allocations: dict[tuple[str, str, str | None], Decimal] = {}
    for match in request.matches:
        _add_reconciliation_match(
            request,
            reconciliation,
            match,
            source_totals,
            target_totals,
            existing_source_allocations,
            existing_target_allocations,
        )

    database.session.flush()
    _update_reconciled_transactions(source_totals, request.matches)
    if audit_event:
        _log_reconciliation_events(request, reconciliation)

    return reconciliation


def _lock_request_transactions(request: BankReconciliationRequest) -> None:
    """Lock sources in deterministic order before testing an idempotent replay."""
    for transaction_id in sorted({match.bank_transaction_id for match in request.matches}):
        transaction = database.session.get(BankTransaction, transaction_id, with_for_update=True)
        if transaction is None:
            raise BankReconciliationError(BANK_TRANSACTION_NOT_FOUND_ERROR)
        if _bank_company(transaction) != request.company:
            raise BankReconciliationError(_("La transacción bancaria pertenece a otra compañía."))


def _matching_reconciliation_replay(request: BankReconciliationRequest) -> Reconciliation | None:
    """Return a prior reconciliation only when the complete economic request matches."""
    requested = Counter(
        (match.bank_transaction_id, match.target_type, match.target_id, _decimal_value(match.allocated_amount))
        for match in request.matches
    )
    candidates = database.session.execute(
        select(Reconciliation)
        .where(
            Reconciliation.company == request.company,
            Reconciliation.recon_date == request.reconciliation_date,
            Reconciliation.recon_type == "bank",
        )
        .order_by(Reconciliation.created.desc())
    ).scalars()
    for reconciliation in candidates:
        persisted = Counter(
            (item.source_id, item.target_type, item.target_id, _decimal_value(item.allocated_amount or item.amount))
            for item in database.session.execute(
                select(ReconciliationItem).where(ReconciliationItem.reconciliation_id == reconciliation.id)
            ).scalars()
            if item.source_type == "bank_transaction" and item.status != "cancelled"
        )
        if persisted == requested:
            return reconciliation
    return None


def _add_reconciliation_match(
    request, reconciliation, match, source_totals, target_totals, existing_source_allocations, existing_target_allocations
) -> None:
    """Valida y persiste una línea de conciliación bancaria."""
    transaction = _validate_reconciliation_match(match=match, company=request.company)
    target_leg = transaction.bank_account_id if match.target_type == "payment_entry" else None
    target_key = (match.target_type, match.target_id, target_leg)
    source_pending, target_pending = _reconciliation_pending_amounts(
        transaction=transaction,
        target_type=match.target_type,
        target_id=match.target_id,
        source_totals=source_totals,
        target_totals=target_totals,
        existing_source_allocations=existing_source_allocations,
        existing_target_allocations=existing_target_allocations,
    )
    if match.allocated_amount > source_pending:
        raise BankReconciliationError(_("El monto excede el saldo bancario pendiente de conciliar."))
    if match.allocated_amount > target_pending:
        raise BankReconciliationError(_("El monto excede el saldo pendiente del documento destino."))
    status = "reconciled" if match.allocated_amount == source_pending == target_pending else "partial"
    context = _allocation_context(transaction, request.company, request.reconciliation_date)
    database.session.add(
        ReconciliationItem(
            reconciliation_id=reconciliation.id,
            reference_type="bank_transaction",
            reference_id=transaction.id,
            amount=match.allocated_amount,
            allocated_amount=match.allocated_amount,
            reconciliation_date=request.reconciliation_date,
            status=status,
            source_type="bank_transaction",
            source_id=transaction.id,
            target_type=match.target_type,
            target_id=match.target_id,
            **context,
        )
    )
    source_totals[transaction.id] = source_totals.get(transaction.id, Decimal("0")) + match.allocated_amount
    target_totals[target_key] = target_totals.get(target_key, Decimal("0")) + match.allocated_amount


def _validate_gl_reconciliation_match(match: BankReconciliationMatch, transaction: BankTransaction) -> None:
    """Validate a GL entry against the reconciled bank account."""
    entry = database.session.get(GLEntry, match.target_id)
    if entry and _is_active_payment_gl_mirror(entry, transaction.bank_account_id):
        raise BankReconciliationError(_("La conciliación de un pago debe vincularse con su documento de pago."))
    bank_gl_account_id = _bank_gl_account_id(transaction)
    if not entry or not bank_gl_account_id or entry.account_id != bank_gl_account_id:
        raise BankReconciliationError(_("La entrada GL no pertenece a la cuenta bancaria conciliada."))
    if entry.bank_account_id and entry.bank_account_id != transaction.bank_account_id:
        raise BankReconciliationError(_("La entrada GL pertenece a otra cuenta bancaria."))
    _validate_gl_entry_eligibility(entry)
    if _gl_direction(entry) != _bank_direction(transaction):
        raise BankReconciliationError(_("La entrada GL no coincide con la dirección bancaria."))


def _is_active_payment_gl_mirror(entry: GLEntry, bank_account_id: str) -> bool:
    """Identify a posted payment's GL representation for its own bank leg."""
    voucher_type = str(entry.voucher_type or "").replace("_", "").lower()
    if voucher_type != "paymententry":
        return False
    payment = database.session.get(PaymentEntry, entry.voucher_id)
    return bool(
        payment
        and payment.company == entry.company
        and payment.docstatus == 1
        and _payment_belongs_to_bank(payment, bank_account_id)
    )


def _validate_payment_reconciliation_match(match: BankReconciliationMatch, transaction: BankTransaction) -> None:
    """Validate a payment entry against the reconciled bank account."""
    payment = database.session.get(PaymentEntry, match.target_id)
    if not payment or not _payment_belongs_to_bank(payment, transaction.bank_account_id):
        raise BankReconciliationError(_("El pago no pertenece a la cuenta bancaria conciliada."))
    if _payment_direction(payment, transaction) != _bank_direction(transaction):
        raise BankReconciliationError(_("El tipo de pago no coincide con la dirección bancaria."))


def _validate_reconciliation_match(*, match: BankReconciliationMatch, company: str) -> BankTransaction:
    """Valida una linea de conciliacion y devuelve la transaccion bancaria."""
    if match.allocated_amount <= 0:
        raise BankReconciliationError(_("El monto conciliado debe ser mayor que cero."))
    # CAS-02: FOR UPDATE para prevenir duplicación concurrente
    transaction = database.session.get(BankTransaction, match.bank_transaction_id, with_for_update=True)
    if not transaction:
        raise BankReconciliationError(BANK_TRANSACTION_NOT_FOUND_ERROR)
    if _bank_company(transaction) != company:
        raise BankReconciliationError(_("La transacción bancaria pertenece a otra compañía."))
    _lock_reconciliation_target(match.target_type, match.target_id)
    if _target_company(match.target_type, match.target_id) != company:
        raise BankReconciliationError(_("El documento destino pertenece a otra compañía."))
    if match.target_type == "gl_entry":
        _validate_gl_reconciliation_match(match, transaction)
    elif match.target_type == "payment_entry":
        _validate_payment_reconciliation_match(match, transaction)
    return transaction


def _lock_reconciliation_target(target_type: str, target_id: str) -> None:
    """Bloquea el documento destino antes de leer su saldo conciliable."""
    model = {"payment_entry": PaymentEntry, "gl_entry": GLEntry}.get(target_type)
    if model is None:
        raise BankReconciliationError(UNSUPPORTED_TARGET_TYPE_ERROR)
    target = database.session.get(model, target_id, with_for_update=True)
    if target is None:
        raise BankReconciliationError(_("El documento destino no existe."))


def _reconciliation_pending_amounts(
    *,
    transaction: BankTransaction,
    target_type: str,
    target_id: str,
    source_totals: dict[str, Decimal],
    target_totals: dict[tuple[str, str, str | None], Decimal],
    existing_source_allocations: dict[str, Decimal],
    existing_target_allocations: dict[tuple[str, str, str | None], Decimal],
) -> tuple[Decimal, Decimal]:
    """Calcula saldos pendientes source/target considerando asignaciones previas."""
    target_leg = transaction.bank_account_id if target_type == "payment_entry" else None
    target_key = (target_type, target_id, target_leg)
    _validate_target_allocation_currency(target_type, target_id, transaction)
    leg_account_id = transaction.bank_account_id if target_type == "payment_entry" else None
    existing_source_allocations.setdefault(transaction.id, _allocated_for_source(transaction.id))
    existing_target_allocations.setdefault(
        target_key, _allocated_for_target(target_type, target_id, bank_account_id=leg_account_id)
    )
    source_pending = (
        _bank_amount(transaction)
        - existing_source_allocations[transaction.id]
        - source_totals.get(transaction.id, Decimal("0"))
    )
    target_pending = (
        _target_amount(target_type, target_id, transaction)
        - existing_target_allocations[target_key]
        - target_totals.get(target_key, Decimal("0"))
    )
    return source_pending, target_pending


def execute_bank_reconciliation_review(req: Any, user: Any) -> Any:
    """Ejecuta una revision aprobada de conciliacion bancaria."""
    from cacao_accounting.bancos.services import _post_bank_difference_adjustment

    payload = req.review_payload
    matches = [
        BankReconciliationMatch(**{**item, "allocated_amount": Decimal(item["allocated_amount"])})
        for item in payload["matches"]
    ]
    result = reconcile_bank_items(
        BankReconciliationRequest(req.company_id, date.fromisoformat(payload["date"]), matches),
        actor_id=str(user.id),
        differences=payload.get("differences", []),
    )
    for transaction_id, amount in payload.get("differences", []):
        transaction = database.session.get(BankTransaction, transaction_id, with_for_update=True)
        if transaction is None:
            raise ValueError(_("La transacción bancaria no existe."))
        _post_bank_difference_adjustment(result.id, transaction, Decimal(amount), user_id=str(user.id))
    return result


register_review_executor("bank_reconciliation", execute_bank_reconciliation_review)
