# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Confinamiento del cierre operativo y del cierre de año fiscal.

Escenario de negocio (issue #1024): el año fiscal cerrado administrativamente
bloquea toda operación salvo el asiento de cierre de año fiscal, y el
período cerrado admite únicamente comprobantes de cierre operativo.
``allow_closing`` no debe desbloquear el año completo.
"""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import database

# pylint: disable=redefined-outer-name

ANIO_ACTUAL = 2026
ANIO_CERRADO = ANIO_ACTUAL - 1
FECHA_PERIODO_CERRADO = date(ANIO_ACTUAL, 6, 15)


@pytest.fixture
def closed_fiscal_year_scenario():
    """Aplicación con año fiscal cerrado y períodos vigentes sin superposición."""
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
    with application.app_context():
        database.create_all()
        from cacao_accounting.database import AccountingPeriod, Currency, Entity, FiscalYear

        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="cacao",
                    name="Cacao Accounting",
                    company_name="Cacao Accounting SA",
                    tax_id="J0001",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                FiscalYear(
                    entity="cacao",
                    name=f"AF{ANIO_CERRADO}",
                    year_start_date=date(ANIO_CERRADO, 1, 1),
                    year_end_date=date(ANIO_CERRADO, 12, 31),
                    is_closed=True,
                    financial_closed=False,
                ),
                FiscalYear(
                    entity="cacao",
                    name=f"AF{ANIO_ACTUAL}",
                    year_start_date=date(ANIO_ACTUAL, 1, 1),
                    year_end_date=date(ANIO_ACTUAL, 12, 31),
                    is_closed=False,
                    financial_closed=False,
                ),
            ]
        )
        database.session.flush()
        from sqlalchemy import select

        año_cerrado_id = database.session.execute(
            select(FiscalYear.id).filter_by(entity="cacao", name=f"AF{ANIO_CERRADO}")
        ).scalar_one()
        año_actual_id = database.session.execute(
            select(FiscalYear.id).filter_by(entity="cacao", name=f"AF{ANIO_ACTUAL}")
        ).scalar_one()
        database.session.add_all(
            [
                AccountingPeriod(
                    entity="cacao",
                    fiscal_year_id=año_cerrado_id,
                    name=f"{ANIO_CERRADO}-ANUAL",
                    start=date(ANIO_CERRADO, 1, 1),
                    end=date(ANIO_CERRADO, 12, 31),
                    is_closed=False,
                    enabled=True,
                    status="open",
                ),
                AccountingPeriod(
                    entity="cacao",
                    fiscal_year_id=año_actual_id,
                    name=f"{ANIO_ACTUAL}-01-05",
                    start=date(ANIO_ACTUAL, 1, 1),
                    end=date(ANIO_ACTUAL, 6, 9),
                    is_closed=False,
                    enabled=True,
                    status="open",
                ),
                AccountingPeriod(
                    entity="cacao",
                    fiscal_year_id=año_actual_id,
                    name=f"{ANIO_ACTUAL}-06-CERRADO",
                    start=date(ANIO_ACTUAL, 6, 10),
                    end=date(ANIO_ACTUAL, 6, 20),
                    is_closed=True,
                    enabled=True,
                    status="closed",
                ),
                AccountingPeriod(
                    entity="cacao",
                    fiscal_year_id=año_actual_id,
                    name=f"{ANIO_ACTUAL}-07-12",
                    start=date(ANIO_ACTUAL, 6, 21),
                    end=date(ANIO_ACTUAL, 12, 31),
                    is_closed=False,
                    enabled=True,
                    status="open",
                ),
            ]
        )
        database.session.commit()
    yield application
    with application.app_context():
        database.session.remove()
        database.engine.dispose()


def test_closed_fiscal_year_blocks_normal_movements(closed_fiscal_year_scenario):
    """Un documento operativo no publica dentro del año fiscal cerrado."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.document_identifiers import IdentifierConfigurationError, validate_accounting_period

        with pytest.raises(IdentifierConfigurationError):
            validate_accounting_period("cacao", date(ANIO_CERRADO, 7, 15))


def test_allow_closing_does_not_unlock_closed_fiscal_year(closed_fiscal_year_scenario):
    """Regresión del issue: allow_closing ya no entra al año fiscal sellado."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.document_identifiers import IdentifierConfigurationError, validate_accounting_period

        with pytest.raises(IdentifierConfigurationError):
            validate_accounting_period("cacao", date(ANIO_CERRADO, 7, 15), allow_closing=True)


def test_fiscal_year_closing_validation_allows_the_sealed_year(closed_fiscal_year_scenario):
    """Solo el servicio de cierre (allow_fiscal_year_closing) publica en el año cerrado."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.document_identifiers import validate_accounting_period

        validate_accounting_period("cacao", date(ANIO_CERRADO, 7, 15), allow_fiscal_year_closing=True)


def test_closed_period_only_allows_closing_vouchers(closed_fiscal_year_scenario):
    """El comportamiento histórico del cierre operativo de período se conserva."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.document_identifiers import IdentifierConfigurationError, validate_accounting_period

        # Año abierto administrativamente: el período cerrado bloquea operaciones
        # normales y admite únicamente comprobantes de cierre operativo.
        assert validate_accounting_period("cacao", FECHA_PERIODO_CERRADO, allow_closing=True) is None
        with pytest.raises(IdentifierConfigurationError):
            validate_accounting_period("cacao", FECHA_PERIODO_CERRADO)
        # Dentro del año cerrado, incluso el cierre operativo queda bloqueado
        # salvo el asiento de cierre de año.
        with pytest.raises(IdentifierConfigurationError):
            validate_accounting_period("cacao", date(ANIO_CERRADO, 12, 15), allow_closing=True)


def test_fiscal_year_closing_voucher_is_numbered_within_the_sealed_year(closed_fiscal_year_scenario):
    """El voucher de cierre se numera en el año cerrado vía su bandera exclusiva."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.contabilidad.journal_service import _assign_identifier_if_needed
        from cacao_accounting.database import ComprobanteContable

        journal = ComprobanteContable(
            entity="cacao",
            date=date(ANIO_CERRADO, 12, 31),
            is_closing=True,
            is_fiscal_year_closing=True,
        )
        database.session.add(journal)
        database.session.flush()
        _assign_identifier_if_needed(journal, naming_series_id=None)
        assert journal.document_no, "El asiento de cierre debe numerarse dentro del año fiscal que cierra."


def test_manual_journal_is_not_numbered_in_a_closed_fiscal_year(closed_fiscal_year_scenario):
    """Un comprobante manual retroactivo queda fuera del año sellado."""
    application = closed_fiscal_year_scenario
    with application.app_context():
        from cacao_accounting.contabilidad.journal_service import _assign_identifier_if_needed
        from cacao_accounting.database import ComprobanteContable

        journal_abierto = ComprobanteContable(entity="cacao", date=date(ANIO_ACTUAL, 7, 1), is_closing=False)
        database.session.add(journal_abierto)
        database.session.flush()
        _assign_identifier_if_needed(journal_abierto, naming_series_id=None)
        assert journal_abierto.document_no

        journal = ComprobanteContable(entity="cacao", date=date(ANIO_CERRADO, 7, 1), is_closing=False)
        database.session.add(journal)
        database.session.flush()
        _assign_identifier_if_needed(journal, naming_series_id=None)
        assert not journal.document_no, "El comprobante manual no debe numerar en el año fiscal cerrado."
