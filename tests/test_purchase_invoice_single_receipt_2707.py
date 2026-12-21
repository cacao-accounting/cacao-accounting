# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2707: no consolidar varias recepciones si el flujo no lo soporta."""

from __future__ import annotations

import pytest
from werkzeug.datastructures import MultiDict

from cacao_accounting.compras.services import _reject_multiple_receipt_sources


def test_dos_recepciones_se_rechazan():
    """Una factura con líneas de dos recepciones distintas no se crea."""
    form = MultiDict(
        {
            "source_type_0": "purchase_receipt",
            "source_id_0": "PR-A",
            "source_type_1": "purchase_receipt",
            "source_id_1": "PR-B",
        }
    )

    with pytest.raises(ValueError, match="una sola recepción"):
        _reject_multiple_receipt_sources(form)


def test_una_recepcion_se_acepta():
    """Varias líneas de la misma recepción siguen permitidas."""
    form = MultiDict(
        {
            "source_type_0": "purchase_receipt",
            "source_id_0": "PR-A",
            "source_type_1": "purchase_receipt",
            "source_id_1": "PR-A",
        }
    )

    _reject_multiple_receipt_sources(form)
