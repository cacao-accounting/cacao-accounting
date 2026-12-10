# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2603: mapeo unico de referencias y resolucion cambiaria canonica en Bancos.

El modulo Bancos debe consumir el mapeo de referencias y el Currency Resolver
del dominio, sin conservar copias locales ni importar helpers privados de otros
modulos.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import (
    Currency,
    ExchangeRate,
    PurchaseInvoice,
    PurchaseOrder,
    SalesInvoice,
    SalesOrder,
    database,
)
from cacao_accounting.document_flow.payment import payment_reference_model

FECHA = date(2026, 5, 15)


@pytest.mark.parametrize(
    ("source_type", "expected"),
    [
        ("purchase_invoice", PurchaseInvoice),
        ("purchase_credit_note", PurchaseInvoice),
        ("purchase_debit_note", PurchaseInvoice),
        ("purchase_order", PurchaseOrder),
        ("sales_invoice", SalesInvoice),
        ("sales_credit_note", SalesInvoice),
        ("sales_debit_note", SalesInvoice),
        ("sales_return", SalesInvoice),
        ("sales_order", SalesOrder),
    ],
)
def test_mapeo_canonico_de_referencias(source_type, expected):
    """Cada tipo logico resuelve su unico modelo fisico."""
    assert payment_reference_model(source_type) is expected


def test_mapeo_canonico_normaliza_el_tipo():
    """El mapeo acepta las variantes de URL o formulario."""
    assert payment_reference_model("Purchase Invoice") is PurchaseInvoice
    assert payment_reference_model("sales-order") is SalesOrder


def test_mapeo_canonico_rechaza_tipo_invalido():
    """Un tipo fuera del contrato falla cerrado."""
    with pytest.raises(ValueError):
        payment_reference_model("journal_entry")


def test_bancos_no_conserva_un_mapeo_paralelo():
    """Bancos consume el mapeo canonico en lugar de mantener su copia."""
    from cacao_accounting.bancos import services

    assert not hasattr(services, "_payment_reference_model")


def test_tasa_historica_usa_el_currency_resolver(entorno_contable_aislado):
    """La tasa se resuelve desde el catalogo historico canonico."""
    from cacao_accounting.bancos.services import historical_conversion_rate

    with entorno_contable_aislado.app.app_context():
        if database.session.get(Currency, "EUR") is None:
            database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
        database.session.add(ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40"), date=FECHA))
        database.session.commit()

        assert historical_conversion_rate("EUR", "NIO", FECHA) == Decimal("40")


def test_tasa_historica_falla_sin_tasa(entorno_contable_aislado):
    """Sin tasa aplicable se propaga el error del resolver, no se inventa una tasa."""
    from cacao_accounting.bancos.services import historical_conversion_rate

    with entorno_contable_aislado.app.app_context():
        with pytest.raises(ValueError):
            historical_conversion_rate("GBP", "NIO", FECHA)
