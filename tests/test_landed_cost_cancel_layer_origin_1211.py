# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1211: la cancelación de landed cost usa la procedencia efectiva de la capa."""

from __future__ import annotations

import json
from types import SimpleNamespace

from cacao_accounting.contabilidad.cancellation_service import _layer_consumes_source


def test_salida_que_consumio_otra_capa_no_bloquea_la_anterior():
    """Una salida FIFO de otra recepción no se atribuye a la capa anterior."""
    layer = SimpleNamespace(
        source_layer_id=None,
        consumed_layers=json.dumps([{"layer_id": "LAYER-B", "qty": "1", "rate": "10"}]),
    )

    assert _layer_consumes_source(layer, "LAYER-A") is False


def test_salida_que_consumio_la_capa_origen_si_bloquea():
    layer = SimpleNamespace(
        source_layer_id=None,
        consumed_layers=json.dumps([{"layer_id": "LAYER-A", "qty": "1", "rate": "10"}]),
    )

    assert _layer_consumes_source(layer, "LAYER-A") is True


def test_sin_composicion_conserva_el_bloqueo():
    """Si no puede resolverse la procedencia, se mantiene la regla conservadora."""
    layer = SimpleNamespace(source_layer_id=None, consumed_layers=None)

    assert _layer_consumes_source(layer, "LAYER-A") is True
