# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio de revalorizacion cambiaria NIIF multiledger."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence

from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from cacao_accounting.contabilidad.default_accounts import DefaultAccountError, validate_gl_account_usage
from cacao_accounting.currency_precision import CurrencyPrecisionError, quantize_currency_amount
from cacao_accounting.database import (
    Accounts,
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    AccountingPeriod,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    ComprobanteContable,
    Entity,
    ExchangeRate,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    FiscalYear,
    GLEntry,
    PartyAccount,
    PurchaseInvoice,
    SalesInvoice,
    database,
)
from cacao_accounting.document_flow.service import compute_outstanding_amount
from cacao_accounting.document_identifiers import (
    IdentifierConfigurationError,
    assign_document_identifier,
    resolve_accounting_period,
)
from cacao_accounting.audit_trail_service import log_cancel, log_create, log_submit

from cacao_accounting.i18n import _
from cacao_accounting.database.utc import utcnow

NO_SE_PUEDE_OPERAR_REVALORIZACION_EN_UN_PERIODO_ = "No se puede operar revalorizacion en un periodo cerrado o inexistente."


EXCHANGE_REVALUATION_ENTITY_TYPE = "exchange_revaluation"
EXCHANGE_REVALUATION_STATUS_POSTED = "posted"
EXCHANGE_REVALUATION_STATUS_VOIDED = "voided"
EXCHANGE_REVALUATION_STATUS_NO_CHANGES = "completed_no_changes"


class ExchangeRevaluationError(ValueError):
    """Error controlado del proceso de revalorizacion cambiaria."""


def _quantize_currency(amount: Decimal, currency: str | None) -> Decimal:
    """Quantize a final revaluation value to its destination currency."""
    try:
        return quantize_currency_amount(amount, currency)
    except CurrencyPrecisionError as exc:
        raise ExchangeRevaluationError(_("La moneda requiere una precisión decimal configurada.")) from exc


@dataclass(frozen=True)
class RevaluationCandidate:
    """Partida monetaria abierta candidata a revalorizacion."""

    source_document_type: str
    source_document_id: str
    source_document_no: str | None
    partner_type: str | None
    partner_id: str | None
    account_id: str
    original_currency: str
    open_amount_original: Decimal
    normal_balance: str
    total_amount_original: Decimal
    bank_account_id: str | None = None
    source_ledger_id: str | None = None
    as_of_date: date | None = None


@dataclass(frozen=True)
class RevaluationLineDraft:
    """Calculo incremental de una linea documental."""

    candidate: RevaluationCandidate
    ledger: Book
    closing_rate: Decimal
    previous_ledger_balance: Decimal
    revalued_balance: Decimal
    exchange_difference: Decimal


class ExchangeRevaluationService:
    """Ejecuta y reversa revalorizaciones cambiarias auditables."""

    def run(
        self,
        *,
        company: str,
        year: int | None = None,
        month: int | None = None,
        period_id: str | None = None,
        user_id: str | None = None,
    ) -> ExchangeRevaluation:
        """Ejecuta una revalorizacion para compania y periodo."""
        period, year, month = self._resolve_period(company, year, month, period_id)
        period = self._lock_period_for_run(period)
        defaults = self._validated_defaults(company)
        ledgers = self._active_ledgers(company)
        summary_ledger = self._summary_ledger(company, ledgers)

        effective_run_date = database.func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date)
        previous_runs = (
            database.session.execute(
                select(ExchangeRevaluation)
                .filter_by(company=company, year=year, month=month)
                .where(ExchangeRevaluation.status == EXCHANGE_REVALUATION_STATUS_POSTED)
                .where(effective_run_date >= period.start, effective_run_date <= period.end)
                .order_by(ExchangeRevaluation.run_date.desc(), ExchangeRevaluation.created.desc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        try:
            self._void_previous_runs(previous_runs, company, period, user_id)

            candidates = self._open_candidates(company, period.end, ledgers)

            run = self._build_run_record(
                company=company,
                year=year,
                month=month,
                period=period,
                summary_ledger=summary_ledger,
                user_id=user_id,
                candidates=candidates,
            )

            drafts = self._calculate_lines(candidates, ledgers, period.end)
            affected = [draft for draft in drafts if draft.exchange_difference != 0]
            if not affected:
                run.docstatus = 1
                database.session.commit()
                return run

            journal = self._create_journal(run, user_id)
            entries = self._post_revaluation_entries(run, journal, affected, defaults)

            run.status = EXCHANGE_REVALUATION_STATUS_POSTED
            run.generated_journal = True
            run.journal_entry_id = journal.id
            run.affected_documents_count = len(affected)
            self._compute_run_totals(run, entries, summary_ledger, defaults, period.end)
            # La corrida se marca posteada al final: el guard de controles
            # internos solo admite mutaciones sobre borradores.
            run.docstatus = 1
            log_submit(run)
            database.session.commit()
            return run
        except Exception:
            database.session.rollback()
            raise

    def _resolve_period(
        self,
        company: str,
        year: int | None,
        month: int | None,
        period_id: str | None,
    ) -> tuple[AccountingPeriod, int, int]:
        """Resuelve el periodo contable objetivo y su ano/mes normalizados."""
        if period_id:
            period = database.session.execute(
                select(AccountingPeriod)
                .where(AccountingPeriod.id == period_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if period is None:
                raise ExchangeRevaluationError(_("No existe el periodo contable seleccionado."))
            if period.entity != company:
                raise ExchangeRevaluationError(_("El periodo contable no pertenece a la compañía seleccionada."))
            if period.is_closed or not period.enabled:
                raise ExchangeRevaluationError(_(NO_SE_PUEDE_OPERAR_REVALORIZACION_EN_UN_PERIODO_))
            return period, period.end.year, period.end.month
        if year is None or month is None:
            raise ExchangeRevaluationError(_("El año y el mes son requeridos para ejecutar la revalorización."))
        return self._period_for(company, year, month), year, month

    def _lock_period_for_run(self, period: AccountingPeriod) -> AccountingPeriod:
        """Serializa corridas concurrentes por periodo con la fila del agregado.

        La fila de ``AccountingPeriod`` es el recurso compartido real de la
        revaluacion (misma empresa y mismo periodo): bloquearla antes de leer
        corridas previas evita que dos ejecuciones intercalen la lectura y
        dupliquen asientos en el GL. SQLite ignora ``FOR UPDATE``, por lo que
        reserva el turno de escritura con ``BEGIN IMMEDIATE`` antes de esa
        lectura; la reserva se mantiene hasta confirmar o revertir la corrida.
        """
        if database.engine.dialect.name == "sqlite":
            self._reserve_sqlite_writer(
                _("Otra revalorización está ejecutándose para el período seleccionado. Intente nuevamente.")
            )
        locked = database.session.execute(
            select(AccountingPeriod)
            .where(AccountingPeriod.id == period.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if locked is None or locked.is_closed or not locked.enabled:
            raise ExchangeRevaluationError(_(NO_SE_PUEDE_OPERAR_REVALORIZACION_EN_UN_PERIODO_))
        return locked

    def _reserve_sqlite_writer(self, message: str) -> None:
        """Acquire SQLite's write reservation with a short, restored busy wait."""
        connection = database.session.connection()
        raw_connection = connection.connection.driver_connection
        if raw_connection is not None and raw_connection.in_transaction:
            return
        original_timeout = int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())
        connection.exec_driver_sql("PRAGMA busy_timeout=1000")
        busy_error: OperationalError | None = None
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as exc:
            error_code = getattr(exc.orig, "sqlite_errorcode", None)
            if error_code is None or error_code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            busy_error = exc
        finally:
            connection.exec_driver_sql(f"PRAGMA busy_timeout={original_timeout}")
        if busy_error is not None:
            database.session.rollback()
            raise ExchangeRevaluationError(message) from busy_error

    def _void_previous_runs(
        self,
        previous_runs: Sequence[ExchangeRevaluation],
        company: str,
        period: AccountingPeriod,
        user_id: str | None,
    ) -> None:
        """Anula corridas del periodo y reversa las de periodos anteriores."""
        for previous_run in previous_runs:
            self.void(
                run_id=str(previous_run.id),
                user_id=user_id,
                reason="Reejecucion de revalorizacion del periodo",
                commit=False,
                _period_locked=True,
                _known_run=previous_run,
            )
        database.session.flush()
        self._reverse_prior_period_runs(company, period, user_id)

    def _build_run_record(
        self,
        *,
        company: str,
        year: int,
        month: int,
        period: AccountingPeriod,
        summary_ledger: Book,
        user_id: str | None,
        candidates: list[RevaluationCandidate],
    ) -> ExchangeRevaluation:
        """Crea y registra la corrida con estado inicial sin cambios."""
        run = ExchangeRevaluation(
            company=company,
            posting_date=period.end,
            document_date=period.end,
            run_date=period.end,
            year=year,
            month=month,
            status=EXCHANGE_REVALUATION_STATUS_NO_CHANGES,
            docstatus=0,
            created_by=user_id,
            processed_documents_count=len(candidates),
            affected_documents_count=0,
            total_gain=Decimal("0"),
            total_loss=Decimal("0"),
            currency=summary_ledger.currency,
            generated_journal=False,
            voucher_type=EXCHANGE_REVALUATION_ENTITY_TYPE,
        )
        database.session.add(run)
        database.session.flush()
        self._assign_identifier(run)
        log_create(run)
        return run

    def _post_revaluation_entries(
        self,
        run: ExchangeRevaluation,
        journal: ComprobanteContable,
        affected: list[RevaluationLineDraft],
        defaults: CompanyDefaultAccount,
    ) -> list[GLEntry]:
        """Construye, valida y persiste los asientos de la revalorizacion."""
        entries, items = self._build_entries_and_items(run, journal, affected, defaults)
        self._validate_entries(entries)
        database.session.add_all(entries)
        database.session.flush()
        self._link_items_to_entries(items, entries)
        database.session.add_all(items)
        return entries

    def _compute_run_totals(
        self,
        run: ExchangeRevaluation,
        entries: list[GLEntry],
        summary_ledger: Book,
        defaults: CompanyDefaultAccount,
        period_end: date,
    ) -> None:
        """Deriva ganancia/perdida del libro resumen o, si no aplica, de todos los libros."""
        summary_entries = [entry for entry in entries if entry.ledger_id == summary_ledger.id]
        if summary_entries:
            run.total_gain = self._sum_account_credits(summary_entries, defaults.unrealized_exchange_gain_account_id)
            run.total_loss = self._sum_account_debits(summary_entries, defaults.unrealized_exchange_loss_account_id)
            return
        run.total_gain, run.total_loss = self._converted_totals(entries, summary_ledger, defaults, period_end)

    def _sum_account_credits(self, entries: list[GLEntry], account_id: str | None) -> Decimal:
        return sum(
            (self._decimal(entry.credit) for entry in entries if entry.account_id == account_id),
            Decimal("0"),
        )

    def _sum_account_debits(self, entries: list[GLEntry], account_id: str | None) -> Decimal:
        return sum(
            (self._decimal(entry.debit) for entry in entries if entry.account_id == account_id),
            Decimal("0"),
        )

    def _converted_totals(
        self,
        entries: list[GLEntry],
        summary_ledger: Book,
        defaults: CompanyDefaultAccount,
        period_end: date,
    ) -> tuple[Decimal, Decimal]:
        """Totales convertidos a la moneda del libro resumen con la tasa de cierre."""
        total_gain = Decimal("0")
        total_loss = Decimal("0")
        for entry in entries:
            credit, debit = self._decimal(entry.credit), self._decimal(entry.debit)
            if entry.account_id == defaults.unrealized_exchange_gain_account_id and credit > 0:
                total_gain += self._converted_amount(credit, entry.company_currency, summary_ledger.currency, period_end)
            elif entry.account_id == defaults.unrealized_exchange_loss_account_id and debit > 0:
                total_loss += self._converted_amount(debit, entry.company_currency, summary_ledger.currency, period_end)
        return total_gain, total_loss

    def _converted_amount(self, amount: Decimal, origin: str, destination: str, period_end: date) -> Decimal:
        """Convierte un monto y bloquea la corrida si falta la tasa de cierre."""
        rate = self._closing_rate(origin, destination, period_end)
        return _quantize_currency(amount * rate, destination)

    def void(
        self,
        *,
        run_id: str,
        user_id: str | None = None,
        reason: str | None = None,
        commit: bool = True,
        reversal_date: date | None = None,
        _period_locked: bool = False,
        _known_run: ExchangeRevaluation | None = None,
    ) -> ExchangeRevaluation:
        """Anula una revalorizacion contabilizada mediante reversos GL."""
        # La ruta puede haber abierto un snapshot antes de entrar al servicio.
        # La lectura inicial obtiene la fecha para bloquear primero el periodo,
        # en el mismo orden que run(); despues se relee y bloquea la corrida.
        run = (
            _known_run
            or database.session.execute(
                select(ExchangeRevaluation).where(ExchangeRevaluation.id == run_id)
            ).scalar_one_or_none()
        )
        if run is None:
            raise ExchangeRevaluationError(_("La revalorizacion indicada no existe."))
        effective_reversal_date = reversal_date or self._date_for(run)
        self._validate_reversal_date(run, effective_reversal_date)
        if not _period_locked:
            if database.engine.dialect.name == "sqlite":
                self._reserve_sqlite_writer(_("Otra anulación de revalorización está en curso. Intente nuevamente."))
            self._ensure_period_open(str(run.company), effective_reversal_date)

        run = database.session.execute(
            select(ExchangeRevaluation)
            .where(ExchangeRevaluation.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if run is None:
            raise ExchangeRevaluationError(_("La revalorizacion indicada no existe."))
        if run.status != EXCHANGE_REVALUATION_STATUS_POSTED:
            raise ExchangeRevaluationError(_("Solo se puede anular una revalorizacion contabilizada."))

        self._validate_revaluation_applications(run, effective_reversal_date)
        journal = self._create_journal(run, user_id, reversal=True, posting_date=effective_reversal_date)
        originals = self._active_run_entries(run.id)
        if not originals:
            raise ExchangeRevaluationError(_("La revalorizacion no tiene entradas GL activas para reversar."))

        reversal_period_id, reversal_fiscal_year_id = self._period_ids(str(run.company), effective_reversal_date)
        reversals: list[GLEntry] = []
        from cacao_accounting.internal_control_service import _LEDGER_CANCELLATION_ACTIVE

        cancellation_token = _LEDGER_CANCELLATION_ACTIVE.set(frozenset({(EXCHANGE_REVALUATION_ENTITY_TYPE, run.id)}))
        try:
            for entry in originals:
                reversals.append(
                    GLEntry(
                        posting_date=effective_reversal_date,
                        company=entry.company,
                        ledger_id=entry.ledger_id,
                        account_id=entry.account_id,
                        account_code=entry.account_code,
                        debit=self._decimal(entry.credit),
                        credit=self._decimal(entry.debit),
                        debit_in_account_currency=self._decimal(entry.credit_in_account_currency),
                        credit_in_account_currency=self._decimal(entry.debit_in_account_currency),
                        account_currency=entry.account_currency,
                        company_currency=entry.company_currency,
                        exchange_rate=entry.exchange_rate,
                        party_type=entry.party_type,
                        party_id=entry.party_id,
                        bank_account_id=entry.bank_account_id,
                        is_advance=entry.is_advance,
                        voucher_type=EXCHANGE_REVALUATION_ENTITY_TYPE,
                        voucher_id=run.id,
                        document_no=run.document_no,
                        naming_series_id=run.naming_series_id,
                        fiscal_year_id=reversal_fiscal_year_id,
                        accounting_period_id=reversal_period_id,
                        cost_center_code=entry.cost_center_code,
                        unit_code=entry.unit_code,
                        project_code=entry.project_code,
                        remarks="Reversion revalorizacion cambiaria",
                        is_reversal=True,
                        reversal_of=entry.id,
                        exchange_revaluation_run_id=run.id,
                    )
                )
                entry.is_cancelled = True

            self._validate_entries(reversals)
            database.session.add_all(reversals)
            database.session.flush()
        finally:
            _LEDGER_CANCELLATION_ACTIVE.reset(cancellation_token)
        run.status = EXCHANGE_REVALUATION_STATUS_VOIDED
        run.docstatus = 2
        run.reversal_journal_id = journal.id
        run.voided_by = user_id
        run.voided_at = utcnow()
        run.void_reason = reason
        log_cancel(run)
        if commit:
            database.session.commit()
        return run

    def _validate_revaluation_applications(self, run: ExchangeRevaluation, reversal_date: date) -> None:
        """Block reversal while a dependent AR/AP application remains in effect."""
        from sqlalchemy.orm import aliased

        counter = aliased(ARAPLedgerEntry)
        reversed_before_cutoff = (
            select(counter.id)
            .where(
                counter.reversal_of == ARAPLedgerEntry.id,
                counter.is_reversal.is_(True),
                counter.posting_date <= reversal_date,
            )
            .exists()
        )
        dependent = database.session.execute(
            select(ARAPLedgerEntry.id)
            .join(
                ExchangeRevaluationItem,
                (ExchangeRevaluationItem.source_document_type == ARAPLedgerEntry.document_type)
                & (ExchangeRevaluationItem.source_document_id == ARAPLedgerEntry.document_id),
            )
            .outerjoin(
                ARAPLedgerBookEntry,
                (ARAPLedgerBookEntry.ledger_entry_id == ARAPLedgerEntry.id)
                & (ARAPLedgerBookEntry.ledger_id == ExchangeRevaluationItem.ledger_id),
            )
            .where(
                ExchangeRevaluationItem.revaluation_id == run.id,
                ARAPLedgerEntry.company == run.company,
                ARAPLedgerEntry.event_type == "allocation",
                ARAPLedgerEntry.is_reversal.is_(False),
                ARAPLedgerEntry.posting_date >= (run.run_date or run.posting_date),
                or_(
                    ARAPLedgerBookEntry.account_id == ExchangeRevaluationItem.account_id,
                    ARAPLedgerBookEntry.account_id.is_(None),
                ),
                ~reversed_before_cutoff,
            )
            .limit(1)
        ).first()
        if dependent:
            raise ExchangeRevaluationError(_("Debe revertir las aplicaciones dependientes antes de revertir la revaluación."))

    def _reverse_prior_period_runs(self, company: str, period: AccountingPeriod | date, user_id: str | None) -> None:
        """Revierte corridas abiertas del mismo ejercicio al reejecutar un periodo.

        El barrido se acota al ejercicio fiscal de la nueva corrida y omite las
        corridas cuyo periodo ya esté cerrado o deshabilitado. Así una
        reejecución histórica no altera ejercicios ajenos ni reabre de facto un
        periodo cerrado; el saldo histórico sigue protegido por el filtro
        ``as_of_date`` de ``_active_revaluation_balance``.
        """
        fy_start, fy_end, reversal_floor = self._reversal_scope(company, period)
        effective_date = database.func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date)
        outstanding_runs = database.session.execute(
            select(ExchangeRevaluation)
            .where(
                ExchangeRevaluation.company == company,
                ExchangeRevaluation.status == EXCHANGE_REVALUATION_STATUS_POSTED,
                effective_date >= fy_start,
                effective_date <= fy_end,
            )
            .order_by(ExchangeRevaluation.run_date, ExchangeRevaluation.created)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
        for prior_run in outstanding_runs:
            if self._belongs_to_other_period_in_closing_month(prior_run, period):
                continue
            self._void_outstanding_run(prior_run, user_id, reversal_floor)

    def _belongs_to_other_period_in_closing_month(self, run: ExchangeRevaluation, period: AccountingPeriod) -> bool:
        """Indica si la corrida pertenece a otro segmento del mes que se cierra."""
        run_date = run.run_date or run.posting_date
        if run_date is None:
            return False
        same_closing_month = (run_date.year, run_date.month) == (period.end.year, period.end.month)
        return same_closing_month and not period.start <= run_date <= period.end

    def _reversal_scope(self, company: str, period: AccountingPeriod | date) -> tuple[date, date, date]:
        """Devuelve inicio/fin del ejercicio y la fecha minima de reversa."""
        if isinstance(period, AccountingPeriod):
            reversal_floor = period.start
            fiscal_year_id = period.fiscal_year_id
            reference_year = period.end.year
        else:
            reversal_floor = period
            reference_year = period.year
            try:
                resolved_period = resolve_accounting_period(company, period)
            except IdentifierConfigurationError:
                resolved_period = None
            fiscal_year_id = resolved_period.fiscal_year_id if resolved_period is not None else None
        fiscal_year = database.session.get(FiscalYear, fiscal_year_id) if fiscal_year_id else None
        if fiscal_year is not None:
            return fiscal_year.year_start_date, fiscal_year.year_end_date, reversal_floor
        return date(reference_year, 1, 1), date(reference_year, 12, 31), reversal_floor

    def _void_outstanding_run(self, prior_run: ExchangeRevaluation, user_id: str | None, reversal_floor: date) -> None:
        """Anula una corrida abierta y tolera que otra transaccion la haya anulado."""
        run_date = prior_run.run_date or prior_run.posting_date or reversal_floor
        if not self._period_is_open_for_run(str(prior_run.company), run_date):
            return
        reversal_date = max(reversal_floor, run_date)
        # The first lookup decides whether a closed historical period should
        # be preserved. Lock and revalidate before changing any evidence so a
        # concurrent close cannot race the automatic cancellation.
        self._ensure_period_open(str(prior_run.company), reversal_date)
        try:
            self.void(
                run_id=str(prior_run.id),
                user_id=user_id,
                reason="Reversa automática por una nueva corrida de revaluación",
                commit=False,
                reversal_date=reversal_date,
                _period_locked=True,
                _known_run=prior_run,
            )
        except ExchangeRevaluationError:
            # Otra transaccion ya anulo la corrida (post-lock re-lectura): la
            # reversa automatica es idempotente y no debe abortar la corrida nueva.
            current = database.session.execute(
                select(ExchangeRevaluation.status).where(ExchangeRevaluation.id == prior_run.id).with_for_update()
            ).scalar_one_or_none()
            if current != EXCHANGE_REVALUATION_STATUS_VOIDED:
                raise

    def _period_is_open_for_run(self, company: str, run_date: date) -> bool:
        """Indica si la corrida cae en un periodo resoluble, habilitado y abierto."""
        try:
            run_period = resolve_accounting_period(company, run_date)
        except IdentifierConfigurationError as exc:
            # No se puede asumir que una fecha sin periodo está abierta: la
            # reversa debe detenerse antes de alterar evidencia contable.
            raise ExchangeRevaluationError(str(exc)) from exc
        return bool(run_period.enabled) and not bool(run_period.is_closed)

    def list_runs(self) -> list[ExchangeRevaluation]:
        """Lista ejecuciones recientes de revalorizacion."""
        return list(
            database.session.execute(
                select(ExchangeRevaluation).order_by(
                    ExchangeRevaluation.run_date.desc(),
                    ExchangeRevaluation.created.desc(),
                    ExchangeRevaluation.id.desc(),
                )
            )
            .scalars()
            .all()
        )

    def list_lines(self, run_id: str) -> list[ExchangeRevaluationItem]:
        """Lista lineas documentales de una revalorizacion."""
        return list(
            database.session.execute(
                select(ExchangeRevaluationItem)
                .filter_by(revaluation_id=run_id)
                .order_by(ExchangeRevaluationItem.source_document_no, ExchangeRevaluationItem.id)
            )
            .scalars()
            .all()
        )

    def _period_for(self, company: str, year: int, month: int) -> AccountingPeriod:
        periods = (
            database.session.execute(
                select(AccountingPeriod)
                .filter_by(entity=company, is_closed=False, enabled=True)
                .where(AccountingPeriod.start <= date(year, month, 28))
                .where(AccountingPeriod.end >= date(year, month, 1))
                .order_by(AccountingPeriod.start)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if not periods:
            raise ExchangeRevaluationError(_("No existe un periodo contable abierto para la compañía, mes y anio."))
        if len(periods) != 1:
            raise ExchangeRevaluationError(_("El mes corresponde a más de un periodo contable."))
        return periods[0]

    def _ensure_period_open(self, company: str, posting_date: date) -> None:
        try:
            resolved_period = resolve_accounting_period(company, posting_date)
        except IdentifierConfigurationError as exc:
            raise ExchangeRevaluationError(str(exc)) from exc
        period = database.session.execute(
            select(AccountingPeriod)
            .where(AccountingPeriod.id == resolved_period.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if period is None or period.is_closed or not period.enabled:
            raise ExchangeRevaluationError(_(NO_SE_PUEDE_OPERAR_REVALORIZACION_EN_UN_PERIODO_))

    def _validated_defaults(self, company: str) -> CompanyDefaultAccount:
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalars().first()
        if defaults is None:
            raise ExchangeRevaluationError(_("No existe configuración de cuentas predeterminadas para la compañía."))
        if not defaults.unrealized_exchange_gain_account_id:
            raise ExchangeRevaluationError(_("No existe cuenta de ganancia cambiaria no realizada configurada."))
        if not defaults.unrealized_exchange_loss_account_id:
            raise ExchangeRevaluationError(_("No existe cuenta de perdida cambiaria no realizada configurada."))
        return defaults

    def _active_ledgers(self, company: str) -> list[Book]:
        ledgers = (
            database.session.execute(
                select(Book)
                .filter(Book.entity == company)
                .where(Book.status == "activo")
                .order_by(Book.is_primary.desc(), Book.code)
            )
            .scalars()
            .all()
        )
        if not ledgers:
            raise ExchangeRevaluationError(_("No existen libros contables activos para la compañía."))
        invalid = [ledger.code for ledger in ledgers if not ledger.currency]
        if invalid:
            raise ExchangeRevaluationError("Hay libros activos sin moneda configurada: " + ", ".join(invalid))
        return list(ledgers)

    def _summary_ledger(self, company: str, ledgers: list[Book]) -> Book:
        """Select the entity-currency book used for run-level totals."""
        entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
        entity_currency = str(entity.currency or "") if entity else ""
        return next((ledger for ledger in ledgers if ledger.currency == entity_currency), ledgers[0])

    def _open_candidates(self, company: str, as_of_date: date, ledgers: Sequence[Book]) -> list[RevaluationCandidate]:
        """Collect open monetary items, retaining per-ledger bank exposure."""
        candidates = self._open_sales_invoices(company, as_of_date)
        candidates.extend(self._open_purchase_invoices(company, as_of_date))
        candidates.extend(self._open_bank_accounts(company, as_of_date, ledgers))
        return candidates

    @staticmethod
    def _document_has_gl(company: str, voucher_type: str, voucher_id: Any, as_of_date: date):
        return (
            select(1)
            .select_from(GLEntry)
            .where(
                GLEntry.company == company,
                GLEntry.voucher_type == voucher_type,
                GLEntry.voucher_id == voucher_id,
                GLEntry.is_cancelled.is_(False),
                GLEntry.is_reversal.is_(False),
                GLEntry.posting_date <= as_of_date,
            )
            .exists()
        )

    def _open_sales_invoices(self, company: str, as_of_date: date) -> list[RevaluationCandidate]:
        rows = (
            database.session.execute(
                select(SalesInvoice)
                .filter_by(company=company, docstatus=1)
                .where(
                    SalesInvoice.posting_date <= as_of_date,
                    self._document_has_gl(company, "sales_invoice", SalesInvoice.id, as_of_date),
                )
            )
            .scalars()
            .all()
        )
        candidates = []
        for invoice in rows:
            outstanding = compute_outstanding_amount(invoice, as_of_date=as_of_date)
            if outstanding <= 0:
                continue
            currency = self._document_currency(invoice, company)
            account_id = self._party_account(invoice.customer_id, company, receivable=True)
            if account_id and currency:
                candidates.append(
                    RevaluationCandidate(
                        source_document_type="sales_invoice",
                        source_document_id=invoice.id,
                        source_document_no=invoice.document_no,
                        partner_type="customer",
                        partner_id=invoice.customer_id,
                        account_id=account_id,
                        original_currency=currency,
                        open_amount_original=outstanding,
                        normal_balance="credit" if invoice.is_return else "debit",
                        total_amount_original=self._decimal(invoice.grand_total),
                        as_of_date=as_of_date,
                    )
                )
        return candidates

    def _open_purchase_invoices(self, company: str, as_of_date: date) -> list[RevaluationCandidate]:
        rows = (
            database.session.execute(
                select(PurchaseInvoice)
                .filter_by(company=company, docstatus=1)
                .where(
                    PurchaseInvoice.posting_date <= as_of_date,
                    self._document_has_gl(company, "purchase_invoice", PurchaseInvoice.id, as_of_date),
                )
            )
            .scalars()
            .all()
        )
        candidates = []
        for invoice in rows:
            outstanding = compute_outstanding_amount(invoice, as_of_date=as_of_date)
            if outstanding <= 0:
                continue
            currency = self._document_currency(invoice, company)
            account_id = self._party_account(invoice.supplier_id, company, receivable=False)
            if account_id and currency:
                candidates.append(
                    RevaluationCandidate(
                        source_document_type="purchase_invoice",
                        source_document_id=invoice.id,
                        source_document_no=invoice.document_no,
                        partner_type="supplier",
                        partner_id=invoice.supplier_id,
                        account_id=account_id,
                        original_currency=currency,
                        open_amount_original=outstanding,
                        normal_balance="debit" if invoice.is_return else "credit",
                        total_amount_original=self._decimal(invoice.grand_total),
                        as_of_date=as_of_date,
                    )
                )
        return candidates

    def _open_bank_accounts(self, company: str, as_of_date: date, ledgers: Sequence[Book]) -> list[RevaluationCandidate]:
        """Build one bank candidate per source ledger with an open balance."""
        bank_accounts = (
            database.session.execute(select(BankAccount).filter_by(company=company, is_active=True)).scalars().all()
        )
        candidates = []
        for account in bank_accounts:
            if not account.gl_account_id or not account.currency:
                continue
            for ledger in ledgers:
                amount = self._bank_original_balance(account, as_of_date, ledger.id)
                if amount == 0:
                    continue
                candidates.append(
                    RevaluationCandidate(
                        source_document_type="bank_account",
                        source_document_id=account.id,
                        source_document_no=account.account_no or account.account_name,
                        partner_type=None,
                        partner_id=None,
                        account_id=account.gl_account_id,
                        original_currency=account.currency,
                        open_amount_original=amount,
                        normal_balance="debit",
                        total_amount_original=amount,
                        bank_account_id=account.id,
                        source_ledger_id=ledger.id,
                        as_of_date=as_of_date,
                    )
                )
        return candidates

    def _calculate_lines(
        self, candidates: list[RevaluationCandidate], ledgers: list[Book], closing_date: date
    ) -> list[RevaluationLineDraft]:
        drafts: list[RevaluationLineDraft] = []
        for candidate in candidates:
            for ledger in ledgers:
                if candidate.source_ledger_id and candidate.source_ledger_id != ledger.id:
                    continue
                ledger_currency = str(ledger.currency or "")
                if not ledger_currency or ledger_currency == candidate.original_currency:
                    continue
                rate = self._closing_rate(candidate.original_currency, ledger_currency, closing_date)
                previous = self._current_ledger_balance(candidate, ledger)
                if previous is None:
                    continue
                revalued = _quantize_currency(candidate.open_amount_original * rate, ledger_currency)
                difference = _quantize_currency(revalued - previous, ledger_currency)
                drafts.append(
                    RevaluationLineDraft(
                        candidate=candidate,
                        ledger=ledger,
                        closing_rate=rate,
                        previous_ledger_balance=previous,
                        revalued_balance=revalued,
                        exchange_difference=difference,
                    )
                )
        return drafts

    def _build_entries_and_items(
        self,
        run: ExchangeRevaluation,
        journal: ComprobanteContable,
        drafts: list[RevaluationLineDraft],
        defaults: CompanyDefaultAccount,
    ) -> tuple[list[GLEntry], list[ExchangeRevaluationItem]]:
        entries: list[GLEntry] = []
        items: list[ExchangeRevaluationItem] = []
        period_id, fiscal_year_id = self._period_ids(str(run.company), self._date_for(run))
        for draft in drafts:
            monetary_entry, offset_entry = self._entries_for_draft(run, journal, draft, defaults, period_id, fiscal_year_id)
            entries.extend([monetary_entry, offset_entry])
            items.append(self._item_for_draft(run, draft))
        return entries, items

    def _entries_for_draft(
        self,
        run: ExchangeRevaluation,
        journal: ComprobanteContable,
        draft: RevaluationLineDraft,
        defaults: CompanyDefaultAccount,
        period_id: str | None,
        fiscal_year_id: str | None,
    ) -> tuple[GLEntry, GLEntry]:
        amount = abs(draft.exchange_difference)
        monetary_debit, monetary_credit, offset_account = self._entry_sides(draft, defaults)
        common = {
            "posting_date": self._date_for(run),
            "company": run.company,
            "ledger_id": draft.ledger.id,
            "voucher_type": EXCHANGE_REVALUATION_ENTITY_TYPE,
            "voucher_id": run.id,
            "document_no": run.document_no,
            "naming_series_id": run.naming_series_id,
            "fiscal_year_id": fiscal_year_id,
            "accounting_period_id": period_id,
            "company_currency": draft.ledger.currency,
            "exchange_rate": draft.closing_rate,
            "exchange_revaluation_run_id": run.id,
        }
        monetary = GLEntry(
            **common,
            account_id=draft.candidate.account_id,
            account_code=self._account_code(draft.candidate.account_id),
            debit=amount if monetary_debit else Decimal("0"),
            credit=amount if monetary_credit else Decimal("0"),
            debit_in_account_currency=Decimal("0"),
            credit_in_account_currency=Decimal("0"),
            account_currency=draft.candidate.original_currency,
            party_type=draft.candidate.partner_type,
            party_id=draft.candidate.partner_id,
            bank_account_id=draft.candidate.bank_account_id,
            remarks=f"Revalorizacion {draft.candidate.source_document_no or draft.candidate.source_document_id}",
        )
        offset = GLEntry(
            **common,
            account_id=offset_account,
            account_code=self._account_code(offset_account),
            debit=amount if not monetary_debit else Decimal("0"),
            credit=amount if not monetary_credit else Decimal("0"),
            debit_in_account_currency=amount if not monetary_debit else None,
            credit_in_account_currency=amount if not monetary_credit else None,
            account_currency=draft.ledger.currency,
            remarks=_("Resultado cambiario %(document)s") % {"document": journal.document_no or run.document_no},
        )
        return monetary, offset

    def _entry_sides(self, draft: RevaluationLineDraft, defaults: CompanyDefaultAccount) -> tuple[bool, bool, str]:
        increased = draft.exchange_difference > 0
        if draft.candidate.normal_balance == "credit":
            monetary_debit = not increased
            monetary_credit = increased
            offset_account = (
                defaults.unrealized_exchange_loss_account_id if increased else defaults.unrealized_exchange_gain_account_id
            )
        else:
            monetary_debit = increased
            monetary_credit = not increased
            offset_account = (
                defaults.unrealized_exchange_gain_account_id if increased else defaults.unrealized_exchange_loss_account_id
            )
        if offset_account is None:
            raise ExchangeRevaluationError(_("No existe cuenta de resultado cambiario configurada."))
        return monetary_debit, monetary_credit, offset_account

    def _item_for_draft(self, run: ExchangeRevaluation, draft: RevaluationLineDraft) -> ExchangeRevaluationItem:
        candidate = draft.candidate
        old_rate = None
        if candidate.open_amount_original != 0 and draft.previous_ledger_balance != 0:
            old_rate = (abs(draft.previous_ledger_balance) / abs(candidate.open_amount_original)).quantize(
                Decimal("0.000000001")
            )
        return ExchangeRevaluationItem(
            revaluation_id=run.id,
            reference_type=candidate.source_document_type,
            reference_id=candidate.source_document_id,
            old_rate=old_rate,
            new_rate=draft.closing_rate,
            difference_amount=draft.exchange_difference,
            source_document_type=candidate.source_document_type,
            source_document_id=candidate.source_document_id,
            source_document_no=candidate.source_document_no,
            partner_id=candidate.partner_id,
            partner_type=candidate.partner_type,
            account_id=candidate.account_id,
            ledger_id=draft.ledger.id,
            original_currency_id=candidate.original_currency,
            ledger_currency_id=draft.ledger.currency,
            open_amount_original=candidate.open_amount_original,
            previous_ledger_balance=draft.previous_ledger_balance,
            closing_rate=draft.closing_rate,
            revalued_balance=draft.revalued_balance,
            exchange_difference=draft.exchange_difference,
            bank_account_id=candidate.bank_account_id,
        )

    def _link_items_to_entries(self, items: list[ExchangeRevaluationItem], entries: list[GLEntry]) -> None:
        for item, entry in zip(items, entries[::2], strict=True):
            item.journal_line_id = entry.id

    def _validate_entries(self, entries: list[GLEntry]) -> None:
        for entry in entries:
            if self._decimal(entry.debit) < 0 or self._decimal(entry.credit) < 0:
                raise ExchangeRevaluationError(_("Los montos GL de revalorizacion no pueden ser negativos."))
            if (self._decimal(entry.debit) > 0) == (self._decimal(entry.credit) > 0):
                raise ExchangeRevaluationError(_("Cada linea GL debe afectar solo debe o haber."))
            try:
                validate_gl_account_usage(entry.account_id, entry.voucher_type)
            except DefaultAccountError as exc:
                raise ExchangeRevaluationError(str(exc)) from exc
        for ledger_id in {entry.ledger_id for entry in entries}:
            ledger_entries = [entry for entry in entries if entry.ledger_id == ledger_id]
            debit = sum((self._decimal(entry.debit) for entry in ledger_entries), Decimal("0"))
            credit = sum((self._decimal(entry.credit) for entry in ledger_entries), Decimal("0"))
            if debit != credit:
                raise ExchangeRevaluationError(_("Las entradas de revalorizacion no balancean por libro."))

    def _current_ledger_balance(self, candidate: RevaluationCandidate, ledger: Book) -> Decimal | None:
        original = self._source_gl_balance(candidate, ledger)
        if original is None:
            return None
        revaluations = self._active_revaluation_balance(candidate, ledger)
        return _quantize_currency(original + revaluations, ledger.currency)

    def _source_gl_balance(self, candidate: RevaluationCandidate, ledger: Book) -> Decimal | None:
        """Valor en libros del documento en un libro, sin ajustes de revaluacion.

        Incluye las liquidaciones parciales previas y sus pares de revaluacion
        no realizada; medir desde otro saldo duplicaria la diferencia cambiaria
        ya reconocida. Si no hay entradas GL de soporte se recurre al prorrateo
        historico por proporcion.
        """
        database.session.flush()
        from cacao_accounting.accounting_engine.document_builders import _document_carrying_value_in_ledger

        carrying = _document_carrying_value_in_ledger(
            company=str(ledger.entity),
            document_type=candidate.source_document_type,
            document_id=candidate.source_document_id,
            exclude_payment_id="",
            party_account_id=candidate.account_id,
            ledger_id=ledger.id,
            receivable=candidate.normal_balance == "debit",
            as_of_date=candidate.as_of_date,
        )
        if carrying is not None:
            return carrying
        query = (
            select(GLEntry)
            .filter_by(
                company=ledger.entity,
                ledger_id=ledger.id,
                account_id=candidate.account_id,
                voucher_type=candidate.source_document_type,
                voucher_id=candidate.source_document_id,
                is_cancelled=False,
            )
            .where(GLEntry.is_reversal.is_(False))
        )
        if candidate.bank_account_id:
            query = (
                select(GLEntry)
                .filter_by(
                    company=ledger.entity,
                    ledger_id=ledger.id,
                    account_id=candidate.account_id,
                    bank_account_id=candidate.bank_account_id,
                    is_cancelled=False,
                )
                .where(GLEntry.is_reversal.is_(False))
                .where(GLEntry.posting_date <= (candidate.as_of_date or date.today()))
                .where(GLEntry.voucher_type != EXCHANGE_REVALUATION_ENTITY_TYPE)
            )
        entries = database.session.execute(query).scalars().all()
        if not entries:
            return None
        balance = self._normal_balance(entries, candidate.normal_balance)
        if candidate.total_amount_original > 0 and candidate.open_amount_original < candidate.total_amount_original:
            proportion = candidate.open_amount_original / candidate.total_amount_original
            return _quantize_currency(balance * proportion, ledger.currency)
        return balance

    def _active_revaluation_balance(self, candidate: RevaluationCandidate, ledger: Book) -> Decimal:
        query = (
            select(ExchangeRevaluationItem, GLEntry)
            .join(ExchangeRevaluation, ExchangeRevaluation.id == ExchangeRevaluationItem.revaluation_id)
            .join(GLEntry, GLEntry.id == ExchangeRevaluationItem.journal_line_id)
            .filter(ExchangeRevaluation.status == EXCHANGE_REVALUATION_STATUS_POSTED)
            .filter(ExchangeRevaluationItem.source_document_type == candidate.source_document_type)
            .filter(ExchangeRevaluationItem.source_document_id == candidate.source_document_id)
            .filter(ExchangeRevaluationItem.account_id == candidate.account_id)
            .filter(ExchangeRevaluationItem.ledger_id == ledger.id)
            .filter(GLEntry.is_cancelled.is_(False))
        )
        if candidate.as_of_date is not None:
            query = query.filter(
                database.func.coalesce(ExchangeRevaluation.run_date, ExchangeRevaluation.posting_date) <= candidate.as_of_date
            )
        rows = database.session.execute(query.with_for_update().execution_options(populate_existing=True)).all()
        balance = Decimal("0")
        for item, entry in rows:
            item_balance = self._normal_balance([entry], candidate.normal_balance)
            item_open = self._decimal(item.open_amount_original)
            proportion = min(candidate.open_amount_original / item_open, Decimal("1")) if item_open > 0 else Decimal("1")
            balance += item_balance * proportion
        return _quantize_currency(balance, ledger.currency)

    def _normal_balance(self, entries: Sequence[GLEntry], normal_balance: str) -> Decimal:
        debit = sum((self._decimal(entry.debit) for entry in entries), Decimal("0"))
        credit = sum((self._decimal(entry.credit) for entry in entries), Decimal("0"))
        if normal_balance == "credit":
            return credit - debit
        return debit - credit

    def _bank_original_balance(self, account: BankAccount, as_of_date: date, ledger_id: str) -> Decimal:
        entries = (
            database.session.execute(
                select(GLEntry)
                .filter_by(
                    company=account.company,
                    account_id=account.gl_account_id,
                    bank_account_id=account.id,
                    ledger_id=ledger_id,
                    is_cancelled=False,
                )
                .where(GLEntry.is_reversal.is_(False))
                .where(GLEntry.posting_date <= as_of_date)
                .where(GLEntry.voucher_type != EXCHANGE_REVALUATION_ENTITY_TYPE)
            )
            .scalars()
            .all()
        )
        balance = Decimal("0")
        company_currency = self._document_currency(account, account.company)
        for entry in entries:
            debit_in_account = self._decimal(entry.debit_in_account_currency)
            credit_in_account = self._decimal(entry.credit_in_account_currency)
            if debit_in_account != 0 or credit_in_account != 0:
                balance += debit_in_account - credit_in_account
                continue

            functional_amount = self._decimal(entry.debit) - self._decimal(entry.credit)
            if functional_amount == 0:
                continue
            source_currency = str(entry.company_currency or company_currency or "")
            if not source_currency or source_currency == account.currency:
                balance += functional_amount
                continue
            rate = self._closing_rate(source_currency, str(account.currency), entry.posting_date)
            balance += functional_amount * rate
        return _quantize_currency(balance, account.currency)

    def _closing_rate(self, origin: str, destination: str, closing_date: date) -> Decimal:
        if origin == destination:
            return Decimal("1")

        def _rate(pair_origin: str, pair_destination: str, target_date: date) -> Decimal | None:
            rate = (
                database.session.execute(
                    select(ExchangeRate)
                    .filter_by(origin=pair_origin, destination=pair_destination, date=target_date)
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            if rate is not None:
                return _validated_rate(self._decimal(rate.rate))
            return None

        def _nearest_rate(origin: str, destination: str, target_date: date) -> Decimal | None:
            before = (
                database.session.execute(
                    select(ExchangeRate)
                    .filter_by(origin=origin, destination=destination)
                    .where(ExchangeRate.date <= target_date)
                    .order_by(ExchangeRate.date.desc())
                    .with_for_update()
                )
                .scalars()
                .first()
            )
            if before is not None:
                return _validated_rate(self._decimal(before.rate))
            return None

        def _validated_rate(value: Decimal) -> Decimal:
            """Reject invalid historical rates instead of creating false FX gains."""
            if not value.is_finite() or value <= 0:
                raise ExchangeRevaluationError(_("El tipo de cambio debe ser un número positivo y finito."))
            return value

        rate_val = _rate(origin, destination, closing_date)
        if rate_val is not None:
            return rate_val

        rate_val = _nearest_rate(origin, destination, closing_date)
        if rate_val is not None:
            return rate_val

        rate_val = _rate(destination, origin, closing_date)
        if rate_val is not None:
            return (Decimal("1") / rate_val).quantize(Decimal("0.000000001"))

        rate_val = _nearest_rate(destination, origin, closing_date)
        if rate_val is not None:
            return (Decimal("1") / rate_val).quantize(Decimal("0.000000001"))

        raise ExchangeRevaluationError(
            _("Falta tasa de cierre para %(origin)s -> %(destination)s en %(closing_date)s.")
            % {"origin": origin, "destination": destination, "closing_date": closing_date}
        )

    def _party_account(self, party_id: str | None, company: str, *, receivable: bool) -> str | None:
        if party_id:
            mapping = (
                database.session.execute(select(PartyAccount).filter_by(party_id=party_id, company=company)).scalars().first()
            )
            if mapping:
                account_id = mapping.receivable_account_id if receivable else mapping.payable_account_id
                if account_id:
                    return str(account_id)
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company=company)).scalars().first()
        if defaults is None:
            return None
        return str(defaults.default_receivable if receivable else defaults.default_payable)

    def _document_currency(self, document: Any, company: str) -> str:
        entity = database.session.execute(select(Entity).filter_by(code=company)).scalars().first()
        return str(
            getattr(document, "transaction_currency", None)
            or getattr(document, "base_currency", None)
            or getattr(entity, "currency", None)
        )

    def _account_code(self, account_id: str) -> str | None:
        account = database.session.get(Accounts, account_id)
        return str(account.code) if account and account.code else None

    def _period_ids(self, company: str, posting_date: date) -> tuple[str, str | None]:
        try:
            period = resolve_accounting_period(company, posting_date)
        except IdentifierConfigurationError as exc:
            raise ExchangeRevaluationError(str(exc)) from exc
        if not period.enabled or period.is_closed:
            raise ExchangeRevaluationError(_(NO_SE_PUEDE_OPERAR_REVALORIZACION_EN_UN_PERIODO_))
        return period.id, period.fiscal_year_id

    def _create_journal(
        self,
        run: ExchangeRevaluation,
        user_id: str | None,
        *,
        reversal: bool = False,
        posting_date: date | None = None,
    ) -> ComprobanteContable:
        journal = ComprobanteContable(
            entity=run.company,
            user_id=user_id,
            date=posting_date or self._date_for(run),
            reference=run.document_no or run.id,
            memo=("Reversion " if reversal else "") + "Revalorizacion cambiaria",
            status="submitted",
            voucher_type=EXCHANGE_REVALUATION_ENTITY_TYPE,
            voucher_id=run.id,
            transaction_currency=None,
            base_currency=self._document_currency(run, run.company) or None,
        )
        database.session.add(journal)
        database.session.flush()
        return journal

    def _assign_identifier(self, run: ExchangeRevaluation) -> None:
        try:
            with database.session.begin_nested():
                assign_document_identifier(
                    document=run,
                    entity_type=EXCHANGE_REVALUATION_ENTITY_TYPE,
                    posting_date_raw=run.posting_date,
                    naming_series_id=run.naming_series_id,
                )
        except (IdentifierConfigurationError, SQLAlchemyError):
            # La reejecucion del job debe ser idempotente: si la serie global
            # reinicia su consecutivo (politica mensual con logs generados en
            # el mismo segundo) colisiona contra el registro unico de
            # identificadores; se asigna entonces un numero manual
            # deterministico por corrida sin abortar la transaccion.
            run.document_no = f"{run.company}-EXR-{run.year}-{str(run.month).zfill(2)}-{run.id[-6:]}"

    def _active_run_entries(self, run_id: str) -> list[GLEntry]:
        return list(
            database.session.execute(
                select(GLEntry)
                .filter_by(
                    voucher_type=EXCHANGE_REVALUATION_ENTITY_TYPE,
                    voucher_id=run_id,
                    is_reversal=False,
                    is_cancelled=False,
                )
                .order_by(GLEntry.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )

    def _date_for(self, run: ExchangeRevaluation) -> date:
        posting_date = run.posting_date or run.run_date
        if not posting_date:
            raise ExchangeRevaluationError(_("La revalorizacion no tiene fecha contable."))
        return posting_date

    def _validate_reversal_date(self, run: ExchangeRevaluation, reversal_date: date) -> None:
        """Impide adelantar el efecto de una revalorización a una fecha anterior (#2265)."""
        if reversal_date >= self._date_for(run):
            return
        raise ExchangeRevaluationError(
            _("La fecha de reversión debe ser igual o posterior a la fecha contable de la revalorización.")
        )

    def _decimal(self, value: Any) -> Decimal:
        if value is None:
            return Decimal("0")
        if isinstance(value, Decimal):
            return value
        try:
            return Decimal(str(value))
        except (InvalidOperation, TypeError) as exc:
            raise ExchangeRevaluationError(_("Valor numerico inválido en revalorizacion.")) from exc
