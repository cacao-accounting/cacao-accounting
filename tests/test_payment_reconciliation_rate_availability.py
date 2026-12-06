# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1099: la conciliación multimoneda exige una tasa registrada.

Con monedas distintas entre documento y pago, la conciliación debe usar una
tasa positiva respaldada por una tasa registrada para la fecha; si falta, se
bloquea en vez de aceptar cualquier tasa arbitraria.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.document_flow import DocumentFlowError
from cacao_accounting.document_flow.payment import _require_available_reconciliation_rate
from cacao_accounting.database import Currency, ExchangeRate, database

FECHA = date(2026, 5, 15)


def test_misma_moneda_no_requiere_tasa(entorno_contable):
    """Misma moneda es tasa 1 sin consultar el catálogo."""
    assert _require_available_reconciliation_rate("NIO", "NIO", Decimal("0"), FECHA) == Decimal("1")


def test_tasa_cero_se_rechaza(entorno_contable):
    """Una tasa no positiva no es válida para monedas distintas."""
    with pytest.raises(DocumentFlowError, match="tasa positiva"):
        _require_available_reconciliation_rate("USD", "NIO", Decimal("0"), FECHA)


def _registrar_moneda_eur():
    """Añade EUR al catálogo para aislar pruebas de conversión sin tasa directa."""
    eur = database.session.execute(database.select(Currency).filter_by(code="EUR")).scalar_one_or_none()
    if eur is None:
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True, default=False))
        database.session.flush()


def test_tasa_inversa_disponible_se_acepta(entorno_contable):
    """EUR→NIO respalda NIO→EUR con el recíproco de 40 NIO por EUR."""
    _registrar_moneda_eur()
    database.session.add(ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40"), date=FECHA))
    database.session.flush()

    tasa = _require_available_reconciliation_rate("NIO", "EUR", Decimal("0.025"), FECHA)

    assert tasa == Decimal("0.025")


def test_tasa_ausente_bloquea_la_conciliacion(entorno_contable):
    """Una moneda registrada sin cotización no autoriza la conciliación."""
    _registrar_moneda_eur()

    with pytest.raises(DocumentFlowError, match="No existe una tasa registrada"):
        _require_available_reconciliation_rate("EUR", "NIO", Decimal("1"), FECHA)


def test_tasa_divergente_usa_la_tasa_vigente(entorno_contable):
    """Una tasa declarada distinta no prevalece: se aplica la resuelta."""
    efectiva = _require_available_reconciliation_rate("USD", "NIO", Decimal("99"), FECHA)
    assert efectiva == Decimal("36.5")
