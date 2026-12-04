# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2163: el listado de tasas muestra la precisión persistida."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.database import ExchangeRate, database

pytestmark = pytest.mark.usefixtures("entorno_contable")


def test_listado_de_tasas_conserva_los_decimales_almacenados(app, authenticated_client):
    """La tasa no se redondea a cuatro decimales al listarla."""
    with app.app_context():
        rate = ExchangeRate(
            origin="USD",
            destination="NIO",
            rate=Decimal("37.123456789"),
            date=date(2099, 1, 1),
        )
        database.session.add(rate)
        database.session.commit()

    response = authenticated_client().get("/accounting/exchange")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "1 USD = 37.123456789 NIO" in html
    assert "2099-01-01" in html
    assert "37.1235" not in html
