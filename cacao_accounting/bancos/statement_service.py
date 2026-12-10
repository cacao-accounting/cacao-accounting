# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de importacion de extractos y reglas de matching bancario."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.audit_trail_service import log_task_event

from cacao_accounting.bancos.reconciliation_service import (
    BankCandidate,
    BankReconciliationMatch,
    BankReconciliationRequest,
    _bank_amount,
    find_bank_reconciliation_candidates,
    reconcile_bank_items,
)
from cacao_accounting.database import (
    Accounts,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Book,
    ComprobanteContable,
    ComprobanteContableDetalle,
    CompanyDefaultAccount,
    Entity,
    Reconciliation,
    ReconciliationItem,
    database,
)


from cacao_accounting.i18n import _


class BankStatementError(ValueError):
    """Error controlado de extractos bancarios."""


@dataclass(frozen=True)
class BankMatchingRun:
    """Resultado de ejecucion de una regla de matching."""

    rule_id: str
    candidates_by_transaction: dict[str, list[BankCandidate]]


@dataclass(frozen=True)
class BankAutoReconciliationResult:
    """Resultado auditable de una conciliacion automatica de una transaccion bancaria."""

    bank_transaction_id: str
    reconciled: bool
    rule_id: str | None
    candidate_reference_type: str | None
    candidate_reference_id: str | None
    allocated_amount: Decimal | None
    reason: str | None
    reconciliation_id: str | None = None
    approval_request_id: str | None = None


def _rule_reference_matches(rule: BankMatchingRule, reference_number: str | None) -> bool:
    """Indica si la referencia de la transacción satisface el filtro de la regla.

    La comparación es literal e insensible a mayúsculas en todos los motores,
    de modo que el filtro manual y el automático aplican el mismo contrato.
    """
    if not rule.reference_contains:
        return True
    return str(rule.reference_contains).casefold() in str(reference_number or "").casefold()


def _find_auto_reconcile_rules(
    bank_account_id: str, company: str, reference_number: str | None = None
) -> list[BankMatchingRule]:
    """Devuelve las reglas activas de matching con auto-reconciliacion para una cuenta.

    Una regla aplica cuando su alcance es la cuenta específica (``bank_account_id``)
    o toda la compañía (``bank_account_id IS NULL``).  Se priorizan las
    específicas sobre las globales ordenando por ``priority``.  Si la regla
    configura ``reference_contains``, solo participa cuando la referencia de la
    transacción contiene ese texto (#1509), igual que en el matching manual.
    """
    query = select(BankMatchingRule).where(
        BankMatchingRule.company == company,
        BankMatchingRule.is_active.is_(True),
        BankMatchingRule.auto_reconcile.is_(True),
        database.or_(
            BankMatchingRule.bank_account_id == bank_account_id,
            BankMatchingRule.bank_account_id.is_(None),
        ),
    )
    if database.session.get_bind().dialect.name != "sqlite":
        # Lectura actual bajo el lock de alcance: una regla confirmada mientras
        # la conciliación esperaba no puede quedar oculta por el snapshot.
        query = query.with_for_update()
    rules = database.session.execute(query.order_by(BankMatchingRule.priority)).scalars().all()
    return [rule for rule in rules if _rule_reference_matches(rule, reference_number)]


def _accumulate_exact_candidate(
    seen: dict[tuple[str, str], tuple[BankCandidate, BankMatchingRule]],
    candidate: BankCandidate,
    rule: BankMatchingRule,
) -> bool:
    """Acumula un candidato exacto por destino y rechaza importes dispares.

    El importe de un candidato se deriva del saldo pendiente del destino y del
    importe bancario, no de la tolerancia de la regla. Por eso dos evaluaciones
    del mismo destino sobre la misma transacción no deberían discrepir; el
    rechazo protege la conciliación si el estado cambia entre evaluaciones.
    """
    key = (candidate.reference_type, candidate.reference_id)
    existing = seen.get(key)
    if existing is None:
        seen[key] = (candidate, rule)
        return True
    if existing[0].amount != candidate.amount:
        return False
    if candidate.score > existing[0].score:
        seen[key] = (candidate, rule)
    return True


def auto_reconcile_bank_transaction(bank_transaction_id: str, *, actor_id: str | None = None) -> BankAutoReconciliationResult:
    """Intenta conciliar automaticamente una transaccion contra un unico candidato exacto.

    Busca las reglas de matching activas con ``auto_reconcile`` habilitado para la
    cuenta y compañía de la transacción.  Si la regla define ``reference_contains``,
    también exige que la referencia de la transacción contenga ese texto (#1509).
    Si una regla produce un único candidato con estado ``exact`` (importe dentro
    de la tolerancia y saldo total pendiente del destino), aplica la conciliación
    y devuelve el resultado auditable.

    No se concilia cuando hay más de un candidato exacto (ambigüedad) o cuando
    ninguna regla produce candidatos; en esos casos la conciliación queda a cargo
    manual.
    """
    transaction = database.session.get(BankTransaction, bank_transaction_id)
    if not transaction:
        raise BankStatementError(_("La transacción bancaria no existe."))
    if transaction.is_reconciled:
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=None,
            candidate_reference_type=None,
            candidate_reference_id=None,
            allocated_amount=None,
            reason="already_reconciled",
        )
    bank_account = database.session.get(BankAccount, transaction.bank_account_id)
    if not bank_account:
        raise BankStatementError(_("La cuenta bancaria no existe."))
    company = str(bank_account.company)
    bank_account_id = str(transaction.bank_account_id)

    # Las reglas y los candidatos deben evaluarse bajo el mismo lock que las
    # altas de reglas; de lo contrario una regla confirmada durante la espera
    # puede cambiar el conjunto después de la búsqueda inicial.
    from cacao_accounting.default_scope import lock_default_scopes

    lock_default_scopes("bank_auto_reconcile", [(company, None), (company, bank_account_id)])
    transaction = database.session.get(BankTransaction, bank_transaction_id, with_for_update=True, populate_existing=True)
    if transaction is None:
        raise BankStatementError(_("La transacción bancaria no existe."))
    if transaction.is_reconciled:
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=None,
            candidate_reference_type=None,
            candidate_reference_id=None,
            allocated_amount=None,
            reason="already_reconciled",
        )

    rules = _find_auto_reconcile_rules(bank_account_id, company, transaction.reference_number)
    if not rules:
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=None,
            candidate_reference_type=None,
            candidate_reference_id=None,
            allocated_amount=None,
            reason="no_active_rule",
        )

    seen_candidates: dict[tuple[str, str], tuple[BankCandidate, BankMatchingRule]] = {}
    for rule in rules:
        candidates = find_bank_reconciliation_candidates(
            bank_transaction_id,
            days_tolerance=rule.days_tolerance,
            amount_tolerance=rule.amount_tolerance,
        )
        exact_candidates = [candidate for candidate in candidates if candidate.status == "exact"]
        if len(exact_candidates) == 1:
            # #1644: el mismo destino con importes dispares no es inequívoco.
            if not _accumulate_exact_candidate(seen_candidates, exact_candidates[0], rule):
                return BankAutoReconciliationResult(
                    bank_transaction_id=bank_transaction_id,
                    reconciled=False,
                    rule_id=None,
                    candidate_reference_type=None,
                    candidate_reference_id=None,
                    allocated_amount=None,
                    reason="ambiguous",
                )
        elif len(exact_candidates) > 1:
            return BankAutoReconciliationResult(
                bank_transaction_id=bank_transaction_id,
                reconciled=False,
                rule_id=rule.id,
                candidate_reference_type=None,
                candidate_reference_id=None,
                allocated_amount=None,
                reason="ambiguous",
            )

    if not seen_candidates:
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=None,
            candidate_reference_type=None,
            candidate_reference_id=None,
            allocated_amount=None,
            reason="no_unique_exact_match",
        )

    # #1721: reglas distintas pueden aportar candidatos exactos diferentes.
    # El contrato exige no conciliar mientras exista más de un candidato exacto
    # distinto, aunque cada regla individualmente solo devuelva uno.
    if len(seen_candidates) > 1:
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=None,
            candidate_reference_type=None,
            candidate_reference_id=None,
            allocated_amount=None,
            reason="ambiguous",
        )

    candidate, best_rule = next(iter(seen_candidates.values()))
    return _apply_auto_reconciliation(
        transaction=transaction,
        bank_transaction_id=bank_transaction_id,
        company=company,
        candidate=candidate,
        best_rule=best_rule,
        actor_id=actor_id,
    )


def _apply_auto_reconciliation(
    *,
    transaction: BankTransaction,
    bank_transaction_id: str,
    company: str,
    candidate: BankCandidate,
    best_rule: BankMatchingRule | None,
    actor_id: str | None = None,
) -> BankAutoReconciliationResult:
    """Aplica la conciliación o reporta la revisión pendiente sin marcarla."""
    transaction_amount = _bank_amount(transaction)
    allocated = min(transaction_amount, candidate.amount)
    reconciliation = reconcile_bank_items(
        BankReconciliationRequest(
            company=company,
            reconciliation_date=transaction.posting_date,
            matches=[
                BankReconciliationMatch(
                    bank_transaction_id=bank_transaction_id,
                    target_type=candidate.reference_type,
                    target_id=candidate.reference_id,
                    allocated_amount=allocated,
                )
            ],
        ),
        actor_id=actor_id,
        audit_event=False,
    )
    from cacao_accounting.database import ApprovalRequest

    rule_name = best_rule.name if best_rule else ""
    rule_id = best_rule.id if best_rule else None
    if isinstance(reconciliation, ApprovalRequest):
        # #1503: la revisión independiente devuelve la solicitud pendiente y
        # todavía no aplica partidas ni marca la transacción como conciliada.
        log_task_event(
            transaction,
            "pending_approval",
            _("Conciliación automática pendiente de aprobación por la regla de matching '{0}' contra {1} {2} por {3}.").format(
                rule_name,
                candidate.reference_type,
                candidate.reference_id,
                allocated,
            ),
        )
        return BankAutoReconciliationResult(
            bank_transaction_id=bank_transaction_id,
            reconciled=False,
            rule_id=rule_id,
            candidate_reference_type=candidate.reference_type,
            candidate_reference_id=candidate.reference_id,
            allocated_amount=allocated,
            reason="pending_approval",
            approval_request_id=str(reconciliation.id),
        )
    fully_reconciled = allocated >= transaction_amount
    event_action = "reconciled" if fully_reconciled else "partially_reconciled"
    event_prefix = _("Conciliación automática aplicada") if fully_reconciled else _("Conciliación automática parcial aplicada")
    log_task_event(
        transaction,
        event_action,
        _("{0} por la regla de matching '{1}' contra {2} {3} por {4} (conciliación {5}).").format(
            event_prefix,
            rule_name,
            candidate.reference_type,
            candidate.reference_id,
            allocated,
            reconciliation.id,
        ),
    )
    return BankAutoReconciliationResult(
        bank_transaction_id=bank_transaction_id,
        reconciled=fully_reconciled,
        rule_id=rule_id,
        candidate_reference_type=candidate.reference_type,
        candidate_reference_id=candidate.reference_id,
        allocated_amount=allocated,
        reason=None if fully_reconciled else "partial_match",
        reconciliation_id=reconciliation.id,
    )


def apply_bank_matching_rule(rule_id: str, bank_account_id: str, date_range: tuple[date, date]) -> BankMatchingRun:
    """Ejecuta una regla y devuelve candidatos por transaccion.

    El filtro de referencia es literal e insensible a mayúsculas, el mismo que
    aplica la auto conciliación, para que ambos modos coincidan en todos los
    motores de base de datos (#1509).
    """
    rule = database.session.get(BankMatchingRule, rule_id)
    if not rule or not rule.is_active:
        raise BankStatementError(_("La regla de matching no existe o esta inactiva."))
    # #1261: una regla ligada a una cuenta no puede ejecutarse sobre otra;
    # las reglas con bank_account_id NULL aplican a toda la compañía.
    if rule.bank_account_id and str(rule.bank_account_id) != str(bank_account_id):
        raise BankStatementError(_("La regla de matching está configurada para otra cuenta bancaria."))
    account = database.session.get(BankAccount, bank_account_id)
    if account is None:
        raise BankStatementError(_("La cuenta bancaria indicada no existe."))
    if account.company != rule.company:
        raise BankStatementError(_("La cuenta bancaria no pertenece a la compañía de la regla."))
    query = (
        select(BankTransaction)
        .filter_by(bank_account_id=bank_account_id, is_reconciled=False)
        .where(BankTransaction.posting_date >= date_range[0])
        .where(BankTransaction.posting_date <= date_range[1])
    )
    result: dict[str, list[BankCandidate]] = {}
    for transaction in database.session.execute(query).scalars().all():
        if not _rule_reference_matches(rule, transaction.reference_number):
            continue
        result[transaction.id] = find_bank_reconciliation_candidates(
            transaction.id,
            days_tolerance=rule.days_tolerance,
            amount_tolerance=rule.amount_tolerance,
        )
    return BankMatchingRun(rule_id=rule_id, candidates_by_transaction=result)


def _load_bank_reconciliation(reconciliation_id: str) -> Reconciliation:
    """Load the reconciliation required by a bank difference journal."""
    reconciliation = database.session.get(Reconciliation, reconciliation_id)
    if not reconciliation:
        raise BankStatementError(_("La conciliación no existe."))
    return reconciliation


def _resolve_difference_account(reconciliation: Reconciliation, account_id: str | None) -> Accounts:
    """Resolve the configured or explicitly supplied difference account."""
    defaults = database.session.execute(
        select(CompanyDefaultAccount).filter_by(company=reconciliation.company)
    ).scalar_one_or_none()
    difference_account_id = account_id or (defaults.bank_difference_account_id if defaults else None)
    if not difference_account_id:
        raise BankStatementError(_("Falta cuenta de diferencia bancaria configurada."))
    difference_account = database.session.get(Accounts, difference_account_id)
    if not difference_account or difference_account.entity != reconciliation.company:
        raise BankStatementError(_("La cuenta de diferencia bancaria no pertenece a la compañía."))
    return difference_account


def _find_reconciliation_bank_item(reconciliation: Reconciliation, transaction_id: str | None) -> ReconciliationItem:
    """Find the single bank transaction item represented by a reconciliation."""
    item_query = select(ReconciliationItem).filter_by(
        reconciliation_id=reconciliation.id,
        source_type="bank_transaction",
    )
    if transaction_id:
        item_query = item_query.where(ReconciliationItem.source_id == transaction_id)
    reconciliation_items = database.session.execute(item_query.limit(2)).scalars().all()
    if len(reconciliation_items) != 1:
        raise BankStatementError(_("La conciliación no identifica una transacción bancaria unica."))
    return reconciliation_items[0]


def _resolve_reconciliation_bank_account(reconciliation_item: ReconciliationItem) -> BankAccount:
    """Resolve the bank account and ensure it has a GL account."""
    transaction = database.session.get(BankTransaction, reconciliation_item.source_id)
    bank_account = database.session.get(BankAccount, transaction.bank_account_id) if transaction else None
    if not bank_account or not bank_account.gl_account_id:
        raise BankStatementError(_("No se encontro cuenta bancaria GL para balancear el ajuste."))
    return bank_account


def _validate_difference_accounts(
    reconciliation: Reconciliation, difference_account: Accounts, bank_account: BankAccount
) -> Accounts:
    """Load and validate the bank GL account against the reconciliation company."""
    del difference_account
    bank_gl_account = database.session.get(Accounts, bank_account.gl_account_id)
    if not bank_gl_account or bank_gl_account.entity != reconciliation.company:
        raise BankStatementError(_("La cuenta bancaria GL no pertenece a la compañía."))
    return bank_gl_account


def _resolve_bank_difference_currency(reconciliation: Reconciliation, bank_account: BankAccount) -> tuple[Entity | None, str]:
    """Resolve the transaction currency and company entity for the adjustment."""
    entity = database.session.execute(select(Entity).where(Entity.code == reconciliation.company)).scalars().first()
    transaction_currency = bank_account.currency or (entity.currency if entity else None)
    if not transaction_currency:
        raise BankStatementError(_("No se pudo determinar la moneda de la cuenta bancaria."))
    return entity, transaction_currency


def _active_company_books(company: str) -> list[Book]:
    """Load active books that receive the bank adjustment."""
    return list(
        database.session.execute(
            select(Book).where(Book.entity == company, Book.status == "activo").order_by(Book.code)
        ).scalars()
    )


def create_bank_difference_journal(
    reconciliation_id: str,
    amount: Decimal,
    account_id: str | None = None,
    transaction_id: str | None = None,
    user_id: str | None = None,
) -> ComprobanteContable:
    """Crea un comprobante de ajuste por diferencia bancaria."""
    reconciliation = _load_bank_reconciliation(reconciliation_id)
    difference_account = _resolve_difference_account(reconciliation, account_id)
    reconciliation_item = _find_reconciliation_bank_item(reconciliation, transaction_id)
    bank_account = _resolve_reconciliation_bank_account(reconciliation_item)
    bank_gl_account = _validate_difference_accounts(reconciliation, difference_account, bank_account)
    entity, transaction_currency = _resolve_bank_difference_currency(reconciliation, bank_account)
    books = _active_company_books(reconciliation.company)
    journal = ComprobanteContable(
        entity=reconciliation.company,
        date=reconciliation.recon_date,
        memo="Ajuste de diferencia bancaria",
        status="draft",
        user_id=user_id,
        voucher_type="journal_entry",
        book=books[0].code if books else None,
        book_codes=json.dumps([book.code for book in books]) if books else None,
        transaction_currency=transaction_currency,
        base_currency=entity.currency if entity else transaction_currency,
    )
    database.session.add(journal)
    database.session.flush()
    debit_account = difference_account if amount > 0 else bank_gl_account
    credit_account = bank_gl_account if amount > 0 else difference_account
    database.session.add_all(
        [
            ComprobanteContableDetalle(
                transaction="journal_entry",
                transaction_id=journal.id,
                entity=reconciliation.company,
                account=debit_account.code,
                currency_id=transaction_currency,
                bank_account_id=bank_account.id if debit_account.id == bank_gl_account.id else None,
                value=abs(amount),
                memo="Diferencia bancaria",
            ),
            ComprobanteContableDetalle(
                transaction="journal_entry",
                transaction_id=journal.id,
                entity=reconciliation.company,
                account=credit_account.code,
                currency_id=transaction_currency,
                bank_account_id=bank_account.id if credit_account.id == bank_gl_account.id else None,
                value=-abs(amount),
                memo="Diferencia bancaria",
            ),
        ]
    )
    return journal
