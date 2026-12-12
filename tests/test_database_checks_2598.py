# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""CHECK portables de integridad del esquema (#2598).

Cada CHECK nuevo se prueba con persistencia directa contra la base: los
valores válidos se guardan y los inválidos son rechazados por la propia
base de datos (no por validación de servicios), incluyendo actualizaciones.
El marcador ``database`` permite ejecutar la misma prueba sobre SQLite,
PostgreSQL y MySQL reales en el job de motores de CI.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.engine import make_url

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    ARAPLedgerEntry,
    AccountingPeriod,
    Currency,
    Entity,
    ExchangeRate,
    ExchangeRevaluation,
    Party,
    FiscalYear,
    PaymentEntry,
    PurchaseOrder,
    RecurringJournalTemplate,
    SalesInvoice,
    Sequence,
    database,
)

pytestmark = pytest.mark.database

DIA = date(2026, 1, 15)


@pytest.fixture
def escenario_checks(tmp_path):
    """App sobre el motor configurado con padres mínimos sembrados."""
    configured_uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    expected_dialect = make_url(configured_uri).get_backend_name()
    database_uri = configured_uri
    if expected_dialect == "sqlite":
        database_uri = f"sqlite:///{tmp_path / 'checks-2598.sqlite'}"

    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": database_uri,
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "SECRET_KEY": "checks-2598-test",
        }
    )
    suffix = uuid4().hex[:8]

    with app.app_context():
        assert database.engine.dialect.name == expected_dialect
        database.create_all()
        # La entidad se reutiliza si existe: la base del motor real persiste
        # entre pruebas, a diferencia de un archivo SQLite por prueba.
        if database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one_or_none() is None:
            database.session.add(
                Entity(code="cacao", company_name=f"QA Checks {suffix}", tax_id=f"QA-{suffix}", status="active")
            )
        for code, name in (("USD", "Dólar QA"), ("NIO", "Córdoba QA")):
            if database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none() is None:
                database.session.add(Currency(code=code, name=name, decimals=2, active=True, default=code == "NIO"))
        database.session.commit()

    yield app, suffix

    with app.app_context():
        database.session.rollback()
        database.session.remove()
        database.engine.dispose()


def _rechazado_por_flush(objeto) -> None:
    """Agrega el objeto y exige que la base rechace la escritura.

    MySQL informa la violación de un CHECK como ``OperationalError``
    (errno 3819) en lugar de ``IntegrityError``; en ambos casos el mensaje
    identifica la restricción y la fila no queda persistida.
    """
    database.session.add(objeto)
    with pytest.raises((IntegrityError, OperationalError)) as error:
        database.session.flush()
    if not isinstance(error.value, IntegrityError):
        assert "Check constraint" in str(error.value)
    database.session.rollback()


def _aceptado_por_flush(objeto) -> None:
    """Agrega el objeto, lo persiste y revierte para aislar la prueba."""
    database.session.add(objeto)
    database.session.flush()
    database.session.rollback()


def test_todas_las_tablas_docbase_declaran_el_check_de_vocabulario(escenario_checks):
    """Las 20 tablas DocBase llevan su CHECK de vocabulario; la plantilla no.

    El nombre es único por tabla porque MySQL exige nombres de CHECK únicos
    por esquema.
    """
    tablas_docbase = {
        table.name
        for table in database.metadata.tables.values()
        if "docstatus" in table.c and table.name != "recurring_journal_template"
    }
    con_check = {
        table.name
        for table in database.metadata.tables.values()
        if any(getattr(constraint, "name", None) == f"ck_{table.name}_docstatus_vocab" for constraint in table.constraints)
    }

    assert len(tablas_docbase) == 20
    assert con_check == tablas_docbase
    # El CHECK preexistente de stock_bin se conserva sin duplicar.
    stock_bin = database.metadata.tables["stock_bin"]
    assert any(
        getattr(constraint, "name", None) == "ck_stock_bin_reserved_non_negative" for constraint in stock_bin.constraints
    )


@pytest.mark.parametrize(
    "modelo,kwargs",
    [
        (PurchaseOrder, {}),
        (SalesInvoice, {}),
        (ExchangeRevaluation, {}),
        (PaymentEntry, {"payment_type": "receive"}),
    ],
)
@pytest.mark.parametrize("docstatus", [3, -1])
def test_docstatus_fuera_del_vocabulario_es_rechazado(escenario_checks, modelo, kwargs, docstatus):
    """docstatus 3 o negativo no puede persistirse en ningún modelo DocBase."""
    app, _suffix = escenario_checks
    with app.app_context():
        _rechazado_por_flush(modelo(docstatus=docstatus, **kwargs))


def test_docstatus_valido_persiste_y_la_actualizacion_invalida_falla(escenario_checks):
    """0/1/2 persisten; mutar a un valor fuera del vocabulario es rechazado."""
    app, _suffix = escenario_checks
    with app.app_context():
        factura = SalesInvoice(docstatus=0)
        database.session.add(factura)
        database.session.flush()
        factura.docstatus = 1
        database.session.flush()
        factura.docstatus = 2
        database.session.flush()
        factura.docstatus = 7
        with pytest.raises((IntegrityError, OperationalError)):
            database.session.flush()
        database.session.rollback()


def test_plantilla_recurrente_conserva_su_vocabulario_propio(escenario_checks):
    """RecurringJournalTemplate no es DocBase: su docstatus=3 (completada) persiste."""
    app, suffix = escenario_checks
    with app.app_context():
        plantilla = RecurringJournalTemplate(
            code=f"QA-{suffix}",
            company="cacao",
            name="Plantilla de verificación",
            start_date=DIA,
            end_date=DIA + timedelta(days=30),
            docstatus=3,
        )
        _aceptado_por_flush(plantilla)


def test_accounting_period_exige_inicio_menor_o_igual_que_fin(escenario_checks):
    """Un período de un día es válido; el rango invertido se rechaza al insertar y al actualizar."""
    app, suffix = escenario_checks
    with app.app_context():
        valido = AccountingPeriod(name=f"QA-{suffix}", start=DIA, end=DIA)
        _aceptado_por_flush(valido)

        _rechazado_por_flush(AccountingPeriod(name=f"QA-{suffix}-inv", start=DIA, end=DIA - timedelta(days=1)))

        periodo = AccountingPeriod(name=f"QA-{suffix}-upd", start=DIA, end=DIA + timedelta(days=30))
        database.session.add(periodo)
        database.session.flush()
        periodo.end = DIA - timedelta(days=1)
        with pytest.raises((IntegrityError, OperationalError)):
            database.session.flush()
        database.session.rollback()


def test_fiscal_year_exige_inicio_menor_o_igual_que_fin(escenario_checks):
    """El año fiscal admite un día y rechaza el rango invertido."""
    app, suffix = escenario_checks
    with app.app_context():
        _aceptado_por_flush(FiscalYear(entity="cacao", name=f"QA-{suffix}", year_start_date=DIA, year_end_date=DIA))
        _rechazado_por_flush(
            FiscalYear(
                entity="cacao",
                name=f"QA-{suffix}-inv",
                year_start_date=DIA,
                year_end_date=DIA - timedelta(days=1),
            )
        )


def test_exchange_rate_exige_tasa_positiva(escenario_checks):
    """La tasa mínima positiva de escala 9 persiste; cero y negativas no."""
    app, _suffix = escenario_checks
    with app.app_context():
        _aceptado_por_flush(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("0.000000001"), date=date(2026, 2, 1)))
        _rechazado_por_flush(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("0"), date=date(2026, 2, 2)))
        _rechazado_por_flush(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("-1"), date=date(2026, 2, 3)))


@pytest.mark.parametrize("incremento", [0, -1])
def test_sequence_exige_incremento_positivo(escenario_checks, incremento):
    """La numeración es ascendente: incrementos de cero o negativos no persisten."""
    app, suffix = escenario_checks
    with app.app_context():
        _rechazado_por_flush(Sequence(name=f"QA-{suffix}-{incremento}", increment=incremento))
        _aceptado_por_flush(Sequence(name=f"QA-{suffix}-ok-{incremento}", increment=1))


def test_importes_negativos_legitimos_siguen_admitidos(escenario_checks):
    """Un importe negativo permitido por el contrato no lo bloquean los CHECK nuevos."""
    app, suffix = escenario_checks
    with app.app_context():
        tercero = Party(code=f"PARTY-{suffix}", name="Tercero de prueba")
        database.session.add(tercero)
        database.session.flush()
        movimiento = ARAPLedgerEntry(
            company="cacao",
            ledger_type="AR",
            party_type="customer",
            party_id=tercero.id,
            document_type="sales_invoice",
            document_id=f"DOC-{suffix}",
            posting_date=DIA,
            event_type="invoice",
            currency="NIO",
            document_amount=Decimal("-10.00000000"),
        )
        database.session.add(movimiento)
        database.session.flush()
        assert database.session.get(ARAPLedgerEntry, movimiento.id).document_amount == Decimal("-10.00000000")
        database.session.rollback()
