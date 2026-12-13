# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Incidencia de escala: la tasa de valuación promedio no cabe en la columna 8.

Al aprobar una factura de venta con ``update_inventory`` la Nota de Entrega
calcula la tasa de valuación promedio (valor de stock / unidades). Cuando el
valor total no es divisible exactamente entre las unidades, el cociente
tiene decimales repetidos; si esa tasa se persiste sin cuantizar en una
columna ``Numeric(24, 8)`` la base de datos rechaza el valor y la petición
termina en 500.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from re import findall
from uuid import uuid4

from flask_login import login_user
from sqlalchemy import inspect, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import post_stock_entry
from cacao_accounting.database import (
    Accounts,
    CompanyDefaultAccount,
    DeliveryNote,
    Entity,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockValuationLayer,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)
RUTA_ENVIO = "/sales/sales-invoice/{invoice_id}/submit"


def _cliente(entorno):
    """Autentica al administrador sobre la app SQLite aislada."""
    client = entorno.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(inspect(entorno.admin_user).identity[0])
        session["_fresh"] = True
    return client


def _mensajes(respuesta) -> list[str]:
    """Extrae el texto de los mensajes flash renderizados."""
    html = respuesta.get_data(as_text=True)
    bloques = findall(r"alert alert-\w+[^>]*>(.*?)<button", html, flags=16)
    return [" ".join(bloque.split()) for bloque in bloques]


def _crear_item_y_bodega(app) -> tuple[str, str]:
    """Crea un artículo inventariable y una bodega propios de la prueba."""
    item_code = f"ESC-{uuid4().hex[:8].upper()}"
    warehouse_code = f"W-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=item_code, name="Artículo escala", item_type="goods", is_stock_item=True, default_uom="UND")
        )
        database.session.add(Warehouse(code=warehouse_code, name="Bodega escala", company="cacao"))
        database.session.flush()
        entity = database.session.execute(select(Entity).filter_by(code="cacao")).scalar_one()
        entity.valuation_method = "fifo"
        inventory = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1109")).scalar_one()
        adjustment = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        cogs = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5101")).scalar_one()
        for account in (inventory, adjustment, cogs):
            account.active = True
            account.enabled = True
            account.group = False
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.inventory_adjustment_account_id = adjustment.id
        defaults.default_cogs = cogs.id
        database.session.add(
            WarehouseCompanyAccount(
                warehouse_code=warehouse_code,
                company="cacao",
                inventory_account_id=inventory.id,
            )
        )
        database.session.commit()
    return item_code, warehouse_code


def _aperturar_stock(app, item_code: str, warehouse_code: str, qty: Decimal, basic_rate: Decimal) -> None:
    """Registra una entrada real de inventario valorizada a la tasa indicada."""
    with app.app_context():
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
                qty=qty,
                uom="UND",
                qty_in_base_uom=qty,
                basic_rate=basic_rate,
                amount=qty * basic_rate,
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(f"/inventory/stock-entry/{opening.id}"):
            login_user(actor)
            with audit_actor(actor.id, actor.name), approved_execution(opening, actor.id):
                post_stock_entry(opening)
        database.session.commit()


def _crear_factura(app, item_code: str, warehouse_code: str) -> str:
    """Crea un borrador de factura de venta con una línea del artículo."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"INV-ESC-{uuid4().hex[:8]}",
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
            docstatus=0,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item_code,
                item_name="Artículo escala",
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
        config = database.session.execute(select(SalesMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if config is None:
            config = SalesMatchingConfig(company="cacao")
            database.session.add(config)
        config.matching_type = "2-way"
        config.require_sales_order = False
        config.allow_invoice_without_stock = False
        database.session.commit()
        return str(invoice.id)


def test_entrega_con_tasa_de_valuacion_repetida_no_falla(entorno_contable_aislado):
    """La tasa promedio 10.00666... se persiste sin exceder la escala de la columna."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    # 3 unidades a 10.005 = 30.015, que el importe redondea a 30.02:
    # el promedio por unidad queda 10.006666...
    _aperturar_stock(app, item_code, warehouse_code, Decimal("3"), Decimal("10.005"))
    invoice_id = _crear_factura(app, item_code, warehouse_code)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert any("aprobada" in mensaje.lower() for mensaje in _mensajes(respuesta)), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 1
        delivery = database.session.execute(select(DeliveryNote)).scalar_one()
        capa = database.session.execute(
            select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=delivery.id)
        ).scalar_one()
        # La tasa persistida respeta la escala 9 de su columna.
        assert capa.rate == capa.rate.quantize(Decimal("0.000000001"))
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert bin_row.actual_qty == Decimal("2")


def _postear_salida_material(app, item_code: str, warehouse_code: str, qty: Decimal) -> None:
    """Registra y postea una salida de material valorizada."""
    with app.app_context():
        issue = StockEntry(
            purpose="material_issue",
            company="cacao",
            posting_date=FECHA,
            from_warehouse=warehouse_code,
            document_no=f"OUT-{uuid4().hex[:8]}",
            transaction_currency="NIO",
            base_currency="NIO",
            docstatus=1,
        )
        database.session.add(issue)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=issue.id,
                item_code=item_code,
                source_warehouse=warehouse_code,
                target_warehouse=warehouse_code,
                qty=qty,
                uom="UND",
                qty_in_base_uom=qty,
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(f"/inventory/stock-entry/{issue.id}"):
            login_user(actor)
            with audit_actor(actor.id, actor.name), approved_execution(issue, actor.id):
                post_stock_entry(issue)
        database.session.commit()


def test_salida_de_material_cuantiza_el_costo_para_el_gl(entorno_contable_aislado):
    """El costo promedio repetido no rompe el asiento GL de una salida de material."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    _aperturar_stock(app, item_code, warehouse_code, Decimal("3"), Decimal("10.005"))

    _postear_salida_material(app, item_code, warehouse_code, Decimal("1"))

    with app.app_context():
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert bin_row.actual_qty == Decimal("2")
