# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2669: la cadena O2C deja sus relaciones y el flujo documental las expone.

Los dos recorridos de la UI se reproducen con sus POST reales:

- orden -> remisión -> factura (los campos ``source_*`` provienen de la API
  de líneas pendientes, igual que los campos ocultos del formulario);
- orden -> factura con ``update_inventory`` (la remisión se genera sola).

Además se valida que ``build_document_flow_tree`` devuelve la cadena, para
que el badge del flujo documental no dependa de relaciones ausentes.
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DocumentRelation,
    NamingSeries,
    Party,
    SalesOrder,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company
from cacao_accounting.document_flow.tree import build_document_flow_tree


def _authenticated_client(app):
    """Crea un cliente autenticado como administrador del escenario aislado."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = str(admin.id), admin.auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session.update({"_user_id": user_id, "_auth_version": auth_version, "_fresh": True})
    return client


def _post_redirect(client, path: str, payload: dict[str, object], label: str) -> str:
    """Envía un formulario real y devuelve el ID del documento redirigido."""
    response = client.post(path, data=payload)
    assert response.status_code in (
        301,
        302,
        303,
        307,
        308,
    ), f"{label}: HTTP {response.status_code}: {response.get_data(as_text=True)[-1200:]}"
    return response.headers["Location"].rstrip("/").rsplit("/", 1)[-1]


def _prepare_configuration(app) -> dict[str, str]:
    """Configura series, cuentas de inventario y bodega del escenario."""
    with app.app_context():
        ensure_default_naming_series_for_company("cacao", ["stock_entry", "sales_order", "sales_invoice"])
        series = {
            entity_type: str(
                database.session.execute(
                    select(NamingSeries.id).filter_by(entity_type=entity_type, company="cacao")
                ).scalar_one()
            )
            for entity_type in ("stock_entry", "sales_order", "sales_invoice")
        }
        inventory = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        warehouse = database.session.execute(select(Warehouse).filter_by(code="BOD01")).scalar_one()
        mapping = database.session.execute(
            select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if mapping is None:
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=warehouse.code,
                    inventory_account_id=inventory.id,
                    is_active=True,
                )
            )
        else:
            mapping.inventory_account_id = inventory.id
            mapping.is_active = True
        database.session.commit()
        return series


def _receive_initial_stock(client, series_id: str, suffix: str) -> None:
    """Carga existencias por la ruta HTTP real de entrada de inventario."""
    receipt_id = _post_redirect(
        client,
        "/inventory/stock-entry/material-receipt/new",
        {
            "purpose": "material_receipt",
            "company": "cacao",
            "naming_series": series_id,
            "posting_date": "2026-05-15",
            "transaction_currency": "NIO",
            "to_warehouse": "BOD01",
            "remarks": f"O2C-SEED-{suffix}",
            "item_code_0": "ART01",
            "qty_0": "10",
            "rate_0": "50",
            "uom_0": "UND",
            "target_warehouse_0": "BOD01",
        },
        "stock receipt",
    )
    assert client.post(f"/inventory/stock-entry/{receipt_id}/submit").status_code == 302


def _pending_lines(client, source_type: str, target_type: str, source_id: str) -> list[dict]:
    """Obtiene las líneas que la UI vuelca en el formulario derivado."""
    response = client.get(
        "/api/document-flow/pending-lines",
        query_string={
            "source_type": source_type,
            "target_type": target_type,
            "source_id": source_id,
            "company": "cacao",
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["items"]


def _line_fields(payload: dict[str, object], index: int, item: dict) -> None:
    """Copia una línea pendiente a los campos del formulario, como el JS."""
    payload[f"item_code_{index}"] = item.get("item_code") or ""
    payload[f"item_name_{index}"] = item.get("item_name") or ""
    payload[f"qty_{index}"] = str(item.get("qty") or item.get("pending_qty") or "")
    payload[f"uom_{index}"] = item.get("uom") or ""
    payload[f"rate_{index}"] = str(item.get("rate") or "0")
    payload[f"warehouse_{index}"] = item.get("warehouse") or item.get("target_warehouse") or "BOD01"
    payload[f"source_type_{index}"] = item.get("source_type") or ""
    payload[f"source_id_{index}"] = item.get("source_id") or ""
    payload[f"source_item_id_{index}"] = item.get("source_item_id") or ""


def _create_order(client, series_id: str, customer_id: str, suffix: str) -> str:
    """Crea y aprueba una orden de venta de 8 unidades."""
    order_id = _post_redirect(
        client,
        "/sales/sales-order/new",
        {
            "company": "cacao",
            "customer_id": customer_id,
            "posting_date": "2026-05-15",
            "naming_series": series_id,
            "transaction_currency": "NIO",
            "remarks": f"O2C-{suffix}",
            "item_code_0": "ART01",
            "item_name_0": "Artículo Comercial",
            "qty_0": "8",
            "rate_0": "80",
            "uom_0": "UND",
            "warehouse": "BOD01",
        },
        "sales order",
    )
    assert client.post(f"/sales/sales-order/{order_id}/submit").status_code == 302
    with client.application.app_context():
        assert database.session.get(SalesOrder, order_id).docstatus == 1
    return order_id


def _relation_pairs(app) -> set[tuple[str, str]]:
    """Devuelve los pares documento origen -> destino registrados."""
    with app.app_context():
        return set(database.session.execute(select(DocumentRelation.source_type, DocumentRelation.target_type)).all())


def _create_delivery_from_order(client, order_id: str, customer_id: str, suffix: str) -> str:
    """Crea y aprueba la remisión volcando las líneas pendientes de la orden."""
    order_items = _pending_lines(client, "sales_order", "delivery_note", order_id)
    assert order_items, "la orden debe ofrecer líneas pendientes de entrega"
    payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-16",
        "from_order": order_id,
        "transaction_currency": "NIO",
        "remarks": f"O2C-DN-{suffix}",
        "from_warehouse": "BOD01",
        "warehouse": "BOD01",
    }
    for index, item in enumerate(order_items):
        _line_fields(payload, index, item)
    delivery_id = _post_redirect(client, "/sales/delivery-note/new", payload, "delivery note")
    assert client.post(f"/sales/delivery-note/{delivery_id}/submit").status_code == 302
    return delivery_id


def _create_invoice_from_delivery(client, series: dict[str, str], delivery_id: str, customer_id: str, suffix: str) -> str:
    """Crea y aprueba la factura volcando las líneas pendientes de la remisión."""
    note_items = _pending_lines(client, "delivery_note", "sales_invoice", delivery_id)
    assert note_items, "la remisión debe ofrecer líneas pendientes de facturar"
    payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-17",
        "naming_series": series["sales_invoice"],
        "transaction_currency": "NIO",
        "remarks": f"O2C-SI-{suffix}",
        "document_type": "sales_invoice",
        "from_note": delivery_id,
    }
    for index, item in enumerate(note_items):
        _line_fields(payload, index, item)
    invoice_id = _post_redirect(client, "/sales/sales-invoice/new", payload, "sales invoice")
    assert client.post(f"/sales/sales-invoice/{invoice_id}/submit").status_code == 302
    return invoice_id


def _tree_document_types(nodes: list[dict]) -> set[str]:
    """Recorre el árbol anidado y reúne los tipos documentales expuestos."""
    found: set[str] = set()
    for node in nodes:
        if node.get("document_type"):
            found.add(node["document_type"])
        found |= _tree_document_types(node.get("children") or [])
    return found


def test_cadena_orden_remision_factura_registra_relaciones(entorno_contable_sqlite_persistente):
    """La remisión manual desde la orden y la factura desde la remisión se enlazan."""
    app = entorno_contable_sqlite_persistente.app
    app.config.update(MODO_ESCRITORIO=True, INTERNAL_CONTROLS_ENFORCE=True)
    suffix = uuid4().hex[:8].upper()
    series = _prepare_configuration(app)
    client = _authenticated_client(app)
    _receive_initial_stock(client, series["stock_entry"], suffix)
    with app.app_context():
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())

    order_id = _create_order(client, series["sales_order"], customer_id, suffix)
    delivery_id = _create_delivery_from_order(client, order_id, customer_id, suffix)
    invoice_id = _create_invoice_from_delivery(client, series, delivery_id, customer_id, suffix)

    pairs = _relation_pairs(app)
    assert ("sales_order", "delivery_note") in pairs
    assert ("delivery_note", "sales_invoice") in pairs
    # La página de detalle renderiza el componente del flujo documental.
    assert client.get(f"/sales/sales-invoice/{invoice_id}").status_code == 200

    with app.app_context():
        tree = build_document_flow_tree("sales_invoice", invoice_id)
        upstream_types = _tree_document_types(tree["upstream"])
        assert {"sales_order", "delivery_note"} <= upstream_types
        assert tree["meta"]["node_count"] >= 2


def test_factura_desde_orden_con_remision_automatica_registra_relaciones(entorno_contable_sqlite_persistente):
    """La factura desde la orden con inventario enlaza orden, remisión y factura."""
    app = entorno_contable_sqlite_persistente.app
    app.config.update(MODO_ESCRITORIO=True, INTERNAL_CONTROLS_ENFORCE=True)
    suffix = uuid4().hex[:8].upper()
    series = _prepare_configuration(app)
    client = _authenticated_client(app)
    _receive_initial_stock(client, series["stock_entry"], suffix)
    with app.app_context():
        customer_id = str(database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one())

    order_id = _create_order(client, series["sales_order"], customer_id, suffix)
    order_items = _pending_lines(client, "sales_order", "sales_invoice", order_id)
    assert order_items, "la orden debe ofrecer líneas pendientes de facturar"
    invoice_payload: dict[str, object] = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": "2026-05-17",
        "naming_series": series["sales_invoice"],
        "transaction_currency": "NIO",
        "remarks": f"O2C-AUTO-{suffix}",
        "document_type": "sales_invoice",
        "from_order": order_id,
        "update_inventory": "1",
    }
    for index, item in enumerate(order_items):
        _line_fields(invoice_payload, index, item)
    invoice_id = _post_redirect(client, "/sales/sales-invoice/new", invoice_payload, "sales invoice from order")
    assert client.post(f"/sales/sales-invoice/{invoice_id}/submit").status_code == 302

    pairs = _relation_pairs(app)
    assert ("sales_order", "sales_invoice") in pairs
    assert ("sales_order", "delivery_note") in pairs
    assert ("delivery_note", "sales_invoice") in pairs
