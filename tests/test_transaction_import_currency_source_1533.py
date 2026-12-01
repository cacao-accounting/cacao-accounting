# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1533: la importación no hereda tasas de una moneda distinta."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cacao_accounting.database import Currency, database
from cacao_accounting.imports.adapters.transaction_documents import (
    TransactionDocumentAdapter,
    TransactionImportConfig,
)


def _adapter() -> TransactionDocumentAdapter:
    return TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )


def test_no_hereda_tasa_de_un_origen_en_otra_moneda(entorno_contable_aislado):
    """Una fila EUR no puede reutilizar la tasa USD/NIO del documento origen."""
    with entorno_contable_aislado.app.app_context():
        database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True, default=False))
        database.session.flush()
        source = SimpleNamespace(transaction_currency="USD", exchange_rate=Decimal("36"))

        with pytest.raises(ValueError, match="No existe tipo de cambio para EUR"):
            _adapter()._currency_and_rate({"moneda": "EUR"}, source, "cacao", date(2026, 5, 15))


def test_rechaza_monedas_distintas_en_el_mismo_documento(entorno_contable_aislado):
    """Todas las filas de un document_ref deben declarar la misma moneda."""
    with entorno_contable_aislado.app.app_context():
        base = {
            "document_ref": "PR-CUR-1533",
            "fecha": date(2026, 5, 15),
            "producto": "ART01",
            "cantidad": "1",
            "precio_unitario": "10",
        }
        errores = _adapter().validate_document(
            [{**base, "moneda": "NIO"}, {**base, "moneda": "USD"}],
            {"company_id": "cacao"},
        )

        assert any("moneda" in error and "no coincide" in error for error in errores)
