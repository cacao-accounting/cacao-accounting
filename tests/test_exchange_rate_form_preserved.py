# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1956: altas y ediciones rechazadas conservan ambas monedas."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import ExchangeRate, database

pytestmark = pytest.mark.usefixtures("entorno_contable")


def test_exchange_rate_currency_fields_use_search_select(authenticated_client):
    """Currency pickers load real choices on focus and submit currency codes."""
    client = authenticated_client("admin")
    response = client.get("/accounting/exchange/new")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'doctype: "currency"' in html
    assert html.count("preloadOnFocus: true") == 2
    assert 'name: "origin"' in html
    assert 'name: "destination"' in html
    assert 'id="origin" name="origin"' in html
    assert 'id="destination" name="destination"' in html
    assert '<datalist id="monedas">' not in html

    options = client.get("/api/search-select?doctype=currency").get_json()["results"]
    assert {option["value"] for option in options} >= {"NIO", "USD"}


def test_alta_rechazada_conserva_origen_y_destino(authenticated_client):
    """El rechazo conserva campos enviados y no agrega evidencia de tasa."""
    with database.session() as session:
        antes = session.execute(
            database.select(
                ExchangeRate.id, ExchangeRate.origin, ExchangeRate.destination, ExchangeRate.rate, ExchangeRate.date
            ).order_by(ExchangeRate.id)
        ).all()

    response = authenticated_client("admin").post(
        "/accounting/exchange/new",
        data={"origin": "NIO", "destination": "NIO", "rate": "1", "date": "2026-11-23"},
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "La moneda origen y destino deben ser diferentes." in html
    assert 'initialValue: "NIO"' in html
    assert html.count('initialValue: "NIO"') == 2
    with database.session() as session:
        despues = session.execute(
            database.select(
                ExchangeRate.id, ExchangeRate.origin, ExchangeRate.destination, ExchangeRate.rate, ExchangeRate.date
            ).order_by(ExchangeRate.id)
        ).all()
    assert despues == antes


def test_edicion_rechazada_conserva_post_y_get_muestra_tasa_actual(app, authenticated_client):
    """GET de edición repuebla datos guardados y POST inválido mantiene lo enviado."""
    rate_date = date(2099, 1, 1)
    with app.app_context():
        rate = ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=rate_date)
        database.session.add(rate)
        database.session.commit()
        rate_id = rate.id

    client = authenticated_client("admin")
    initial = client.get(f"/accounting/exchange/{rate_id}/edit")
    assert initial.status_code == 200
    initial_html = initial.get_data(as_text=True)
    assert 'initialValue: "USD"' in initial_html
    assert 'initialValue: "NIO"' in initial_html
    assert re.search(r'id="rate"[^>]*value="36(?:\.0+)?"', initial_html)
    assert re.search(r'id="date"[^>]*value="2099-01-01"', initial_html)

    rejected = client.post(
        f"/accounting/exchange/{rate_id}/edit",
        data={"origin": "NIO", "destination": "NIO", "rate": "37", "date": rate_date.isoformat()},
    )

    assert rejected.status_code == 200
    html = rejected.get_data(as_text=True)
    assert "La moneda origen y destino deben ser diferentes." in html
    assert 'initialValue: "NIO"' in html
    assert html.count('initialValue: "NIO"') == 2
    assert re.search(r'id="rate"[^>]*value="37(?:\.0+)?"', html)
    assert re.search(r'id="date"[^>]*value="2099-01-01"', html)
    with app.app_context():
        database.session.expire_all()
        persisted = database.session.get(ExchangeRate, rate_id)
        assert persisted is not None
        assert (persisted.origin, persisted.destination, persisted.rate, persisted.date) == (
            "USD",
            "NIO",
            Decimal("36"),
            rate_date,
        )
