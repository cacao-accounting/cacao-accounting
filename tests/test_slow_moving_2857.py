"""Regresiones del umbral de inactividad por artículo y bodega."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cacao_accounting.reportes import services


@pytest.mark.parametrize(
    ("movements", "expected"),
    [
        ([(4, 3)], None),
        ([(30, 3)], None),
        ([(31, 3)], 31),
        ([(60, 3), (40, -3)], None),
        ([(60, 3), (40, -3), (4, 3)], None),
        ([(60, 3), (4, -1)], None),
        ([(60, 3), (35, -1)], 35),
    ],
)
def test_stock_age(monkeypatch, movements, expected):
    """Exigir más de treinta días desde la entrada vigente o la última salida."""
    cutoff = date(2026, 12, 30)
    entries = [
        SimpleNamespace(
            item_code="ART01",
            warehouse="BOD01",
            id=str(index),
            is_reversal=False,
            posting_date=cutoff - timedelta(days=age),
            qty_change=Decimal(qty),
            stock_value_difference=Decimal(qty),
        )
        for index, (age, qty) in enumerate(movements)
    ]
    monkeypatch.setattr(services, "_stock_reversal_ids_as_of", lambda *_: set())
    monkeypatch.setattr(services, "company_primary_currency", lambda _: "NIO")
    monkeypatch.setattr(services.database.session, "execute", lambda _: SimpleNamespace(scalars=lambda: entries))
    filters = services.OperationalReportFilters(company="cacao", date_to=cutoff)
    rows = services.get_slow_moving_items(filters, 30).rows
    assert [row.values["inactive_days"] for row in rows] == ([] if expected is None else [expected])
    if rows and len(entries) == 1:
        assert rows[0].values["last_outgoing_date"] is None
