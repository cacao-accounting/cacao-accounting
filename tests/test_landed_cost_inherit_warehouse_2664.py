# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2664: el costo de importación hereda la bodega y resuelve su cuenta de inventario."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

from cacao_accounting.compras.services import _save_import_landed_cost_items
from cacao_accounting.database import (
    Accounts,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.warehouse_accounting import inventory_account_id_for_document_line


def test_grid_publica_bodega_oculta_de_linea_2664():
    """El grid serializa la bodega de la línea aunque la columna no esté visible."""
    template = Path(__file__).parents[1] / "cacao_accounting/templates/transaction_form_macros.html"
    content = template.read_text(encoding="utf-8")
    assert "!visibleColumns.some((column) => column.field === 'warehouse')" in content
    assert ":name=\"'warehouse_' + index\" :value=\"line.warehouse || ''\"" in content


def test_linea_landed_cost_hereda_bodega_default_del_item_y_resuelve_inventario(entorno_contable_aislado):
    """Sin bodega en el formulario se conserva el default del artículo."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:6].upper()
    with app.app_context():
        warehouse = Warehouse(code=f"W{suffix}", name="Bodega landed cost", company="cacao", is_active=True)
        inventory = Accounts(
            entity="cacao",
            code=f"INV{suffix}",
            name="Inventario landed cost",
            classification="asset",
            account_type="stock",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add_all([warehouse, inventory])
        database.session.flush()
        item = Item(
            code=f"ITEM{suffix}",
            name="Artículo landed cost",
            item_type="goods",
            is_stock_item=True,
            is_purchase_item=True,
            default_uom="UND",
            default_warehouse_id=warehouse.code,
        )
        database.session.add(item)
        database.session.flush()
        database.session.add(
            WarehouseCompanyAccount(
                company="cacao",
                warehouse_code=warehouse.code,
                inventory_account_id=inventory.id,
                is_active=True,
            )
        )
        invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_type="purchase_invoice",
            supplier_name="Proveedor landed cost",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
            docstatus=1,
        )
        database.session.add(invoice)
        database.session.flush()
        invoice_item = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item.code,
            item_name=item.name,
            qty=2,
            qty_in_base_uom=2,
            uom="UND",
            rate=10,
            amount=20,
        )
        database.session.add(invoice_item)
        database.session.flush()
        document = ImportLandedCost(
            company="cacao",
            posting_date=date(2026, 5, 15),
            document_date=date(2026, 5, 15),
            document_type="import_landed_cost",
            allocation_method="by_value",
            purchase_invoice_id=invoice.id,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=1,
        )
        database.session.add(document)
        database.session.commit()
        document_id = document.id

        with app.test_request_context(
            method="POST",
            data={
                "item_item_code_0": item.code,
                "item_qty_0": "2",
                "item_uom_0": "UND",
                "item_rate_0": "10",
                "item_source_type_0": "purchase_invoice",
                "item_source_id_0": invoice.id,
                "item_source_item_id_0": invoice_item.id,
            },
        ):
            _save_import_landed_cost_items(document)
            database.session.commit()

        line = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=document_id)
        ).scalar_one()
        persisted = database.session.get(ImportLandedCost, document_id)
        assert line.warehouse == warehouse.code
        assert persisted is not None
        assert inventory_account_id_for_document_line(persisted, line, "cacao") == inventory.id
