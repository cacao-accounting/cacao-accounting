# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio para la gestión de presupuestos."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import sqlite3
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    Budget,
    BudgetLine,
    CostCenter,
    Entity,
    FiscalYear,
    Project,
    Unit,
    database,
)


from cacao_accounting.i18n import _
from cacao_accounting.currency_precision import CurrencyPrecisionError, quantize_currency_amount

EL_MONTO_EXCEDE_EL_RANGO_PERMITIDO_PARA_EL_PRESU = "El monto excede el rango permitido para el presupuesto."


class BudgetError(Exception):
    """Excepción base para errores de presupuesto."""

    _safe_for_display = True


_MAX_BUDGET_AMOUNT = Decimal("9999999999999999.99999999")


def _lock_budget_for_line_write(budget_id: str) -> Budget | None:
    """Serialize line writers on the budget aggregate across supported engines."""
    session = database.session
    if session.get_bind().dialect.name == "sqlite":
        connection = session.connection()
        raw_connection = connection.connection.driver_connection
        if raw_connection is not None and not raw_connection.in_transaction:
            original_timeout = int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())
            connection.exec_driver_sql("PRAGMA busy_timeout=5000")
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
                session.rollback()
                raise BudgetError(_("Otro usuario está modificando este presupuesto. Intente nuevamente.")) from busy_error

    return session.execute(
        select(Budget).where(Budget.id == budget_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _parse_budget_amount(value: Any, *, currency_code: str, dialect_name: str | None = None) -> Decimal:
    """Quantize a budget amount to its currency and validate NUMERIC(24,8) storage."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BudgetError(_("El monto debe ser numérico.")) from exc
    if not amount.is_finite():
        raise BudgetError(_("El monto debe ser finito."))
    try:
        amount = quantize_currency_amount(amount, currency_code)
    except CurrencyPrecisionError as exc:
        raise BudgetError(_("La moneda del presupuesto requiere precisión decimal configurada.")) from exc
    if amount.copy_abs() > _MAX_BUDGET_AMOUNT:
        raise BudgetError(_(EL_MONTO_EXCEDE_EL_RANGO_PERMITIDO_PARA_EL_PRESU))
    if dialect_name is None:
        dialect_name = database.session.get_bind().dialect.name
    if dialect_name == "sqlite":
        try:
            expected_amount = amount.quantize(Decimal("0.00000001"))
            sqlite_amount = Decimal(f"{float(amount):.8f}")
        except (InvalidOperation, OverflowError) as exc:
            raise BudgetError(_(EL_MONTO_EXCEDE_EL_RANGO_PERMITIDO_PARA_EL_PRESU)) from exc
        if not sqlite_amount.is_finite() or sqlite_amount.copy_abs() > _MAX_BUDGET_AMOUNT:
            raise BudgetError(_(EL_MONTO_EXCEDE_EL_RANGO_PERMITIDO_PARA_EL_PRESU))
        if sqlite_amount != expected_amount:
            raise BudgetError(_("El monto no puede almacenarse con ocho decimales sin perder precisión."))
    return amount


class BudgetService:
    """Servicio para manejar la lógica de negocio de presupuestos."""

    def create_budget(self, data: Dict[str, Any], user_id: str) -> Budget:
        """Crea un nuevo presupuesto en estado borrador."""
        self._validate_header_data(data)

        budget = Budget(
            company=data["company"],
            ledger_id=data["ledger_id"],
            fiscal_year_id=data["fiscal_year_id"],
            budget_code=data["budget_code"],
            name=data["name"],
            description=data.get("description"),
            currency_id=data["currency_id"],
            status="draft",
            created_by=user_id,
        )
        database.session.add(budget)
        database.session.commit()
        return budget

    def update_budget(self, budget_id: str, data: Dict[str, Any], user_id: str) -> Budget:
        """Actualiza el encabezado de un presupuesto en borrador."""
        budget = database.session.get(Budget, budget_id)
        if not budget:
            raise BudgetError(_("Presupuesto no encontrado."))

        if budget.status != "draft":
            raise BudgetError(_("Solo se pueden editar presupuestos en estado borrador."))

        # No permitir cambiar compañía, libro o año fiscal si ya tiene líneas
        has_lines = database.session.query(BudgetLine).filter_by(budget_id=budget_id).first() is not None
        if has_lines and (
            data.get("company") != budget.company
            or data.get("ledger_id") != budget.ledger_id
            or data.get("fiscal_year_id") != budget.fiscal_year_id
        ):
            raise BudgetError(_("No se puede cambiar la compañía, libro o año fiscal si el presupuesto ya tiene líneas."))

        self._validate_header_data(data, exclude_id=budget_id)

        budget.company = data.get("company", budget.company)
        budget.ledger_id = data.get("ledger_id", budget.ledger_id)
        budget.fiscal_year_id = data.get("fiscal_year_id", budget.fiscal_year_id)
        budget.budget_code = data.get("budget_code", budget.budget_code)
        budget.name = data.get("name", budget.name)
        budget.description = data.get("description", budget.description)
        budget.currency_id = data.get("currency_id", budget.currency_id)
        budget.modified_by = user_id
        budget.modified = datetime.now()

        database.session.commit()
        return budget

    def add_budget_line(self, budget_id: str, data: Dict[str, Any], user_id: str) -> BudgetLine:
        """Agrega una línea a un presupuesto en borrador."""
        budget = _lock_budget_for_line_write(budget_id)
        if not budget or budget.status != "draft":
            raise BudgetError(_("El presupuesto no existe o no está en borrador."))

        amount = _parse_budget_amount(data["amount"], currency_code=budget.currency_id)
        self._validate_line_data(budget, data)

        line = BudgetLine(
            budget_id=budget_id,
            account_id=data["account_id"],
            cost_center_id=data["cost_center_id"],
            business_unit_id=data.get("business_unit_id"),
            project_id=data.get("project_id"),
            period_id=data["period_id"],
            amount=amount,
            description=data.get("description"),
            created_by=user_id,
        )
        database.session.add(line)
        database.session.commit()
        return line

    def update_budget_line(self, line_id: str, data: Dict[str, Any], user_id: str) -> BudgetLine:
        """Actualiza una línea de presupuesto."""
        line = database.session.get(BudgetLine, line_id)
        if not line:
            raise BudgetError(_("Línea de presupuesto no encontrada."))

        budget = _lock_budget_for_line_write(line.budget_id)
        line = database.session.execute(
            select(BudgetLine).where(BudgetLine.id == line_id).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if not line:
            raise BudgetError(_("Línea de presupuesto no encontrada."))
        if not budget or budget.status != "draft":
            raise BudgetError(_("Solo se pueden editar líneas de presupuestos en borrador."))

        amount = _parse_budget_amount(data.get("amount", line.amount), currency_code=budget.currency_id)
        self._validate_line_data(budget, data, exclude_line_id=line_id)

        line.account_id = data.get("account_id", line.account_id)
        line.cost_center_id = data.get("cost_center_id", line.cost_center_id)
        line.business_unit_id = data.get("business_unit_id", line.business_unit_id)
        line.project_id = data.get("project_id", line.project_id)
        line.period_id = data.get("period_id", line.period_id)
        line.amount = amount
        line.description = data.get("description", line.description)
        line.modified_by = user_id
        line.modified = datetime.now()

        database.session.commit()
        return line

    def delete_budget_line(self, line_id: str, user_id: str):
        """Elimina una línea de presupuesto."""
        del user_id
        line = database.session.get(BudgetLine, line_id)
        if not line:
            return

        budget = database.session.get(Budget, line.budget_id)
        if not budget or budget.status != "draft":
            raise BudgetError(_("Solo se pueden eliminar líneas de presupuestos en borrador."))

        database.session.delete(line)
        database.session.commit()

    def approve_budget(self, budget_id: str, user_id: str):
        """Aprueba un presupuesto."""
        budget = database.session.get(Budget, budget_id)
        if not budget or budget.status != "draft":
            raise BudgetError(_("El presupuesto no puede ser aprobado."))

        # Validar que tenga al menos una línea
        has_lines = database.session.query(BudgetLine).filter_by(budget_id=budget_id).first() is not None
        if not has_lines:
            raise BudgetError(_("No se puede aprobar un presupuesto sin líneas."))

        budget.status = "approved"
        budget.approved_by = user_id
        budget.approved_at = datetime.now()
        database.session.commit()

    def close_budget(self, budget_id: str, user_id: str):
        """Cierra un presupuesto aprobado."""
        budget = database.session.get(Budget, budget_id)
        if not budget or budget.status != "approved":
            raise BudgetError(_("Solo se pueden cerrar presupuestos aprobados."))

        budget.status = "closed"
        budget.closed_by = user_id
        budget.closed_at = datetime.now()
        database.session.commit()

    def _validate_header_data(self, data: Dict[str, Any], exclude_id: Optional[str] = None):
        """Valida datos del encabezado."""
        entity = database.session.execute(database.select(Entity).filter_by(code=data["company"])).scalar_one_or_none()
        if entity is None:
            raise BudgetError(_("Compañía no válida."))

        ledger = database.session.get(Book, data["ledger_id"])
        if not ledger or ledger.entity != data["company"]:
            raise BudgetError(_("Libro contable no válido para la compañía."))
        ledger_currency = ledger.currency or entity.currency
        if data.get("currency_id") != ledger_currency:
            raise BudgetError(_("La moneda del presupuesto debe coincidir con la moneda del libro contable."))

        fy = database.session.get(FiscalYear, data["fiscal_year_id"])
        if not fy or fy.entity != data["company"]:
            raise BudgetError(_("Año fiscal no válido para la compañía."))

        # Validar duplicidad de código
        query = database.session.query(Budget).filter_by(
            company=data["company"],
            ledger_id=data["ledger_id"],
            fiscal_year_id=data["fiscal_year_id"],
            budget_code=data["budget_code"],
        )
        if exclude_id:
            query = query.filter(Budget.id != exclude_id)

        if query.first():
            raise BudgetError(_("El código de presupuesto ya existe para este año fiscal y libro."))

    def _validate_line_data(self, budget: Budget, data: Dict[str, Any], exclude_line_id: Optional[str] = None):
        """Valida datos de una línea de presupuesto."""
        self._validate_line_account(budget, data)
        self._validate_line_cost_center(budget, data)
        self._validate_line_period(budget, data)
        self._validate_line_business_unit(budget, data)
        self._validate_line_project(budget, data)
        self._validate_line_uniqueness(budget, data, exclude_line_id)

    def _validate_line_account(self, budget: Budget, data: Dict[str, Any]) -> None:
        account = database.session.get(Accounts, data["account_id"])
        if not account or account.entity != budget.company:
            raise BudgetError(_("Cuenta contable no válida."))
        if account.group:
            raise BudgetError(_("No se puede presupuestar en una cuenta agrupadora."))

    def _validate_line_cost_center(self, budget: Budget, data: Dict[str, Any]) -> None:
        cc = database.session.get(CostCenter, data["cost_center_id"])
        if not cc or cc.entity != budget.company:
            raise BudgetError(_("Centro de costo no válido."))

    def _validate_line_period(self, budget: Budget, data: Dict[str, Any]) -> None:
        period = database.session.get(AccountingPeriod, data["period_id"])
        if not period or period.fiscal_year_id != budget.fiscal_year_id:
            raise BudgetError(_("El período no pertenece al año fiscal del presupuesto."))

    def _validate_line_business_unit(self, budget: Budget, data: Dict[str, Any]) -> None:
        unit_id = data.get("business_unit_id")
        if not unit_id:
            return
        unit = database.session.get(Unit, unit_id)
        if not unit or unit.entity != budget.company:
            raise BudgetError(_("Unidad de negocio no válida."))

    def _validate_line_project(self, budget: Budget, data: Dict[str, Any]) -> None:
        project_id = data.get("project_id")
        if not project_id:
            return
        project = database.session.get(Project, project_id)
        if not project or project.entity != budget.company:
            raise BudgetError(_("Proyecto no válido."))

    def _validate_line_uniqueness(self, budget: Budget, data: Dict[str, Any], exclude_line_id: Optional[str] = None) -> None:
        business_unit_id = data.get("business_unit_id")
        project_id = data.get("project_id")

        query = select(BudgetLine).where(
            BudgetLine.budget_id == budget.id,
            BudgetLine.account_id == data["account_id"],
            BudgetLine.cost_center_id == data["cost_center_id"],
            BudgetLine.period_id == data["period_id"],
            (
                BudgetLine.business_unit_id.is_(None)
                if business_unit_id is None
                else BudgetLine.business_unit_id == business_unit_id
            ),
            BudgetLine.project_id.is_(None) if project_id is None else BudgetLine.project_id == project_id,
        )
        if exclude_line_id:
            query = query.where(BudgetLine.id != exclude_line_id)

        existing = (
            database.session.execute(query.with_for_update().execution_options(populate_existing=True)).scalars().first()
        )
        if existing:
            raise BudgetError(_("Ya existe una línea para esta combinación de dimensiones y período."))

    def get_budget_totals(self, budget_id: str) -> Dict[str, Decimal]:
        """Obtiene totales del presupuesto agrupados por período."""
        from sqlalchemy import func

        results = (
            database.session.query(BudgetLine.period_id, func.sum(BudgetLine.amount))
            .filter_by(budget_id=budget_id)
            .group_by(BudgetLine.period_id)
            .all()
        )
        return dict(results)

    def resolve_expense_account(self, item_code: str, company: str) -> Accounts | None:
        """Resuelve la cuenta de gastos para un artículo y compañía."""
        from cacao_accounting.database import ItemAccount, CompanyDefaultAccount, Accounts

        if item_code:
            item_acc = database.session.query(ItemAccount).filter_by(item_code=item_code, company=company).first()
            if item_acc and item_acc.expense_account_id:
                acc = database.session.query(Accounts).filter_by(id=item_acc.expense_account_id).first()
                if acc:
                    return acc
        defaults = database.session.query(CompanyDefaultAccount).filter_by(company=company).first()
        if defaults and defaults.default_expense:
            acc = database.session.query(Accounts).filter_by(id=defaults.default_expense).first()
            if acc:
                return acc
        return None

    def resolve_cost_center(self, item_code: str, company: str, supplier_id: str | None = None) -> CostCenter | None:
        """Resuelve el centro de costos para un artículo, compañía y proveedor opcional."""
        from cacao_accounting.database import ItemAccount, CompanyParty, CostCenter

        if item_code:
            item_acc = database.session.query(ItemAccount).filter_by(item_code=item_code, company=company).first()
            if item_acc and item_acc.cost_center_code:
                cc = database.session.query(CostCenter).filter_by(code=item_acc.cost_center_code, entity=company).first()
                if cc:
                    return cc
        if supplier_id:
            cp = database.session.query(CompanyParty).filter_by(party_id=supplier_id, company=company).first()
            if cp and cp.default_cost_center:
                cc = database.session.query(CostCenter).filter_by(code=cp.default_cost_center, entity=company).first()
                if cc:
                    return cc
        consulta = database.session.query(CostCenter).filter_by(entity=company, group=False, active=True, enabled=True)
        canonical = consulta.filter_by(code="MAIN").first()
        if canonical:
            return canonical
        # Compatibilidad con bases que aún conservan otro default posteable.
        return consulta.filter_by(default=True).order_by(CostCenter.code).first()

    @staticmethod
    def _no_budget_result(amount: Decimal) -> Dict[str, Any]:
        """Retorna resultado cuando no hay período presupuestario activo."""
        return {
            "exceeded": False,
            "budget": Decimal("0"),
            "committed": Decimal("0"),
            "available": Decimal("0"),
            "requested": amount,
            "excess": Decimal("0"),
        }

    @staticmethod
    def _resolve_account_id(company: str, account_id: str) -> str:
        """Resuelve el ID de cuenta por código o ID."""
        from cacao_accounting.database import Accounts

        acc = (
            database.session.query(Accounts)
            .filter(Accounts.entity == company, (Accounts.id == account_id) | (Accounts.code == account_id))
            .first()
        )
        return acc.id if acc else account_id

    @staticmethod
    def _resolve_cost_center_id(company: str, cost_center_id: str) -> str:
        """Resuelve el ID de centro de costo por código o ID."""
        from cacao_accounting.database import CostCenter

        cc = (
            database.session.query(CostCenter)
            .filter(CostCenter.entity == company, (CostCenter.id == cost_center_id) | (CostCenter.code == cost_center_id))
            .first()
        )
        return cc.id if cc else cost_center_id

    @staticmethod
    def _resolve_primary_ledger(company: str, ledger_id: str | None) -> str | None:
        """Resuelve el ledger primario si no se proporciona uno explícito."""
        if ledger_id:
            return ledger_id
        from cacao_accounting.database import Book

        primary_book = (
            database.session.query(Book)
            .filter(
                Book.entity == company,
                Book.status == "activo",
            )
            .order_by(Book.is_primary.desc(), Book.code)
            .first()
        )
        return primary_book.id if primary_book else None

    @staticmethod
    def _sum_budget_amount(
        budget_ids: list,
        resolved_account_id: str,
        resolved_cost_center_id: str,
        period_id: str,
        business_unit_id: str | None = None,
        project_id: str | None = None,
    ) -> Decimal:
        """Suma los montos de las líneas de presupuesto para una combinación dada."""
        if not budget_ids:
            return Decimal("0")
        from cacao_accounting.database import BudgetLine

        lines = database.session.query(BudgetLine).filter(
            BudgetLine.budget_id.in_(budget_ids),
            BudgetLine.account_id == resolved_account_id,
            BudgetLine.cost_center_id == resolved_cost_center_id,
            BudgetLine.period_id == period_id,
        )
        # A missing dimension means a global transaction, not an aggregate of
        # every dimension-specific budget.  Otherwise a project-only budget
        # could authorize an unrelated transaction without that project.
        lines = lines.filter(
            BudgetLine.business_unit_id.is_(None)
            if business_unit_id is None
            else BudgetLine.business_unit_id == business_unit_id
        )
        lines = lines.filter(BudgetLine.project_id.is_(None) if project_id is None else BudgetLine.project_id == project_id)
        return sum(line.amount for line in lines.all())

    @staticmethod
    def _compute_committed_amount(
        company: str,
        period_id: str,
        resolved_account_id: str,
        resolved_ledger_id: str | None,
        cost_center_code: str | None,
        unit_code: str | None = None,
        project_code: str | None = None,
    ) -> Decimal:
        """Calcula el monto comprometido a partir de asientos contables reales."""
        from cacao_accounting.database import Accounts, GLEntry
        from cacao_accounting.cancellation_scope import effective_gl_scope
        from cacao_accounting.reportes.services import (
            account_classification_is_debit_positive,
            normalize_account_classification,
        )

        gl_query = (
            database.session.query(GLEntry.debit, GLEntry.credit, Accounts.classification, Accounts.account_type)
            .join(Accounts, GLEntry.account_id == Accounts.id)
            .filter(
                GLEntry.company == company,
                GLEntry.accounting_period_id == period_id,
                GLEntry.account_id == resolved_account_id,
                *effective_gl_scope(),
                GLEntry.is_fiscal_year_closing.is_(False),
            )
        )
        if resolved_ledger_id:
            gl_query = gl_query.filter(GLEntry.ledger_id == resolved_ledger_id)
        if cost_center_code:
            gl_query = gl_query.filter(GLEntry.cost_center_code == cost_center_code)
        if unit_code:
            gl_query = gl_query.filter(GLEntry.unit_code == unit_code)
        if project_code:
            gl_query = gl_query.filter(GLEntry.project_code == project_code)

        committed = Decimal("0")
        for entry in gl_query.all():
            classification = normalize_account_classification(entry.classification, entry.account_type)
            if account_classification_is_debit_positive(classification):
                committed += entry.debit - entry.credit
            else:
                committed += entry.credit - entry.debit
        return committed

    def validate_transaction(
        self,
        company: str,
        date_val: datetime | date,
        account_id: str,
        cost_center_id: str,
        amount: Decimal,
        document_id: str,
        document_type: str,
        ledger_id: str | None = None,
        business_unit_id: str | None = None,
        project_id: str | None = None,
    ) -> Dict[str, Any]:
        """Valida si una transacción excede el presupuesto disponible.

        Retorna un diccionario con exceeded, budget, committed, available, requested y excess.
        """
        del document_id, document_type
        from cacao_accounting.database import AccountingPeriod, Budget

        if hasattr(date_val, "date"):
            date_val = date_val.date()  # type: ignore

        period = (
            database.session.query(AccountingPeriod)
            .filter(
                AccountingPeriod.entity == company,
                AccountingPeriod.start <= date_val,
                AccountingPeriod.end >= date_val,
                AccountingPeriod.enabled.is_(True),
            )
            .first()
        )
        if not period:
            return self._no_budget_result(amount)

        resolved_account_id = self._resolve_account_id(company, account_id)
        resolved_cost_center_id = self._resolve_cost_center_id(company, cost_center_id)
        resolved_ledger_id = self._resolve_primary_ledger(company, ledger_id)
        unit = database.session.get(Unit, business_unit_id) if business_unit_id else None
        project = database.session.get(Project, project_id) if project_id else None
        if business_unit_id and (not unit or unit.entity != company):
            raise BudgetError(_("Unidad de negocio no válida."))
        if project_id and (not project or project.entity != company):
            raise BudgetError(_("Proyecto no válido."))

        budgets = database.session.query(Budget).filter_by(
            company=company, fiscal_year_id=period.fiscal_year_id, status="approved"
        )
        if resolved_ledger_id:
            budgets = budgets.filter_by(ledger_id=resolved_ledger_id)
        budget_ids = [b.id for b in budgets.all()]

        budget_amount = self._sum_budget_amount(
            budget_ids, resolved_account_id, resolved_cost_center_id, period.id, business_unit_id, project_id
        )

        cc = database.session.get(CostCenter, resolved_cost_center_id)
        committed_amount = self._compute_committed_amount(
            company,
            period.id,
            resolved_account_id,
            resolved_ledger_id,
            cc.code if cc else None,
            unit.code if unit else None,
            project.code if project else None,
        )

        available_amount = budget_amount - committed_amount
        exceeded = amount > available_amount
        excess = (amount - available_amount) if exceeded else Decimal("0")

        return {
            "exceeded": exceeded,
            "budget": budget_amount,
            "committed": committed_amount,
            "available": available_amount,
            "requested": amount,
            "excess": excess,
        }
