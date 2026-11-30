# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1112: las fichas de cliente y proveedor muestran su historial de confirmaciones."""

from __future__ import annotations

from datetime import date

from cacao_accounting.database import BalanceConfirmation, Party, database


def test_cliente_y_proveedor_muestran_confirmaciones(entorno_contable, authenticated_client, monkeypatch):
    """El helper usa las compañías autorizadas cuando la plantilla no pasa company."""
    monkeypatch.setitem(entorno_contable.app.config, "MODO_ESCRITORIO", False)
    with entorno_contable.app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        database.session.add_all(
            [
                BalanceConfirmation(
                    company="cacao",
                    document_no="BC-CLI-1112",
                    party_type="customer",
                    party_id=customer.id,
                    cutoff_date=date(2026, 5, 15),
                ),
                BalanceConfirmation(
                    company="cacao",
                    document_no="BC-PRV-1112",
                    party_type="supplier",
                    party_id=supplier.id,
                    cutoff_date=date(2026, 5, 15),
                ),
            ]
        )
        database.session.commit()
        customer_id, supplier_id = customer.id, supplier.id

    client = authenticated_client("admin")
    customer_page = client.get(f"/sales/customer/{customer_id}")
    supplier_page = client.get(f"/buying/supplier/{supplier_id}")

    assert customer_page.status_code == 200
    assert "BC-CLI-1112" in customer_page.get_data(as_text=True)
    assert supplier_page.status_code == 200
    assert "BC-PRV-1112" in supplier_page.get_data(as_text=True)
