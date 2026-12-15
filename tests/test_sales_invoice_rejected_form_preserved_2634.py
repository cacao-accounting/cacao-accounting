# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2634: un guardado rechazado de factura conserva el encabezado capturado.

El POST inválido debe volver a mostrar el formulario con la moneda, el cliente, la
secuencia, el almacén y las líneas enviados, usando las claves que consume
``transaction-form.js`` (``currency``, ``party`` y ``naming_series``). No debe crear
ningún documento.
"""

from __future__ import annotations

import json
import re
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.database import (
    CompanyParty,
    NamingSeries,
    Party,
    SalesInvoice,
    Sequence,
    SeriesSequenceMap,
    User,
    database,
)

FECHA = date(2026, 5, 15)
_X_DATA = re.compile(r"x-data='transactionForm\((.*?)\)'", re.S)


def _cliente(app):
    """Autentica al administrador de la aplicación aislada."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(inspect(admin).identity[0])
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def _customer(app, suffix: str) -> tuple[str, str]:
    """Crea un cliente activo y habilitado para la compañía de prueba."""
    name = f"Cliente {suffix}"
    with app.app_context():
        customer = Party(code=f"CLI-{suffix}", name=name, is_customer=True, is_active=True)
        database.session.add(customer)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=customer.id, is_active=True))
        database.session.commit()
        return str(customer.id), name


def _naming_series(app) -> tuple[str, str]:
    """Devuelve una serie de ventas activa con secuencia, creándola si hace falta."""
    with app.app_context():
        series = (
            database.session.execute(
                select(NamingSeries)
                .join(SeriesSequenceMap, SeriesSequenceMap.naming_series_id == NamingSeries.id)
                .filter(NamingSeries.entity_type == "sales_invoice", NamingSeries.is_active.is_(True))
            )
            .scalars()
            .first()
        )
        if series is None:
            sequence = Sequence(
                name=f"FV-2634 {uuid4().hex[:8]}",
                current_value=0,
                increment=1,
                padding=5,
                reset_policy="yearly",
            )
            series = NamingSeries(
                name=f"FV-2634-{uuid4().hex[:8]}",
                entity_type="sales_invoice",
                company="cacao",
                prefix_template="FV-",
                is_active=True,
                is_default=False,
            )
            database.session.add_all([sequence, series])
            database.session.flush()
            database.session.add(SeriesSequenceMap(naming_series_id=series.id, sequence_id=sequence.id, priority=0))
            database.session.commit()
        return str(series.id), f"{series.name} ({series.prefix_template})"


def _payload(customer_id: str, series_id: str, remarks: str, currency_field: str = "currency") -> dict[str, str]:
    """Payload HTTP con una línea incompleta que fuerza el rechazo de validación."""
    return {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": FECHA.isoformat(),
        currency_field: "NIO",
        "naming_series": series_id,
        "warehouse": "BOD-2634",
        "remarks": remarks,
        "item_code_0": "",
        "item_name_0": "Linea incompleta",
        "qty_0": "3",
        "uom_0": "UND",
    }


def _transaction_config(response) -> dict:
    """Extrae el objeto transaction_config embebido en el formulario."""
    match = _X_DATA.search(response.get_data(as_text=True))
    assert match, "El formulario re-renderizado no contiene transactionForm"
    return json.loads(match.group(1))


def _assert_header_preserved(config: dict, customer_id: str, customer_name: str, series_id: str, series_label: str):
    """Verifica las claves de encabezado que lee el formulario, no las del POST."""
    header = config["initialHeader"]
    assert header["company"] == "cacao"
    assert header["currency"] == "NIO"
    assert header["party"] == customer_id
    assert header["party_label"] == customer_name
    assert header["naming_series"] == series_id
    assert header["naming_series_label"] == series_label
    assert header["warehouse"] == "BOD-2634"
    assert header["posting_date"] == FECHA.isoformat()
    assert config["initialLines"][0]["item_name"] == "Linea incompleta"
    assert config["initialLines"][0]["qty"] == "3"


@pytest.mark.parametrize("currency_field", ["currency", "transaction_currency"])
def test_rechazo_conserva_encabezado_lineas_y_series(entorno_contable_aislado, currency_field):
    """Un rechazo re-renderiza con los datos capturados y sin persistir la factura."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8]
    customer_id, customer_name = _customer(app, f"2634-{suffix}")
    series_id, series_label = _naming_series(app)
    remarks = f"FACTURA-RECHAZADA-{suffix}"
    client = _cliente(app)

    response = client.post(
        "/sales/sales-invoice/new",
        data=_payload(customer_id, series_id, remarks, currency_field),
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "El documento requiere al menos una línea." in body
    assert "Recurso no encontrado" not in body
    config = _transaction_config(response)
    _assert_header_preserved(config, customer_id, customer_name, series_id, series_label)
    assert "initialValue: header.naming_series" in body
    assert "initialLabel: header.naming_series_label" in body
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=remarks)).scalar_one_or_none() is None

    header = config["initialHeader"]
    second = client.post(
        "/sales/sales-invoice/new",
        data=_payload(header["party"], header["naming_series"], remarks),
    )
    assert second.status_code == 200
    second_config = _transaction_config(second)
    _assert_header_preserved(second_config, customer_id, customer_name, series_id, series_label)
    with app.app_context():
        assert database.session.execute(select(SalesInvoice).filter_by(remarks=remarks)).scalar_one_or_none() is None
