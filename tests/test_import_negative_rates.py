# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1064: la prevalidación rechaza tarifas negativas.

La base impone `rate >= 0`; el importador debe reportar el error antes de
habilitar la ejecución y no dejar documentos parcialmente confirmados.
"""

from __future__ import annotations

# pylint: disable=redefined-outer-name

from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Item, UOM, database
from cacao_accounting.imports.adapters.transaction_documents import (
    PurchaseRequestAdapter,
    PurchaseOrderAdapter,
    TransactionDocumentAdapter,
    TransactionImportConfig,
)


@pytest.fixture
def negative_rate_scenario():
    """Create a company with a functional currency."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {uuid4().hex[:6]}",
                    tax_id=f"TAX-{uuid4().hex[:6]}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
            ]
        )
        database.session.commit()

    yield app

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _transaction_adapter() -> TransactionDocumentAdapter:
    """Build the generic transaction adapter."""
    return TransactionDocumentAdapter(
        TransactionImportConfig(
            entity_type="purchase_request",
            header_model=object,
            item_model=object,
            parent_field="purchase_request_id",
        )
    )


@pytest.mark.parametrize("rate", ["-0.01", "-1"])
def test_transaction_row_rejects_negative_unit_price(negative_rate_scenario, rate):
    """The row reports the negative price."""
    app = negative_rate_scenario

    with app.app_context():
        errors = _transaction_adapter().validate_row({"document_ref": "PR-1", "cantidad": "1", "precio_unitario": rate})

    assert "El precio unitario no puede ser negativo." in errors


def test_purchase_order_validation_rejects_negative_price(negative_rate_scenario):
    """The purchase-order prevalidation reports the same rule."""
    app = negative_rate_scenario
    row = {
        "document_ref": "PO-1",
        "fecha": "2026-05-10",
        "tercero": "SUP-1",
        "producto": "ITEM-1",
        "cantidad": "1",
        "precio_unitario": "-1",
    }

    with app.app_context():
        errors = PurchaseOrderAdapter().validate_row(row)

    assert "El precio unitario no puede ser negativo." in errors


@pytest.mark.parametrize(
    ("currency_code", "active"),
    [
        ("OFF", False),
        ("NOPE", None),
    ],
)
def test_transaction_currency_must_exist_and_be_active(negative_rate_scenario, currency_code, active):
    """Explicit exchange rates cannot bypass the active currency catalog."""
    app = negative_rate_scenario
    with app.app_context():
        if active is not None:
            database.session.add(Currency(code=currency_code, name="Moneda deshabilitada", decimals=2, active=active))
            database.session.commit()

        errors = _transaction_adapter().validate_document(
            [
                {
                    "document_ref": "PR-CURRENCY",
                    "fecha": "2026-05-10",
                    "producto": "ITEM-1",
                    "cantidad": "1",
                    "precio_unitario": "1",
                    "moneda": currency_code,
                    "tipo_cambio": "1.2",
                }
            ],
            {"company_id": "alpha"},
        )

    expected = (
        f"La moneda transaccional '{currency_code}' está inactiva."
        if active is False
        else f"La moneda transaccional '{currency_code}' no existe en el catálogo."
    )
    assert expected in errors


def test_same_currency_import_uses_unit_rate(negative_rate_scenario):
    """A same-currency document keeps a unit exchange rate despite the payload rate."""
    app = negative_rate_scenario
    with app.app_context():
        database.session.add(UOM(code="UND", name="Unidad", is_active=True))
        database.session.flush()
        database.session.add(
            Item(
                code="ITEM-SAME-CURRENCY",
                name="Artículo de prueba",
                item_type="goods",
                is_stock_item=False,
                is_purchase_item=True,
                default_uom="UND",
            )
        )
        database.session.flush()
        document = PurchaseRequestAdapter().build_document(
            [
                {
                    "document_ref": "PR-SAME-CURRENCY",
                    "fecha": "2026-05-10",
                    "producto": "ITEM-SAME-CURRENCY",
                    "cantidad": "1",
                    "precio_unitario": "1",
                    "moneda": "NIO",
                    "tipo_cambio": "99",
                }
            ],
            {"company_id": "alpha"},
        )

    assert document["header"].transaction_currency == "NIO"
    assert document["header"].base_currency == "NIO"
    assert document["header"].exchange_rate == Decimal("1")
    assert document["items"][0].amount == Decimal("1")
