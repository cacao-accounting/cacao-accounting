# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1961: los formularios renderizan los Incoterms activos del catálogo."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import Incoterm, database


def test_formularios_de_compra_y_venta_muestran_incoterms_activos(app, entorno_contable, authenticated_client):
    """La macro compartida recibe el catálogo activo y excluye los inactivos."""
    del entorno_contable
    suffix = uuid4().hex[:8]
    active_code = f"A{suffix}"
    inactive_code = f"I{suffix}"

    try:
        with app.app_context():
            database.session.add_all(
                [
                    Incoterm(code=active_code, version="2020", name="Active term", is_active=True),
                    Incoterm(code=inactive_code, version="2020", name="Inactive term", is_active=False),
                ]
            )
            database.session.commit()

        client = authenticated_client("admin")
        compras = client.get("/buying/purchase-order/new")
        ventas = client.get("/sales/sales-order/new")

        assert compras.status_code == 200
        assert ventas.status_code == 200
        for respuesta in (compras, ventas):
            cuerpo = respuesta.get_data(as_text=True)
            assert 'name="incoterm_code"' in cuerpo
            assert f'value="{active_code}"' in cuerpo
            assert f'value="{inactive_code}"' not in cuerpo
    finally:
        with app.app_context():
            database.session.execute(database.delete(Incoterm).where(Incoterm.code.in_([active_code, inactive_code])))
            database.session.commit()
