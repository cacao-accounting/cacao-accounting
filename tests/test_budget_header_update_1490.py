# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1490: la edición de un presupuesto persiste libro y año fiscal.

El formulario permite cambiar compañía, libro y año fiscal mientras el
presupuesto no tiene líneas; el servicio debe guardar esos valores validados y
seguir bloqueándolos cuando ya existen líneas.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.budget_service import BudgetError, BudgetService
from cacao_accounting.database import (
    Accounts,
    Book,
    Budget,
    BudgetLine,
    CostCenter,
    Entity,
    FiscalYear,
    database,
)


def _escenario_destino() -> tuple[Entity, Book, FiscalYear]:
    """Compañía B con libro USD y año fiscal propios."""
    suffix = uuid4().hex[:6]
    entity = Entity(
        code=f"B{suffix[:6]}",
        name="Compañía B",
        company_name=f"Compañía B {suffix}",
        tax_id=f"TAX-B-{suffix}",
        currency="USD",
        enabled=True,
    )
    database.session.add(entity)
    database.session.flush()
    book = Book(
        entity=entity.code,
        code=f"BOOK-B-{suffix}",
        name="Libro B",
        status="activo",
        currency="USD",
        is_primary=True,
    )
    fiscal_year = FiscalYear(
        id=f"FY-B-{suffix}",
        entity=entity.code,
        name="2026 B",
        year_start_date=date(2026, 1, 1),
        year_end_date=date(2026, 12, 31),
        is_closed=False,
    )
    database.session.add_all([book, fiscal_year])
    database.session.flush()
    return entity, book, fiscal_year


def _crear_presupuesto(code: str) -> Budget:
    """Crea un presupuesto borrador en la compañía y libro primarios."""
    return BudgetService().create_budget(
        {
            "company": "cacao",
            "ledger_id": database.session.execute(select(Book.id).filter_by(code="DEFAULT_BOOK")).scalar_one(),
            "fiscal_year_id": "FY2026",
            "budget_code": code,
            "name": "Presupuesto original",
            "description": "Antes",
            "currency_id": "NIO",
        },
        "admin",
    )


def _datos_destino(entity: Entity, book: Book, fiscal_year: FiscalYear, code: str) -> dict[str, str]:
    return {
        "company": entity.code,
        "ledger_id": book.id,
        "fiscal_year_id": fiscal_year.id,
        "budget_code": code,
        "name": "Presupuesto destino",
        "description": "Después",
        "currency_id": "USD",
    }


def test_edicion_vacia_persiste_compania_libro_y_anio(entorno_contable_aislado):
    """Cambiar el encabezado de un borrador vacío guarda los cuatro campos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        entity, book, fiscal_year = _escenario_destino()
        budget = _crear_presupuesto(f"B-{uuid4().hex[:6]}")

        updated = BudgetService().update_budget(
            budget.id,
            _datos_destino(entity, book, fiscal_year, budget.budget_code),
            "admin",
        )

        persisted = database.session.get(Budget, budget.id)
        assert persisted is not None
        assert updated.company == entity.code
        assert persisted.company == entity.code
        assert persisted.ledger_id == book.id
        assert persisted.fiscal_year_id == fiscal_year.id
        assert persisted.currency_id == "USD"
        assert persisted.name == "Presupuesto destino"


@pytest.mark.parametrize("campo", ["company", "ledger_id", "fiscal_year_id"])
def test_edicion_con_lineas_rechaza_cambiar_campo_estructural(entorno_contable_aislado, campo):
    """Con líneas, cada campo estructural del encabezado es inmutable."""
    app = entorno_contable_aislado.app
    with app.app_context():
        entity, _, _ = _escenario_destino()
        budget = _crear_presupuesto(f"B-{uuid4().hex[:6]}")
        data = {
            "company": "cacao",
            "ledger_id": budget.ledger_id,
            "fiscal_year_id": budget.fiscal_year_id,
            "budget_code": budget.budget_code,
            "name": budget.name,
            "description": budget.description,
            "currency_id": budget.currency_id,
        }
        if campo == "company":
            data[campo] = entity.code
        elif campo == "ledger_id":
            ledger = Book(
                entity="cacao",
                code=f"BOOK-{uuid4().hex[:6]}",
                name="Libro alternativo",
                status="activo",
                currency="NIO",
            )
            database.session.add(ledger)
            database.session.flush()
            data[campo] = ledger.id
        else:
            alternate_year = FiscalYear(
                id=f"FY-{uuid4().hex[:6]}",
                entity="cacao",
                name="2027",
                year_start_date=date(2027, 1, 1),
                year_end_date=date(2027, 12, 31),
                is_closed=False,
            )
            database.session.add(alternate_year)
            database.session.flush()
            data[campo] = alternate_year.id

        account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        center = CostCenter(
            entity="cacao",
            code=f"CC{uuid4().hex[:5]}",
            name="Centro 1490",
            active=True,
            enabled=True,
            default=False,
            group=False,
        )
        database.session.add(center)
        database.session.flush()
        database.session.add(
            BudgetLine(
                budget_id=budget.id,
                account_id=account.id,
                cost_center_id=center.id,
                period_id="P2026-05",
                amount=Decimal("100"),
            )
        )
        database.session.flush()

        with pytest.raises(BudgetError, match="ya tiene líneas"):
            BudgetService().update_budget(budget.id, data, "admin")

        persisted = database.session.get(Budget, budget.id)
        assert persisted is not None
        assert (persisted.company, persisted.ledger_id, persisted.fiscal_year_id) == (
            "cacao",
            budget.ledger_id,
            "FY2026",
        )
        assert (persisted.budget_code, persisted.name, persisted.description, persisted.currency_id) == (
            budget.budget_code,
            "Presupuesto original",
            "Antes",
            "NIO",
        )
