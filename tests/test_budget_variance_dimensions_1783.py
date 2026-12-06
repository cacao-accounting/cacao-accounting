# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1783: la variación presupuestaria respeta dimensiones y saldo normal.

``get_budget_variance()`` sumaba ``debit - credit`` para toda cuenta y no
filtraba unidad/proyecto, duplicando el real por línea y mostrando importes
negativos en cuentas de saldo acreedor.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Accounts,
    Budget,
    BudgetLine,
    CostCenter,
    Currency,
    GLEntry,
    Project,
    Unit,
    database,
)
from cacao_accounting.reportes.services import FinancialReportFilters, get_budget_variance

FECHA = date(2026, 5, 20)


def _contexto(aplicacion, entorno) -> dict[str, str]:
    """Resuelve identificadores primitivos del escenario contable."""
    with aplicacion.app_context():
        libro = database.session.merge(entorno.book_primary)
        periodo = database.session.merge(entorno.period)
        return {"ledger": libro.id, "period": periodo.id, "fiscal_year": periodo.fiscal_year_id}


def _dimensiones(aplicacion) -> dict[str, str]:
    """Crea centro de costo, dos unidades y dos proyectos de la compañía."""
    sufijo = uuid4().hex[:6].upper()
    with aplicacion.app_context():
        centro = CostCenter(code=f"CC-{sufijo}", name=f"Centro {sufijo}", entity="cacao")
        unidad_a = Unit(code=f"UA-{sufijo}", name=f"Unidad A {sufijo}", entity="cacao", enabled=True)
        unidad_b = Unit(code=f"UB-{sufijo}", name=f"Unidad B {sufijo}", entity="cacao", enabled=True)
        proyecto_a = Project(code=f"PRA-{sufijo}", name=f"Proyecto A {sufijo}", entity="cacao", enabled=True)
        proyecto_b = Project(code=f"PRB-{sufijo}", name=f"Proyecto B {sufijo}", entity="cacao", enabled=True)
        database.session.add_all([centro, unidad_a, unidad_b, proyecto_a, proyecto_b])
        database.session.commit()
        return {
            "centro": centro.id,
            "unidad_a": unidad_a.id,
            "unidad_b": unidad_b.id,
            "proyecto_a": proyecto_a.id,
            "proyecto_b": proyecto_b.id,
            "codigo_centro": centro.code,
            "codigo_unidad_a": unidad_a.code,
            "codigo_unidad_b": unidad_b.code,
            "codigo_proyecto_a": proyecto_a.code,
            "codigo_proyecto_b": proyecto_b.code,
        }


def _presupuesto(aplicacion, contexto, dimensiones, codigo_cuenta: str, lineas: list[dict]) -> tuple[str, dict]:
    """Crea un presupuesto aprobado con sus líneas en el período del entorno."""
    sufijo = uuid4().hex[:6].upper()
    with aplicacion.app_context():
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code=codigo_cuenta)).scalar_one()
        moneda = database.session.execute(database.select(Currency).filter_by(code="NIO")).scalar_one()
        presupuesto = Budget(
            company="cacao",
            ledger_id=contexto["ledger"],
            fiscal_year_id=contexto["fiscal_year"],
            budget_code=f"BP-{sufijo}",
            name=f"Presupuesto {sufijo}",
            currency_id=moneda.code,
            status="approved",
        )
        database.session.add(presupuesto)
        database.session.flush()
        for linea in lineas:
            database.session.add(
                BudgetLine(
                    budget_id=presupuesto.id,
                    account_id=cuenta.id,
                    cost_center_id=dimensiones["centro"],
                    period_id=contexto["period"],
                    amount=Decimal(linea["importe"]),
                    business_unit_id=linea.get("unit"),
                    project_id=linea.get("project"),
                )
            )
        database.session.commit()
        return presupuesto.budget_code, {"cuenta": cuenta.id, "codigo": cuenta.code}


def _asiento(
    aplicacion,
    contexto,
    cuenta: dict,
    *,
    debit: str,
    credit: str,
    cost_center_code: str,
    unit_code: str | None = None,
    project_code: str | None = None,
) -> None:
    """Registra un asiento GL con las dimensiones indicadas."""
    with aplicacion.app_context():
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=contexto["ledger"],
                account_id=cuenta["cuenta"],
                account_code=cuenta["codigo"],
                voucher_type="journal_entry",
                voucher_id=f"JE-{uuid4().hex[:10]}",
                posting_date=FECHA,
                debit=Decimal(debit),
                credit=Decimal(credit),
                cost_center_code=cost_center_code,
                unit_code=unit_code,
                project_code=project_code,
                is_cancelled=False,
            )
        )
        database.session.commit()


def _filtros(contexto, budget_code: str) -> FinancialReportFilters:
    return FinancialReportFilters(company="cacao", accounting_period=contexto["period"], budget_code=budget_code)


def test_la_variacion_separa_unidad_y_no_duplica_el_real(entorno_contable):
    """Cada fila toma solo su unidad y el total real no se duplica."""
    aplicacion = entorno_contable.app
    contexto = _contexto(aplicacion, entorno_contable)
    dimensiones = _dimensiones(aplicacion)
    codigo, cuenta = _presupuesto(
        aplicacion,
        contexto,
        dimensiones,
        "5201",
        [
            {"importe": "200", "unit": dimensiones["unidad_a"]},
            {"importe": "800", "unit": dimensiones["unidad_b"]},
        ],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="100",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        unit_code=dimensiones["codigo_unidad_a"],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="900",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        unit_code=dimensiones["codigo_unidad_b"],
    )

    reporte = get_budget_variance(_filtros(contexto, codigo))

    por_presupuesto = {
        row.values["budget_amount"]: (
            row.values["actual_amount"],
            row.values["variance"],
            row.values["utilization_pct"],
        )
        for row in reporte.rows
    }
    assert por_presupuesto == {
        Decimal("200"): (Decimal("100"), Decimal("-100"), Decimal("50")),
        Decimal("800"): (Decimal("900"), Decimal("100"), Decimal("112.5")),
    }
    assert reporte.totals["actual"] == Decimal("1000")
    assert reporte.totals["budget"] == Decimal("1000")
    assert reporte.totals["variance"] == Decimal("0")


def test_la_variacion_usa_el_saldo_normal_de_la_cuenta(entorno_contable):
    """Una cuenta de ingresos con crédito 80 presenta real positivo."""
    aplicacion = entorno_contable.app
    contexto = _contexto(aplicacion, entorno_contable)
    dimensiones = _dimensiones(aplicacion)
    codigo, cuenta = _presupuesto(aplicacion, contexto, dimensiones, "4101", [{"importe": "100"}])
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="0",
        credit="80",
        cost_center_code=dimensiones["codigo_centro"],
    )

    reporte = get_budget_variance(_filtros(contexto, codigo))

    fila = reporte.rows[0].values
    assert fila["actual_amount"] == Decimal("80")
    assert fila["variance"] == Decimal("-20")
    assert fila["utilization_pct"] == Decimal("80")


def test_la_linea_sin_dimension_suma_todas_las_unidades(entorno_contable):
    """Sin unidad presupuestada se conserva la política de no filtrar."""
    aplicacion = entorno_contable.app
    contexto = _contexto(aplicacion, entorno_contable)
    dimensiones = _dimensiones(aplicacion)
    codigo, cuenta = _presupuesto(aplicacion, contexto, dimensiones, "5201", [{"importe": "1000"}])
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="100",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        unit_code=dimensiones["codigo_unidad_a"],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="900",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        unit_code=dimensiones["codigo_unidad_b"],
    )

    reporte = get_budget_variance(_filtros(contexto, codigo))

    assert reporte.rows[0].values["actual_amount"] == Decimal("1000")
    assert reporte.rows[0].values["variance"] == Decimal("0")
    assert reporte.rows[0].values["utilization_pct"] == Decimal("100")
    assert reporte.totals == {
        "budget": Decimal("1000"),
        "actual": Decimal("1000"),
        "variance": Decimal("0"),
    }


def test_la_variacion_separa_proyectos_y_no_duplica_el_real(entorno_contable):
    """Cada fila toma solo su proyecto y el total conserva una vez el GL."""
    aplicacion = entorno_contable.app
    contexto = _contexto(aplicacion, entorno_contable)
    dimensiones = _dimensiones(aplicacion)
    codigo, cuenta = _presupuesto(
        aplicacion,
        contexto,
        dimensiones,
        "5201",
        [
            {"importe": "200", "project": dimensiones["proyecto_a"]},
            {"importe": "800", "project": dimensiones["proyecto_b"]},
        ],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="100",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        project_code=dimensiones["codigo_proyecto_a"],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="900",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        project_code=dimensiones["codigo_proyecto_b"],
    )

    reporte = get_budget_variance(_filtros(contexto, codigo))

    por_presupuesto = {
        fila.values["budget_amount"]: (fila.values["actual_amount"], fila.values["variance"]) for fila in reporte.rows
    }
    assert por_presupuesto == {
        Decimal("200"): (Decimal("100"), Decimal("-100")),
        Decimal("800"): (Decimal("900"), Decimal("100")),
    }
    assert reporte.totals["actual"] == Decimal("1000")
    assert reporte.totals["budget"] == Decimal("1000")


def test_la_linea_sin_proyecto_suma_todos_los_proyectos(entorno_contable):
    """Sin proyecto presupuestado se conserva la política de no filtrar."""
    aplicacion = entorno_contable.app
    contexto = _contexto(aplicacion, entorno_contable)
    dimensiones = _dimensiones(aplicacion)
    codigo, cuenta = _presupuesto(aplicacion, contexto, dimensiones, "5201", [{"importe": "1000"}])
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="100",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        project_code=dimensiones["codigo_proyecto_a"],
    )
    _asiento(
        aplicacion,
        contexto,
        cuenta,
        debit="900",
        credit="0",
        cost_center_code=dimensiones["codigo_centro"],
        project_code=dimensiones["codigo_proyecto_b"],
    )

    reporte = get_budget_variance(_filtros(contexto, codigo))

    assert reporte.rows[0].values["actual_amount"] == Decimal("1000")
    assert reporte.totals["actual"] == Decimal("1000")
