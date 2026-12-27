# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1812: la DN automática es propiedad de la factura y no se duplica el stock."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import (
    PostingError,
    cancel_document,
    post_stock_entry,
    submit_document,
)
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DocumentRelation,
    DeliveryNote,
    Entity,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesOrder,
    SalesOrderItem,
    StockBin,
    StockEntry,
    StockEntryItem,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import _cancel_linked_delivery_note, _create_delivery_note_from_invoice

FECHA = date(2026, 5, 15)


def _preparar_inventario(app) -> tuple[str, str]:
    """Crea item/bodega y stock inicial real para una salida de una unidad."""
    item_code = f"OWN-{uuid4().hex[:8].upper()}"
    warehouse_code = f"W-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=item_code, name="Artículo propiedad", item_type="goods", is_stock_item=True, default_uom="UND")
        )
        database.session.add(Warehouse(code=warehouse_code, name="Bodega propiedad", company="cacao"))
        database.session.flush()
        entity = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        inventory = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        for account in (inventory, adjustment):
            account.active = True
            account.enabled = True
            account.group = False
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=warehouse_code,
                company="cacao",
                inventory_account_id=inventory.id,
            )
        )
        database.session.commit()

        opening = StockEntry(
            purpose="adjustment_positive",
            company="cacao",
            posting_date=FECHA,
            to_warehouse=warehouse_code,
            from_warehouse=warehouse_code,
            document_no=f"OPEN-{uuid4().hex[:8]}",
            transaction_currency="NIO",
            base_currency="NIO",
            docstatus=1,
        )
        database.session.add(opening)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=opening.id,
                item_code=item_code,
                source_warehouse=warehouse_code,
                target_warehouse=warehouse_code,
                qty=Decimal("5"),
                uom="UND",
                qty_in_base_uom=Decimal("5"),
                basic_rate=Decimal("10"),
                amount=Decimal("50"),
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(f"/inventory/stock-entry/{opening.id}"):
            login_user(actor)
            with audit_actor(actor.id, actor.name), approved_execution(opening, actor.id):
                post_stock_entry(opening)
        database.session.commit()
    return item_code, warehouse_code


def _factura(app, item_code: str, warehouse_code: str, *, update_inventory: bool = True) -> str:
    """Crea y postea una factura de una unidad con saldo AR de 100."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"INV-OWN-{uuid4().hex[:8]}",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=update_inventory,
            total=Decimal("100"),
            base_total=Decimal("100"),
            grand_total=Decimal("100"),
            base_grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item_code,
                item_name="Artículo propiedad",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                warehouse=warehouse_code,
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
                income_account_id=income.id,
            )
        )
        database.session.flush()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        return str(invoice.id)


def _dn_automatica(app, invoice_id: str) -> str:
    """Ejecuta el helper real que crea, postea y enlaza la DN de la factura."""
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/sales"), audit_actor(actor.id, actor.name):
            dn = _create_delivery_note_from_invoice(invoice)
        database.session.commit()
        return str(dn.id)


def test_dn_automatica_no_puede_cancelarse_con_factura_activa(entorno_contable_aislado):
    """La relación de propiedad bloquea la cancelación y conserva stock/GL."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _preparar_inventario(app)
    with app.app_context():
        invoice_id = _factura(app, item_code, warehouse_code)
        dn_id = _dn_automatica(app, invoice_id)
        ownership = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "delivery_note",
                    DocumentRelation.source_id == dn_id,
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.target_id == invoice_id,
                    DocumentRelation.relation_type == "invoice_delivery_note",
                    DocumentRelation.status == "active",
                )
            )
            .scalars()
            .all()
        )
        assert ownership
        dn = database.session.get(DeliveryNote, dn_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(dn, actor.id):
            with pytest.raises(ValueError, match="efectos activos"):
                cancel_document(dn, reason="Cancelar DN hija", actor_user_id=actor.id, cancellation_date=FECHA)
        database.session.rollback()

        dn = database.session.get(DeliveryNote, dn_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        stock = database.session.execute(
            select(StockBin).filter_by(item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert dn.docstatus == 1
        assert invoice.docstatus == 1
        assert stock.actual_qty == Decimal("4")


def test_factura_cancela_solo_su_dn_automatica(entorno_contable_aislado, monkeypatch):
    """El helper reverte la propiedad y cancela la DN hija, restaurando stock."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _preparar_inventario(app)
    with app.app_context():
        invoice_id = _factura(app, item_code, warehouse_code)
        dn_id = _dn_automatica(app, invoice_id)
        invoice = database.session.get(SalesInvoice, invoice_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        monkeypatch.setitem(app.config, "INTERNAL_CONTROLS_ENFORCE", True)
        with app.test_request_context("/sales"), audit_actor(actor.id, actor.name):
            _cancel_linked_delivery_note(invoice, reason="Cancelar factura", actor_user_id=actor.id)
        database.session.commit()

        dn = database.session.get(DeliveryNote, dn_id)
        ownership = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "delivery_note",
                    DocumentRelation.source_id == dn_id,
                    DocumentRelation.target_type == "sales_invoice",
                    DocumentRelation.target_id == invoice_id,
                    DocumentRelation.relation_type == "invoice_delivery_note",
                )
            )
            .scalars()
            .all()
        )
        stock = database.session.execute(
            select(StockBin).filter_by(item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert dn.docstatus == 2
        assert ownership and all(row.status == "reverted" for row in ownership)
        assert stock.actual_qty == Decimal("5")


def test_factura_desde_dn_no_cancela_la_entrega_origen(entorno_contable_aislado):
    """Un FK de origen sin marcador de propiedad no convierte la DN en hija."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        source = DeliveryNote(company="cacao", customer_id=customer.id, posting_date=FECHA, docstatus=1)
        database.session.add(source)
        database.session.flush()
        invoice = SalesInvoice(
            company="cacao",
            customer_id=customer.id,
            posting_date=FECHA,
            delivery_note_id=source.id,
            update_inventory=True,
            docstatus=1,
        )
        database.session.add(invoice)
        database.session.flush()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

        with app.test_request_context("/sales"):
            _cancel_linked_delivery_note(invoice, reason="Cancelar factura", actor_user_id=actor.id)

        assert database.session.get(DeliveryNote, source.id).docstatus == 1


def test_no_genera_segunda_dn_si_las_lineas_ya_provienen_de_una_dn(entorno_contable_aislado):
    """El selector de líneas no puede producir una segunda salida de inventario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        source = DeliveryNote(company="cacao", customer_id=customer.id, posting_date=FECHA, docstatus=1)
        database.session.add(source)
        database.session.flush()
        invoice = SalesInvoice(
            company="cacao",
            customer_id=customer.id,
            posting_date=FECHA,
            document_no=f"INV-DUP-{uuid4().hex[:8]}",
            transaction_currency="NIO",
            base_currency="NIO",
            update_inventory=True,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code="ART01",
                item_name="Artículo duplicado",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_amount=Decimal("100"),
            )
        )
        database.session.add(
            DocumentRelation(
                source_type="delivery_note",
                source_id=source.id,
                target_type="sales_invoice",
                target_id=invoice.id,
                company="cacao",
                qty=Decimal("1"),
                amount=Decimal("100"),
                relation_type="document_flow",
                status="active",
            )
        )
        database.session.commit()
        before = database.session.execute(select(database.func.count()).select_from(DeliveryNote)).scalar_one()

        with pytest.raises(PostingError, match="duplicado"):
            _create_delivery_note_from_invoice(invoice)

        after = database.session.execute(select(database.func.count()).select_from(DeliveryNote)).scalar_one()
        assert after == before


def test_factura_cancela_dn_y_revierte_relaciones_con_la_orden(entorno_contable_aislado):
    """#1040: la DN cancelada revierte la relación con la orden y su cache."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _preparar_inventario(app)
    with app.app_context():
        invoice_id = _factura(app, item_code, warehouse_code)
        dn_id = _dn_automatica(app, invoice_id)
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        orden = SalesOrder(
            company="cacao",
            customer_id=customer.id,
            posting_date=FECHA,
            docstatus=1,
            status="open",
        )
        database.session.add(orden)
        database.session.flush()
        linea = SalesOrderItem(
            sales_order_id=orden.id,
            item_code=item_code,
            item_name="Artículo propiedad",
            qty=Decimal("1"),
            uom="UND",
            qty_in_base_uom=Decimal("1"),
            rate=Decimal("100"),
            amount=Decimal("100"),
            delivered_qty=Decimal("1"),
        )
        database.session.add(linea)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                company="cacao",
                source_type="sales_order",
                source_id=orden.id,
                source_item_id=linea.id,
                target_type="delivery_note",
                target_id=dn_id,
                target_item_id=linea.id,
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                relation_type="delivery",
                status="active",
            )
        )
        database.session.commit()
        invoice = database.session.get(SalesInvoice, invoice_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/sales"), audit_actor(actor.id, actor.name):
            _cancel_linked_delivery_note(invoice, reason="Cancelar factura", actor_user_id=actor.id)
        database.session.commit()

        relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="sales_order",
                source_id=orden.id,
                target_type="delivery_note",
                target_id=dn_id,
            )
        ).scalar_one()
        database.session.refresh(linea)

    assert relation.status == "reverted"
    assert linea.delivered_qty == Decimal("0")
