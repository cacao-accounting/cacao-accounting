# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William JosÃ© Moreno Reyes

"""#2686: las facturas de cargos liquidan estimaciones al recibir mercancÃ­a."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.accounting_engine.document_builders import _landed_cost_purchase_invoice_account_lines
from cacao_accounting.compras.services import _validate_invoice_requires_supplier_link
from cacao_accounting.contabilidad.posting_service import post_purchase_receipt, submit_document
from cacao_accounting.document_identifiers import IdentifierConfigurationError
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    CompanyDefaultAccount,
    CompanyParty,
    Currency,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostItem,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    StockBin,
    StockLedgerBookEntry,
    StockLedgerEntry,
    StockEntry,
    StockEntryItem,
    StockValuationLayer,
    UOM,
    User,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)

FECHA = date(2026, 5, 20)


def _crear_flujo(
    env,
    *,
    con_recepcion: bool,
    consumo_landed_cost: Decimal = Decimal("0"),
    accounting_treatment: str = "capitalizable_inventory_cost",
) -> dict[str, str]:
    """Create a shipment with one estimate and an optionally partial receipt."""
    suffix = uuid4().hex[:7].upper()
    with env.app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        company_party = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier.id)
        ).scalar_one_or_none()
        if company_party is None:
            company_party = CompanyParty(company="cacao", party_id=supplier.id, is_active=True)
            database.session.add(company_party)
        company_party.allow_purchase_invoice_without_receipt = False
        company_party.allow_purchase_invoice_without_order = False
        charge_supplier = Party(
            code=f"FRT{suffix}",
            name=f"Proveedor de flete {suffix}",
            is_supplier=True,
            is_active=True,
        )
        database.session.add(charge_supplier)
        database.session.flush()
        database.session.add(
            CompanyParty(
                company="cacao",
                party_id=charge_supplier.id,
                is_active=True,
                allow_purchase_invoice_without_receipt=False,
                allow_purchase_invoice_without_order=False,
            )
        )

        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        pending = Accounts(
            entity="cacao",
            code=f"LCP{suffix}",
            name="Costos importaciÃ³n pendientes",
            classification="liability",
            account_type="bridge",
            active=True,
            enabled=True,
            group=False,
        )
        goods_bridge = Accounts(
            entity="cacao",
            code=f"GRN{suffix}",
            name="Mercadería recibida pendiente de factura",
            classification="liability",
            account_type="bridge",
            active=True,
            enabled=True,
            group=False,
        )
        expense = Accounts(
            entity="cacao",
            code=f"LCX{suffix}",
            name="Costo de venta",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        inventory = Accounts(
            entity="cacao",
            code=f"LCI{suffix}",
            name="Inventario de mercancÃ­as",
            classification="asset",
            account_type="stock",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add_all([pending, goods_bridge, expense, inventory])
        database.session.flush()
        defaults.landed_cost_pending_account_id = pending.id
        defaults.bridge_account_id = goods_bridge.id
        defaults.default_expense = expense.id

        unit = database.session.execute(select(UOM).filter_by(code="UND")).scalar_one()
        warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao")).scalars().first()
        assert warehouse is not None
        goods = database.session.execute(select(Item).filter_by(code="ART01")).scalar_one()
        service = Item(
            code=f"SVC{suffix}",
            name="Servicio de flete",
            item_type="service",
            is_stock_item=False,
            is_purchase_item=True,
            default_uom=unit.code,
            is_active=True,
        )
        database.session.add(service)

        order = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 10),
            docstatus=1,
            document_no=f"PO-LC-{suffix}",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        order_item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=goods.code,
            item_name=goods.name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=unit.code,
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(order_item)
        database.session.flush()

        landed = ImportLandedCost(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=order.id,
            posting_date=date(2026, 5, 12),
            document_date=date(2026, 5, 12),
            docstatus=1,
            allocation_method="by_value",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(landed)
        database.session.flush()
        landed_item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=goods.code,
            item_name=goods.name,
            qty=Decimal("10"),
            uom=unit.code,
            rate=Decimal("10"),
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            warehouse=warehouse.code,
        )
        charge = ImportLandedCostCharge(
            import_landed_cost_id=landed.id,
            concept="Flete marÃ­timo",
            charge_type="charge",
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            accounting_treatment=accounting_treatment,
            account_id=expense.id if accounting_treatment == "separate_tax_account" else None,
            supplier_id=charge_supplier.id,
            support_reference="BL-2686",
        )
        database.session.add_all([landed_item, charge])
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_item.id,
                target_type="import_landed_cost",
                target_id=landed.id,
                target_item_id=landed_item.id,
                company="cacao",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom=unit.code,
                rate=Decimal("10"),
                amount=Decimal("100"),
                relation_type="landed_cost",
                status="active",
            )
        )

        warehouse_mapping = database.session.execute(
            select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=warehouse.code)
        ).scalar_one_or_none()
        if warehouse_mapping is None:
            warehouse_mapping = WarehouseCompanyAccount(
                company="cacao",
                warehouse_code=warehouse.code,
                inventory_account_id=inventory.id,
                is_active=True,
            )
            database.session.add(warehouse_mapping)
        else:
            warehouse_mapping.inventory_account_id = inventory.id
            warehouse_mapping.is_active = True
        receipt_id = ""
        if con_recepcion:
            receipt = PurchaseReceipt(
                company="cacao",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                purchase_order_id=order.id,
                import_landed_cost_id=landed.id,
                posting_date=date(2026, 5, 15),
                docstatus=1,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                is_return=False,
            )
            database.session.add(receipt)
            database.session.flush()
            receipt_item = PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code=goods.code,
                item_name=goods.name,
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom=unit.code,
                rate=Decimal("10"),
                amount=Decimal("50"),
                warehouse=warehouse.code,
            )
            database.session.add(receipt_item)
            database.session.flush()
            database.session.add(
                StockBin(
                    company="cacao",
                    item_code=goods.code,
                    warehouse=warehouse.code,
                    actual_qty=Decimal("3") if consumo_landed_cost else Decimal("5"),
                    reserved_qty=Decimal("0"),
                    stock_value=(
                        Decimal("60")
                        if consumo_landed_cost
                        else Decimal("50") if accounting_treatment == "separate_tax_account" else Decimal("100")
                    ),
                    valuation_rate=Decimal("10") if accounting_treatment == "separate_tax_account" else Decimal("20"),
                )
            )
            landed_layer = StockValuationLayer(
                company="cacao",
                item_code=goods.code,
                warehouse=warehouse.code,
                qty=Decimal("0"),
                rate=Decimal("10"),
                stock_value_difference=Decimal("50"),
                remaining_qty=Decimal("5"),
                remaining_stock_value=Decimal("50"),
                voucher_type="purchase_receipt",
                voucher_id=receipt.id,
                posting_date=receipt.posting_date,
            )
            database.session.add(landed_layer)
            database.session.flush()
            database.session.add_all(
                [
                    DocumentRelation(
                        source_type="import_landed_cost",
                        source_id=landed.id,
                        source_item_id=landed_item.id,
                        target_type="purchase_receipt",
                        target_id=receipt.id,
                        target_item_id=receipt_item.id,
                        company="cacao",
                        qty=Decimal("5"),
                        qty_in_base_uom=Decimal("5"),
                        uom=unit.code,
                        rate=Decimal("10"),
                        amount=Decimal("50"),
                        relation_type="receipt",
                        status="active",
                    ),
                    LandedCostAllocation(
                        company="cacao",
                        document_type="purchase_receipt",
                        document_id=receipt.id,
                        document_line_id=receipt_item.id,
                        item_code=goods.code,
                        warehouse=warehouse.code,
                        posting_date=receipt.posting_date,
                        base_amount=Decimal("0") if accounting_treatment == "separate_tax_account" else Decimal("50"),
                        allocated_amount=Decimal("0") if accounting_treatment == "separate_tax_account" else Decimal("50"),
                        final_inventory_cost=(
                            Decimal("50") if accounting_treatment == "separate_tax_account" else Decimal("100")
                        ),
                        unit_inventory_cost=Decimal("10") if accounting_treatment == "separate_tax_account" else Decimal("20"),
                        allocation_detail_json=json.dumps(
                            [
                                {
                                    "source_rule_id": charge.id,
                                    "amount": "0" if accounting_treatment == "separate_tax_account" else "50",
                                    "concept": charge.concept,
                                }
                            ]
                        ),
                        stock_valuation_layer_id=landed_layer.id,
                    ),
                ]
            )
            if consumo_landed_cost:
                database.session.add(
                    StockValuationLayer(
                        company="cacao",
                        item_code=goods.code,
                        warehouse=warehouse.code,
                        qty=Decimal("-2"),
                        rate=Decimal("20"),
                        stock_value_difference=Decimal("-40"),
                        remaining_qty=Decimal("0"),
                        remaining_stock_value=Decimal("0"),
                        voucher_type="delivery_note",
                        voucher_id=f"DN-LC-{suffix}",
                        posting_date=date(2026, 5, 18),
                        consumed_layers=json.dumps(
                            [
                                {
                                    "layer_id": "",
                                    "qty": "2",
                                    "rate": "20",
                                    "landed_attributed": True,
                                    "landed_costs": {landed_layer.id: str(consumo_landed_cost)},
                                }
                            ]
                        ),
                    )
                )
            receipt_id = receipt.id
        invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=charge_supplier.id,
            supplier_name=charge_supplier.name,
            supplier_invoice_no=f"INV-LC-{suffix}",
            import_landed_cost_id=landed.id,
            document_type="purchase_invoice",
            posting_date=FECHA,
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(invoice)
        database.session.flush()
        invoice_item = PurchaseInvoiceItem(
            purchase_invoice_id=invoice.id,
            item_code=service.code,
            item_name=service.name,
            description=charge.concept,
            qty=Decimal("1"),
            uom=unit.code,
            rate=Decimal("120"),
            amount=Decimal("120"),
            base_rate=Decimal("120"),
            base_amount=Decimal("120"),
            import_landed_cost_charge_id=charge.id,
        )
        database.session.add(invoice_item)
        database.session.commit()
        return {
            "charge_id": str(charge.id),
            "invoice_id": str(invoice.id),
            "invoice_item_id": str(invoice_item.id),
            "landed_cost_id": str(landed.id),
            "pending_account_id": str(pending.id),
            "goods_bridge_account_id": str(goods_bridge.id),
            "inventory_account_id": str(warehouse_mapping.inventory_account_id),
            "expense_account_id": str(expense.id),
            "receipt_id": receipt_id,
            "warehouse_code": warehouse.code,
            "service_code": service.code,
        }


def _partial_receipt_for_landed_item(landed, landed_item, supplier, warehouse, posting_date, qty, amount):
    """Build one unposted receipt tied to the requested expediente line."""
    receipt = PurchaseReceipt(
        company=landed.company,
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        purchase_order_id=landed.purchase_order_id,
        import_landed_cost_id=landed.id,
        posting_date=posting_date,
        docstatus=0,
        transaction_currency=landed.transaction_currency,
        base_currency=landed.base_currency,
        exchange_rate=landed.exchange_rate,
        is_return=False,
    )
    database.session.add(receipt)
    database.session.flush()
    rate = amount / qty
    receipt_item = PurchaseReceiptItem(
        purchase_receipt_id=receipt.id,
        item_code=landed_item.item_code,
        item_name=landed_item.item_name,
        qty=qty,
        qty_in_base_uom=qty,
        uom=landed_item.uom,
        rate=rate,
        amount=amount,
        warehouse=warehouse.code,
    )
    database.session.add(receipt_item)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="import_landed_cost",
            source_id=landed.id,
            source_item_id=landed_item.id,
            target_type="purchase_receipt",
            target_id=receipt.id,
            target_item_id=receipt_item.id,
            company=landed.company,
            qty=qty,
            qty_in_base_uom=qty,
            uom=landed_item.uom,
            rate=rate,
            amount=amount,
            relation_type="receipt",
            status="active",
        )
    )
    database.session.flush()
    return receipt, receipt_item


def test_factura_del_cargo_sin_recepcion_queda_en_puente_sin_bloqueo_sintetico(entorno_contable_aislado):
    """A supplier's three-way policy accepts the explicit landed-cost source before receipt."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        assert invoice is not None and item is not None
        _validate_invoice_requires_supplier_link(invoice.id)
        lines = _landed_cost_purchase_invoice_account_lines(invoice, [item], "cacao")

    assert [(line.account_id, line.side, line.amount) for line in lines] == [
        (ids["pending_account_id"], "debit", Decimal("120"))
    ]


def test_factura_del_cargo_se_contabiliza_antes_de_recibir_sin_stock_parcial(entorno_contable_aislado):
    """An open period permits the actual supplier bill before receipt, with no stock effect."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert invoice is not None

        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()

        entries = database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all()
        stock_entries = database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=invoice.id)).scalars().all()
        by_ledger: dict[str, dict[str, Decimal]] = {}
        for entry in entries:
            amounts = by_ledger.setdefault(str(entry.ledger_id), {"debit": Decimal("0"), "credit": Decimal("0")})
            amounts["debit"] += Decimal(str(entry.debit or "0"))
            amounts["credit"] += Decimal(str(entry.credit or "0"))

        pending_debits = {
            str(entry.ledger_id): Decimal(str(entry.debit or "0"))
            for entry in entries
            if entry.account_id == ids["pending_account_id"] and Decimal(str(entry.debit or "0")) > 0
        }

    assert invoice.docstatus == 1
    assert by_ledger
    assert all(amounts["debit"] == amounts["credit"] for amounts in by_ledger.values())
    assert pending_debits and all(amount == Decimal("120.00") for amount in pending_debits.values())
    assert stock_entries == []


def test_cierre_prepara_snapshot_de_factura_real_sin_contabilizar_borrador(entorno_contable_aislado):
    """The closure records the supplier bill and recognized estimate before posting."""
    from cacao_accounting.compras.landed_cost_closure import prepare_charge_closure

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert invoice is not None
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()

        second = PurchaseInvoice(
            company=invoice.company,
            supplier_id=invoice.supplier_id,
            supplier_name=invoice.supplier_name,
            supplier_invoice_no=f"PARTIAL-{uuid4().hex[:8]}",
            import_landed_cost_id=invoice.import_landed_cost_id,
            document_type="purchase_invoice",
            posting_date=FECHA,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=0,
        )
        database.session.add(second)
        database.session.flush()
        second_item = PurchaseInvoiceItem(
            purchase_invoice_id=second.id,
            item_code=ids["service_code"],
            qty=Decimal("1"),
            uom="UND",
            rate=Decimal("30"),
            amount=Decimal("30"),
            base_rate=Decimal("30"),
            base_amount=Decimal("30"),
            import_landed_cost_charge_id=ids["charge_id"],
        )
        database.session.add(second_item)
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(second, actor.id):
            submit_document(second)
        database.session.commit()

        closure = prepare_charge_closure(ids["charge_id"], FECHA)
        retried_closure = prepare_charge_closure(ids["charge_id"], FECHA)
        assert retried_closure.id == closure.id
        assert closure.docstatus == 0
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.invoiced_base_amount == Decimal("150")
        assert closure.adjustment_base_amount == Decimal("50")
        snapshot = json.loads(closure.invoice_lines_snapshot)
        assert len(snapshot) == 2
        by_invoice_id = {row["invoice_id"]: row for row in snapshot}
        assert by_invoice_id[ids["invoice_id"]]["invoice_item_id"] == ids["invoice_item_id"]
        assert by_invoice_id[ids["invoice_id"]]["currency"] == "NIO"
        assert Decimal(by_invoice_id[ids["invoice_id"]]["base_amount"]) == Decimal("120")
        assert Decimal(by_invoice_id[str(second.id)]["base_amount"]) == Decimal("30")
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=closure.id)).scalars().all() == []


def test_recepciones_parciales_prorratean_600_400_y_dejan_48_pendientes(entorno_contable_aislado):
    """A C$120 freight allocation follows C$600/C$400 item values across receipts."""
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        assert landed is not None
        original_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=ids["landed_cost_id"])
        ).scalar_one()
        original_relation = database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed.id,
                DocumentRelation.target_item_id == original_item.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one()
        order_item = database.session.get(PurchaseOrderItem, original_relation.source_item_id)
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        assert landed is not None and order_item is not None and charge is not None and supplier is not None and warehouse

        order_item.rate = order_item.base_rate = Decimal("60")
        order_item.amount = order_item.base_amount = Decimal("600")
        original_item.rate = Decimal("60")
        original_item.amount = original_item.base_amount = Decimal("600")
        original_relation.rate = Decimal("60")
        original_relation.amount = Decimal("600")
        charge.amount = charge.base_amount = Decimal("120")

        second_order_item = PurchaseOrderItem(
            purchase_order_id=landed.purchase_order_id,
            item_code=original_item.item_code,
            item_name=original_item.item_name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=original_item.uom,
            rate=Decimal("40"),
            amount=Decimal("400"),
            base_rate=Decimal("40"),
            base_amount=Decimal("400"),
        )
        second_landed_item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=original_item.item_code,
            item_name=original_item.item_name,
            qty=Decimal("10"),
            uom=original_item.uom,
            rate=Decimal("40"),
            amount=Decimal("400"),
            base_rate=Decimal("40"),
            base_amount=Decimal("400"),
            warehouse=original_item.warehouse,
        )
        database.session.add_all([second_order_item, second_landed_item])
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=second_order_item.id,
                target_type="import_landed_cost",
                target_id=landed.id,
                target_item_id=second_landed_item.id,
                company="cacao",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom=original_item.uom,
                rate=Decimal("40"),
                amount=Decimal("400"),
                relation_type="landed_cost",
                status="active",
            )
        )

        first_receipt, first_item = _partial_receipt_for_landed_item(
            landed, original_item, supplier, warehouse, date(2026, 5, 15), Decimal("10"), Decimal("600")
        )
        first_allocations, first_total = _receipt_landed_cost_costs(first_receipt, [first_item])
        first_receipt.docstatus = 1

        second_receipt, second_item = _partial_receipt_for_landed_item(
            landed, second_landed_item, supplier, warehouse, date(2026, 5, 16), Decimal("10"), Decimal("400")
        )
        second_allocations, second_total = _receipt_landed_cost_costs(second_receipt, [second_item])

    assert first_total == Decimal("72.00")
    assert second_total == Decimal("48.00")
    assert first_total + second_total == Decimal("120.00")
    assert sum(Decimal(str(row["amount"])) for row in first_allocations) == Decimal("72.00")
    assert sum(Decimal(str(row["amount"])) for row in second_allocations) == Decimal("48.00")


def test_factura_de_cargo_sin_tasa_no_deja_factura_ni_asiento(entorno_contable_aislado):
    """A missing functional conversion rate rejects the charge bill atomically."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        original_charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        assert landed is not None and original_charge is not None
        extra_charge = ImportLandedCostCharge(
            import_landed_cost_id=landed.id,
            concept="Flete facturado en USD",
            charge_type="charge",
            amount=Decimal("10"),
            base_amount=Decimal("10"),
            accounting_treatment="capitalizable_inventory_cost",
            supplier_id=original_charge.supplier_id,
            support_reference="USD-2686",
        )
        database.session.add(extra_charge)
        missing_rate_currency = Currency(code="XTS", name="Test Currency", decimals=2, active=True, default=False)
        database.session.add(missing_rate_currency)
        charge_id = str(extra_charge.id)
        supplier_id = str(original_charge.supplier_id)
        invoice_ids_before = set(
            database.session.execute(select(PurchaseInvoice.id).filter_by(import_landed_cost_id=landed.id)).scalars()
        )
        database.session.commit()

        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin.id)
            session["_auth_version"] = admin.auth_version
            session["_fresh"] = True

    invoice_reference = f"USD-LC-{uuid4().hex[:8]}"
    response = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
        data={
            "supplier_id": supplier_id,
            "supplier_invoice_no": invoice_reference,
            "posting_date": FECHA.isoformat(),
            "transaction_currency": "XTS",
            "include_charge": charge_id,
            f"item_code_{charge_id}": ids["service_code"],
            f"amount_{charge_id}": "10",
        },
    )

    assert response.status_code == 200
    with env.app.app_context():
        invoice_ids_after = set(
            database.session.execute(
                select(PurchaseInvoice.id).filter_by(import_landed_cost_id=ids["landed_cost_id"])
            ).scalars()
        )
        assert invoice_ids_after == invoice_ids_before
        assert (
            database.session.execute(
                select(PurchaseInvoice).filter_by(supplier_invoice_no=invoice_reference)
            ).scalar_one_or_none()
            is None
        )


def test_recepcion_contabiliza_costo_real_y_deja_en_puente_la_parte_futura(entorno_contable_aislado):
    """A receipt capitalizes the billed share only for quantities physically received."""
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        order = database.session.get(PurchaseOrder, landed.purchase_order_id if landed else None)
        assert invoice is not None and landed is not None and order is not None
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=ids["landed_cost_id"])
        ).scalar_one()
        order_item = database.session.execute(select(PurchaseOrderItem).filter_by(purchase_order_id=order.id)).scalar_one()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()
        assert (
            database.session.execute(select(StockLedgerEntry).filter_by(company="cacao", item_code="ART01")).scalars().all()
            == []
        )

        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=landed.supplier_id,
            supplier_name=landed.supplier_name,
            purchase_order_id=order.id,
            import_landed_cost_id=landed.id,
            posting_date=date(2026, 5, 25),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("50"),
            base_total=Decimal("50"),
            grand_total=Decimal("50"),
        )
        database.session.add(receipt)
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code="ART01",
            item_name="Artículo comercial",
            qty=Decimal("5"),
            qty_in_base_uom=Decimal("5"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("50"),
            base_amount=Decimal("50"),
            warehouse=ids["warehouse_code"],
        )
        database.session.add(receipt_item)
        database.session.flush()
        relation_values = {
            "company": "cacao",
            "qty": Decimal("5"),
            "qty_in_base_uom": Decimal("5"),
            "uom": "UND",
            "rate": Decimal("10"),
            "amount": Decimal("50"),
            "relation_type": "receipt",
            "status": "active",
        }
        database.session.add_all(
            [
                DocumentRelation(
                    source_type="import_landed_cost",
                    source_id=landed.id,
                    source_item_id=landed_item.id,
                    target_type="purchase_receipt",
                    target_id=receipt.id,
                    target_item_id=receipt_item.id,
                    **relation_values,
                ),
                DocumentRelation(
                    source_type="purchase_order",
                    source_id=order.id,
                    source_item_id=order_item.id,
                    target_type="purchase_receipt",
                    target_id=receipt.id,
                    target_item_id=receipt_item.id,
                    **relation_values,
                ),
            ]
        )
        database.session.commit()
        preallocated, preallocated_total = _receipt_landed_cost_costs(receipt, [receipt_item])
        assert preallocated_total == Decimal("60.00")
        assert sum((Decimal(str(row["amount"])) for row in preallocated), Decimal("0")) == Decimal("60.00")
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            post_purchase_receipt(receipt)
        database.session.commit()

        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse=ids["warehouse_code"])
        ).scalar_one()
        receipt_lines = (
            database.session.execute(select(GLEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id))
            .scalars()
            .all()
        )
        invoice_lines = (
            database.session.execute(select(GLEntry).filter_by(voucher_type="purchase_invoice", voucher_id=invoice.id))
            .scalars()
            .all()
        )
        receipt_allocations = (
            database.session.execute(
                select(LandedCostAllocation).filter_by(document_type="purchase_receipt", document_id=receipt.id)
            )
            .scalars()
            .all()
        )

    assert bin_row.actual_qty == Decimal("5")
    assert bin_row.stock_value == Decimal("110.00")
    assert len(receipt_allocations) == 1
    assert receipt_allocations[0].allocated_amount == Decimal("60.00")
    assert receipt_allocations[0].final_inventory_cost == Decimal("110.00")
    receipt_by_book = {}
    for line in receipt_lines:
        totals = receipt_by_book.setdefault(
            line.ledger_id, {"inventory": Decimal("0"), "pending": Decimal("0"), "goods": Decimal("0")}
        )
        if line.account_id == ids["inventory_account_id"]:
            totals["inventory"] += line.debit
        elif line.account_id == ids["pending_account_id"]:
            totals["pending"] += line.credit
        elif line.account_id == ids["goods_bridge_account_id"]:
            totals["goods"] += line.credit
    invoice_by_book = {}
    for line in invoice_lines:
        if line.account_id == ids["pending_account_id"]:
            invoice_by_book[line.ledger_id] = invoice_by_book.get(line.ledger_id, Decimal("0")) + line.debit
    assert receipt_by_book
    assert all(
        amounts == {"inventory": Decimal("110.00"), "pending": Decimal("60.00"), "goods": Decimal("50.00")}
        for amounts in receipt_by_book.values()
    )
    assert invoice_by_book and all(amount == Decimal("120.00") for amount in invoice_by_book.values())


def test_impuesto_recuperable_separado_no_se_capitaliza_en_recepcion_ni_en_puente(entorno_contable_aislado):
    """A separately-accounted recoverable tax stays out of stock value and clearing."""
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True, accounting_treatment="separate_tax_account")
    with env.app.app_context():
        receipt = database.session.get(PurchaseReceipt, ids["receipt_id"])
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        assert receipt is not None and invoice is not None and item is not None
        receipt_item = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)
        ).scalar_one()
        allocations, capitalized_total = _receipt_landed_cost_costs(receipt, [receipt_item])
        lines = _landed_cost_purchase_invoice_account_lines(invoice, [item], "cacao")
        bin_row = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse=ids["warehouse_code"])
        ).scalar_one()

    assert allocations == []
    assert capitalized_total == Decimal("0")
    assert [(line.account_id, line.side, line.amount) for line in lines] == [
        (ids["expense_account_id"], "debit", Decimal("120"))
    ]
    assert bin_row.stock_value == Decimal("50")


def test_cargo_nuevo_exige_clasificar_si_capitaliza_inventario(entorno_contable_aislado):
    """An unclassified charge cannot silently increase the received stock value."""
    from cacao_accounting.compras.services import _save_import_landed_cost_charge

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed_cost = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        assert landed_cost is not None and charge is not None

        with pytest.raises(ValueError, match="Seleccione el tratamiento contable"):
            _save_import_landed_cost_charge(
                landed_cost,
                {
                    "concept": "Cargo de demora no clasificado",
                    "amount": "25",
                    "charge_type": "charge",
                    "supplier_id": str(charge.supplier_id),
                    "support_reference": "DEM-2686",
                },
            )

        saved_charges = (
            database.session.execute(select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_cost.id))
            .scalars()
            .all()
        )

    assert len(saved_charges) == 1


def test_cargo_sin_clasificar_no_se_trata_como_inventario(entorno_contable_aislado):
    """A legacy unclassified charge cannot be silently capitalized during posting."""
    from cacao_accounting.accounting_engine.document_builders import (
        CalculationContextBuilderError,
        _landed_cost_charge_is_capitalizable,
    )

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        assert charge is not None
        charge.accounting_treatment = ""
        with pytest.raises(CalculationContextBuilderError, match="tratamiento contable"):
            _landed_cost_charge_is_capitalizable(charge)


def test_expediente_no_confirma_un_cargo_sin_clasificar(entorno_contable_aislado):
    """Approving an order shipment with an unclassified charge leaves no evidence."""
    from cacao_accounting.contabilidad.posting_service import PostingError

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert landed is not None and charge is not None
        landed.docstatus = 0
        charge.accounting_treatment = ""
        database.session.commit()

        with audit_actor(actor.id, actor.name), approved_execution(landed, actor.id):
            with pytest.raises(PostingError, match="tratamiento contable"):
                submit_document(landed)
        database.session.rollback()
        assert database.session.get(ImportLandedCost, ids["landed_cost_id"]).docstatus == 0
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=landed.id)).scalars().all() == []


@pytest.mark.parametrize(
    ("transferred_qty", "mixed_stock"),
    [(Decimal("0"), False), (Decimal("3"), False), (Decimal("6"), False), (Decimal("0"), True)],
)
@pytest.mark.parametrize("closed_period", [False, True])
def test_ajuste_real_reparte_costo_entre_stock_y_venta(entorno_contable_aislado, transferred_qty, mixed_stock, closed_period):
    """Receipt, delivery and supplier invoice retain their real valuation evidence."""
    from cacao_accounting.contabilidad.posting_service import cancel_document, post_delivery_note, post_stock_entry

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        invoice_item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        order_item = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert invoice is not None and invoice_item is not None and supplier is not None

        receipt, receipt_item = _partial_receipt_for_landed_item(
            landed, landed_item, supplier, warehouse, date(2026, 5, 15), Decimal("10"), Decimal("100")
        )
        receipt.docstatus = 1
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=order_item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
                relation_type="receipt",
                status="active",
            )
        )
        with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
            post_purchase_receipt(receipt)
        database.session.commit()

        if mixed_stock:
            entry = StockEntry(
                company="cacao",
                posting_date=date(2026, 5, 16),
                docstatus=1,
                purpose="material_receipt",
                to_warehouse=warehouse.code,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                adjustment_account_id=ids["expense_account_id"],
            )
            database.session.add(entry)
            database.session.flush()
            database.session.add(
                StockEntryItem(
                    stock_entry_id=entry.id,
                    item_code=landed_item.item_code,
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                    uom="UND",
                    target_warehouse=warehouse.code,
                    basic_rate=Decimal("10"),
                    amount=Decimal("100"),
                )
            )
            database.session.flush()
            with audit_actor(actor.id, actor.name), approved_execution(entry, actor.id):
                post_stock_entry(entry)
            database.session.commit()

        delivery = DeliveryNote(
            company="cacao",
            posting_date=date(2026, 5, 18),
            docstatus=1,
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(delivery)
        database.session.flush()
        database.session.add(
            DeliveryNoteItem(
                delivery_note_id=delivery.id,
                item_code=landed_item.item_code,
                item_name=landed_item.item_name,
                qty=Decimal("4"),
                qty_in_base_uom=Decimal("4"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("40"),
                warehouse=warehouse.code,
            )
        )
        database.session.flush()
        with audit_actor(actor.id, actor.name), approved_execution(delivery, actor.id):
            post_delivery_note(delivery)
        database.session.commit()
        stock_warehouse = warehouse.code
        if transferred_qty:
            target = Warehouse(code=f"TR{uuid4().hex[:6]}", name="Bodega destino", company="cacao", is_active=True)
            database.session.add(target)
            database.session.flush()
            database.session.add(
                WarehouseCompanyAccount(
                    company="cacao",
                    warehouse_code=target.code,
                    inventory_account_id=ids["inventory_account_id"],
                    is_active=True,
                )
            )
            transfer = StockEntry(
                company="cacao",
                posting_date=date(2026, 5, 19),
                docstatus=1,
                purpose="material_transfer",
                from_warehouse=warehouse.code,
                to_warehouse=target.code,
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
            )
            database.session.add(transfer)
            database.session.flush()
            database.session.add(
                StockEntryItem(
                    stock_entry_id=transfer.id,
                    item_code=landed_item.item_code,
                    qty=transferred_qty,
                    qty_in_base_uom=transferred_qty,
                    uom="UND",
                    source_warehouse=warehouse.code,
                    target_warehouse=target.code,
                )
            )
            database.session.flush()
            with audit_actor(actor.id, actor.name), approved_execution(transfer, actor.id):
                post_stock_entry(transfer)
            database.session.commit()
            stock_warehouse = target.code
        invoice_item.amount = invoice_item.rate = invoice_item.base_amount = invoice_item.base_rate = Decimal("150")
        if closed_period:
            period = database.session.get(AccountingPeriod, "P2026-05")
            assert period is not None
            period.is_closed = True
            database.session.commit()
            with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
                with pytest.raises(IdentifierConfigurationError, match="periodo contable cerrado"):
                    submit_document(invoice)
            database.session.rollback()
            assert database.session.get(PurchaseInvoice, ids["invoice_id"]).docstatus == 0
            assert database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []
            assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []
            stock = database.session.execute(
                select(StockBin).filter_by(company="cacao", item_code=landed_item.item_code, warehouse=stock_warehouse)
            ).scalar_one()
            expected_before = Decimal("240") if mixed_stock else (transferred_qty or Decimal("6")) * Decimal("20")
            assert stock.stock_value == expected_before
            return
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()

        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=landed_item.item_code, warehouse=stock_warehouse)
        ).scalar_one()
        entries = database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all()
        by_book: dict[str, dict[str, Decimal]] = {}
        for entry in entries:
            totals = by_book.setdefault(str(entry.ledger_id), {"inventory": Decimal("0"), "expense": Decimal("0")})
            if entry.account_id == ids["inventory_account_id"]:
                totals["inventory"] += Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))
            if entry.account_id == ids["expense_account_id"]:
                totals["expense"] += Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))

        expected_qty = Decimal("16") if mixed_stock else transferred_qty or Decimal("6")
        assert stock.actual_qty == expected_qty
        assert stock.stock_value == (Decimal("280") if mixed_stock else expected_qty * Decimal("25"))
        if transferred_qty and transferred_qty < 6:
            original = database.session.execute(
                select(StockBin).filter_by(company="cacao", item_code=landed_item.item_code, warehouse=warehouse.code)
            ).scalar_one()
            assert original.actual_qty == Decimal("6") - transferred_qty
            assert original.stock_value == (Decimal("6") - transferred_qty) * Decimal("25")
        expected_gl = (
            {"inventory": Decimal("40"), "expense": Decimal("10")}
            if mixed_stock
            else {"inventory": Decimal("30"), "expense": Decimal("20")}
        )
        assert by_book and all(row == expected_gl for row in by_book.values())

        original_entries = {str(entry.id): (entry.debit, entry.credit) for entry in entries}
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            cancel_document(invoice, reason="Reversión del cargo", actor_user_id=actor.id, cancellation_date=FECHA)
        database.session.commit()
        assert invoice.docstatus == 2
        assert stock.stock_value == (Decimal("240") if mixed_stock else expected_qty * Decimal("20"))
        if transferred_qty and transferred_qty < 6:
            assert original.stock_value == (Decimal("6") - transferred_qty) * Decimal("20")
        for entry_id, values in original_entries.items():
            retained = database.session.get(GLEntry, entry_id)
            assert retained is not None and (retained.debit, retained.credit) == values


def test_factura_final_ajusta_existencia_vendida_y_deja_resto_en_puente(entorno_contable_aislado):
    """A partial receipt settles its actual share; the unreceived share remains pending."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True, consumo_landed_cost=Decimal("20"))
    with env.app.app_context():
        from cacao_accounting.contabilidad.posting_service import (
            _cancel_import_landed_cost_invoice_adjustments,
            _persist_import_landed_cost_invoice_adjustments,
        )

        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        assert invoice is not None and item is not None
        lines = _landed_cost_purchase_invoice_account_lines(invoice, [item], "cacao")
        debit_by_account = {
            account: sum((line.amount for line in lines if line.account_id == account and line.side == "debit"), Decimal("0"))
            for account in {line.account_id for line in lines}
            if any(line.account_id == account and line.side == "debit" for line in lines)
        }
        credit_lines = [(line.account_id, line.amount) for line in lines if line.side == "credit" and line.amount]
        stock_adjustments = getattr(invoice, "_landed_cost_stock_adjustments")
        _persist_import_landed_cost_invoice_adjustments(invoice)
        database.session.flush()
        bin_row = database.session.execute(
            select(StockBin).filter_by(
                company="cacao",
                item_code="ART01",
                warehouse=ids["warehouse_code"],
            )
        ).scalar_one()
        value_after_adjustment = Decimal(str(bin_row.stock_value))
        movements = (
            database.session.execute(
                select(StockLedgerEntry).filter_by(
                    company="cacao",
                    voucher_type="purchase_invoice_landed_cost_adjustment",
                    voucher_id=invoice.id,
                )
            )
            .scalars()
            .all()
        )
        cancellation_entries = _cancel_import_landed_cost_invoice_adjustments(invoice, "cacao", date(2026, 5, 25))
        database.session.flush()
        restored_bin = database.session.execute(
            select(StockBin).filter_by(
                company="cacao",
                item_code="ART01",
                warehouse=ids["warehouse_code"],
            )
        ).scalar_one()

    assert debit_by_account == {
        ids["pending_account_id"]: Decimal("120"),
        ids["inventory_account_id"]: Decimal("6"),
        ids["expense_account_id"]: Decimal("4"),
    }
    assert credit_lines == [(ids["pending_account_id"], Decimal("10.00"))]
    assert stock_adjustments == [
        {
            "receipt_item_id": stock_adjustments[0]["receipt_item_id"],
            "item_code": "ART01",
            "warehouse": ids["warehouse_code"],
            "amount": "6.00",
            "charge_id": ids["charge_id"],
            "concept": "Flete marÃ­timo",
        }
    ]
    assert value_after_adjustment == Decimal("66.00")
    assert sum((movement.stock_value_difference for movement in movements), Decimal("0")) == Decimal("6.00")
    assert cancellation_entries == []
    assert restored_bin.stock_value == Decimal("60.00")


def test_anular_factura_reclasifica_el_costo_consumido_despues_de_la_facturacion(entorno_contable_aislado):
    """Cancellation removes remaining stock value and reverses later COGS attribution."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True, consumo_landed_cost=Decimal("20"))
    with env.app.app_context():
        from cacao_accounting.contabilidad.posting_service import (
            LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
            _cancel_import_landed_cost_invoice_adjustments,
            _persist_import_landed_cost_invoice_adjustments,
        )

        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        item = database.session.get(PurchaseInvoiceItem, ids["invoice_item_id"])
        assert invoice is not None and item is not None
        _landed_cost_purchase_invoice_account_lines(invoice, [item], "cacao")
        _persist_import_landed_cost_invoice_adjustments(invoice)
        allocation = database.session.execute(
            select(LandedCostAllocation).filter_by(
                document_type=LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                document_id=invoice.id,
            )
        ).scalar_one()
        layer_id = allocation.stock_valuation_layer_id
        bin_row = database.session.execute(
            select(StockBin).filter_by(
                company="cacao",
                item_code="ART01",
                warehouse=ids["warehouse_code"],
            )
        ).scalar_one()
        bin_row.actual_qty = Decimal("2")
        bin_row.stock_value = Decimal("46")
        bin_row.valuation_rate = Decimal("23")
        stock_out = StockLedgerEntry(
            posting_date=date(2026, 5, 22),
            item_code="ART01",
            warehouse=ids["warehouse_code"],
            company="cacao",
            qty_change=Decimal("-1"),
            qty_after_transaction=Decimal("2"),
            valuation_rate=Decimal("20"),
            stock_value_difference=Decimal("-20"),
            stock_value=Decimal("46"),
            voucher_type="delivery_note",
            voucher_id="DN-LC-FUTURE",
        )
        database.session.add(stock_out)
        database.session.flush()
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code="ART01",
                warehouse=ids["warehouse_code"],
                qty=Decimal("-1"),
                rate=Decimal("20"),
                stock_value_difference=Decimal("-20"),
                remaining_qty=Decimal("0"),
                remaining_stock_value=Decimal("0"),
                voucher_type="delivery_note",
                voucher_id="DN-LC-FUTURE",
                posting_date=date(2026, 5, 22),
                consumed_layers=json.dumps(
                    [
                        {
                            "layer_id": "",
                            "qty": "1",
                            "rate": "20",
                            "landed_attributed": True,
                            "landed_costs": {layer_id: "2"},
                        }
                    ]
                ),
            )
        )
        inventory = database.session.get(Accounts, ids["inventory_account_id"])
        expense = database.session.get(Accounts, ids["expense_account_id"])
        books = database.session.execute(select(Book).where(Book.entity == "cacao", Book.status == "activo")).scalars()
        for book in books:
            database.session.add(
                StockLedgerBookEntry(
                    stock_ledger_entry_id=stock_out.id,
                    ledger_id=book.id,
                    posting_date=stock_out.posting_date,
                    book_currency=book.currency,
                    book_amount=Decimal("-20"),
                    exchange_rate=Decimal("1"),
                )
            )
            database.session.add_all(
                [
                    GLEntry(
                        posting_date=stock_out.posting_date,
                        company="cacao",
                        ledger_id=book.id,
                        account_id=inventory.id,
                        account_code=inventory.code,
                        debit=Decimal("0"),
                        credit=Decimal("20"),
                        debit_in_account_currency=Decimal("0"),
                        credit_in_account_currency=Decimal("20"),
                        account_currency=book.currency,
                        company_currency=book.currency,
                        exchange_rate=Decimal("1"),
                        voucher_type="delivery_note",
                        voucher_id="DN-LC-FUTURE",
                        is_cancelled=False,
                    ),
                    GLEntry(
                        posting_date=stock_out.posting_date,
                        company="cacao",
                        ledger_id=book.id,
                        account_id=expense.id,
                        account_code=expense.code,
                        debit=Decimal("20"),
                        credit=Decimal("0"),
                        debit_in_account_currency=Decimal("20"),
                        credit_in_account_currency=Decimal("0"),
                        account_currency=book.currency,
                        company_currency=book.currency,
                        exchange_rate=Decimal("1"),
                        voucher_type="delivery_note",
                        voucher_id="DN-LC-FUTURE",
                        is_cancelled=False,
                    ),
                ]
            )
        database.session.flush()

        adjustment_entries = _cancel_import_landed_cost_invoice_adjustments(invoice, "cacao", date(2026, 5, 25))
        database.session.flush()
        restored_value = Decimal(str(bin_row.stock_value))

    assert restored_value == Decimal("42.00")
    assert len(adjustment_entries) == 4
    by_ledger = {}
    for entry in adjustment_entries:
        by_ledger.setdefault(entry.ledger_id, {"inventory_debit": Decimal("0"), "expense_credit": Decimal("0")})
        if entry.account_id == ids["inventory_account_id"]:
            by_ledger[entry.ledger_id]["inventory_debit"] += entry.debit
        if entry.account_id == ids["expense_account_id"]:
            by_ledger[entry.ledger_id]["expense_credit"] += entry.credit
    assert by_ledger
    assert all(
        values == {"inventory_debit": Decimal("2.00"), "expense_credit": Decimal("2.00")} for values in by_ledger.values()
    )


def test_pantalla_crea_factura_del_proveedor_del_cargo_sin_exigir_recepcion(entorno_contable_aislado):
    """A supported third-party charge gets a normal invoice before goods arrive."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        original_charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        assert original_charge is not None
        charge = ImportLandedCostCharge(
            import_landed_cost_id=ids["landed_cost_id"],
            concept="Seguro internacional",
            charge_type="charge",
            amount=Decimal("80"),
            base_amount=Decimal("80"),
            supplier_id=original_charge.supplier_id,
            support_reference="POL-2686",
        )
        database.session.add(charge)
        database.session.commit()
        charge_id = str(charge.id)
        supplier_id = str(original_charge.supplier_id)
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        auth_version = admin.auth_version
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = admin_id
            session["_auth_version"] = auth_version
            session["_fresh"] = True

    response = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
        data={
            "supplier_id": supplier_id,
            "supplier_invoice_no": "FRT-2686-01",
            "posting_date": FECHA.isoformat(),
            "transaction_currency": "NIO",
            "include_charge": charge_id,
            f"item_code_{charge_id}": ids["service_code"],
            f"amount_{charge_id}": "80",
        },
    )

    assert response.status_code == 302
    with env.app.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FRT-2686-01")).scalar_one()
        invoice_item = database.session.execute(
            select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice.id)
        ).scalar_one()
        _validate_invoice_requires_supplier_link(invoice.id)
        assert invoice.docstatus == 0
        assert invoice.company == "cacao"
        assert invoice.supplier_id == supplier_id
        assert invoice.import_landed_cost_id == ids["landed_cost_id"]
        assert invoice.total == Decimal("80.00")
        assert invoice_item.import_landed_cost_charge_id == charge_id
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []
        period = database.session.get(AccountingPeriod, "P2026-05")
        assert period is not None
        period.is_closed = True
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        database.session.commit()

        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            with pytest.raises(IdentifierConfigurationError, match="periodo contable cerrado"):
                submit_document(invoice)
        database.session.rollback()

        saved_invoice = database.session.get(PurchaseInvoice, invoice.id)
        assert saved_invoice is not None and saved_invoice.docstatus == 0
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []
        assert (
            database.session.execute(
                select(LandedCostAllocation).filter_by(
                    document_id=invoice.id, document_type="purchase_invoice_landed_cost_adjustment"
                )
            )
            .scalars()
            .all()
            == []
        )
