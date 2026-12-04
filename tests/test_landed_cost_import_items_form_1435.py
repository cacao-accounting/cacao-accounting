# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1435: el formulario compartido persiste líneas de Landed Cost."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostItem,
    Item,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    User,
    Warehouse,
    database,
)


def _seed_source_invoice(app) -> dict[str, str]:
    """Create an approved source invoice with an available stock item line."""
    suffix = uuid4().hex[:8].upper()
    item_code = f"LC-{suffix}"
    posting_date = date(2026, 5, 20)

    with app.app_context():
        item = Item(
            code=item_code,
            name="Artículo importado",
            item_type="goods",
            is_active=True,
            is_purchase_item=True,
            is_stock_item=True,
            default_uom="UND",
        )
        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"PI-1435-{suffix}",
            posting_date=posting_date,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add_all([item, invoice])
        database.session.flush()
        source_line = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=item_code,
            item_name=item.name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("200"),
        )
        database.session.add(source_line)
        database.session.commit()
        return {
            "item_code": item_code,
            "invoice_id": str(invoice.id),
            "source_line_id": str(source_line.id),
            "admin_id": str(database.session.execute(database.select(User).filter_by(user="admin")).scalar_one().id),
            "warehouse_code": database.session.execute(database.select(Warehouse).filter_by(company="cacao"))
            .scalar_one()
            .code,
            "posting_date": posting_date.isoformat(),
        }


def test_alta_http_persiste_linea_de_grilla_compartida_1435(entorno_contable_aislado):
    """El POST crea la línea y relación documental desde las claves compartidas de la grilla."""
    app = entorno_contable_aislado.app
    seed = _seed_source_invoice(app)

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = seed["admin_id"]
        session["_fresh"] = True

    response = client.post(
        "/buying/import-landed-cost/new",
        data={
            "company": "cacao",
            "posting_date": seed["posting_date"],
            "from_invoice": seed["invoice_id"],
            "allocation_method": "by_value",
            "item_code_0": seed["item_code"],
            "item_name_0": "Artículo importado",
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "10.00",
            "warehouse_0": seed["warehouse_code"],
        },
    )

    assert response.status_code == 302
    with app.app_context():
        landed_cost = database.session.execute(
            database.select(ImportLandedCost).filter_by(purchase_invoice_id=seed["invoice_id"])
        ).scalar_one()
        line = database.session.execute(
            database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost.id)
        ).scalar_one()
        relation = database.session.execute(
            database.select(DocumentRelation).filter_by(
                source_type="purchase_invoice",
                source_id=seed["invoice_id"],
                source_item_id=seed["source_line_id"],
                target_type="import_landed_cost",
                target_id=landed_cost.id,
                target_item_id=line.id,
                status="active",
            )
        ).scalar_one()

        assert line.item_code == seed["item_code"]
        assert (line.qty, line.uom, line.rate, line.amount, line.base_amount) == (
            Decimal("2"),
            "UND",
            Decimal("10"),
            Decimal("20"),
            Decimal("20"),
        )
        assert line.warehouse == seed["warehouse_code"]
        assert (relation.qty, relation.qty_in_base_uom) == (
            Decimal("2"),
            Decimal("2"),
        )
