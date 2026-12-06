# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2274: la cantidad base convertida se conserva a lo largo del flujo documental."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    ItemUOMConversion,
    SalesOrder,
    SalesOrderItem,
    SalesRequest,
    SalesRequestItem,
    UOM,
    database,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document


def _pedido(sufijo: str, uom: str, qty: Decimal, base_qty: Decimal) -> tuple[str, str]:
    """Crea un pedido aprobado con una línea en la UOM indicada."""
    pedido = SalesRequest(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        status="open",
        customer_name="Cliente 2274",
        document_no=f"SR-{sufijo}",
    )
    database.session.add(pedido)
    database.session.flush()
    linea = SalesRequestItem(
        sales_request_id=pedido.id,
        item_code="ART01",
        item_name="Artículo de prueba",
        qty=qty,
        uom=uom,
        qty_in_base_uom=base_qty,
        rate=Decimal("5"),
        amount=qty * Decimal("5"),
    )
    database.session.add(linea)
    database.session.commit()
    return pedido.id, linea.id


def test_conversion_alternativa_se_conserva_en_linea_relacion_y_siguiente_flujo(entorno_contable_aislado):
    """Dos cajas equivalen a 24 unidades en el pedido, la orden y la entrega."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA", name="Caja", is_active=True))
        database.session.flush()
        database.session.add(
            ItemUOMConversion(item_code="ART01", from_uom="CAJA", to_uom="UND", conversion_factor=Decimal("12"))
        )
        pedido_id, linea_id = _pedido(sufijo, "CAJA", Decimal("2"), Decimal("24"))

        orden = create_target_document(
            {
                "target_document_type": "sales_order",
                "company": "cacao",
                "posting_date": "2026-05-15",
                "lines": [
                    {
                        "source_document_type": "sales_request",
                        "source_document_id": pedido_id,
                        "source_row_id": linea_id,
                        "qty": "2",
                    }
                ],
            },
            commit=False,
        )
        item_orden = database.session.get(SalesOrderItem, orden["lines"][0]["target_item_id"])
        assert item_orden.qty == Decimal("2")
        assert item_orden.uom == "CAJA"
        assert item_orden.qty_in_base_uom == Decimal("24")
        assert item_orden.amount == Decimal("10")  # 2 cajas × 5 por caja.
        relacion_orden = database.session.execute(
            database.select(DocumentRelation).filter_by(target_type="sales_order", target_id=orden["target_id"])
        ).scalar_one()
        assert relacion_orden.qty == Decimal("2")
        assert relacion_orden.uom == "CAJA"
        assert relacion_orden.qty_in_base_uom == Decimal("24")
        assert relacion_orden.amount == Decimal("10")

        orden_aprobada = database.session.get(SalesOrder, orden["target_id"])
        orden_aprobada.docstatus = 1
        database.session.commit()

        entrega = create_target_document(
            {
                "target_document_type": "delivery_note",
                "company": "cacao",
                "posting_date": "2026-05-16",
                "lines": [
                    {
                        "source_document_type": "sales_order",
                        "source_document_id": orden["target_id"],
                        "source_row_id": item_orden.id,
                        "qty": "2",
                    }
                ],
            },
            commit=False,
        )
        item_entrega = database.session.get(DeliveryNoteItem, entrega["lines"][0]["target_item_id"])
        assert item_entrega.qty == Decimal("2")
        assert item_entrega.uom == "CAJA"
        assert item_entrega.qty_in_base_uom == Decimal("24")
        assert item_entrega.amount == Decimal("10")
        relacion_entrega = database.session.execute(
            database.select(DocumentRelation).filter_by(target_type="delivery_note", target_id=entrega["target_id"])
        ).scalar_one()
        assert relacion_entrega.qty == Decimal("2")
        assert relacion_entrega.uom == "CAJA"
        assert relacion_entrega.qty_in_base_uom == Decimal("24")
        assert relacion_entrega.amount == Decimal("10")
        assert database.session.execute(database.select(DeliveryNote.id).filter_by(id=entrega["target_id"])).scalar_one()


def test_conversion_ausente_rechaza_todo_el_documento_sin_escrituras(entorno_contable_aislado):
    """Una línea sin conversión impide que se persista el resto del destino."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJON", name="Cajón", is_active=True))
        database.session.flush()
        pedido_id, linea_valida_id = _pedido(f"{sufijo}-a", "UND", Decimal("1"), Decimal("1"))
        pedido2 = SalesRequest(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_name="Cliente 2274",
            document_no=f"SR-{sufijo}-b",
        )
        database.session.add(pedido2)
        database.session.flush()
        linea_invalida = SalesRequestItem(
            sales_request_id=pedido2.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            uom="CAJON",
            qty_in_base_uom=Decimal("1"),
            rate=Decimal("5"),
            amount=Decimal("5"),
        )
        database.session.add(linea_invalida)
        database.session.commit()
        pedidos_antes = database.session.query(SalesOrder).count()
        lineas_antes = database.session.query(SalesOrderItem).count()
        relaciones_antes = database.session.query(DocumentRelation).count()

        with pytest.raises(DocumentFlowError, match="No se pudo convertir"):
            create_target_document(
                {
                    "target_document_type": "sales_order",
                    "company": "cacao",
                    "posting_date": "2026-05-15",
                    "lines": [
                        {
                            "source_document_type": "sales_request",
                            "source_document_id": pedido_id,
                            "source_row_id": linea_valida_id,
                            "qty": "1",
                        },
                        {
                            "source_document_type": "sales_request",
                            "source_document_id": pedido2.id,
                            "source_row_id": linea_invalida.id,
                            "qty": "1",
                        },
                    ],
                },
                commit=True,
            )
        database.session.rollback()

        assert database.session.query(SalesOrder).count() == pedidos_antes
        assert database.session.query(SalesOrderItem).count() == lineas_antes
        assert database.session.query(DocumentRelation).count() == relaciones_antes


def test_pendiente_se_expresa_en_la_uom_de_presentacion(entorno_contable_aislado):
    """Una orden de 2 CAJA ofrece 2 CAJA pendientes, no 24 con etiqueta CAJA."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA-PEND", name="Caja pendiente", is_active=True))
        database.session.flush()
        database.session.add(
            ItemUOMConversion(item_code="ART01", from_uom="CAJA-PEND", to_uom="UND", conversion_factor=Decimal("12"))
        )
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_name="Cliente 947",
            document_no=f"SO-{sufijo}",
        )
        database.session.add(orden)
        database.session.flush()
        linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("2"),
            uom="CAJA-PEND",
            qty_in_base_uom=Decimal("24"),
            rate=Decimal("5"),
            amount=Decimal("10"),
        )
        database.session.add(linea)
        database.session.commit()

        from cacao_accounting.document_flow.service import get_source_items

        payload = get_source_items("sales_order", orden.id, "delivery_note")[0]
        assert Decimal(str(payload["qty"])) == Decimal("2")
        assert Decimal(str(payload["pending_qty"])) == Decimal("2")
        assert Decimal(str(payload["pending_qty_in_base_uom"])) == Decimal("24")
        assert payload["uom"] == "CAJA-PEND"
        assert Decimal(str(payload["rate"])) == Decimal("5")
        assert Decimal(str(payload["amount"])) == Decimal("10")

        entrega = create_target_document(
            {
                "target_document_type": "delivery_note",
                "company": "cacao",
                "posting_date": "2026-05-16",
                "lines": [
                    {
                        "source_document_type": "sales_order",
                        "source_document_id": orden.id,
                        "source_row_id": linea.id,
                        "qty": "2",
                    }
                ],
            },
            commit=False,
        )
        item_entrega = database.session.get(DeliveryNoteItem, entrega["lines"][0]["target_item_id"])
        relacion = database.session.execute(
            database.select(DocumentRelation).filter_by(target_type="delivery_note", target_id=entrega["target_id"])
        ).scalar_one()

    assert item_entrega.qty == Decimal("2")
    assert item_entrega.uom == "CAJA-PEND"
    assert item_entrega.qty_in_base_uom == Decimal("24")
    assert item_entrega.amount == Decimal("10")  # 2 cajas × 5 por caja.
    assert relacion.qty == Decimal("2")
    assert relacion.uom == "CAJA-PEND"
    assert relacion.qty_in_base_uom == Decimal("24")
    assert relacion.amount == Decimal("10")


def test_estado_pendiente_compara_cantidades_base_consumidas(entorno_contable_aislado):
    """#966: 5 EA consumidas de 24 EA dejan 19 EA pendientes, no 0."""
    from cacao_accounting.document_flow.status import calculate_document_status

    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        database.session.add(UOM(code="CAJA-966", name="Caja 966", is_active=True))
        database.session.flush()
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_name="Cliente 966",
            document_no=f"SO-966-{sufijo}",
        )
        database.session.add(orden)
        database.session.flush()
        linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo 966",
            qty=Decimal("2"),
            uom="CAJA-966",
            qty_in_base_uom=Decimal("24"),
            rate=Decimal("5"),
            amount=Decimal("10"),
        )
        entrega = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 16),
            docstatus=1,
            customer_name="Cliente 966",
            document_no=f"DN-966-{sufijo}",
        )
        database.session.add_all([linea, entrega])
        database.session.flush()
        linea_entrega = DeliveryNoteItem(
            delivery_note_id=entrega.id,
            item_code="ART01",
            item_name="Artículo 966",
            qty=Decimal("5"),
            uom="UND",
            qty_in_base_uom=Decimal("5"),
            rate=Decimal("5"),
            amount=Decimal("25"),
        )
        database.session.add(linea_entrega)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_order",
                source_id=orden.id,
                source_item_id=linea.id,
                target_type="delivery_note",
                target_id=entrega.id,
                target_item_id=linea_entrega.id,
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("5"),
                amount=Decimal("25"),
                relation_type="delivery",
                status="active",
            )
        )
        database.session.commit()

        estado = calculate_document_status("sales_order", orden)

    assert estado.code == "partially_delivered"
