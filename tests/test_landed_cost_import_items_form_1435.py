# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1435: landed cost debe leer líneas con claves de grilla compartida."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from flask import Flask

from cacao_accounting.compras import services
from cacao_accounting.compras.services import _parse_grid_rows_from_form, _save_import_landed_cost_items


class _FakeQuery:
    def __init__(self, item):
        self._item = item

    def filter_by(self, **kwargs):
        return self

    def scalar_one_or_none(self):
        return self._item


class _FakeSession:
    def __init__(self, item):
        self._item = item
        self.added = []

    def execute(self, _query):
        return _FakeQuery(self._item)

    def add(self, obj):
        self.added.append(obj)


def test_parse_grid_rows_accepts_shared_grid_keys_1435():
    """La grilla compartida usa item_code_0, no item_item_code_0."""
    app = Flask(__name__)
    with app.test_request_context(
        "/compras/landed-cost/new",
        method="POST",
        data={
            "item_code_0": "ITM001",
            "item_name_0": "Item 1",
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "10.00",
            "warehouse_0": "WH1",
        },
    ):
        rows = _parse_grid_rows_from_form(
            "item",
            [
                "item_code",
                "item_name",
                "qty",
                "uom",
                "rate",
                "amount",
                "warehouse",
                "weight_uom",
                "weight",
                "volume_uom",
                "volume",
            ],
        )

    assert rows["0"]["item_code"] == "ITM001"
    assert rows["0"]["qty"] == "2"


def test_save_landed_cost_items_accepts_shared_grid_keys_1435(monkeypatch):
    """#1435: guardar landed cost no debe perder líneas de la grilla compartida."""
    item = SimpleNamespace(code="ITM001", name="Item 1", is_active=True, is_purchase_item=True, is_stock_item=True)
    fake_session = _FakeSession(item)
    monkeypatch.setattr(services.database, "session", fake_session)
    monkeypatch.setattr(services, "_validated_landed_cost_item_uom", lambda _uom: "UND")

    registro = SimpleNamespace(id="LC-1", exchange_rate=Decimal("1"))
    app = Flask(__name__)
    with app.test_request_context(
        "/compras/landed-cost/new",
        method="POST",
        data={
            "item_code_0": "ITM001",
            "qty_0": "2",
            "rate_0": "10.00",
            "uom_0": "UND",
            "warehouse_0": "WH1",
        },
    ):
        total = _save_import_landed_cost_items(registro)

    assert total == Decimal("20.00")
    assert len(fake_session.added) == 1
    saved = fake_session.added[0]
    assert saved.item_code == "ITM001"
    assert saved.qty == Decimal("2")
    assert saved.rate == Decimal("10.00")
