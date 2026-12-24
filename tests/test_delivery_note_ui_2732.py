# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2732: la remisión conserva encabezado y tarifa al editar o guardar."""

from __future__ import annotations

import json
import re
from datetime import date

from sqlalchemy import select

from cacao_accounting.database import DeliveryNote, DeliveryNoteItem, NamingSeries, Party, User, database

FECHA = date(2026, 5, 15)


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _initial_header(html: str) -> dict[str, object]:
    """Extrae el encabezado inicial del config de transactionForm."""
    match = re.search(r'"initialHeader":\s*(\{[^}]*\})', html)
    assert match is not None
    return json.loads(match.group(1))


def test_edicion_precarga_serie_de_numeracion(entorno_contable_aislado):
    """El formulario de edición conserva la secuencia del documento."""
    app = entorno_contable_aislado.app
    with app.app_context():
        series = NamingSeries(
            name="REM-2732",
            entity_type="delivery_note",
            company="cacao",
            prefix_template="REM-2732-",
            is_active=True,
            is_default=True,
        )
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add(series)
        database.session.flush()
        note = DeliveryNote(
            company="cacao",
            customer_id=customer.id,
            customer_name=customer.name,
            posting_date=FECHA,
            transaction_currency="NIO",
            naming_series_id=series.id,
            docstatus=0,
        )
        database.session.add(note)
        database.session.flush()
        database.session.add(
            DeliveryNoteItem(
                delivery_note_id=note.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=FECHA.day,
                qty_in_base_uom=FECHA.day,
                uom="UND",
                rate=100,
                amount=100 * FECHA.day,
                warehouse="BOD01",
            )
        )
        database.session.commit()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        note_id = str(note.id)
        series_id = str(series.id)

    response = _authenticated_client(app, admin_id).get(f"/sales/delivery-note/{note_id}/edit")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    header = _initial_header(html)
    assert header["naming_series"] == series_id
    assert header["naming_series_label"] == "REM-2732"
    assert header["from_warehouse"] == "BOD01"
    assert "initialValue: header.from_warehouse" in html
    assert 'x-show="!header.currency"' not in html


def test_edicion_hidrata_moneda_funcional_si_el_borrador_no_la_tiene(entorno_contable_aislado):
    """Un borrador sin moneda transaccional no puede quedar bloqueado al editar."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        note = DeliveryNote(
            company="cacao",
            customer_id=customer.id,
            customer_name=customer.name,
            posting_date=FECHA,
            transaction_currency=None,
            docstatus=0,
        )
        database.session.add(note)
        database.session.commit()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        note_id = str(note.id)

    response = _authenticated_client(app, admin_id).get(f"/sales/delivery-note/{note_id}/edit")

    assert response.status_code == 200
    header = _initial_header(response.get_data(as_text=True))
    assert header["currency"] == "NIO"


def test_grilla_envia_tarifa_aunque_la_columna_este_oculta(entorno_contable_aislado):
    """La tarifa resuelta del catálogo viaja en un input oculto si no se muestra el precio."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    html = _authenticated_client(app, admin_id).get("/sales/delivery-note/new").get_data(as_text=True)

    assert "!visibleColumns.some((column) => column.field === 'rate')" in html
    assert "!visibleColumns.some((column) => column.field === 'amount')" in html
