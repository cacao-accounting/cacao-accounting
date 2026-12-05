# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1204/#1205: la prevalidación de conciliación iguala al flujo de aplicación.

Cubre que los ajustes no igualen o superen el monto asignado y que el saldo
disponible del pago se acumule entre líneas de la misma carga.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Party, PaymentEntry, SalesInvoice, database


def _escenario_api(app, invoice_totals: list[str], payment_totals: list[str] | None = None) -> dict[str, object]:
    """Create approved invoices and payments for validation endpoint tests."""
    suffix = uuid4().hex[:8]
    payment_totals = payment_totals or ["100"]
    with app.app_context():
        customer = Party(code=f"BATCH-{suffix}", name="Cliente batch", is_customer=True, is_active=True)
        database.session.add(customer)
        database.session.flush()
        invoices = [
            SalesInvoice(
                company="cacao",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                document_no=f"BATCH-{suffix}-{index}",
                document_type="sales_invoice",
                customer_id=customer.id,
                customer_name=customer.name,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                grand_total=Decimal(total),
                outstanding_amount=Decimal(total),
            )
            for index, total in enumerate(invoice_totals, start=1)
        ]
        payments = [
            PaymentEntry(
                company="cacao",
                payment_type="receive",
                posting_date=date(2026, 5, 15),
                paid_amount=Decimal(total),
                received_amount=Decimal(total),
                currency="NIO",
                party_type="customer",
                party_id=customer.id,
                docstatus=1,
                document_no=f"BATCH-PAY-{suffix}-{index}",
            )
            for index, total in enumerate(payment_totals, start=1)
        ]
        database.session.add_all([*invoices, *payments])
        database.session.commit()
        return {
            "party": customer.id,
            "payments": [payment.id for payment in payments],
            "invoices": [invoice.id for invoice in invoices],
        }


def _fila(ids: dict[str, object], invoice_index: int, amount: str, payment_index: int = 0) -> dict[str, str]:
    """Build one imported allocation line from seeded document identities."""
    payment_ids = ids["payments"]
    invoice_ids = ids["invoices"]
    return {
        "payment_id": str(payment_ids[payment_index]),
        "reference_type": "sales_invoice",
        "reference_id": str(invoice_ids[invoice_index]),
        "allocated_amount": amount,
    }


def _validar_lote_api(authenticated_client, ids: dict[str, object], rows: list[dict[str, str]]) -> dict[str, object]:
    """Validate supplied payment-reconciliation lines through the public API."""
    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {
                "company_id": "cacao",
                "allocation_date": "2026-05-15",
                "filters": {"party_type": "customer", "party_id": ids["party"]},
            },
            "rows": rows,
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_api_rechaza_ajustes_que_igualan_el_monto(app, authenticated_client):
    """#1204: el contrato de importación rechaza ajustes iguales al aplicado."""
    ids = _escenario_api(app, ["500"])
    row = _fila(ids, 0, "100") | {"discount_amount": "60", "gain_loss_amount": "40"}

    payload = _validar_lote_api(authenticated_client, ids, [row])

    assert payload["valid"] is False
    assert len(payload["errors"]) == 1
    error = payload["errors"][0]
    assert error["row"] == 1
    assert error["field"] == "discount_amount"
    assert "igual o mayor al monto aplicado" in error["message"]


def test_api_acepta_ajustes_inferiores_al_monto(app, authenticated_client):
    """#1204: los ajustes menores al aplicado conservan consumo positivo."""
    ids = _escenario_api(app, ["500"])
    row = _fila(ids, 0, "100") | {"discount_amount": "10", "gain_loss_amount": "5"}

    payload = _validar_lote_api(authenticated_client, ids, [row])

    assert payload["valid"] is True
    assert payload["errors"] == []
    assert len(payload["rows"]) == 1


def test_api_rechaza_acumulado_del_pago_entre_documentos_distintos(app, authenticated_client):
    """El API rechaza 60 + 60 contra dos facturas y un pago de 100."""
    ids = _escenario_api(app, ["60", "60"])
    rows = [_fila(ids, 0, "60"), _fila(ids, 1, "60")]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is False
    assert any(error["row"] == 2 and "saldo disponible del pago" in error["message"] for error in payload["errors"])
    assert all(error["row"] != 1 for error in payload["errors"])


def test_api_rechaza_acumulado_de_pago_y_documento_en_la_misma_pareja(app, authenticated_client):
    """El API informa que la segunda fila excede ambos saldos de 100."""
    ids = _escenario_api(app, ["100"])
    rows = [_fila(ids, 0, "60"), _fila(ids, 0, "60")]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is False
    row_two_errors = [error for error in payload["errors"] if error["row"] == 2]
    assert any("saldo disponible del pago" in error["message"] for error in row_two_errors)
    assert any("saldo pendiente del documento" in error["message"] for error in row_two_errors)
    assert all(error["row"] != 1 for error in payload["errors"])


def test_api_acepta_asignaciones_dentro_del_saldo_del_pago(app, authenticated_client):
    """Dos asignaciones de 40 a documentos distintos caben en el pago de 100."""
    ids = _escenario_api(app, ["40", "40"])
    rows = [_fila(ids, 0, "40"), _fila(ids, 1, "40")]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is True
    assert payload["errors"] == []
    assert len(payload["rows"]) == 2


def test_api_acumula_saldo_documental_entre_pagos(app, authenticated_client):
    """Dos pagos no pueden asignar juntos más que los 100 de una factura."""
    ids = _escenario_api(app, ["100"], ["80", "80"])
    rows = [_fila(ids, 0, "80", payment_index=0), _fila(ids, 0, "80", payment_index=1)]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is False
    assert any(error["row"] == 2 and "saldo pendiente del documento" in error["message"] for error in payload["errors"])
    assert all(error["row"] != 1 for error in payload["errors"])


def test_api_acepta_asignaciones_dentro_del_saldo_documental(app, authenticated_client):
    """Dos pagos distintos pueden aplicar 80 + 80 sobre una factura de 200."""
    ids = _escenario_api(app, ["200"], ["80", "80"])
    rows = [_fila(ids, 0, "80", payment_index=0), _fila(ids, 0, "80", payment_index=1)]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is True
    assert payload["errors"] == []
    assert len(payload["rows"]) == 2


def test_api_fila_rechazada_no_consume_saldo_documental(app, authenticated_client):
    """Una fila rechazada por pago no reserva saldo de factura para la siguiente."""
    ids = _escenario_api(app, ["100"], ["20", "60"])
    rows = [_fila(ids, 0, "80", payment_index=0), _fila(ids, 0, "50", payment_index=1)]

    payload = _validar_lote_api(authenticated_client, ids, rows)

    assert payload["valid"] is False
    assert any(error["row"] == 1 and "saldo disponible del pago" in error["message"] for error in payload["errors"])
    assert all(error["row"] != 2 for error in payload["errors"])
