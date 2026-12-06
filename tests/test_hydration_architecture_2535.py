# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones de arquitectura del servicio central de hidratación (#2535)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json

import pytest
from sqlalchemy import func, select

from cacao_accounting.database import (
    GLEntry,
    Party,
    SalesOrder,
    SalesOrderItem,
    database,
)
from cacao_accounting.document_flow.hydration import (
    prepare_append_source_lines,
    prepare_derived_document,
    prepare_source_context,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document, get_pending_lines


def _party(code: str) -> Party:
    """Recupera un tercero vigente en la sesión de la prueba."""
    return database.session.execute(select(Party).filter_by(code=code)).scalar_one()


def _sales_order(*, number: str, rate: str = "36.5", posting_date: date | None = None) -> SalesOrder:
    """Crea una orden de venta aprobada con una línea y moneda explícita."""
    customer = _party("CLI001")
    order = SalesOrder(
        company="cacao",
        document_no=number,
        customer_id=customer.id,
        customer_name=customer.name,
        posting_date=posting_date or date(2026, 5, 10),
        docstatus=1,
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal(rate),
    )
    database.session.add(order)
    database.session.flush()
    database.session.add(
        SalesOrderItem(
            sales_order_id=order.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            description="Línea de origen",
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("5"),
            amount=Decimal("10"),
            warehouse="BOD01",
        )
    )
    database.session.commit()
    return order


def test_derived_document_and_append_lines_share_the_same_mapping(entorno_contable_aislado):
    """Crear desde y cargar elementos producen el mismo contrato observable."""
    order = _sales_order(number="SO-HYD-ARCH-1")
    derived = prepare_derived_document("sales_order", order.id, "sales_invoice")
    appended = prepare_append_source_lines(
        "sales_invoice",
        {"company": "cacao", "lines": []},
        [{"source_type": "sales_order", "source_id": order.id}],
    )

    for header in (derived["header"], appended["header"]):
        assert header["company"] == "cacao"
        assert header["transaction_currency"] == "USD"
        assert header["customer_id"] == _party("CLI001").id
        assert header["customer_name"] == _party("CLI001").name

    derived_line, appended_line = derived["lines"][0], appended["lines"][0]
    for field in ("source_type", "source_id", "source_item_id", "item_code", "uom", "rate", "amount", "warehouse"):
        assert derived_line[field] == appended_line[field]
    assert Decimal(derived_line["qty"]) == Decimal(appended_line["qty"]) == Decimal("2")
    assert (
        Decimal(derived_line["pending_qty_in_base_uom"]) == Decimal(appended_line["pending_qty_in_base_uom"]) == Decimal("2")
    )


def test_hydration_accepts_sources_with_different_historical_rates(entorno_contable_aislado):
    """La tasa del destino se resuelve por su fecha, no por igualdad de tasas."""
    first = _sales_order(number="SO-HYD-RATE-1", rate="36.5", posting_date=date(2026, 5, 1))
    second = _sales_order(number="SO-HYD-RATE-2", rate="37.0", posting_date=date(2026, 5, 2))
    assert first.exchange_rate != second.exchange_rate

    context = prepare_source_context(
        "sales_invoice",
        [
            {"source_type": "sales_order", "source_id": first.id},
            {"source_type": "sales_order", "source_id": second.id},
        ],
        company="cacao",
    )

    assert context["transaction_currency"] == "USD"
    assert context["base_currency"] == "NIO"
    assert context["exchange_rate"] == Decimal("36.500000000")
    assert database.session.get(SalesOrder, first.id).exchange_rate == Decimal("36.5")
    assert database.session.get(SalesOrder, second.id).exchange_rate == Decimal("37.0")


def test_hydration_rejects_client_header_manipulation(entorno_contable_aislado):
    """El navegador no puede sustituir el tercero ni la moneda del origen."""
    order = _sales_order(number="SO-HYD-TAMPER-1")
    other = Party(code="CLI-OTHER", name="Cliente Ajeno", is_customer=True)
    database.session.add(other)
    database.session.commit()

    with pytest.raises(DocumentFlowError):
        prepare_derived_document(
            "sales_order",
            order.id,
            "sales_invoice",
            payload={"customer_id": other.id},
        )
    with pytest.raises(DocumentFlowError):
        prepare_derived_document(
            "sales_order",
            order.id,
            "sales_invoice",
            payload={"transaction_currency": "NIO"},
        )


def test_hydration_does_not_write_financial_evidence(entorno_contable_aislado):
    """Preparar una propuesta no crea GL ni relaciones documentales."""
    order = _sales_order(number="SO-HYD-READONLY-1")
    before = database.session.execute(select(func.count(GLEntry.id))).scalar_one()
    prepare_derived_document("sales_order", order.id, "sales_invoice")
    prepare_append_source_lines(
        "sales_invoice",
        {"company": "cacao", "lines": []},
        [{"source_type": "sales_order", "source_id": order.id}],
    )
    after = database.session.execute(select(func.count(GLEntry.id))).scalar_one()
    assert before == after


def test_hydration_rejects_mixed_currencies(entorno_contable_aislado):
    """Dos fuentes con monedas distintas no se consolidan en un destino."""
    first = _sales_order(number="SO-HYD-MIX-1", rate="36.5")
    second = _sales_order(number="SO-HYD-MIX-2", rate="36.5")
    second.transaction_currency = "NIO"
    database.session.commit()

    with pytest.raises(DocumentFlowError):
        prepare_source_context(
            "sales_invoice",
            [
                {"source_type": "sales_order", "source_id": first.id},
                {"source_type": "sales_order", "source_id": second.id},
            ],
            company="cacao",
        )


def test_append_lines_preserves_existing_target_lines(entorno_contable_aislado):
    """Una línea ya incorporada no se duplica y conserva su cantidad."""
    order = _sales_order(number="SO-HYD-DUP-1")
    line_id = database.session.execute(select(SalesOrderItem.id).filter_by(sales_order_id=order.id)).scalar_one()
    appended = prepare_append_source_lines(
        "sales_invoice",
        {
            "company": "cacao",
            "customer_name": "Nombre editado por el usuario",
            "lines": [
                {
                    "source_type": "sales_order",
                    "source_id": order.id,
                    "source_item_id": line_id,
                    "qty": "1",
                }
            ],
        },
        [{"source_type": "sales_order", "source_id": order.id}],
    )

    assert Decimal(appended["lines"][0]["eligible_qty"]) == Decimal("1")
    assert appended["header"]["customer_name"] == "Nombre editado por el usuario"

    full = prepare_append_source_lines(
        "sales_invoice",
        {
            "company": "cacao",
            "lines": [
                {
                    "source_type": "sales_order",
                    "source_id": order.id,
                    "source_item_id": line_id,
                    "qty": "2",
                }
            ],
        },
        [{"source_type": "sales_order", "source_id": order.id}],
    )
    assert full["lines"] == []


def test_pending_lines_service_uses_existing_target_lines(entorno_contable_aislado):
    """El endpoint de pendientes descuenta lo ya incorporado al formulario."""
    order = _sales_order(number="SO-HYD-API-REMAINDER")
    line_id = database.session.execute(select(SalesOrderItem.id).filter_by(sales_order_id=order.id)).scalar_one()

    lines = get_pending_lines(
        source_document_type="sales_order",
        source_document_ids=[order.id],
        target_document_type="sales_invoice",
        company="cacao",
        target_context={
            "lines": [
                {
                    "source_type": "sales_order",
                    "source_id": order.id,
                    "source_item_id": line_id,
                    "qty": "1",
                }
            ]
        },
    )

    assert len(lines) == 1
    assert Decimal(lines[0]["eligible_qty"]) == Decimal("1")


def test_pending_lines_api_returns_header_and_remaining_quantity(entorno_contable_aislado):
    """El endpoint devuelve cabecera y remanente al formulario abierto."""
    order = _sales_order(number="SO-HYD-API-CONTEXT")
    line_id = database.session.execute(select(SalesOrderItem.id).filter_by(sales_order_id=order.id)).scalar_one()
    client = entorno_contable_aislado.app.test_client()
    client.post("/login", data={"usuario": "admin", "acceso": "AdminPass!123"}, follow_redirects=True)
    target_context = {
        "header": {"company": "cacao", "customer_name": "Nombre editado"},
        "lines": [
            {
                "source_type": "sales_order",
                "source_id": order.id,
                "source_item_id": line_id,
                "qty": "1",
            }
        ],
    }

    response = client.get(
        "/api/document-flow/pending-lines",
        query_string={
            "source_type": "sales_order",
            "target_type": "sales_invoice",
            "source_id": order.id,
            "company": "cacao",
            "target_context": json.dumps(target_context),
        },
    )

    assert response.status_code == 200
    data = response.get_json()
    assert Decimal(data["items"][0]["qty"]) == Decimal("1")
    assert data["header"]["customer_name"] == "Nombre editado"
    assert data["conflicts"] == []


def test_create_target_rejects_payload_party_manipulation(entorno_contable_aislado):
    """La API persistente tampoco confía en un tercero enviado por el cliente."""
    order = _sales_order(number="SO-HYD-API-TAMPER")
    other = Party(code="CLI-API-OTHER", name="Cliente Ajeno API", is_customer=True)
    database.session.add(other)
    database.session.commit()

    with pytest.raises(DocumentFlowError):
        create_target_document(
            {
                "target_document_type": "sales_invoice",
                "company": "cacao",
                "posting_date": "2026-05-15",
                "customer_id": other.id,
                "lines": [
                    {
                        "source_document_type": "sales_order",
                        "source_document_id": order.id,
                        "source_row_id": database.session.execute(
                            select(SalesOrderItem.id).filter_by(sales_order_id=order.id)
                        ).scalar_one(),
                        "qty": "1",
                    }
                ],
            },
            commit=False,
        )
