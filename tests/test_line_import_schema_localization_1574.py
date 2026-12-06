# SPDX-License-Identifier: Apache-2.0
"""Regresión #1574: etiquetas del esquema de importación se traducen."""

from __future__ import annotations

from cacao_accounting.database import User, database


def test_sales_request_schema_localizes_labels_and_keeps_aliases(app, authenticated_client):
    """Localiza etiquetas inglesas sin alterar aliases usados al importar."""
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        previous_language = admin.language
        admin.language = "en"
        database.session.commit()

    try:
        response = authenticated_client("admin").get("/api/line-import/schema?doctype=sales_request")
        assert response.status_code == 200
        schema = response.get_json()
        columns = {column["key"]: column for column in schema["columns"]}
        assert schema["label"] == "Sales Order Request"
        assert columns["item_code"]["label"] == "Item"
        assert columns["delivery_date"]["label"] == "Date of delivery"
        assert "artículo" in columns["item_code"]["aliases"] or "producto" in columns["item_code"]["aliases"]
        assert "item" in columns["item_code"]["aliases"]
    finally:
        with app.app_context():
            admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
            admin.language = previous_language
            database.session.commit()
