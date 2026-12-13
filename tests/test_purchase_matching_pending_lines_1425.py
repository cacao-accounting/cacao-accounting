# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1425: el matching valora solo las líneas fuente que siguen pendientes.

Con líneas repetidas del mismo artículo a tarifas distintas, el cálculo de
referencia promediaba el grupo histórico completo (consumidas + pendientes) y
marcaba en disputa una factura que coincidía exactamente con la línea
disponible. El total debe usar la tarifa de las líneas aún asignables.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event as sqlalchemy_event

from cacao_accounting import create_app
from cacao_accounting.compras.purchase_reconciliation_service import (
    PurchaseReconciliationItem,
    reconcile_purchase_invoice,
)
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    Currency,
    Entity,
    Item,
    Modules,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseEconomicEvent,
    PurchaseMatchingConfig,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReconciliation,
    UOM,
    database,
)

FECHA = date(2026, 5, 12)


@pytest.fixture(name="matching_scenario")
def matching_scenario_fixture():
    """Orden y recepción con dos líneas repetidas de tarifas 10 y 20."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    sufijo = uuid4().hex[:6].upper()
    item_code = f"ITEM-{sufijo}"
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="purchases", default=True, enabled=True),
                Entity(
                    code="alpha",
                    name="Alfa",
                    company_name=f"Compañía Alfa {sufijo}",
                    tax_id=f"TAX-{sufijo}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                UOM(code="EA", name="Each", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(Item(code=item_code, name="Artículo", item_type="goods", is_stock_item=True, default_uom="EA"))
        database.session.flush()
        proveedor = Party(code=f"SUP-{sufijo}", name="Proveedor", is_supplier=True, is_active=True)
        database.session.add(proveedor)
        database.session.flush()
        orden = PurchaseOrder(
            company="alpha",
            document_no=f"PO-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            transaction_currency="NIO",
        )
        database.session.add(orden)
        database.session.flush()
        lineas_orden = [
            PurchaseOrderItem(
                purchase_order_id=orden.id,
                item_code=item_code,
                item_name="Artículo",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="EA",
                rate=tarifa,
                amount=Decimal("10") * tarifa,
            )
            for tarifa in (Decimal("10"), Decimal("20"))
        ]
        database.session.add_all(lineas_orden)
        recepcion = PurchaseReceipt(
            company="alpha",
            document_no=f"PR-{sufijo}",
            supplier_id=proveedor.id,
            supplier_name=proveedor.name,
            purchase_order_id=orden.id,
            posting_date=date(2026, 5, 11),
            docstatus=1,
            transaction_currency="NIO",
        )
        database.session.add(recepcion)
        database.session.flush()
        database.session.add_all(
            [
                PurchaseReceiptItem(
                    purchase_receipt_id=recepcion.id,
                    item_code=item_code,
                    item_name="Artículo",
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                    uom="EA",
                    rate=tarifa,
                    amount=Decimal("10") * tarifa,
                )
                for tarifa in (Decimal("10"), Decimal("20"))
            ]
        )
        database.session.add(
            PurchaseMatchingConfig(
                company="alpha",
                matching_type="2-way",
                require_purchase_order=True,
                bridge_account_required=False,
                auto_reconcile=False,
                price_tolerance_type="percentage",
                price_tolerance_value=Decimal("0"),
                qty_tolerance_type="percentage",
                qty_tolerance_value=Decimal("50"),
                allow_price_difference=False,
            )
        )
        database.session.commit()
        ids = {
            "item_code": item_code,
            "supplier_id": proveedor.id,
            "order_id": orden.id,
            "receipt_id": recepcion.id,
            "order_line_low": lineas_orden[0].id,
            "order_line_high": lineas_orden[1].id,
        }
    yield app, ids
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _factura(
    ids: dict,
    *,
    receipt_id: str | None,
    tarifa: Decimal,
    marca: str,
    qty: Decimal = Decimal("10"),
    amount: Decimal | None = None,
) -> str:
    """Crea una factura aprobada con cantidad e importe controlables."""
    factura = PurchaseInvoice(
        company="alpha",
        document_type="purchase_invoice",
        document_no=f"PI-{marca}",
        supplier_id=ids["supplier_id"],
        supplier_name="Proveedor",
        supplier_invoice_no=f"FAC-{marca}",
        posting_date=FECHA,
        docstatus=1,
        purchase_order_id=ids["order_id"],
        purchase_receipt_id=receipt_id,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(factura)
    database.session.flush()
    database.session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=factura.id,
            item_code=ids["item_code"],
            item_name="Artículo",
            qty=qty,
            qty_in_base_uom=qty,
            uom="EA",
            rate=tarifa,
            amount=amount if amount is not None else qty * tarifa,
        )
    )
    database.session.commit()
    return factura.id


def _consumir_linea(ids: dict, linea_id: str, *, receipt: bool, tarifa: Decimal) -> None:
    """Registra una conciliación previa que agota una de las dos líneas fuente."""
    factura_consumo = PurchaseInvoice(
        company="alpha",
        document_type="purchase_invoice",
        document_no=f"PI-CONS-{uuid4().hex[:6]}",
        supplier_id=ids["supplier_id"],
        supplier_name="Proveedor",
        posting_date=FECHA,
        docstatus=1,
        purchase_order_id=ids["order_id"],
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(factura_consumo)
    database.session.flush()
    linea_factura = PurchaseInvoiceItem(
        purchase_invoice_id=factura_consumo.id,
        item_code=ids["item_code"],
        item_name="Artículo",
        qty=Decimal("10"),
        qty_in_base_uom=Decimal("10"),
        uom="EA",
        rate=tarifa,
        amount=Decimal("10") * tarifa,
    )
    database.session.add(linea_factura)
    database.session.flush()
    conciliacion = PurchaseReconciliation(
        company="alpha",
        matching_type="2-way",
        status="reconciled",
    )
    database.session.add(conciliacion)
    database.session.flush()
    database.session.add(
        PurchaseReconciliationItem(
            purchase_reconciliation_id=conciliacion.id,
            purchase_order_item_id=None if receipt else linea_id,
            purchase_receipt_item_id=linea_id if receipt else None,
            purchase_invoice_item_id=linea_factura.id,
            item_code=ids["item_code"],
            uom="EA",
            received_qty=Decimal("10"),
            invoiced_qty=Decimal("10"),
            matched_qty=Decimal("10"),
            received_amount=Decimal("10") * tarifa,
            invoiced_amount=Decimal("10") * tarifa,
            matched_amount=Decimal("10") * tarifa,
            status="reconciled",
        )
    )
    database.session.commit()


def test_dos_vias_usa_la_tarifa_de_la_linea_pendiente(matching_scenario):
    """Agotada la línea de 10, la factura de 20 coincide con la línea restante."""
    app, ids = matching_scenario
    with app.app_context():
        _consumir_linea(ids, ids["order_line_low"], receipt=False, tarifa=Decimal("10"))
        factura_id = _factura(ids, receipt_id=None, tarifa=Decimal("20"), marca=f"2W-{uuid4().hex[:6]}")

        resultado = reconcile_purchase_invoice(factura_id)

        assert resultado.price_difference == Decimal("0")
        assert resultado.matching_result == "MATCH_OK"
        assert Decimal(str(resultado.matched_amount)) == Decimal("200")


def test_dos_vias_mantiene_la_diferencia_cuando_la_tarifa_no_coincide(matching_scenario):
    """La tolerancia sigue evaluando la tarifa real de la línea pendiente."""
    app, ids = matching_scenario
    with app.app_context():
        _consumir_linea(ids, ids["order_line_low"], receipt=False, tarifa=Decimal("10"))
        factura_id = _factura(ids, receipt_id=None, tarifa=Decimal("25"), marca=f"2WX-{uuid4().hex[:6]}")

        resultado = reconcile_purchase_invoice(factura_id)
        reconciliation = database.session.execute(
            database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=factura_id)
        ).scalar_one()
        event = database.session.execute(
            database.select(PurchaseEconomicEvent).filter_by(
                document_type="purchase_reconciliation", document_id=reconciliation.id
            )
        ).scalar_one()

        assert resultado.matching_result == "MATCH_FAILED"
        assert Decimal(str(resultado.matched_amount)) == Decimal("0")
        assert Decimal(str(reconciliation.matched_amount)) == Decimal("0")
        assert json.loads(event.payload)["matched_amount"] == "0"
        assert (
            not database.session.execute(
                database.select(PurchaseReconciliationItem).filter_by(purchase_reconciliation_id=reconciliation.id)
            )
            .scalars()
            .all()
        )


def test_dos_vias_alinea_cabecera_evento_y_detalles_sin_actualizar_evidencia(matching_scenario):
    """El split 10/3 queda cuantizado por moneda y append-only en el detalle."""
    app, ids = matching_scenario
    with app.app_context():
        config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="alpha")).scalar_one()
        config.price_tolerance_type = "absolute"
        config.price_tolerance_value = Decimal("0.01")
        for line in database.session.execute(
            database.select(PurchaseOrderItem).filter_by(purchase_order_id=ids["order_id"])
        ).scalars():
            database.session.delete(line)
        database.session.flush()
        source_amount = Decimal("3.33333333")
        source_lines = [
            PurchaseOrderItem(
                purchase_order_id=ids["order_id"],
                item_code=ids["item_code"],
                item_name="ArtÃ­culo",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="EA",
                rate=source_amount,
                amount=source_amount,
            )
            for _ in range(3)
        ]
        database.session.add_all(source_lines)
        database.session.commit()
        invoice_id = _factura(
            ids,
            receipt_id=None,
            tarifa=Decimal("3.33333333"),
            marca=f"ROUND-{uuid4().hex[:6]}",
            qty=Decimal("3"),
            amount=Decimal("10.00"),
        )
        item_updates: list[str] = []

        def capture_item_updates(connection, cursor, statement, parameters, context, executemany):
            del connection, cursor, parameters, context, executemany
            if statement.lstrip().upper().startswith("UPDATE PURCHASE_RECONCILIATION_ITEM"):
                item_updates.append(statement)

        sqlalchemy_event.listen(database.engine, "before_cursor_execute", capture_item_updates)
        try:
            result = reconcile_purchase_invoice(invoice_id)
        finally:
            sqlalchemy_event.remove(database.engine, "before_cursor_execute", capture_item_updates)

        reconciliation = database.session.execute(
            database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id)
        ).scalar_one()
        details = (
            database.session.execute(
                database.select(PurchaseReconciliationItem)
                .filter_by(purchase_reconciliation_id=reconciliation.id)
                .order_by(PurchaseReconciliationItem.id)
            )
            .scalars()
            .all()
        )
        event = database.session.execute(
            database.select(PurchaseEconomicEvent).filter_by(
                document_type="purchase_reconciliation", document_id=reconciliation.id
            )
        ).scalar_one()

    amounts = [Decimal(str(detail.matched_amount)) for detail in details]
    assert result.matching_result == "MATCH_OK"
    assert Decimal(str(result.matched_amount)) == Decimal("10.00")
    assert Decimal(str(reconciliation.matched_amount)) == Decimal("10.00")
    assert sorted(amounts) == [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")]
    assert sum(amounts, Decimal("0")) == Decimal(str(reconciliation.matched_amount))
    assert Decimal(json.loads(event.payload)["matched_amount"]) == Decimal("10.00")
    assert item_updates == []


def test_tres_vias_alinea_cabecera_evento_y_detalles_sin_actualizar_evidencia(matching_scenario):
    """El split 10/3 del recibo queda alineado sin actualizar evidencia insertada."""
    app, ids = matching_scenario
    with app.app_context():
        config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="alpha")).scalar_one()
        config.matching_type = "3-way"
        config.price_tolerance_type = "absolute"
        config.price_tolerance_value = Decimal("0.01")
        for line in database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=ids["receipt_id"])
        ).scalars():
            database.session.delete(line)
        database.session.flush()
        source_amount = Decimal("3.33333333")
        database.session.add_all(
            [
                PurchaseReceiptItem(
                    purchase_receipt_id=ids["receipt_id"],
                    item_code=ids["item_code"],
                    item_name="Rounding item",
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom="EA",
                    rate=source_amount,
                    amount=source_amount,
                )
                for _ in range(3)
            ]
        )
        database.session.commit()
        invoice_id = _factura(
            ids,
            receipt_id=ids["receipt_id"],
            tarifa=Decimal("3.33333333"),
            marca=f"ROUND-3W-{uuid4().hex[:6]}",
            qty=Decimal("3"),
            amount=Decimal("10.00"),
        )
        item_updates: list[str] = []

        def capture_item_updates(connection, cursor, statement, parameters, context, executemany):
            del connection, cursor, parameters, context, executemany
            if statement.lstrip().upper().startswith("UPDATE PURCHASE_RECONCILIATION_ITEM"):
                item_updates.append(statement)

        sqlalchemy_event.listen(database.engine, "before_cursor_execute", capture_item_updates)
        try:
            result = reconcile_purchase_invoice(invoice_id)
        finally:
            sqlalchemy_event.remove(database.engine, "before_cursor_execute", capture_item_updates)

        reconciliation = database.session.execute(
            database.select(PurchaseReconciliation).filter_by(purchase_invoice_id=invoice_id)
        ).scalar_one()
        details = (
            database.session.execute(
                database.select(PurchaseReconciliationItem)
                .filter_by(purchase_reconciliation_id=reconciliation.id)
                .order_by(PurchaseReconciliationItem.id)
            )
            .scalars()
            .all()
        )
        event = database.session.execute(
            database.select(PurchaseEconomicEvent).filter_by(
                document_type="purchase_reconciliation", document_id=reconciliation.id
            )
        ).scalar_one()

    amounts = [Decimal(str(detail.matched_amount)) for detail in details]
    assert result.matching_result == "MATCH_OK"
    assert Decimal(str(result.matched_amount)) == Decimal("10.00")
    assert Decimal(str(reconciliation.matched_amount)) == Decimal("10.00")
    assert sorted(amounts) == [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")]
    assert sum(amounts, Decimal("0")) == Decimal(str(reconciliation.matched_amount))
    assert Decimal(json.loads(event.payload)["matched_amount"]) == Decimal("10.00")
    assert item_updates == []


def test_tres_vias_usa_la_tarifa_de_la_linea_pendiente(matching_scenario):
    """El mismo cálculo aplica al camino 3-way sobre la recepción."""
    app, ids = matching_scenario
    with app.app_context():
        config = database.session.execute(database.select(PurchaseMatchingConfig).filter_by(company="alpha")).scalar_one()
        config.matching_type = "3-way"
        database.session.commit()
        linea_baja = (
            database.session.execute(
                database.select(PurchaseReceiptItem)
                .filter_by(purchase_receipt_id=ids["receipt_id"])
                .order_by(PurchaseReceiptItem.rate)
            )
            .scalars()
            .first()
        )
        _consumir_linea(ids, linea_baja.id, receipt=True, tarifa=Decimal("10"))
        factura_id = _factura(ids, receipt_id=ids["receipt_id"], tarifa=Decimal("20"), marca=f"3W-{uuid4().hex[:6]}")

        resultado = reconcile_purchase_invoice(factura_id)

        assert resultado.price_difference == Decimal("0")
        assert resultado.matching_result == "MATCH_OK"
