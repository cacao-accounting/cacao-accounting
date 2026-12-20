# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Pruebas de las fábricas de datos usadas por el seed de desarrollo."""

# pylint: disable=protected-access

from __future__ import annotations

import pytest

from cacao_accounting.datos.dev import master_data, transacciones
from cacao_accounting.datos.dev import data as demo_data


@pytest.mark.parametrize(
    "factory",
    [
        demo_data._make_unidades,
        demo_data._make_entidades,
        demo_data._make_cuentas,
        demo_data._make_centros_de_costos,
        demo_data._make_proyectos,
        demo_data._make_tasas_de_cambio,
        demo_data._make_comprobantes_contables,
        demo_data._make_recurring_templates,
        demo_data._make_periodos,
        demo_data._make_bancos,
        demo_data._make_terceros,
        demo_data._make_unidades_medida,
        demo_data._make_articulos,
        demo_data._make_bodegas,
        demo_data._make_documentos,
        demo_data._make_items_orden_compra,
        demo_data._make_items_orden_venta,
        demo_data._make_items_recepcion,
        demo_data._make_items_factura_compra,
        demo_data._make_items_entrega,
        demo_data._make_items_factura_venta,
    ],
    ids=lambda factory: factory.__name__,
)
def test_fabricas_de_demo_producen_colecciones_frescas(factory):
    """Cada seed entrega filas y no reutiliza instancias ORM entre ejecuciones."""
    first = factory()
    second = factory()

    assert first
    assert second
    assert len(first) == len(second)
    assert {id(row) for row in first}.isdisjoint({id(row) for row in second})


def test_documentos_demo_conservan_referencias_y_totales_esperados():
    """Los documentos de ejemplo mantienen las relaciones del ciclo O2C/S2P."""
    documents = {type(document).__name__: document for document in demo_data._make_documentos()}

    assert documents["PurchaseReceipt"].purchase_order_id == demo_data.PURCHASE_ORDER_ID
    assert documents["PurchaseInvoice"].purchase_receipt_id == demo_data.PURCHASE_RECEIPT_ID
    assert documents["DeliveryNote"].sales_order_id == demo_data.SALES_ORDER_ID
    assert documents["SalesInvoice"].delivery_note_id == demo_data.DELIVERY_NOTE_ID
    assert documents["PurchaseInvoice"].grand_total == 50
    assert documents["SalesInvoice"].grand_total == 40


def test_master_data_ejecuta_etapas_maestras_en_orden(monkeypatch):
    """La carga maestra coordina cada bloque una vez en el orden de dependencias."""
    names = (
        "demo_usuarios",
        "asignar_usuario_a_roles",
        "demo_entidad",
        "demo_libros",
        "demo_unidades",
        "cargar_centros_de_costos",
        "cargar_proyectos",
        "tasas_de_cambio",
        "cargar_catalogo_de_cuentas",
        "cargar_bancos",
        "cargar_terceros",
        "cargar_unidades_medida",
        "cargar_articulos",
        "cargar_bodegas",
    )
    calls = []
    for name in names:
        monkeypatch.setattr("cacao_accounting.datos.dev." + name, lambda name=name: calls.append(name))

    master_data()

    assert calls == list(names)


def test_transacciones_ejecuta_periodos_documentos_y_asientos(monkeypatch):
    """La carga transaccional establece el período antes de crear documentos."""
    calls = []
    for name in ("periodo_contable", "_cargar_documentos_demo", "cargar_comprobantes", "cargar_plantillas_recurrentes"):
        monkeypatch.setattr("cacao_accounting.datos.dev." + name, lambda name=name: calls.append(name))

    transacciones()

    assert calls == ["periodo_contable", "_cargar_documentos_demo", "cargar_comprobantes", "cargar_plantillas_recurrentes"]
