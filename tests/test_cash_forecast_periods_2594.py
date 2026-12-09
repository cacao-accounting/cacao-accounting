# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: períodos y validación de importes del pronóstico de caja.

La periodicidad semanal es una opción de producto y su generador no tenía
pruebas. Se cubren los cortes en el límite del año fiscal, la periodicidad
inválida y el contrato de precisión del importe proyectado.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cacao_accounting.bancos.cash_forecast_service import (
    generate_periods,
    quantize_cash_forecast_amount,
)


def _anio_fiscal(inicio: date, fin: date) -> SimpleNamespace:
    """Rango fiscal mínimo consumido por el generador de períodos."""
    return SimpleNamespace(year_start_date=inicio, year_end_date=fin)


def test_periodos_semanales_recortan_la_ultima_semana():
    """La semana que excede el rango termina en el fin del año fiscal."""
    periodos = generate_periods(_anio_fiscal(date(2026, 5, 1), date(2026, 5, 12)), "weekly")

    assert [(periodo["start_date"], periodo["end_date"]) for periodo in periodos] == [
        (date(2026, 5, 1), date(2026, 5, 7)),
        (date(2026, 5, 8), date(2026, 5, 12)),
    ]
    assert periodos[1]["name"].startswith("Semana 2")


def test_periodos_mensuales_recortan_el_ultimo_mes():
    """El mes final se recorta al fin del rango y no al último día natural."""
    periodos = generate_periods(_anio_fiscal(date(2026, 5, 10), date(2026, 6, 15)), "monthly")

    assert [(periodo["start_date"], periodo["end_date"]) for periodo in periodos] == [
        (date(2026, 5, 10), date(2026, 5, 31)),
        (date(2026, 6, 1), date(2026, 6, 15)),
    ]


def test_periodicidad_invalida_se_rechaza():
    """Solo semanal y mensual son periodicidades válidas."""
    with pytest.raises(ValueError, match="semanal o mensual"):
        generate_periods(_anio_fiscal(date(2026, 1, 1), date(2026, 12, 31)), "daily")


def test_importe_del_pronostico_respeta_precision_configurada(entorno_contable_aislado):
    """El importe se cuantiza por moneda y se rechazan cero y moneda sin precisión."""
    app = entorno_contable_aislado.app
    with app.app_context():
        assert quantize_cash_forecast_amount(Decimal("10.006"), "NIO") == Decimal("10.01")
        with pytest.raises(ValueError, match="precisión decimal"):
            quantize_cash_forecast_amount(Decimal("10"), "ZZZ")
        with pytest.raises(ValueError, match="mayor que cero"):
            quantize_cash_forecast_amount(Decimal("0.001"), "NIO")
