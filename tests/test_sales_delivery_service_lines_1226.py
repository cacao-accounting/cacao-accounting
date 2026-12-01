# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1226: la actualización de inventario omite líneas de servicio.

Una factura con ``update_inventory=True`` debe generar movimientos solo para
artículos inventariables; una línea de servicio sin bodega no debe bloquear la
aprobación ni exigir bodega.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import post_stock_entry, submit_document
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    Entity,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    StockBin,
    StockEntry,
    StockEntryItem,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import _create_delivery_note_from_invoice

FECHA = date(2026, 5, 15)


def _preparar_inventario(app) -> tuple[str, str]:
    """Crea un artículo inventariable con stock real disponible."""
    item_code = f"SRV-{uuid4().hex[:8].upper()}"
    warehouse_code = f"W-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=item_code, name="Artículo con stock", item_type="goods", is_stock_item=True, default_uom="UND")
        )
        database.session.add(Warehouse(code=warehouse_code, name="Bodega servicio", company="cacao"))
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
            WarehouseCompanyAccount(warehouse_code=warehouse_code, company="cacao", inventory_account_id=inventory.id)
        )
        database.session.commit()

        opening = StockEntry(
            purpose="adjustment_positive",
            company="cacao",
            posting_date=FECHA,
            to_warehouse=warehouse_code,
            from_warehouse=warehouse_code,
            document_no=f"OPEN-SRV-{uuid4().hex[:8]}",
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


def _crear_factura(app, lineas: list[tuple[str, str | None, str]]) -> str:
    """Crea y postea una factura con las líneas (item, bodega, importe) indicadas."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"INV-SRV-{uuid4().hex[:8]}",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=True,
            total=Decimal("100"),
            base_total=Decimal("100"),
            grand_total=Decimal("100"),
            base_grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
        )
        database.session.add(invoice)
        database.session.flush()
        for item_code, warehouse, amount in lineas:
            database.session.add(
                SalesInvoiceItem(
                    sales_invoice_id=invoice.id,
                    item_code=item_code,
                    item_name=f"Línea {item_code}",
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom="UND",
                    warehouse=warehouse,
                    rate=Decimal(amount),
                    amount=Decimal(amount),
                    base_amount=Decimal(amount),
                    income_account_id=income.id,
                )
            )
        database.session.flush()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        return str(invoice.id)


def test_factura_mixta_omite_servicio_sin_bodega(entorno_contable_aislado):
    """El servicio sin bodega no bloquea la DN; solo el artículo mueve stock."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _preparar_inventario(app)
    servicio_code = f"SVCSRV-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=servicio_code, name="Servicio", item_type="service", is_stock_item=False, default_uom="UND")
        )
        database.session.commit()

    invoice_id = _crear_factura(app, [(item_code, warehouse_code, "100"), (servicio_code, None, "50")])

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/sales"), audit_actor(actor.id, actor.name):
            dn = _create_delivery_note_from_invoice(invoice)
        database.session.commit()

        assert dn is not None
        lineas = database.session.execute(select(DeliveryNoteItem).filter_by(delivery_note_id=dn.id)).scalars().all()
        assert [linea.item_code for linea in lineas] == [item_code]

        stock = database.session.execute(
            select(StockBin).filter_by(item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert stock.actual_qty == Decimal("4")


def test_factura_solo_servicios_no_genera_nota_de_entrega(entorno_contable_aislado):
    """Sin artículos inventariables no se crea DN ni se exige bodega."""
    app = entorno_contable_aislado.app
    servicio_code = f"SVCSOLO-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=servicio_code, name="Servicio puro", item_type="service", is_stock_item=False, default_uom="UND")
        )
        database.session.commit()

    invoice_id = _crear_factura(app, [(servicio_code, None, "100")])

    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context("/sales"), audit_actor(actor.id, actor.name):
            dn = _create_delivery_note_from_invoice(invoice)
        database.session.commit()

        assert dn is None
        assert (
            database.session.execute(select(DeliveryNote).filter_by(sales_order_id=None, customer_id=invoice.customer_id))
            .scalars()
            .all()
            == []
        )
