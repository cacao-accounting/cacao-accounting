# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2610: política de facturación sin existencias y entrega recuperable."""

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
    ARAPOpenItem,
    CompanyDefaultAccount,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Entity,
    GLEntry,
    Item,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerEntry,
    StockValuationLayer,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.ventas.services import company_allows_invoice_without_stock

FECHA = date(2026, 5, 15)
RUTA_ENVIO = "/sales/sales-invoice/{invoice_id}/submit"
RUTA_ENTREGA = "/sales/sales-invoice/{invoice_id}/delivery-note"


def _cliente(entorno):
    """Autentica al administrador sobre la app SQLite aislada."""
    client = entorno.app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(inspect(entorno.admin_user).identity[0])
        session["_fresh"] = True
    return client


def _tiene_mensaje(respuesta, texto: str) -> bool:
    """Indica si un mensaje flash contiene el texto esperado."""
    return any(texto in mensaje for mensaje in _mensajes(respuesta))


def _mensajes(respuesta) -> list[str]:
    """Extrae el texto de los mensajes flash renderizados."""
    html = respuesta.get_data(as_text=True)
    bloques = findall(r"alert alert-\w+[^>]*>(.*?)<button", html, flags=16)
    return [" ".join(bloque.split()) for bloque in bloques]


def _crear_item_y_bodega(app) -> tuple[str, str]:
    """Crea un artículo inventariable y una bodega propios de la prueba."""
    item_code = f"POL-{uuid4().hex[:8].upper()}"
    warehouse_code = f"W-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=item_code, name="Artículo política", item_type="goods", is_stock_item=True, default_uom="UND")
        )
        database.session.add(Warehouse(code=warehouse_code, name="Bodega política", company="cacao"))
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


def _aperturar_stock(app, item_code: str, warehouse_code: str, qty: Decimal) -> None:
    """Registra una entrada real de inventario valorizada."""
    if qty <= 0:
        return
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
                basic_rate=Decimal("10"),
                amount=qty * Decimal("10"),
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(f"/inventory/stock-entry/{opening.id}"):
            login_user(actor)
            with audit_actor(actor.id, actor.name), approved_execution(opening, actor.id):
                post_stock_entry(opening)
        database.session.commit()


def _consumir_stock(app, item_code: str, warehouse_code: str, qty: Decimal) -> None:
    """Registra una salida real de inventario para probar la revalidación."""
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
                basic_rate=Decimal("10"),
                amount=qty * Decimal("10"),
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with app.test_request_context(f"/inventory/stock-entry/{issue.id}"):
            login_user(actor)
            with audit_actor(actor.id, actor.name), approved_execution(issue, actor.id):
                post_stock_entry(issue)
        database.session.commit()


def _permitir_facturar_sin_existencias(app, permitido: bool) -> None:
    """Configura la bandera por compañía con la que opera la prueba."""
    with app.app_context():
        config = database.session.execute(select(SalesMatchingConfig).filter_by(company="cacao")).scalar_one_or_none()
        if config is None:
            config = SalesMatchingConfig(company="cacao")
            database.session.add(config)
        config.matching_type = "2-way"
        config.require_sales_order = False
        config.allow_invoice_without_stock = permitido
        database.session.commit()


def _crear_factura(
    app,
    item_code: str,
    warehouse_code: str | None,
    qty: Decimal = Decimal("1"),
    *,
    update_inventory: bool = True,
    defer_delivery: bool = False,
) -> str:
    """Crea un borrador de factura con una línea del artículo indicado."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        income = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            document_date=FECHA,
            document_no=f"INV-POL-{uuid4().hex[:8]}",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            update_inventory=update_inventory,
            defer_delivery=defer_delivery,
            total=Decimal("100") * qty,
            base_total=Decimal("100") * qty,
            grand_total=Decimal("100") * qty,
            base_grand_total=Decimal("100") * qty,
            outstanding_amount=Decimal("100") * qty,
            base_outstanding_amount=Decimal("100") * qty,
            docstatus=0,
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code=item_code,
                item_name="Artículo política",
                qty=qty,
                qty_in_base_uom=qty,
                uom="UND",
                warehouse=warehouse_code,
                rate=Decimal("100"),
                amount=Decimal("100") * qty,
                base_amount=Decimal("100") * qty,
                income_account_id=income.id,
            )
        )
        database.session.commit()
        return str(invoice.id)


def _vincular_entrega_previa(app, invoice_id: str, qty: Decimal) -> str:
    """Registra una Nota de Entrega aprobada que ya cubrió la línea."""
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        line = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalar_one()
        note = DeliveryNote(
            company="cacao",
            customer_id=invoice.customer_id,
            posting_date=FECHA,
            docstatus=1,
        )
        database.session.add(note)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="delivery_note",
                source_id=note.id,
                target_type="sales_invoice",
                target_id=invoice_id,
                target_item_id=line.id,
                company="cacao",
                qty=qty,
                qty_in_base_uom=qty,
                uom="UND",
                relation_type="invoice_delivery_note",
                status="active",
            )
        )
        database.session.commit()
        return str(note.id)


def _contar_gl(app, invoice_id: str) -> int:
    """Cuenta asientos GL atribuidos a la factura."""
    with app.app_context():
        return len(database.session.execute(select(GLEntry.id).filter_by(voucher_id=invoice_id)).scalars().all())


def test_bandera_desactivada_rechaza_contabilizacion_con_faltante(entorno_contable_aislado):
    """Sin stock y sin política, la factura conserva borrador y no deja efectos."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True)
    _permitir_facturar_sin_existencias(app, False)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice.docstatus == 0
        assert _contar_gl(app, invoice_id) == 0
        assert database.session.execute(select(ARAPOpenItem).filter_by(document_id=invoice_id)).scalars().all() == []
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []
        document_no = invoice.document_no
    detalle = _cliente(entorno_contable_aislado).get(f"/sales/sales-invoice/{invoice_id}")
    assert detalle.status_code == 200
    assert document_no in detalle.get_data(as_text=True)


def test_bandera_aislada_por_compania(entorno_contable_aislado):
    """La bandera de una compañía no habilita a otra compañía."""
    app = entorno_contable_aislado.app
    _permitir_facturar_sin_existencias(app, True)
    with app.app_context():
        assert company_allows_invoice_without_stock("cacao") is True
        assert company_allows_invoice_without_stock("otra") is False
        assert company_allows_invoice_without_stock(None) is False


def test_borrador_con_faltante_se_guarda_y_advierte(entorno_contable_aislado):
    """El borrador HTTP se guarda con advertencia, se reabre intacto y el
    backend revalida al contabilizar cuando el stock cambió entre acciones."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    _permitir_facturar_sin_existencias(app, False)
    with app.app_context():
        customer_id = str(database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one().id)
    cliente = _cliente(entorno_contable_aislado)
    marca = f"BORRADOR-2610-{uuid4().hex[:8]}"
    payload = {
        "company": "cacao",
        "customer_id": customer_id,
        "posting_date": FECHA.isoformat(),
        "transaction_currency": "NIO",
        "document_type": "sales_invoice",
        "remarks": marca,
        "update_inventory": "1",
        "item_code_0": item_code,
        "item_name_0": "Artículo política",
        "qty_0": "2",
        "uom_0": "UND",
        "rate_0": "100",
        "warehouse_0": warehouse_code,
    }

    guardado = cliente.post("/sales/sales-invoice/new", data=payload, follow_redirects=True)

    assert guardado.status_code == 200
    assert "Factura de venta creada correctamente." in guardado.get_data(as_text=True)
    assert "No hay unidades disponibles en esta bodega" in guardado.get_data(as_text=True)
    with app.app_context():
        invoice = database.session.execute(select(SalesInvoice).filter_by(remarks=marca)).scalar_one()
        invoice_id = str(invoice.id)
        line = database.session.execute(select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).scalar_one()
        assert invoice.docstatus == 0
        assert invoice.customer_id == customer_id
        assert invoice.posting_date == FECHA
        assert invoice.update_inventory is True
        assert line.item_code == item_code
        assert line.qty == Decimal("2.000000000")
        assert line.warehouse == warehouse_code

    reapertura = cliente.get(f"/sales/sales-invoice/{invoice_id}/edit")
    assert reapertura.status_code == 200
    html = reapertura.get_data(as_text=True)
    assert marca in html
    assert item_code in html
    assert warehouse_code in html

    _aperturar_stock(app, item_code, warehouse_code, Decimal("2"))

    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice.docstatus == 1
        delivery = database.session.execute(select(DeliveryNote)).scalar_one()
        assert delivery.docstatus == 1


def test_factura_sin_bodega_no_omite_la_politica(entorno_contable_aislado):
    """Una línea inventariable sin bodega no elude la política de existencias."""
    app = entorno_contable_aislado.app
    item_code, _warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, None, update_inventory=False)
    _permitir_facturar_sin_existencias(app, False)
    cliente = _cliente(entorno_contable_aislado)

    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 0
        assert _contar_gl(app, invoice_id) == 0
        assert database.session.execute(select(ARAPOpenItem).filter_by(document_id=invoice_id)).scalars().all() == []

    _permitir_facturar_sin_existencias(app, True)
    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 1


def test_allow_negative_stock_no_omite_la_politica(entorno_contable_aislado):
    """La regla de stock negativo del artículo no desactiva la política #2610."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    with app.app_context():
        item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one()
        item.allow_negative_stock = True
        database.session.commit()
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True)
    _permitir_facturar_sin_existencias(app, False)
    cliente = _cliente(entorno_contable_aislado)

    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 0
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []

    _permitir_facturar_sin_existencias(app, True)
    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), data={"defer_delivery": "1"}, follow_redirects=True)
    assert _tiene_mensaje(respuesta, "Pendiente de entrega"), _mensajes(respuesta)

    respuesta = cliente.post(RUTA_ENTREGA.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se generó la Nota de Entrega por falta de existencias."), _mensajes(respuesta)
    with app.app_context():
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []


def test_stock_agotado_despues_del_borrador_rechaza_al_contabilizar(entorno_contable_aislado):
    """La disponibilidad se revalida al contabilizar, no se confía en la pantalla."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    _aperturar_stock(app, item_code, warehouse_code, Decimal("1"))
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True)
    _permitir_facturar_sin_existencias(app, False)
    _consumir_stock(app, item_code, warehouse_code, Decimal("1"))

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 0
        assert _contar_gl(app, invoice_id) == 0
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []


def test_update_inventory_con_stock_suficiente_postea_factura_y_entrega_juntas(entorno_contable_aislado):
    """Con existencias, la factura y su DN se completan en una sola operación."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    _aperturar_stock(app, item_code, warehouse_code, Decimal("2"))
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True)
    _permitir_facturar_sin_existencias(app, False)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "Factura de venta aprobada y contabilizada."), _mensajes(respuesta)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        delivery = database.session.execute(select(DeliveryNote)).scalar_one()
        assert invoice.docstatus == 1
        assert invoice.delivery_note_id == delivery.id
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        movimientos = (
            database.session.execute(select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=delivery.id))
            .scalars()
            .all()
        )
        assert stock.actual_qty == Decimal("1")
        assert len(movimientos) == 1
        assert movimientos[0].qty_change == Decimal("-1")
        capas = (
            database.session.execute(
                select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=delivery.id)
            )
            .scalars()
            .all()
        )
        assert len(capas) == 1 and capas[0].qty == Decimal("-1")
        relacion = (
            database.session.execute(
                select(DocumentRelation).filter_by(
                    source_type="delivery_note",
                    source_id=delivery.id,
                    target_type="sales_invoice",
                    target_id=invoice_id,
                    status="active",
                )
            )
            .scalars()
            .all()
        )
        assert relacion
        assert len(database.session.execute(select(GLEntry).filter_by(voucher_id=invoice_id)).scalars().all()) > 0


def test_update_inventory_sin_stock_rechaza_toda_la_contabilizacion(entorno_contable_aislado):
    """Aun con la bandera activa, Actualizar inventario no deja factura sola."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True, defer_delivery=False)
    _permitir_facturar_sin_existencias(app, True)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 0
        assert _contar_gl(app, invoice_id) == 0
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []
        assert database.session.execute(select(StockValuationLayer)).scalars().all() == []


def test_bandera_activa_permite_facturar_sin_actualizar_inventario(entorno_contable_aislado):
    """La política habilita facturar sin entrega, pero no crea una DN."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=False)
    _permitir_facturar_sin_existencias(app, True)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 1
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []


def test_servicio_no_se_bloquea_por_falta_de_stock(entorno_contable_aislado):
    """Un servicio sin bodega no participa de la política de existencias."""
    app = entorno_contable_aislado.app
    service_code = f"SVC-{uuid4().hex[:8].upper()}"
    with app.app_context():
        database.session.add(
            Item(code=service_code, name="Servicio política", item_type="service", is_stock_item=False, default_uom="UND")
        )
        database.session.commit()
    invoice_id = _crear_factura(app, service_code, None, update_inventory=False)
    _permitir_facturar_sin_existencias(app, False)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 1


def test_unidades_ya_entregadas_no_exigen_stock_actual(entorno_contable_aislado):
    """Una DN válida previa descuenta el pendiente aunque el stock sea cero."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=False)
    _vincular_entrega_previa(app, invoice_id, Decimal("1"))
    _permitir_facturar_sin_existencias(app, False)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert respuesta.status_code == 200
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 1


def test_bandera_desactivada_rechaza_facturar_sin_actualizar_inventario(entorno_contable_aislado):
    """Facturar unidades pendientes sin mover inventario también exige la política."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=False)
    _permitir_facturar_sin_existencias(app, False)

    respuesta = _cliente(entorno_contable_aislado).post(RUTA_ENVIO.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "No se contabilizó la factura por falta de existencias"), _mensajes(respuesta)
    with app.app_context():
        assert database.session.get(SalesInvoice, invoice_id).docstatus == 0
        assert _contar_gl(app, invoice_id) == 0


def test_entrega_parcial_reintenta_solo_el_saldo(entorno_contable_aislado):
    """Una DN previa parcial descuenta su cantidad y el reintento entrega el resto."""
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    _aperturar_stock(app, item_code, warehouse_code, Decimal("1"))
    invoice_id = _crear_factura(app, item_code, warehouse_code, qty=Decimal("2"), update_inventory=True, defer_delivery=True)
    prior_dn_id = _vincular_entrega_previa(app, invoice_id, Decimal("1"))
    _permitir_facturar_sin_existencias(app, True)
    cliente = _cliente(entorno_contable_aislado)

    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), data={"defer_delivery": "1"}, follow_redirects=True)
    assert _tiene_mensaje(respuesta, "Pendiente de entrega"), _mensajes(respuesta)

    respuesta = cliente.post(RUTA_ENTREGA.format(invoice_id=invoice_id), follow_redirects=True)

    assert _tiene_mensaje(respuesta, "Se ha creado y aprobado la Nota de Entrega"), _mensajes(respuesta)
    with app.app_context():
        nueva = database.session.execute(select(DeliveryNote).where(DeliveryNote.id != prior_dn_id)).scalars().all()
        assert len(nueva) == 1
        linea = database.session.execute(select(DeliveryNoteItem).filter_by(delivery_note_id=nueva[0].id)).scalar_one()
        assert linea.qty == Decimal("1")
        assert linea.qty_in_base_uom == Decimal("1")


def test_entrega_diferida_reintento_sin_stock_y_entrega_unica(entorno_contable_aislado):
    """Flujo diferido completo: pendiente, reintento fallido, entrega única.

    Además concilia GL, CxC, kardex y valoración para probar que la entrega no
    duplica factura, ingreso ni cuentas por cobrar.
    """
    app = entorno_contable_aislado.app
    item_code, warehouse_code = _crear_item_y_bodega(app)
    invoice_id = _crear_factura(app, item_code, warehouse_code, update_inventory=True, defer_delivery=True)
    _permitir_facturar_sin_existencias(app, True)
    cliente = _cliente(entorno_contable_aislado)

    respuesta = cliente.post(RUTA_ENVIO.format(invoice_id=invoice_id), data={"defer_delivery": "1"}, follow_redirects=True)
    assert _tiene_mensaje(respuesta, "Pendiente de entrega"), _mensajes(respuesta)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        assert invoice.docstatus == 1
        assert invoice.delivery_note_id is None
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        gl_inicial = _contar_gl(app, invoice_id)
        cxc_inicial = database.session.execute(select(ARAPOpenItem).filter_by(document_id=invoice_id)).scalars().all()
        assert gl_inicial > 0 and cxc_inicial
    detalle = cliente.get(f"/sales/sales-invoice/{invoice_id}")
    assert "Pendiente de entrega" in detalle.get_data(as_text=True)
    assert "Generar Nota de Entrega" in detalle.get_data(as_text=True)

    respuesta = cliente.post(RUTA_ENTREGA.format(invoice_id=invoice_id), follow_redirects=True)
    assert _tiene_mensaje(respuesta, "No se generó la Nota de Entrega por falta de existencias."), _mensajes(respuesta)
    with app.app_context():
        assert database.session.execute(select(DeliveryNote)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry)).scalars().all() == []
        assert _contar_gl(app, invoice_id) == gl_inicial

    _aperturar_stock(app, item_code, warehouse_code, Decimal("1"))

    respuesta = cliente.post(RUTA_ENTREGA.format(invoice_id=invoice_id), follow_redirects=True)
    assert _tiene_mensaje(respuesta, "Se ha creado y aprobado la Nota de Entrega"), _mensajes(respuesta)
    with app.app_context():
        invoice = database.session.get(SalesInvoice, invoice_id)
        delivery = database.session.execute(select(DeliveryNote)).scalar_one()
        movimientos = (
            database.session.execute(select(StockLedgerEntry).filter_by(voucher_type="delivery_note", voucher_id=delivery.id))
            .scalars()
            .all()
        )
        capas = (
            database.session.execute(
                select(StockValuationLayer).filter_by(voucher_type="delivery_note", voucher_id=delivery.id)
            )
            .scalars()
            .all()
        )
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=item_code, warehouse=warehouse_code)
        ).scalar_one()
        assert invoice.delivery_note_id == delivery.id
        assert len(movimientos) == 1 and movimientos[0].qty_change == Decimal("-1")
        assert len(capas) == 1 and capas[0].qty == Decimal("-1")
        assert stock.actual_qty == Decimal("0")
        assert _contar_gl(app, invoice_id) == gl_inicial
        cxc_final = database.session.execute(select(ARAPOpenItem).filter_by(document_id=invoice_id)).scalars().all()
        assert [(row.id, row.unallocated_amount) for row in cxc_final] == [
            (row.id, row.unallocated_amount) for row in cxc_inicial
        ]

    respuesta = cliente.post(RUTA_ENTREGA.format(invoice_id=invoice_id), follow_redirects=True)
    assert _tiene_mensaje(respuesta, "No hay saldo pendiente de entrega."), _mensajes(respuesta)
    with app.app_context():
        assert len(database.session.execute(select(DeliveryNote)).scalars().all()) == 1
        assert (
            len(database.session.execute(select(StockLedgerEntry).filter_by(voucher_type="delivery_note")).scalars().all())
            == 1
        )
        assert _contar_gl(app, invoice_id) == gl_inicial
