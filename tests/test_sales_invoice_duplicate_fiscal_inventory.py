# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2260: duplicar una factura conserva su configuración fiscal y de inventario."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import inspect

import pytest

from cacao_accounting.database import (
    Accounts,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    GLEntry,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.document_flow.repository import consumed_qty_for_source
from cacao_accounting.fiscal_persistence_service import (
    build_tax_rule_contexts_from_snapshot,
    load_document_fiscal_lines,
    persist_document_fiscal_snapshot,
)


def _cliente(escenario):
    """Autentica al administrador del escenario aislado."""
    application = escenario.app
    user_id = str(inspect(escenario.admin_user).identity[0])
    client = application.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _linea_fiscal(sufijo: str) -> dict:
    """Serializa una línea fiscal manual como la captura del formulario."""
    return {
        "manual": True,
        "source_rule_id": f"MANUAL-IVA-{sufijo}",
        "concept": "iva",
        "tax_type": "tax",
        "calculation_method": "percentage",
        "base_amount": "100",
        "rate": "15",
        "amount": "15",
        "accounting_treatment": "separate_tax_account",
        "affects_document_total": True,
        "included_in_price": False,
    }


def test_duplicado_conserva_snapshot_fiscal_y_actualizacion_inventario(entorno_contable_aislado):
    """La copia mantiene el impuesto calculado y la decisión de inventario del original."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        cuenta_iva = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        origen = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=True,
            total=Decimal("100"),
            grand_total=Decimal("115"),
            outstanding_amount=Decimal("115"),
            base_total=Decimal("100"),
            base_grand_total=Decimal("115"),
            base_outstanding_amount=Decimal("115"),
        )
        database.session.add(origen)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=origen.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.flush()
        origen_id = origen.id

        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=origen_id,
            currency="NIO",
            tax_lines=[{**_linea_fiscal(sufijo), "account_id": cuenta_iva.id}],
            tax_summary={"subtotal": "100", "grand_total": "115"},
            server_subtotal=Decimal("100"),
            server_total=Decimal("115"),
        )
        database.session.commit()

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{origen_id}/duplicate")
    assert respuesta.status_code == 302

    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != origen_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        assert copia.update_inventory is True
        assert copia.grand_total == Decimal("115")

        originales = load_document_fiscal_lines("sales_invoice", origen_id)
        duplicadas = load_document_fiscal_lines("sales_invoice", copia.id)
        assert len(originales) == len(duplicadas) == 1
        assert duplicadas[0].concept == originales[0].concept
        assert duplicadas[0].base_amount == originales[0].base_amount
        assert duplicadas[0].rate == originales[0].rate
        assert duplicadas[0].amount == originales[0].amount
        assert duplicadas[0].account_id == originales[0].account_id

        restauradas = build_tax_rule_contexts_from_snapshot(
            document_type="sales_invoice",
            document_id=copia.id,
            recognition_event="sales_invoice_confirmed",
        )
        assert [regla.amount for regla in restauradas] == [Decimal("15.0000")]


def test_duplicado_no_infla_disponibilidad_ni_hereda_entrega(entorno_contable_aislado):
    """El duplicado no consume stock ni reutiliza la relación de entrega del origen."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        entrega = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_name="Cliente 2260",
            document_no=f"NE-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(entrega)
        database.session.flush()
        entrega_linea = DeliveryNoteItem(
            delivery_note_id=entrega.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(entrega_linea)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_name="Cliente 2260",
            document_no=f"FV-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(factura)
        database.session.flush()
        factura_linea = SalesInvoiceItem(
            sales_invoice_id=factura.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(factura_linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="delivery_note",
                source_id=entrega.id,
                source_item_id=entrega_linea.id,
                target_type="sales_invoice",
                target_id=factura.id,
                target_item_id=factura_linea.id,
                company="cacao",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                relation_type="billing",
                status="active",
            )
        )
        database.session.commit()
        entrega_id = entrega.id
        entrega_linea_id = entrega_linea.id
        factura_id = factura.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{factura_id}/duplicate")
    assert respuesta.status_code == 302

    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != factura_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        assert copia.delivery_note_id is None
        assert (
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(
                    target_type="sales_invoice", target_id=copia.id, source_type="delivery_note", status="active"
                )
            ).scalar_one_or_none()
            is None
        )
        consumido = consumed_qty_for_source(
            "delivery_note", entrega_id, entrega_linea_id, "sales_invoice", exclude_draft_targets=True
        )
        assert consumido == Decimal("1")


def test_duplicado_de_orden_agotada_conserva_snapshot_sin_consumir_la_orden(entorno_contable_aislado):
    """#1618: la copia de una factura que agotó su orden conserva el snapshot y no re-consuma la orden."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        cuenta_iva = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"OV-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(orden)
        database.session.flush()
        orden_linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(orden_linea)
        database.session.flush()
        origen = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-{sufijo}",
            sales_order_id=orden.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=True,
            total=Decimal("100"),
            grand_total=Decimal("115"),
            outstanding_amount=Decimal("115"),
            base_total=Decimal("100"),
            base_grand_total=Decimal("115"),
            base_outstanding_amount=Decimal("115"),
        )
        database.session.add(origen)
        database.session.flush()
        origen_linea = SalesInvoiceItem(
            sales_invoice_id=origen.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
            warehouse="BOD01",
        )
        database.session.add(origen_linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_order",
                source_id=orden.id,
                source_item_id=orden_linea.id,
                target_type="sales_invoice",
                target_id=origen.id,
                target_item_id=origen_linea.id,
                company="cacao",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                relation_type="billing",
                status="active",
            )
        )
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=origen.id,
            currency="NIO",
            tax_lines=[{**_linea_fiscal(sufijo), "account_id": cuenta_iva.id}],
            tax_summary={"subtotal": "100", "grand_total": "115"},
            server_subtotal=Decimal("100"),
            server_total=Decimal("115"),
        )
        database.session.commit()
        origen_id = origen.id
        orden_id = orden.id
        orden_linea_id = orden_linea.id

    cliente_http = _cliente(entorno_contable_aislado)
    assert cliente_http.post(f"/sales/sales-invoice/{origen_id}/duplicate").status_code == 302

    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != origen_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        copia_id = copia.id
        assert copia.update_inventory is True
        assert load_document_fiscal_lines("sales_invoice", copia_id)
        # #1618: el borrador duplicado no hereda los vínculos del origen, así que
        # no vuelve a consumir la cantidad ya facturada de la orden agotada.
        assert copia.sales_order_id is None
        assert copia.delivery_note_id is None
        assert (
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(target_type="sales_invoice", target_id=copia_id)
            )
            .scalars()
            .all()
            == []
        )
        assert consumed_qty_for_source("sales_order", orden_id, orden_linea_id, "sales_invoice") == Decimal("1")
        assert (
            database.session.execute(database.select(GLEntry.id).filter_by(voucher_type="sales_invoice", voucher_id=copia_id))
            .scalars()
            .all()
            == []
        )
        assert (
            database.session.execute(database.select(StockLedgerEntry.id).filter_by(company="cacao", item_code="ART01"))
            .scalars()
            .all()
            == []
        )


def test_duplicado_de_factura_con_entrega_no_comparte_nota(entorno_contable_aislado):
    """La copia independiente no reutiliza la nota de entrega del original."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        entrega = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"NE-DUP-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(entrega)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-DUP-{sufijo}",
            delivery_note_id=entrega.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(factura)
        database.session.flush()
        linea = SalesInvoiceItem(
            sales_invoice_id=factura.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="delivery_note",
                source_id=entrega.id,
                target_type="sales_invoice",
                target_id=factura.id,
                target_item_id=linea.id,
                company="cacao",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                relation_type="billing",
                status="active",
            )
        )
        database.session.commit()
        factura_id = factura.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{factura_id}/duplicate")
    assert respuesta.status_code == 302

    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != factura_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        assert copia.delivery_note_id is None
        assert (
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(
                    target_type="sales_invoice", target_id=copia.id, source_type="delivery_note", status="active"
                )
            ).scalar_one_or_none()
            is None
        )


@pytest.mark.parametrize(
    ("document_type", "is_return"),
    [
        ("sales_credit_note", False),
        ("sales_debit_note", False),
        ("sales_return", False),
        ("sales_invoice", True),
    ],
)
def test_duplicado_documento_no_positivo_3way_no_se_bloquea(entorno_contable_aislado, document_type, is_return):
    """Las notas y devoluciones conservan la duplicación aunque la compañía sea 3-way."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add(SalesMatchingConfig(company="cacao", matching_type="3-way", require_sales_order=True))
        nota = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type=document_type,
            is_return=is_return,
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"NC-3W-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(nota)
        database.session.commit()
        nota_id = nota.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{nota_id}/duplicate")
    assert respuesta.status_code == 302
    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != nota_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        assert copia.document_type == document_type
        assert copia.is_return is is_return


@pytest.mark.parametrize("relacion_ajena", [False, True])
def test_duplicado_2way_con_orden_valida_se_permite(entorno_contable_aislado, relacion_ajena):
    """2-way exige relación con la orden de la cabecera; la copia nace sin vínculos (#1618)."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add(SalesMatchingConfig(company="cacao", matching_type="2-way", require_sales_order=True))
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"OV-2W-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(orden)
        database.session.flush()
        orden_linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(orden_linea)
        database.session.flush()
        otra = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"OV-2W-B-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(otra)
        database.session.flush()
        otra_linea = SalesOrderItem(
            sales_order_id=otra.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(otra_linea)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-2W-{sufijo}",
            sales_order_id=orden.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(factura)
        database.session.flush()
        factura_linea = SalesInvoiceItem(
            sales_invoice_id=factura.id,
            item_code="ART01",
            item_name="Artículo de prueba",
            qty=Decimal("1"),
            qty_in_base_uom=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(factura_linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="sales_order",
                source_id=otra.id if relacion_ajena else orden.id,
                source_item_id=otra_linea.id if relacion_ajena else orden_linea.id,
                target_type="sales_invoice",
                target_id=factura.id,
                target_item_id=factura_linea.id,
                company="cacao",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                relation_type="billing",
                status="active",
            )
        )
        database.session.commit()
        factura_id = factura.id
        orden_id = orden.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{factura_id}/duplicate")
    assert respuesta.status_code == 302
    with app.app_context():
        copias = (
            database.session.execute(
                database.select(SalesInvoice).where(SalesInvoice.id != factura_id, SalesInvoice.docstatus == 0)
            )
            .scalars()
            .all()
        )
        if relacion_ajena:
            assert copias == []
            return
        copia = copias[0]
        # #1618: la copia es un borrador independiente y no conserva la orden
        # ni las relaciones de facturación del origen.
        assert copia.sales_order_id is None
        assert (
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(
                    source_type="sales_order", target_type="sales_invoice", target_id=copia.id, status="active"
                )
            ).scalar_one_or_none()
            is None
        )


@pytest.mark.parametrize("relacion_faltante", [False, True])
def test_duplicado_2way_exige_relacion_por_cada_linea(entorno_contable_aislado, relacion_faltante):
    """2-way rechaza una copia cuando alguna línea no tiene relación con la orden."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add(SalesMatchingConfig(company="cacao", matching_type="2-way", require_sales_order=True))
        orden = SalesOrder(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            status="open",
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"OV-ML-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(orden)
        database.session.flush()
        orden_lineas = [
            SalesOrderItem(
                sales_order_id=orden.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
            )
            for _ in range(2)
        ]
        database.session.add_all(orden_lineas)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-ML-{sufijo}",
            sales_order_id=orden.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("200"),
            grand_total=Decimal("200"),
        )
        database.session.add(factura)
        database.session.flush()
        factura_lineas = [
            SalesInvoiceItem(
                sales_invoice_id=factura.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
            )
            for _ in range(2)
        ]
        database.session.add_all(factura_lineas)
        database.session.flush()
        for indice, (orden_linea, factura_linea) in enumerate(zip(orden_lineas, factura_lineas)):
            if relacion_faltante and indice == 1:
                continue
            database.session.add(
                DocumentRelation(
                    source_type="sales_order",
                    source_id=orden.id,
                    source_item_id=orden_linea.id,
                    target_type="sales_invoice",
                    target_id=factura.id,
                    target_item_id=factura_linea.id,
                    company="cacao",
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom="UND",
                    rate=Decimal("100"),
                    amount=Decimal("100"),
                    relation_type="billing",
                    status="active",
                )
            )
        database.session.commit()
        factura_id = factura.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{factura_id}/duplicate")
    assert respuesta.status_code == 302
    with app.app_context():
        copias = (
            database.session.execute(
                database.select(SalesInvoice).where(SalesInvoice.id != factura_id, SalesInvoice.docstatus == 0)
            )
            .scalars()
            .all()
        )
        assert (len(copias) == 0) is relacion_faltante


@pytest.mark.parametrize(
    ("matching_type", "require_order"),
    [("3-way", True), ("3-way", False), ("2-way", True)],
)
def test_duplicado_con_entrega_sin_orden_se_rechaza(entorno_contable_aislado, matching_type, require_order):
    """Una copia que perdería su origen no se crea en modalidades que lo exigen."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add(
            SalesMatchingConfig(
                company="cacao",
                matching_type=matching_type,
                require_sales_order=require_order,
            )
        )
        entrega = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"NE-3W-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
        )
        database.session.add(entrega)
        database.session.flush()
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=1,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-3W-{sufijo}",
            delivery_note_id=entrega.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(factura)
        database.session.commit()
        factura_id = factura.id

    respuesta = _cliente(entorno_contable_aislado).post(f"/sales/sales-invoice/{factura_id}/duplicate")

    assert respuesta.status_code == 302
    with app.app_context():
        assert (
            database.session.execute(database.select(SalesInvoice).where(SalesInvoice.id != factura_id)).scalars().all() == []
        )


def test_duplicado_aprobado_genera_evidencia_fiscal_gl_e_inventario_propia(entorno_contable_aislado):
    """La copia aprobada calcula sus impuestos y genera asiento y stock propios."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        cuenta_iva = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        cuenta_iva_id = cuenta_iva.id
        cuenta_inventario = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="1109")
        ).scalar_one()
        database.session.add(
            WarehouseCompanyAccount(warehouse_code="BOD01", company="cacao", inventory_account_id=cuenta_inventario.id)
        )
        origen = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=0,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-{sufijo}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=True,
            total=Decimal("100"),
            grand_total=Decimal("115"),
            outstanding_amount=Decimal("115"),
            base_total=Decimal("100"),
            base_grand_total=Decimal("115"),
            base_outstanding_amount=Decimal("115"),
        )
        database.session.add(origen)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=origen.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.add(
            StockLedgerEntry(
                posting_date=date(2026, 5, 1),
                item_code="ART01",
                warehouse="BOD01",
                company="cacao",
                qty_change=Decimal("5"),
                qty_after_transaction=Decimal("5"),
                valuation_rate=Decimal("10"),
                stock_value=Decimal("50"),
                voucher_type="stock_entry",
                voucher_id=f"SE-{sufijo}",
            )
        )
        database.session.add(
            StockBin(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                actual_qty=Decimal("5"),
                stock_value=Decimal("50"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.add(
            StockValuationLayer(
                posting_date=date(2026, 5, 1),
                item_code="ART01",
                warehouse="BOD01",
                company="cacao",
                qty=Decimal("5"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                voucher_type="stock_entry",
                voucher_id=f"SE-{sufijo}",
            )
        )
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=origen.id,
            currency="NIO",
            tax_lines=[{**_linea_fiscal(sufijo), "account_id": cuenta_iva_id}],
            tax_summary={"subtotal": "100", "grand_total": "115"},
            server_subtotal=Decimal("100"),
            server_total=Decimal("115"),
        )
        database.session.commit()
        origen_id = origen.id

    cliente_http = _cliente(entorno_contable_aislado)
    assert cliente_http.post(f"/sales/sales-invoice/{origen_id}/duplicate").status_code == 302

    with app.app_context():
        copia = database.session.execute(
            database.select(SalesInvoice).where(SalesInvoice.id != origen_id, SalesInvoice.docstatus == 0)
        ).scalar_one()
        copia_id = copia.id
        assert copia.delivery_note_id is None
        assert [linea.amount for linea in load_document_fiscal_lines("sales_invoice", copia_id)] == [Decimal("15.0000")]

    respuesta_origen = cliente_http.post(f"/sales/sales-invoice/{origen_id}/submit", follow_redirects=True)
    assert respuesta_origen.status_code == 200
    assert b"Factura de venta aprobada y contabilizada" in respuesta_origen.data

    with app.app_context():
        assert database.session.get(SalesInvoice, origen_id).docstatus == 1

    with app.app_context():
        copia = database.session.get(SalesInvoice, copia_id)
        linea_copia = database.session.execute(
            database.select(SalesInvoiceItem).filter_by(sales_invoice_id=copia_id)
        ).scalar_one()
        linea_copia.rate = Decimal("200")
        linea_copia.amount = Decimal("200")
        copia.total = copia.base_total = Decimal("200")
        copia.grand_total = copia.base_grand_total = Decimal("230")
        copia.outstanding_amount = copia.base_outstanding_amount = Decimal("230")
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=copia_id,
            currency="NIO",
            tax_lines=[
                {
                    **_linea_fiscal(sufijo),
                    "base_amount": "200",
                    "rate": "15",
                    "amount": "30",
                    "account_id": cuenta_iva_id,
                }
            ],
            tax_summary={"subtotal": "200", "grand_total": "230"},
            server_subtotal=Decimal("200"),
            server_total=Decimal("230"),
        )
        database.session.commit()

    assert cliente_http.post(f"/sales/sales-invoice/{copia_id}/submit", follow_redirects=True).status_code == 200

    with app.app_context():
        database.session.expire_all()
        origen = database.session.get(SalesInvoice, origen_id)
        copia = database.session.get(SalesInvoice, copia_id)
        assert copia.docstatus == 1
        assert copia.delivery_note_id != origen.delivery_note_id

        def creditos_impuesto(invoice_id: str) -> set[Decimal]:
            return {
                Decimal(entry.credit or "0")
                for entry in database.session.execute(
                    database.select(GLEntry).filter_by(
                        voucher_type="sales_invoice", voucher_id=invoice_id, account_code="2105"
                    )
                )
                .scalars()
                .all()
            }

        assert creditos_impuesto(origen_id) == {Decimal("15")}
        assert creditos_impuesto(copia_id) == {Decimal("30")}

        def movimientos(delivery_note_id: str) -> list[Decimal]:
            return [
                Decimal(entry.qty_change)
                for entry in database.session.execute(
                    database.select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=delivery_note_id)
                )
                .scalars()
                .all()
            ]

        assert movimientos(origen.delivery_note_id) == [Decimal("-1.000000000")]
        assert movimientos(copia.delivery_note_id) == [Decimal("-1.000000000")]

        lineas_copia = load_document_fiscal_lines("sales_invoice", copia_id)
        assert [linea.amount for linea in lineas_copia] == [Decimal("30.0000")]
        assert [linea.id for linea in lineas_copia] != [
            linea.id for linea in load_document_fiscal_lines("sales_invoice", origen_id)
        ]
        assert [
            regla.amount
            for regla in build_tax_rule_contexts_from_snapshot(
                document_type="sales_invoice", document_id=copia_id, recognition_event="sales_invoice_confirmed"
            )
        ] == [Decimal("30.0000")]


def test_duplicado_contabiliza_snapshot_copiado_sin_reemplazo_y_con_tasa(entorno_contable_aislado):
    """La copia sin editar usa su snapshot fiscal y la tasa heredada en GL e inventario (#2309)."""
    app = entorno_contable_aislado.app
    sufijo = uuid4().hex[:6]
    tasa = Decimal("36.50")
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        cuenta_iva = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        cuenta_inventario = database.session.execute(
            database.select(Accounts).filter_by(entity="cacao", code="1109")
        ).scalar_one()
        database.session.add(
            WarehouseCompanyAccount(warehouse_code="BOD01", company="cacao", inventory_account_id=cuenta_inventario.id)
        )
        origen = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="sales_invoice",
            docstatus=0,
            customer_id=cliente.id,
            customer_name=cliente.name,
            document_no=f"FV-FX-{sufijo}",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=tasa,
            update_inventory=True,
            total=Decimal("100"),
            grand_total=Decimal("115"),
            outstanding_amount=Decimal("115"),
            base_total=Decimal("3650"),
            base_grand_total=(Decimal("115") * tasa),
            base_outstanding_amount=(Decimal("115") * tasa),
        )
        database.session.add(origen)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=origen.id,
                item_code="ART01",
                item_name="Artículo de prueba",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                warehouse="BOD01",
            )
        )
        database.session.add(
            StockLedgerEntry(
                posting_date=date(2026, 5, 1),
                item_code="ART01",
                warehouse="BOD01",
                company="cacao",
                qty_change=Decimal("5"),
                qty_after_transaction=Decimal("5"),
                valuation_rate=Decimal("10"),
                stock_value=Decimal("50"),
                voucher_type="stock_entry",
                voucher_id=f"SE-FX-{sufijo}",
            )
        )
        database.session.add(
            StockBin(
                company="cacao",
                item_code="ART01",
                warehouse="BOD01",
                actual_qty=Decimal("5"),
                stock_value=Decimal("50"),
                valuation_rate=Decimal("10"),
            )
        )
        database.session.add(
            StockValuationLayer(
                posting_date=date(2026, 5, 1),
                item_code="ART01",
                warehouse="BOD01",
                company="cacao",
                qty=Decimal("5"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                voucher_type="stock_entry",
                voucher_id=f"SE-FX-{sufijo}",
            )
        )
        persist_document_fiscal_snapshot(
            company="cacao",
            document_type="sales_invoice",
            document_id=origen.id,
            currency="USD",
            tax_lines=[{**_linea_fiscal(sufijo), "account_id": cuenta_iva.id}],
            tax_summary={"subtotal": "100", "grand_total": "115"},
            server_subtotal=Decimal("100"),
            server_total=Decimal("115"),
        )
        database.session.commit()
        origen_id = origen.id

    cliente_http = _cliente(entorno_contable_aislado)
    respuesta_duplicacion = cliente_http.post(f"/sales/sales-invoice/{origen_id}/duplicate")
    assert respuesta_duplicacion.status_code == 302
    copia_id = respuesta_duplicacion.headers["Location"].rsplit("/", maxsplit=1)[-1]

    with app.app_context():
        copia = database.session.get(SalesInvoice, copia_id)
        assert copia is not None
        assert copia.id != origen_id
        assert copia.docstatus == 0
        assert copia.transaction_currency == "USD"
        assert copia.base_currency == "NIO"
        assert copia.exchange_rate == tasa
        lineas_antes = load_document_fiscal_lines("sales_invoice", copia_id)
        assert [linea.amount for linea in lineas_antes] == [Decimal("15.0000")]

    assert cliente_http.post(f"/sales/sales-invoice/{origen_id}/submit", follow_redirects=True).status_code == 200
    assert cliente_http.post(f"/sales/sales-invoice/{copia_id}/submit", follow_redirects=True).status_code == 200

    with app.app_context():
        database.session.expire_all()
        origen = database.session.get(SalesInvoice, origen_id)
        copia = database.session.get(SalesInvoice, copia_id)
        assert origen.docstatus == copia.docstatus == 1
        assert copia.delivery_note_id != origen.delivery_note_id

        lineas_despues = load_document_fiscal_lines("sales_invoice", copia_id)
        assert [linea.id for linea in lineas_despues] == [linea.id for linea in lineas_antes]
        assert [linea.amount for linea in lineas_despues] == [Decimal("15.0000")]
        assert [
            regla.amount
            for regla in build_tax_rule_contexts_from_snapshot(
                document_type="sales_invoice", document_id=copia_id, recognition_event="sales_invoice_confirmed"
            )
        ] == [Decimal("15.0000")]

        def impuestos(invoice_id: str) -> list[tuple[Decimal, Decimal, str, str]]:
            return [
                (entry.credit, entry.credit_in_account_currency, entry.account_currency or "", entry.company_currency or "")
                for entry in database.session.execute(
                    database.select(GLEntry).filter_by(
                        voucher_type="sales_invoice", voucher_id=invoice_id, account_code="2105"
                    )
                )
                .scalars()
                .all()
            ]

        impuesto_esperado = (Decimal("547.50000000"), Decimal("15.00000000"), "USD", "NIO")
        assert impuestos(origen_id) == [impuesto_esperado, impuesto_esperado]
        assert impuestos(copia_id) == [impuesto_esperado, impuesto_esperado]

        def movimientos(invoice: SalesInvoice) -> list[Decimal]:
            return [
                Decimal(entry.qty_change)
                for entry in database.session.execute(
                    database.select(StockLedgerEntry).filter_by(
                        voucher_type="delivery_note", voucher_id=invoice.delivery_note_id
                    )
                )
                .scalars()
                .all()
            ]

        assert movimientos(origen) == movimientos(copia) == [Decimal("-1.000000000")]
