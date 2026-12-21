# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1785: el reporte Real vs Presupuesto solo expone presupuestos aprobados.

Un presupuesto en borrador debe devolver el reporte vacío, incluso si se
invoca con su id; uno aprobado conserva su estructura y sus cifras. La
regresión cubre ambos estados con datos reales de línea presupuestaria.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from uuid import uuid4

import pytest

from cacao_accounting.contabilidad.journal_service import create_journal_draft, submit_journal
from cacao_accounting.contabilidad.budget_report_service import BudgetReportService
from cacao_accounting.database import (
    Accounts,
    AccountingPeriod,
    Book,
    Budget,
    BudgetLine,
    CostCenter,
    Entity,
    FiscalYear,
    User,
    database,
)


class _ReportRows(HTMLParser):
    """Collect visible cells from report-table rows."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None and data.strip():
            self._cell.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._row is not None and self._cell is not None:
            self._row.append(" ".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


@pytest.fixture
def presupuestos(entorno_contable_aislado, request):
    """Crea presupuestos aislados con una línea real cada uno."""
    app = entorno_contable_aislado.app
    # #1785: la gestión de presupuesto es una función de Cloud. El escenario
    # fuerza ese modo para cubrir las rutas también en la corrida desktop, donde
    # el blueprint las desvía a la portada de contabilidad.
    previous_mode_present = "MODO_ESCRITORIO" in app.config
    previous_mode = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = False

    def _restore_mode() -> None:
        if previous_mode_present:
            app.config["MODO_ESCRITORIO"] = previous_mode
        else:
            app.config.pop("MODO_ESCRITORIO", None)

    request.addfinalizer(_restore_mode)
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        centro = CostCenter(
            entity="cacao",
            code=f"CC{sufijo}",
            name=f"Centro {sufijo}",
            active=True,
            enabled=True,
        )
        database.session.add(centro)
        database.session.flush()
        book_id = database.session.execute(database.select(Book.id).filter_by(code="DEFAULT_BOOK")).scalar_one()
        fiscal_id = database.session.execute(database.select(FiscalYear.id).filter_by(id="FY2026")).scalar_one()
        period_id = database.session.execute(database.select(AccountingPeriod.id).filter_by(id="P2026-05")).scalar_one()
        admin_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()
        cuenta = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        comunes = {
            "company": "cacao",
            "ledger_id": book_id,
            "fiscal_year_id": fiscal_id,
            "currency_id": "NIO",
            "name": f"Presupuesto {sufijo}",
        }
        borrador = Budget(budget_code=f"BOR-{sufijo}", status="draft", **comunes)
        aprobado = Budget(
            budget_code=f"APR-{sufijo}",
            status="approved",
            approved_by=admin_id,
            approved_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
            **comunes,
        )
        database.session.add_all([borrador, aprobado])
        database.session.flush()
        for presupuesto in (borrador, aprobado):
            database.session.add(
                BudgetLine(
                    budget_id=presupuesto.id,
                    account_id=cuenta.id,
                    cost_center_id=centro.id,
                    period_id=period_id,
                    amount=Decimal("1200"),
                    description=f"Línea {presupuesto.status}",
                )
            )
        database.session.commit()
        return {
            "app": app,
            "borrador": borrador.id,
            "aprobado": aprobado.id,
            "ledger": book_id,
            "fiscal": fiscal_id,
        }


def _filtros(presupuesto_id: str, datos: dict[str, str]) -> dict[str, str]:
    """Filtros completos para resolver un presupuesto concreto."""
    return {
        "company": "cacao",
        "budget_id": presupuesto_id,
        "ledger_id": datos["ledger"],
        "fiscal_year_id": datos["fiscal"],
        "period_from_id": "P2026-05",
        "period_to_id": "P2026-05",
        "granularity": "month",
    }


def _cliente(app):
    """Autentica al administrador de la aplicación aislada."""
    from sqlalchemy import inspect

    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(inspect(admin).identity[0])
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def test_presupuesto_en_borrador_devuelve_reporte_vacio(presupuestos):
    """Aunque el id exista, un presupuesto no aprobado no expone cifras."""
    with presupuestos["app"].app_context():
        reporte = BudgetReportService().get_real_vs_budget_report(_filtros(presupuestos["borrador"], presupuestos))

    assert reporte.rows == []
    assert reporte.columns == []
    assert reporte.totals == {}


def test_ruta_de_borrador_no_responde_500(presupuestos):
    """La ruta informa que el presupuesto no está aprobado en vez de fallar."""
    response = _cliente(presupuestos["app"]).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string=_filtros(presupuestos["borrador"], presupuestos),
        follow_redirects=True,
    )

    assert response.status_code != 500
    assert "aprobado" in response.get_data(as_text=True).lower()


def test_presupuesto_aprobado_expone_estructura_y_cifras(presupuestos):
    """El presupuesto aprobado sí construye el reporte con su moneda y línea."""
    with presupuestos["app"].app_context():
        reporte = BudgetReportService().get_real_vs_budget_report(_filtros(presupuestos["aprobado"], presupuestos))

    assert reporte.ledger_currency == "NIO"
    assert len(reporte.rows) == 1
    row = reporte.rows[0].values
    assert (row["account_code"], row["budget"], row["actual"], row["variance"], row["variance_pct"]) == (
        "5201",
        Decimal("1200.0000"),
        Decimal("0.0000"),
        Decimal("-1200.0000"),
        Decimal("-100.0"),
    )
    assert reporte.totals == {
        "budget": Decimal("1200.0000"),
        "actual": Decimal("0.0000"),
        "variance": Decimal("-1200.0000"),
    }


def test_rango_de_cuentas_filtra_presupuesto_en_servicio_y_ruta(presupuestos):
    """The selected account range constrains budget and actual rows before report totals."""
    app = presupuestos["app"]
    with app.app_context():
        source_line = database.session.execute(
            database.select(BudgetLine).filter_by(budget_id=presupuestos["aprobado"])
        ).scalar_one()
        source_line.amount = Decimal("50")
        sales_account = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        database.session.add(
            BudgetLine(
                budget_id=presupuestos["aprobado"],
                account_id=sales_account.id,
                cost_center_id=source_line.cost_center_id,
                period_id=source_line.period_id,
                amount=Decimal("100"),
                description="Cuenta dentro del rango",
            )
        )
        database.session.commit()
        user_id = database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one()
        cost_center_code = database.session.execute(
            database.select(CostCenter.code).filter_by(id=source_line.cost_center_id)
        ).scalar_one()

        def _post_journal(lines: list[dict[str, str]]) -> None:
            journal = create_journal_draft(
                {
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "books": ["DEFAULT_BOOK"],
                    "transaction_currency": "NIO",
                    "base_currency": "NIO",
                    "exchange_rate": "1",
                    "lines": lines,
                },
                user_id=str(user_id),
                assign_identifier=False,
            )
            submit_journal(journal.id, user_id=str(user_id))

        _post_journal(
            [
                {"order": 1, "account": "1101", "debit": "100", "credit": ""},
                {
                    "order": 2,
                    "account": "4101",
                    "debit": "",
                    "credit": "100",
                    "cost_center": cost_center_code,
                },
            ]
        )
        _post_journal(
            [
                {
                    "order": 1,
                    "account": "5201",
                    "debit": "50",
                    "credit": "",
                    "cost_center": cost_center_code,
                },
                {"order": 2, "account": "1101", "debit": "", "credit": "50"},
            ]
        )

        filters = {
            **_filtros(presupuestos["aprobado"], presupuestos),
            "account_from": "4101",
            "account_to": "4101",
        }
        reporte = BudgetReportService().get_real_vs_budget_report(filters)

    assert [row.values["account_code"] for row in reporte.rows] == ["4101"]
    assert reporte.totals["budget"] == Decimal("100.0000")
    assert reporte.totals["actual"] == Decimal("100.0000")

    response = _cliente(app).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string={"company": "cacao", **filters},
    )
    assert response.status_code == 200
    parser = _ReportRows()
    parser.feed(response.get_data(as_text=True))
    assert len(parser.rows) == 1
    assert parser.rows[0][1] == "4101"
    assert parser.rows[0][6:10] == ["100.00", "100.00", "0.00", "0.00%"]


def test_limites_parciales_de_periodo_filtran_servicio_y_ruta(presupuestos):
    """A single open period bound filters budget lines in both report entry points."""
    app = presupuestos["app"]
    with app.app_context():
        source_line = database.session.execute(
            database.select(BudgetLine).filter_by(budget_id=presupuestos["aprobado"])
        ).scalar_one()
        extra_periods = (
            ("P2026-04", date(2026, 4, 1), date(2026, 4, 30), Decimal("100")),
            ("P2026-06", date(2026, 6, 1), date(2026, 6, 30), Decimal("200")),
        )
        for period_id, start, end, _amount in extra_periods:
            if database.session.get(AccountingPeriod, period_id) is None:
                database.session.add(
                    AccountingPeriod(
                        id=period_id,
                        entity="cacao",
                        fiscal_year_id=presupuestos["fiscal"],
                        name=period_id,
                        start=start,
                        end=end,
                        enabled=True,
                        is_closed=False,
                    )
                )
        database.session.flush()
        for period_id, _start, _end, amount in extra_periods:
            database.session.add(
                BudgetLine(
                    budget_id=presupuestos["aprobado"],
                    account_id=source_line.account_id,
                    cost_center_id=source_line.cost_center_id,
                    period_id=period_id,
                    amount=amount,
                    description=f"Línea {period_id}",
                )
            )
        database.session.commit()

        filters = _filtros(presupuestos["aprobado"], presupuestos)
        filters.update(period_from_id="P2026-05", period_to_id=None)
        reporte_desde = BudgetReportService().get_real_vs_budget_report(filters)
        desde_por_periodo = {row.values["period_group"]: row.values["budget"] for row in reporte_desde.rows}
        assert desde_por_periodo == {"Mayo 2026": Decimal("1200.0000"), "P2026-06": Decimal("200.0000")}
        assert reporte_desde.totals["budget"] == Decimal("1400.0000")

        filters.update(period_from_id=None, period_to_id="P2026-05")
        reporte_hasta = BudgetReportService().get_real_vs_budget_report(filters)

    hasta_por_periodo = {row.values["period_group"]: row.values["budget"] for row in reporte_hasta.rows}
    assert hasta_por_periodo == {"P2026-04": Decimal("100.0000"), "Mayo 2026": Decimal("1200.0000")}
    assert reporte_hasta.totals["budget"] == Decimal("1300.0000")

    filtros_http = _filtros(presupuestos["aprobado"], presupuestos)
    filtros_http["period_from_id"] = "P2026-05"
    filtros_http.pop("period_to_id")
    response = _cliente(app).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string={"company": "cacao", **filtros_http},
    )

    assert response.status_code == 200
    parser = _ReportRows()
    parser.feed(response.get_data(as_text=True))
    assert [(row[0], row[7]) for row in parser.rows] == [
        ("Mayo 2026", "1,200.00"),
        ("P2026-06", "200.00"),
    ]


def test_reporte_http_con_datos_renderiza_var_porcentaje(presupuestos):
    """El encabezado con datos no activa la interpolación gettext de ``Var %``."""
    response = _cliente(presupuestos["app"]).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string=_filtros(presupuestos["aprobado"], presupuestos),
    )

    assert response.status_code == 200
    parser = _ReportRows()
    parser.feed(response.get_data(as_text=True))
    assert len(parser.rows) == 1
    assert parser.rows[0][1] == "5201"
    assert parser.rows[0][9] == "-100.00%"


@pytest.mark.parametrize("bound", ["period_from_id", "period_to_id"])
def test_reporte_rechaza_periodo_inexistente(presupuestos, bound):
    """Un ID ausente no amplía el rango a todo el calendario."""
    filters = _filtros(presupuestos["aprobado"], presupuestos)
    filters[bound] = "P2026-INEXISTENTE"

    with presupuestos["app"].app_context(), pytest.raises(ValueError, match="No existe el periodo contable"):
        BudgetReportService().get_real_vs_budget_report(filters)

    response = _cliente(presupuestos["app"]).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string=filters,
    )
    assert response.status_code == 400


@pytest.mark.parametrize("bound", ["period_from_id", "period_to_id"])
def test_reporte_rechaza_periodo_de_otra_compania(presupuestos, bound):
    """Un período existente fuera de la compañía no se acepta como límite."""
    app = presupuestos["app"]
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        database.session.add(
            Entity(
                code=f"Z{sufijo}",
                name=f"Compañía {sufijo}",
                company_name=f"Compañía {sufijo} SA",
                tax_id=f"TAX-{sufijo}",
                currency="NIO",
                enabled=True,
                status="activo",
            )
        )
        database.session.flush()
        periodo = AccountingPeriod(
            entity=f"Z{sufijo}",
            name=f"PER-{sufijo}",
            start=date(2026, 5, 1),
            end=date(2026, 5, 31),
            enabled=True,
            is_closed=False,
        )
        database.session.add(periodo)
        database.session.commit()
        periodo_id = periodo.id
        filters = _filtros(presupuestos["aprobado"], presupuestos)
        filters[bound] = periodo_id

        with pytest.raises(ValueError, match="no pertenece a la compañía"):
            BudgetReportService().get_real_vs_budget_report(filters)

    response = _cliente(app).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string=filters,
    )
    assert response.status_code == 400


def test_reporte_rechaza_periodo_de_otro_anio_fiscal(presupuestos):
    """La compañía correcta no basta si el período no está en el calendario solicitado."""
    app = presupuestos["app"]
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        otro_anio = FiscalYear(
            id=f"FY-{sufijo}",
            entity="cacao",
            name=f"Otro {sufijo}",
            year_start_date=date(2025, 1, 1),
            year_end_date=date(2025, 12, 31),
            is_closed=False,
        )
        database.session.add(otro_anio)
        database.session.flush()
        periodo = AccountingPeriod(
            entity="cacao",
            fiscal_year_id=otro_anio.id,
            name=f"PER-{sufijo}",
            start=date(2025, 5, 1),
            end=date(2025, 5, 31),
            enabled=True,
            is_closed=False,
        )
        database.session.add(periodo)
        database.session.commit()
        filters = _filtros(presupuestos["aprobado"], presupuestos)
        filters["period_from_id"] = periodo.id

        with pytest.raises(ValueError, match="no pertenece al año fiscal"):
            BudgetReportService().get_real_vs_budget_report(filters)


def test_reporte_rechaza_rango_invertido(presupuestos):
    """El extremo inicial posterior al final se rechaza antes de consultar cifras."""
    app = presupuestos["app"]
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        for periodo_id, start, end in (
            (f"P-INI-{sufijo}", date(2026, 6, 1), date(2026, 6, 30)),
            (f"P-FIN-{sufijo}", date(2026, 4, 1), date(2026, 4, 30)),
        ):
            database.session.add(
                AccountingPeriod(
                    id=periodo_id,
                    entity="cacao",
                    fiscal_year_id=presupuestos["fiscal"],
                    name=periodo_id,
                    start=start,
                    end=end,
                    enabled=True,
                    is_closed=False,
                )
            )
        database.session.commit()
        filters = _filtros(presupuestos["aprobado"], presupuestos)
        filters.update(period_from_id=f"P-INI-{sufijo}", period_to_id=f"P-FIN-{sufijo}")

        with pytest.raises(ValueError, match="inicial no puede ser posterior"):
            BudgetReportService().get_real_vs_budget_report(filters)

    response = _cliente(app).get(
        "/accounting/presupuestos/report/real-vs-budget",
        query_string=filters,
    )
    assert response.status_code == 400
