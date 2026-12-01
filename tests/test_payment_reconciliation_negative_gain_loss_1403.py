# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1403: rechaza ajustes de cambio negativos al conciliar pagos."""

from __future__ import annotations

from decimal import Decimal

import pytest

from cacao_accounting.document_flow.payment import (
    _ReconciliationLineValues,
    _cash_consumed,
    _validate_reconciliation_line,
)


def _values(**kwargs):
    data = {
        "payment_id": "PAY-1",
        "document_id": "INV-1",
        "flow_source_type": "sales_invoice",
        "model_type": "sales_invoice",
        "allocated": Decimal("100"),
        "discount": Decimal("0"),
        "gain_loss": Decimal("0"),
        "difference": Decimal("0"),
    }
    data.update(kwargs)
    return _ReconciliationLineValues(**data)


def test_reconciliation_rejects_negative_gain_loss():
    """#1403: un ajuste negativo no debe aumentar el efectivo consumido."""
    values = _values(gain_loss=Decimal("-10"), difference=Decimal("-10"))
    with pytest.raises(Exception, match="diferencia de cambio no puede ser negativa"):
        _validate_reconciliation_line(values, set())
    assert _cash_consumed(values.allocated, values.discount, values.gain_loss) == Decimal("110")


def test_reconciliation_rejects_negative_difference_amount():
    """#1403: difference_amount negativo también se rechaza en frontera."""
    values = _values(gain_loss=Decimal("0"), difference=Decimal("-1"))
    with pytest.raises(Exception, match="diferencia de cambio no puede ser negativa"):
        _validate_reconciliation_line(values, set())


def test_reconciliation_accepts_non_negative_gain_loss():
    """Control positivo: ajuste no negativo sigue siendo válido."""
    values = _values(gain_loss=Decimal("5"), difference=Decimal("5"))
    _validate_reconciliation_line(values, set())
