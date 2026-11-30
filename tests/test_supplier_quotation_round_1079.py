# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1079: una cotización no puede quedar huérfana de una ronda cerrada."""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting.compras.services import _validated_supplier_negotiation_round_id
from cacao_accounting.document_flow import DocumentFlowError
from cacao_accounting.database import (
    Party,
    PurchaseNegotiationRound,
    PurchaseQuotation,
    database,
)


def test_ronda_cerrada_rechaza_la_cotizacion(entorno_contable):
    """El POST falla si la ronda se cerró desde que se abrió el formulario."""
    with entorno_contable.app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        rfq = PurchaseQuotation(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="NIO",
        )
        database.session.add(rfq)
        database.session.flush()
        closed = PurchaseNegotiationRound(
            purchase_quotation_id=rfq.id,
            round_number=1,
            status="closed",
        )
        open_round = PurchaseNegotiationRound(
            purchase_quotation_id=rfq.id,
            round_number=2,
            status="open",
        )
        database.session.add_all([closed, open_round])
        database.session.commit()

        with pytest.raises(DocumentFlowError, match="ya no está abierta"):
            _validated_supplier_negotiation_round_id(closed.id, rfq.id)

        assert _validated_supplier_negotiation_round_id(open_round.id, rfq.id) == open_round.id
