# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2083: una transferencia no se confunde con un cobro repetido."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.bancos import services as bank_services
from cacao_accounting.database import PaymentEntry, database


def test_transferencia_interna_no_emite_alerta_por_un_cobro_similar(app, entorno_contable, monkeypatch):
    """Un cobro similar alerta, pero una transferencia no genera otro aviso."""
    with app.app_context():
        database.session.add(
            PaymentEntry(
                company="cacao",
                payment_type="receive",
                posting_date=date(2026, 5, 15),
                received_amount=Decimal("100"),
                paid_amount=Decimal("0"),
                currency="NIO",
                docstatus=1,
                party_id=None,
                document_no="REC-DUP-1",
            )
        )
        database.session.commit()

    llamadas: list[tuple] = []
    monkeypatch.setattr(bank_services, "flash", lambda *args, **kwargs: llamadas.append(args))
    cobro = SimpleNamespace(
        payment_type="receive",
        paid_amount=Decimal("0"),
        received_amount=Decimal("100"),
        posting_date=date(2026, 5, 15),
        company="cacao",
        party_id=None,
        currency="NIO",
        id="RECEIPT-2",
    )
    transferencia = SimpleNamespace(
        payment_type="internal_transfer",
        paid_amount=Decimal("0"),
        received_amount=Decimal("100"),
        posting_date=date(2026, 5, 15),
        company="cacao",
        party_id=None,
        currency="NIO",
        id="TRANSFER-1",
    )

    with app.test_request_context("/"):
        bank_services._warn_duplicate_payment(cobro)
        assert len(llamadas) == 1
        assert llamadas[0][1] == "warning"
        assert "REC-DUP-1" in llamadas[0][0]
        alertas_de_cobro = list(llamadas)

        bank_services._warn_duplicate_payment(transferencia)

    assert llamadas == alertas_de_cobro
