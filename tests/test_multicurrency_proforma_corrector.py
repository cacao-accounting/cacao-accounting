# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1817: el corrector de la pro-forma cancela el residual en moneda de compañía."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    JournalEntryProforma,
)
from cacao_accounting.accounting_engine.orchestrator.mapper import AccountingMapper

TASA = Decimal("36.5")
IMPORTE_DOCUMENTO_USD = Decimal("2.73972602739726027397260274")


def _contexto(**referencias: object) -> CalculationContext:
    """Contexto multimoneda de compra con compañía NIO y documento USD."""
    return CalculationContext(
        company_id="cacao",
        document_type="purchase_invoice",
        event_type="confirmation",
        transaction_direction="purchase",
        transaction_date=date(2026, 5, 15),
        posting_date=date(2026, 5, 15),
        party_type="supplier",
        party_id="proveedor-1",
        currency="USD",
        company_currency="NIO",
        exchange_rate=TASA,
        references=AccountingReferences(custom_references=dict(referencias)),
    )


def _mapear_proforma(lineas: list[dict[str, str]], **referencias: object) -> JournalEntryProforma:
    """Map transaction-currency lines through the public mapper operation."""
    contexto = _contexto(account_lines=lineas, **referencias)
    return AccountingMapper().map_to_proforma(contexto)


def _linea_debito() -> dict[str, str]:
    """Represent USD 2.739726… as exactly 100 NIO at the configured rate."""
    return {"account_id": "A1", "amount": str(IMPORTE_DOCUMENTO_USD), "side": "debit"}


def test_corrector_de_redondeo_cancela_el_residual_real():
    """El corrector debe postear 100 NIO, no 100 escalado por la tasa."""
    proforma = _mapear_proforma([_linea_debito()], default_rounding_account_id="ACC-ROUND")

    corrector = proforma.lines[-1]
    assert corrector.account_id == "ACC-ROUND"
    assert corrector.credit == Decimal("100")
    assert corrector.amount_company_currency == Decimal("100")
    assert corrector.amount_transaction_currency == Decimal("100") / TASA
    assert corrector.exchange_rate_used == TASA
    assert corrector.transaction_currency == "USD"
    assert corrector.company_currency == "NIO"
    assert proforma.lines[0].debit == Decimal("100")
    assert proforma.is_balanced


def test_corrector_de_anticipo_cancela_el_residual_real():
    """La rama de anticipo conserva la misma escala de compañía."""
    proforma = _mapear_proforma(
        [_linea_debito()],
        advance_account_id="ACC-ADV",
        open_payment_amount="100",
    )

    corrector = proforma.lines[-1]
    assert corrector.account_id == "ACC-ADV"
    assert corrector.credit == Decimal("100")
    assert corrector.amount_company_currency == Decimal("100")
    assert corrector.amount_transaction_currency == Decimal("100") / TASA
    assert proforma.is_balanced


def test_proforma_balanceada_no_agrega_corrector():
    """Sin residual no se inventa una línea correctora."""
    lineas = [
        _linea_debito(),
        {"account_id": "A2", "amount": str(IMPORTE_DOCUMENTO_USD), "side": "credit"},
    ]

    proforma = _mapear_proforma(lineas, default_rounding_account_id="ACC-ROUND")

    assert len(proforma.lines) == 2
    assert [(line.account_id, line.debit, line.credit) for line in proforma.lines] == [
        ("A1", Decimal("100"), Decimal("0")),
        ("A2", Decimal("0"), Decimal("100")),
    ]
    assert proforma.is_balanced
