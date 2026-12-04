# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1472: la fecha final inclusiva de un período abierto se acepta al importar.

Las celdas de fecha de XLSX/ODS llegan como ``datetime``. Comparar una columna
``DATE`` de SQLite con un ``datetime`` hacía que el último día del período se
rechazara ("El periodo contable ... está cerrado o no existe") aunque el mismo
día como ``date`` o cadena ISO pasara. ``is_period_open`` normaliza ahora la
entrada a ``date`` antes de consultar.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    AccountingPeriod,
    Bank,
    BankAccount,
    Currency,
    Entity,
    FiscalYear,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter
from cacao_accounting.imports.utils.validation import is_period_open

FECHA_INICIO = date(2026, 10, 1)
FECHA_FIN = date(2026, 10, 31)


@pytest.fixture(name="periodo_abierto")
def periodo_abierto_fixture():
    """Compañía con cuenta bancaria y período de octubre abierto."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": True,
        }
    )
    sufijo = uuid4().hex[:6].upper()
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name=f"Cacao SA {sufijo}",
                    tax_id=f"J-{sufijo}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.flush()
        anio = FiscalYear(
            entity="cacao",
            name=f"AF-{sufijo}",
            year_start_date=date(2026, 1, 1),
            year_end_date=date(2026, 12, 31),
            is_closed=False,
            financial_closed=False,
        )
        database.session.add(anio)
        database.session.flush()
        database.session.add(
            AccountingPeriod(
                entity="cacao",
                fiscal_year_id=anio.id,
                name="Octubre 2026",
                status="open",
                enabled=True,
                is_closed=False,
                start=FECHA_INICIO,
                end=FECHA_FIN,
            )
        )
        banco = Bank(name=f"Banco {sufijo}", swift_code=f"SW{sufijo}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            bank_id=banco.id,
            company="cacao",
            account_name=f"Cuenta {sufijo}",
            account_no=f"ACC-{sufijo}",
            currency="NIO",
            is_active=True,
        )
        database.session.add(cuenta)
        database.session.commit()
        cuenta_id = cuenta.id

    yield app, cuenta_id

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


@pytest.mark.parametrize(
    "posting_date",
    [FECHA_FIN, datetime(FECHA_FIN.year, FECHA_FIN.month, FECHA_FIN.day, 0, 0), FECHA_FIN.isoformat()],
)
def test_ultima_fecha_del_periodo_abierto_se_acepta_en_cualquier_representacion(periodo_abierto, posting_date):
    """La fecha final inclusiva pasa como date, datetime e ISO (#1472)."""
    app, cuenta_id = periodo_abierto
    with app.app_context():
        adapter = BankStatementAdapter()
        filas = [{"bank_account_id": cuenta_id, "posting_date": posting_date, "deposit": "10", "reference_number": "REF"}]
        normalizadas = adapter.build_document(filas, {"company_id": "cacao"})
        errores = adapter.validate_document(normalizadas, {"company_id": "cacao"})

    assert normalizadas[0]["posting_date"] == FECHA_FIN
    assert not errores


@pytest.mark.parametrize(
    "posting_date",
    [datetime(FECHA_INICIO.year, FECHA_INICIO.month, FECHA_INICIO.day, 0, 0), FECHA_INICIO.isoformat()],
)
def test_primera_fecha_del_periodo_abierto_se_acepta(periodo_abierto, posting_date):
    """La fecha de inicio inclusiva también pasa como datetime e ISO (#1472)."""
    app, cuenta_id = periodo_abierto
    with app.app_context():
        adapter = BankStatementAdapter()
        filas = [{"bank_account_id": cuenta_id, "posting_date": posting_date, "deposit": "10", "reference_number": "REF"}]
        normalizadas = adapter.build_document(filas, {"company_id": "cacao"})
        errores = adapter.validate_document(normalizadas, {"company_id": "cacao"})

    assert normalizadas[0]["posting_date"] == FECHA_INICIO
    assert not errores


def test_periodo_cerrado_sigue_rechazando_la_fecha(periodo_abierto):
    """La normalización no relaja el rechazo de un período cerrado."""
    app, _cuenta_id = periodo_abierto
    with app.app_context():
        periodo = database.session.execute(
            database.select(AccountingPeriod).filter_by(entity="cacao", name="Octubre 2026")
        ).scalar_one()
        periodo.is_closed = True
        database.session.commit()

        fecha_cerrada = datetime(FECHA_FIN.year, FECHA_FIN.month, FECHA_FIN.day, 0, 0)
        assert is_period_open("cacao", fecha_cerrada) is False

        adapter = BankStatementAdapter()
        document = adapter.build_document(
            [{"bank_account_id": _cuenta_id, "posting_date": fecha_cerrada, "deposit": "10", "reference_number": "REF"}],
            {"company_id": "cacao"},
        )
        errors = adapter.validate_document(document, {"company_id": "cacao"})

        assert any("periodo contable" in error.lower() for error in errors)


def test_is_period_open_normaliza_datetime_crudo(periodo_abierto):
    """El defecto raíz: comparar DATE con datetime rechazaba el último día (#1472)."""
    app, _cuenta_id = periodo_abierto
    with app.app_context():
        assert is_period_open("cacao", FECHA_FIN) is True
        assert is_period_open("cacao", datetime(FECHA_FIN.year, FECHA_FIN.month, FECHA_FIN.day, 0, 0)) is True
        assert is_period_open("cacao", datetime(FECHA_INICIO.year, FECHA_INICIO.month, FECHA_INICIO.day, 0, 0)) is True
        assert is_period_open("cacao", datetime(2026, 11, 1, 0, 0)) is False
