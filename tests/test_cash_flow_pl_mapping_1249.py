# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1249: las cuentas de resultado no se mapean a secciones del EFE.

Decisión aprobada (IAS 7): ingresos, costos y gastos alimentan la utilidad
neta. La configuración debe rechazarlos y no mostrarlos como mapeados.
"""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Accounts, Book, CashFlowAccountMapping, Currency, Entity, GLEntry, Modules, database
from cacao_accounting.reportes.cash_flow import (
    _cash_flow_movement_totals,
    get_cash_flow_config_overview,
    load_cash_flow_mappings,
    save_cash_flow_mappings,
    suggest_section,
)


@pytest.fixture
def escenario_pl():
    """Compañía con una cuenta de resultado con movimiento y una de efectivo."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    suffix = uuid4().hex[:6].upper()
    with application.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=True, enabled=True),
                Entity(code="cacao", name="Cacao", company_name="Cacao SA", tax_id="J-1", currency="NIO", enabled=True),
            ]
        )
        database.session.flush()
        cash = Accounts(
            entity="cacao",
            code=f"11{suffix}",
            name="Caja",
            classification="asset",
            account_type="cash",
            active=True,
            enabled=True,
            group=False,
        )
        ingreso = Accounts(
            entity="cacao",
            code=f"41{suffix}",
            name="Ingresos por venta",
            classification="income",
            account_type="income",
            active=True,
            enabled=True,
            group=False,
        )
        gasto = Accounts(
            entity="cacao",
            code=f"52{suffix}",
            name="Gastos operativos",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add_all([cash, ingreso, gasto])
        database.session.flush()
        libro = Book(code=f"L{suffix}"[:10], name="Libro", entity="cacao", currency="NIO", status="activo", is_primary=True)
        database.session.add(libro)
        database.session.flush()
        for cuenta, debe, haber in ((ingreso, "0", "150"), (gasto, "40", "0"), (cash, "110", "0")):
            database.session.add(
                GLEntry(
                    company="cacao",
                    ledger_id=libro.id,
                    account_id=cuenta.id,
                    account_code=cuenta.code,
                    voucher_type="journal_entry",
                    voucher_id=uuid4().hex,
                    debit=debe,
                    credit=haber,
                    posting_date=date(2026, 5, 15),
                )
            )
        database.session.commit()
        ids = {"cash": cash.id, "income": ingreso.id, "expense": gasto.id, "book": libro.id}
    yield application, ids
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_mapeo_rechaza_cuenta_de_resultado(escenario_pl):
    """Guardar una cuenta P&L en una sección no efectivo falla con error controlado."""
    application, ids = escenario_pl
    with application.app_context():
        for seccion in ("operating", "investing", "financing"):
            with pytest.raises(ValueError, match="no se mapean"):
                save_cash_flow_mappings("cacao", {ids["income"]: seccion})
        assert load_cash_flow_mappings("cacao") == {}


def test_mapeo_de_resultado_no_se_persiste_ni_aparece_configurado(escenario_pl):
    """La vista no presenta como mapeada una cuenta de resultado."""
    application, ids = escenario_pl
    with application.app_context():
        overview = get_cash_flow_config_overview("cacao")
        filas = {fila["id"]: fila for fila in overview["rows"]}

        assert filas[ids["income"]]["mappable"] is False
        assert filas[ids["income"]]["section"] is None
        assert filas[ids["income"]]["suggestion"] is None
        assert filas[ids["expense"]]["mappable"] is False
        assert filas[ids["cash"]]["mappable"] is True
        # La caja con movimiento aún sin mapear sigue siendo una cuenta pendiente.
        assert overview["pending_count"] == 1


def test_mapeo_previo_de_resultado_se_ignora_en_la_vista(escenario_pl):
    """Un mapeo legacy P&L no se reporta como configuración vigente."""
    application, ids = escenario_pl
    with application.app_context():
        database.session.add(CashFlowAccountMapping(company="cacao", account_id=ids["income"], flow_section="investing"))
        database.session.commit()

        filas = {fila["id"]: fila for fila in get_cash_flow_config_overview("cacao")["rows"]}
        assert filas[ids["income"]]["section"] is None
        assert filas[ids["income"]]["mappable"] is False


def test_sugerencia_no_propone_seccion_para_resultado(escenario_pl):
    """La sugerencia visual tampoco ofrece una sección a cuentas P&L."""
    application, ids = escenario_pl
    with application.app_context():
        ingreso = database.session.get(Accounts, ids["income"])
        gasto = database.session.get(Accounts, ids["expense"])
        assert suggest_section(ingreso) is None
        assert suggest_section(gasto) is None


def test_movimientos_de_resultado_siguen_en_utilidad_neta(escenario_pl):
    """El cálculo del EFE mantiene ingresos y gastos dentro de la utilidad."""
    application, ids = escenario_pl
    with application.app_context():
        from types import SimpleNamespace

        filtros = SimpleNamespace(company="cacao", ledger=ids["book"])
        totales = _cash_flow_movement_totals(filtros, None, None, {})

        assert totales.net_profit == 110
