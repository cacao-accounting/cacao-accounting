# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1099: la prevalidación usa la misma tasa histórica que la aplicación."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import ExchangeRate, Party, PaymentEntry, SalesInvoice, database

FECHA = date(2026, 5, 1)


def _escenario(app, payment_amount: str) -> dict[str, str]:
    """Crea una factura USD y un pago NIO con la tasa histórica 36.5."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        historical_rate = database.session.execute(
            select(ExchangeRate).filter_by(origin="USD", destination="NIO", date=FECHA)
        ).scalar_one_or_none()
        if historical_rate is None:
            database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.50"), date=FECHA))
        cliente = Party(code=f"FX-{suffix}", name="Cliente FX", is_customer=True, is_active=True)
        database.session.add(cliente)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"FX-{suffix}",
            document_type="sales_invoice",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.50"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        pago = PaymentEntry(
            company="cacao",
            payment_type="receive",
            posting_date=FECHA,
            paid_amount=Decimal(payment_amount),
            base_paid_amount=Decimal(payment_amount),
            received_amount=Decimal(payment_amount),
            base_received_amount=Decimal(payment_amount),
            currency="NIO",
            exchange_rate=Decimal("1"),
            party_type="customer",
            party_id=cliente.id,
            docstatus=1,
            document_no=f"FXPAY-{suffix}",
        )
        database.session.add_all([factura, pago])
        database.session.commit()
        return {"payment": pago.id, "reference": factura.id, "party": cliente.id}


def _validar(
    authenticated_client,
    ids: dict[str, str],
    *,
    rate: str,
    allocation_date: date,
) -> dict:
    """Prevalida una asignación multimoneda mediante el endpoint público."""
    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {
                "company_id": "cacao",
                "allocation_date": allocation_date.isoformat(),
                "filters": {"party_type": "customer", "party_id": ids["party"]},
            },
            "rows": [
                {
                    "payment_id": ids["payment"],
                    "reference_type": "sales_invoice",
                    "reference_id": ids["reference"],
                    "allocated_amount": "100",
                    "payment_exchange_rate": rate,
                }
            ],
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_tasa_declarada_baja_no_oculta_el_exceso_historico(app, authenticated_client):
    """Con tasa histórica 36.5 y pago 3600, declarar 35 no debe aceptar 100 USD."""
    ids = _escenario(app, "3600")

    payload = _validar(authenticated_client, ids, rate="35", allocation_date=FECHA)

    assert payload["valid"] is False
    assert any(
        error["field"] == "allocated_amount" and "saldo disponible del pago" in error["message"] for error in payload["errors"]
    )


def test_tasa_declarada_alta_no_rechaza_una_asignacion_valida(app, authenticated_client):
    """Con tasa histórica 36.5 y pago 3700, declarar 40 no debe rechazar 100 USD."""
    ids = _escenario(app, "3700")

    payload = _validar(authenticated_client, ids, rate="40", allocation_date=FECHA)

    assert payload["valid"] is True
    assert payload["errors"] == []
    assert len(payload["rows"]) == 1


def test_el_endpoint_rechaza_una_fecha_de_aplicacion_invalida(authenticated_client):
    """La prevalidación HTTP no acepta una fecha de aplicación malformada."""
    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {"company_id": "cacao", "allocation_date": "no-es-fecha", "filters": {}},
            "rows": [{}],
        },
    )

    assert response.status_code == 400, response.get_data(as_text=True)
    error = response.get_json()["errors"][0]
    assert error["field"] == "allocation_date"
    assert "fecha de aplicación no es válida" in error["message"]


def test_tasa_historica_ausente_bloquea_la_prevalidacion(app, authenticated_client):
    """Sin tasa registrada antes de la fecha, la fila no puede validarse."""
    ids = _escenario(app, "3700")

    payload = _validar(authenticated_client, ids, rate="36.5", allocation_date=date(2026, 4, 30))

    assert payload["valid"] is False
    assert any(
        error["field"] == "payment_exchange_rate" and "tasa registrada" in error["message"] for error in payload["errors"]
    )
