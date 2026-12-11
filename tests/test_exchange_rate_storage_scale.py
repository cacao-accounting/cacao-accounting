# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Contrato de escala de las tasas de cambio persistidas (#2596)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cacao_accounting.numbers import EXCHANGE_RATE_SCALE, quantize_exchange_rate


def test_cuantiza_la_inversa_no_terminante_a_la_escala_de_la_columna():
    """1/36 se persiste con 9 decimales sin exceder la columna."""
    tasa = quantize_exchange_rate(Decimal(1) / Decimal(36))

    assert tasa == Decimal("0.027777778")
    assert -tasa.as_tuple().exponent <= EXCHANGE_RATE_SCALE


def test_conserva_las_tasas_representables():
    """Una tasa ya representable no cambia de valor."""
    assert quantize_exchange_rate(Decimal("36")) == Decimal("36.000000000")
    assert quantize_exchange_rate(Decimal("0.000000001")) == Decimal("0.000000001")


def test_rechaza_la_tasa_cero():
    """Cero no es una tasa válida y nunca se sustituye por 1."""
    with pytest.raises(ValueError):
        quantize_exchange_rate(Decimal("0"))


def test_rechaza_la_inversa_que_se_colapsa_a_cero():
    """Una inversa menor que la unidad mínima no es representable: se rechaza."""
    with pytest.raises(ValueError):
        quantize_exchange_rate(Decimal(1) / Decimal("2000000000"))
