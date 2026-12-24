# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William JosÃ© Moreno Reyes

"""#2686: las facturas de cargos liquidan estimaciones al recibir mercancÃ­a."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask import g
from sqlalchemy import func, select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.accounting_engine.document_builders import (
    _landed_cost_purchase_invoice_account_lines,
    _landed_cost_receipt_rows,
)
from cacao_accounting.compras.services import _validate_invoice_requires_supplier_link
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.contabilidad.posting_service import (
    LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
    post_import_landed_cost,
    post_purchase_receipt,
    submit_document,
)
from cacao_accounting.document_identifiers import IdentifierConfigurationError
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.database import (
    ARAPLedgerEntry,
    AccountingPeriod,
    Accounts,
    AuditTrail,
    CacaoConfig,
    CompanyDefaultAccount,
    CompanyParty,
    Currency,
    DeliveryNote,
    DeliveryNoteItem,
    Entity,
    DocumentRelation,
    DocumentTaxSummary,
    GLEntry,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeTarget,
    ImportLandedCostChargeClosure,
    ImportLandedCostItem,
    Item,
    LandedCostAllocation,
    Modules,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Roles,
    RolesAccess,
    RolesUser,
    StockBin,
    StockLedgerEntry,
    StockEntry,
    StockEntryItem,
    StockValuationLayer,
    Tax,
    TaxTemplate,
    TaxTemplateItem,
    UOM,
    User,
    UserCompanyAccess,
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
            name="Gastos operativos",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        cogs = Accounts(
            entity="cacao",
            code=f"LCC{suffix}",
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
        database.session.add_all([pending, goods_bridge, expense, cogs, inventory])
        database.session.flush()
        defaults.landed_cost_pending_account_id = pending.id
        defaults.bridge_account_id = goods_bridge.id
        defaults.default_expense = expense.id
        defaults.default_cogs = cogs.id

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
            "cogs_account_id": str(cogs.id),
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
        assert closure.recognized_base_amount == Decimal("0")
        assert closure.invoiced_base_amount == Decimal("150")
        assert closure.adjustment_base_amount == Decimal("150")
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
    from cacao_accounting.contabilidad.posting_service import post_delivery_note, post_stock_entry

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

        from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        # #2748: cuando hubo traslado parcial el cargo debe quedar en la bodega
        # de la recepción; se captura el valor del destino antes del cierre para
        # comprobar que no se redistribuye.
        transfer_split = bool(transferred_qty and transferred_qty < 6)
        target_value_before = source_value_before = Decimal("0")
        if transfer_split:
            target_value_before = database.session.execute(
                select(StockBin.stock_value).filter_by(
                    company="cacao", item_code=landed_item.item_code, warehouse=stock_warehouse
                )
            ).scalar_one()
            source_value_before = database.session.execute(
                select(StockBin.stock_value).filter_by(
                    company="cacao", item_code=landed_item.item_code, warehouse=warehouse.code
                )
            ).scalar_one()
        post_charge_closure(closure)
        database.session.commit()

        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=landed_item.item_code, warehouse=stock_warehouse)
        ).scalar_one()
        entries = (
            database.session.execute(select(GLEntry).where(GLEntry.voucher_id.in_([invoice.id, closure.id]))).scalars().all()
        )
        by_book: dict[str, dict[str, Decimal]] = {}
        for entry in entries:
            totals = by_book.setdefault(str(entry.ledger_id), {"inventory": Decimal("0"), "expense": Decimal("0")})
            if entry.account_id == ids["inventory_account_id"]:
                totals["inventory"] += Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))
            if entry.account_id == ids["cogs_account_id"]:
                totals["expense"] += Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))

        expected_gl = (
            {"inventory": Decimal("40"), "expense": Decimal("10")}
            if mixed_stock
            else {"inventory": Decimal("30"), "expense": Decimal("20")}
        )
        expected_qty = Decimal("16") if mixed_stock else transferred_qty or Decimal("6")
        assert stock.actual_qty == expected_qty
        if mixed_stock:
            assert stock.stock_value == Decimal("280")
        elif transfer_split:
            assert stock.stock_value == target_value_before
        else:
            assert stock.stock_value == expected_qty * Decimal("25")
        if transfer_split:
            original = database.session.execute(
                select(StockBin).filter_by(company="cacao", item_code=landed_item.item_code, warehouse=warehouse.code)
            ).scalar_one()
            assert original.actual_qty == Decimal("6") - transferred_qty
            # La bodega de recepción absorbe todo el cargo de inventario del cierre.
            assert original.stock_value == source_value_before + expected_gl["inventory"]
        assert by_book and all(row == expected_gl for row in by_book.values())
        pending_entries = (
            database.session.execute(select(GLEntry).filter_by(account_id=ids["pending_account_id"])).scalars().all()
        )
        assert pending_entries
        for ledger_id in {entry.ledger_id for entry in pending_entries}:
            net = sum(
                (
                    Decimal(str(entry.debit or "0")) - Decimal(str(entry.credit or "0"))
                    for entry in pending_entries
                    if entry.ledger_id == ledger_id
                ),
                Decimal("0"),
            )
            assert net == Decimal("0")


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
        iva_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        tax = Tax(
            name="IVA 15 cargos",
            rate=Decimal("15"),
            tax_type="percentage",
            applies_to="purchase",
            account_id=iva_account.id,
            is_active=True,
        )
        database.session.add(tax)
        database.session.flush()
        template = TaxTemplate(
            name="IVA compras cargos",
            company="cacao",
            template_type="buying",
            currency="NIO",
            is_active=True,
        )
        database.session.add(template)
        database.session.flush()
        database.session.add(
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=tax.id,
                sequence=10,
                calculation_base="net_document",
                behavior="additive",
            )
        )
        supplier_settings = database.session.execute(
            select(CompanyParty).filter_by(company="cacao", party_id=supplier_id)
        ).scalar_one()
        supplier_settings.tax_template_id = template.id
        database.session.commit()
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
        # #2737: el cargo ya contiene su tratamiento fiscal; no se reaplica IVA.
        assert invoice.tax_template_id is None
        assert invoice.grand_total == Decimal("80.00")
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


def test_cierre_rechaza_expediente_con_recepcion_parcial(entorno_contable_aislado):
    """La facturación final no se cierra mientras falte mercancía por recibir."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True)
    with env.app.app_context():
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        invoice.docstatus = 1
        database.session.flush()
        closure = prepare_charge_closure(ids["charge_id"], FECHA)
        with pytest.raises(ValueError, match="totalidad de la mercancía"):
            post_charge_closure(closure)
        database.session.rollback()
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all() == []


def test_pantalla_permite_varias_facturas_parciales_del_mismo_cargo(entorno_contable_aislado):
    """El cargo admite facturas sucesivas hasta que su facturación se cierra."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id, auth_version = str(admin.id), admin.auth_version
        supplier_id = str(charge.supplier_id)
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = admin_id
            session["_auth_version"] = auth_version
            session["_fresh"] = True

    for number, amount in (("FRT-PART-1", "60"), ("FRT-PART-2", "40")):
        response = client.post(
            f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
            data={
                "supplier_id": supplier_id,
                "supplier_invoice_no": number,
                "posting_date": FECHA.isoformat(),
                "transaction_currency": "NIO",
                "include_charge": ids["charge_id"],
                f"item_code_{ids['charge_id']}": ids["service_code"],
                f"amount_{ids['charge_id']}": amount,
            },
        )
        assert response.status_code == 302

    with env.app.app_context():
        invoices = (
            database.session.execute(
                select(PurchaseInvoice).filter(PurchaseInvoice.supplier_invoice_no.in_(["FRT-PART-1", "FRT-PART-2"]))
            )
            .scalars()
            .all()
        )
        assert len(invoices) == 2
        items = (
            database.session.execute(
                select(PurchaseInvoiceItem).where(
                    PurchaseInvoiceItem.purchase_invoice_id.in_([invoice.id for invoice in invoices])
                )
            )
            .scalars()
            .all()
        )
        assert len(items) == 2
        assert {item.import_landed_cost_charge_id for item in items} == {ids["charge_id"]}
        assert sum(item.base_amount for item in items) == Decimal("100.00")
        landed_supplier_id = database.session.get(ImportLandedCost, ids["landed_cost_id"]).supplier_id

    response = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
        data={
            "supplier_id": landed_supplier_id,
            "supplier_invoice_no": "FRT-PART-3",
            "posting_date": FECHA.isoformat(),
            "transaction_currency": "NIO",
            "include_charge": ids["charge_id"],
            f"item_code_{ids['charge_id']}": ids["service_code"],
            f"amount_{ids['charge_id']}": "10",
        },
    )
    assert response.status_code == 200
    assert "solo puede incluir cargos vigentes del proveedor" in response.get_data(as_text=True)


def _flujo_cierre_contabilizado(
    env,
    *,
    invoice_amount: Decimal = Decimal("150"),
    invoice_currency: str = "NIO",
    invoice_exchange_rate: Decimal = Decimal("1"),
    sold_qty: Decimal = Decimal("0"),
    post_invoice: bool = True,
    post_invoice_before_receipt: bool = False,
) -> dict[str, str]:
    """Post a full receipt and its charge invoice to exercise closure reversal."""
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
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        if post_invoice_before_receipt:
            invoice.transaction_currency = invoice_currency
            invoice.exchange_rate = invoice_exchange_rate
            invoice_item.amount = invoice_item.rate = invoice_amount
            invoice_item.base_amount = invoice_item.base_rate = quantize_currency_amount(
                invoice_amount * invoice_exchange_rate, invoice.base_currency
            )
            if post_invoice:
                with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
                    submit_document(invoice)
                database.session.commit()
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
        if sold_qty:
            from cacao_accounting.contabilidad.posting_service import post_delivery_note

            customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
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
                    qty=sold_qty,
                    qty_in_base_uom=sold_qty,
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("10") * sold_qty,
                    warehouse=warehouse.code,
                )
            )
            database.session.flush()
            with audit_actor(actor.id, actor.name), approved_execution(delivery, actor.id):
                post_delivery_note(delivery)
            database.session.commit()
        invoice.transaction_currency = invoice_currency
        invoice.exchange_rate = invoice_exchange_rate
        invoice_item.amount = invoice_item.rate = invoice_amount
        invoice_item.base_amount = invoice_item.base_rate = quantize_currency_amount(
            invoice_amount * invoice_exchange_rate, invoice.base_currency
        )
        if post_invoice and not post_invoice_before_receipt:
            with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
                submit_document(invoice)
            database.session.commit()
        return {
            **ids,
            "actor_id": actor.id,
            "actor_name": actor.name,
            "item_code": landed_item.item_code,
        }


def _netted_by_book(account_id: str) -> dict[str, Decimal]:
    """Return the debit-minus-credit balance of one account per book."""
    totals: dict[str, Decimal] = {}
    for row in database.session.execute(select(GLEntry).filter_by(account_id=account_id)).scalars():
        totals[row.ledger_id] = totals.get(row.ledger_id, Decimal("0")) + (
            Decimal(str(row.debit or "0")) - Decimal(str(row.credit or "0"))
        )
    return totals


def _pending_net(account_id: str) -> Decimal:
    """Return the signed balance of one account across every book."""
    return database.session.execute(
        select(database.func.coalesce(database.func.sum(GLEntry.debit - GLEntry.credit), 0)).where(
            GLEntry.account_id == account_id
        )
    ).scalar_one()


def test_anular_cierre_revierte_asiento_y_stock(entorno_contable_aislado):
    """Cancelling a posted closure restores the pending balance and stock value."""
    from cacao_accounting.compras.landed_cost_closure import (
        cancel_charge_closure,
        post_charge_closure,
        prepare_charge_closure,
    )

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(closure)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        original_entries = {
            entry.id for entry in database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars()
        }
        bin_after = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        value_after = Decimal(str(bin_after.stock_value))

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                closure,
                reason="Error de facturación",
                cancellation_date=date(2026, 5, 25),
                actor_user_id=actor.id,
            )
        database.session.commit()

        assert closure.docstatus == 2
        pending_by_book: dict[str, Decimal] = {}
        for row in database.session.execute(select(GLEntry).filter_by(account_id=ids["pending_account_id"])).scalars():
            pending_by_book[row.ledger_id] = pending_by_book.get(row.ledger_id, Decimal("0")) + (
                Decimal(str(row.debit or "0")) - Decimal(str(row.credit or "0"))
            )
        assert set(pending_by_book.values()) == {Decimal("50")}
        restored_bin = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        reversals = database.session.execute(select(GLEntry).where(GLEntry.reversal_of.in_(original_entries))).scalars().all()

    assert value_after == Decimal("250")
    assert Decimal(str(restored_bin.stock_value)) == Decimal("200")
    assert reversals and all(entry.is_reversal for entry in reversals)


def test_cierre_con_periodo_cerrado_rechaza_sin_efectos(entorno_contable_aislado):
    """A closed period rejects the closure atomically and keeps its draft untouched."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        period = database.session.get(AccountingPeriod, "P2026-05")
        assert period is not None
        period.is_closed = True
        database.session.commit()
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        closure_id = closure.id

        with pytest.raises(IdentifierConfigurationError, match="periodo contable cerrado"):
            post_charge_closure(closure)
        database.session.rollback()

        assert database.session.get(ImportLandedCostChargeClosure, closure_id) is None
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure_id)).scalars().all() == []
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=closure_id)).scalars().all() == []
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        assert Decimal(str(stock.stock_value)) == Decimal("200")


def test_cierre_multimoneda_usa_el_importe_funcional_de_la_factura(entorno_contable_aislado):
    """The closure reconciles invoice base amounts, not the receipt exchange rate."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(
        env,
        invoice_amount=Decimal("5"),
        invoice_currency="USD",
        invoice_exchange_rate=Decimal("35"),
    )
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert closure.invoiced_base_amount == Decimal("175")
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.adjustment_base_amount == Decimal("75")
        post_charge_closure(closure)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")


def test_cierre_inicial_parte_del_costo_real_capitalizado_antes_de_la_factura(entorno_contable_aislado):
    """An invoice posted before receipt leaves no second adjustment after receipt capitalization."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(
        env,
        invoice_amount=Decimal("120"),
        post_invoice_before_receipt=True,
    )
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert closure.recognized_base_amount == Decimal("120")
        assert closure.invoiced_base_amount == Decimal("120")
        assert closure.adjustment_base_amount == Decimal("0")
        post_charge_closure(closure)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")


def test_cierre_preparado_antes_de_recepcion_se_invalida_al_capitalizar(entorno_contable_aislado):
    """A draft prepared before receipt cannot post against a changed capitalization baseline."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        order_item = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()

        stale = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert stale.recognized_base_amount == Decimal("0")
        assert stale.adjustment_base_amount == Decimal("120")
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

        with pytest.raises(ValueError, match="capitalizados"):
            post_charge_closure(stale)
        database.session.rollback()
        current = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert current.id != stale.id
        assert current.recognized_base_amount == Decimal("120")
        assert current.adjustment_base_amount == Decimal("0")


def test_prorrateo_de_recepcion_suma_facturas_parciales_del_mismo_cargo(entorno_contable_aislado):
    """All posted partial invoice lines contribute before receipt-currency conversion."""
    from cacao_accounting.accounting_engine.document_builders import _posted_landed_cost_charge_amounts

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        original = database.session.get(PurchaseInvoice, ids["invoice_id"])
        second = PurchaseInvoice(
            company=original.company,
            supplier_id=original.supplier_id,
            supplier_name=original.supplier_name,
            supplier_invoice_no="FRT-PARCIAL-2686",
            import_landed_cost_id=original.import_landed_cost_id,
            document_type="purchase_invoice",
            posting_date=date(2026, 5, 21),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(second)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=second.id,
                item_code=ids["service_code"],
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("50"),
                amount=Decimal("50"),
                base_rate=Decimal("50"),
                base_amount=Decimal("50"),
                import_landed_cost_charge_id=ids["charge_id"],
            )
        )
        receipt = database.session.execute(
            select(PurchaseReceipt).filter_by(import_landed_cost_id=ids["landed_cost_id"], docstatus=1)
        ).scalar_one()
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        receipt.transaction_currency = "USD"
        receipt.exchange_rate = Decimal("2")
        database.session.flush()
        assert _posted_landed_cost_charge_amounts(
            database.session.get(ImportLandedCost, ids["landed_cost_id"]), [charge], receipt
        ) == {ids["charge_id"]: Decimal("100")}
        database.session.rollback()


def test_cierre_rechaza_factura_de_otra_compania(entorno_contable_aislado):
    """A charge invoice from another company cannot enter the closure snapshot."""
    from cacao_accounting.compras.landed_cost_closure import prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        supplier = database.session.get(Party, charge.supplier_id)
        foreign_company = Entity(
            code="OTRA2686",
            name="Otra compañía",
            company_name="Otra compañía SA",
            tax_id="T-OTRA-2686",
            currency="NIO",
            enabled=True,
        )
        database.session.add(foreign_company)
        database.session.flush()
        foreign_invoice = PurchaseInvoice(
            company=foreign_company.code,
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            supplier_invoice_no="FRT-OTRA-2686",
            import_landed_cost_id=ids["landed_cost_id"],
            document_type="purchase_invoice",
            posting_date=FECHA,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(foreign_invoice)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=foreign_invoice.id,
                item_code=ids["service_code"],
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("10"),
                base_rate=Decimal("10"),
                base_amount=Decimal("10"),
                import_landed_cost_charge_id=charge.id,
            )
        )
        database.session.commit()

        with pytest.raises(ValueError, match="no coincide con la compañía"):
            prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))


def test_cierre_reintentado_no_duplica_evidencia(entorno_contable_aislado):
    """Preparing or posting the same closure twice keeps one document and one posting."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        retry = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert retry.id == closure.id
        post_charge_closure(closure)
        database.session.commit()
        gl_count = len(database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all())
        sle_count = len(database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=closure.id)).scalars().all())
        assert gl_count and sle_count

        repeated = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert repeated.id == closure.id
        with pytest.raises(ValueError, match="borrador"):
            post_charge_closure(repeated)
        database.session.rollback()

        assert len(database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all()) == gl_count
        assert (
            len(database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=closure.id)).scalars().all())
            == sle_count
        )


def test_anular_cierre_con_costo_consumido(entorno_contable_aislado):
    """Cancelling a closure also reverses the cost-of-sales share it recognized."""
    from cacao_accounting.compras.landed_cost_closure import (
        cancel_charge_closure,
        post_charge_closure,
        prepare_charge_closure,
    )

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, sold_qty=Decimal("4"))
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        expense_before = _netted_by_book(ids["cogs_account_id"])
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(closure)
        database.session.commit()
        expense_after = _netted_by_book(ids["cogs_account_id"])

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                closure,
                reason="Error de facturación",
                cancellation_date=date(2026, 5, 25),
                actor_user_id=actor.id,
            )
        database.session.commit()
        expense_restored = _netted_by_book(ids["cogs_account_id"])

    assert {book: amount - expense_before.get(book, Decimal("0")) for book, amount in expense_after.items()} == {
        book: Decimal("20") for book in expense_after
    }
    assert expense_restored == expense_before


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("docstatus", "no coincide con el expediente aprobado"),
        ("supplier", "no coincide con el expediente aprobado"),
        ("company", "no coincide con el expediente aprobado"),
        ("order", "no coincide con el expediente aprobado"),
        ("qty", "excede la cantidad aprobada"),
    ],
)
def test_recepcion_rechaza_expediente_incoherente(entorno_contable_aislado, mutation, message):
    """A receipt can only capitalize its own approved shipment."""
    from cacao_accounting.accounting_engine.document_builders import (
        CalculationContextBuilderError,
        _receipt_landed_cost_costs,
    )

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        qty = Decimal("11") if mutation == "qty" else Decimal("10")
        receipt, receipt_item = _partial_receipt_for_landed_item(
            landed, landed_item, supplier, warehouse, date(2026, 5, 15), qty, qty * Decimal("10")
        )
        if mutation == "docstatus":
            landed.docstatus = 0
        elif mutation == "supplier":
            receipt.supplier_id = database.session.get(ImportLandedCostCharge, ids["charge_id"]).supplier_id
        elif mutation == "company":
            database.session.add(
                Entity(
                    code="OTRA2686",
                    name="Otra",
                    company_name="Otra SA",
                    tax_id="T-OTRA-2686",
                    currency="NIO",
                    enabled=True,
                )
            )
            database.session.flush()
            receipt.company = "OTRA2686"
        elif mutation == "order":
            receipt.purchase_order_id = None
        with pytest.raises(CalculationContextBuilderError, match=message):
            _receipt_landed_cost_costs(receipt, [receipt_item])


def test_segundo_cierre_contabiliza_solo_la_factura_tardia(entorno_contable_aislado):
    """A late invoice after a closure is posted, and the next closure only adds its delta."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        first = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(first)
        database.session.commit()
        assert first.adjustment_base_amount == Decimal("50")

        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = ids["actor_id"]
            session["_auth_version"] = actor.auth_version
            session["_fresh"] = True
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        supplier_id = str(charge.supplier_id)
        page = client.get(f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice")
        assert f'value="{ids["charge_id"]}"' in page.get_data(as_text=True)
        response = client.post(
            f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
            data={
                "supplier_id": supplier_id,
                "supplier_invoice_no": "FRT-LATE-2686",
                "posting_date": FECHA.isoformat(),
                "transaction_currency": "NIO",
                "include_charge": ids["charge_id"],
                f"item_code_{ids['charge_id']}": ids["service_code"],
                f"amount_{ids['charge_id']}": "20",
            },
        )
        assert response.status_code == 302
        late = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FRT-LATE-2686")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(late, actor.id):
            submit_document(late)
        database.session.commit()

        second = prepare_charge_closure(ids["charge_id"], date(2026, 5, 26))
        assert second.previous_closure_id == first.id
        assert second.adjustment_base_amount == Decimal("20")
        post_charge_closure(second)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")


def test_cargo_dirigido_no_se_reparte_a_otra_linea_del_mismo_articulo(entorno_contable_aislado):
    """A specific tariff stays on its order line even when another line has the same item."""
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs
    from cacao_accounting.compras.services import _save_import_landed_cost_charge

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        original_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        second_order_item = PurchaseOrderItem(
            purchase_order_id=landed.purchase_order_id,
            item_code=original_item.item_code,
            item_name=original_item.item_name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=original_item.uom,
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(second_order_item)
        database.session.flush()
        second_landed_item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=original_item.item_code,
            item_name=original_item.item_name,
            qty=Decimal("10"),
            uom=original_item.uom,
            rate=Decimal("10"),
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            warehouse=warehouse.code,
        )
        database.session.add(second_landed_item)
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
                rate=Decimal("10"),
                amount=Decimal("100"),
                relation_type="landed_cost",
                status="active",
            )
        )
        database.session.flush()
        _save_import_landed_cost_charge(
            landed,
            {
                "concept": "Arancel específico",
                "amount": "30",
                "charge_type": "charge",
                "accounting_treatment": "capitalizable_inventory_cost",
                "supplier_id": supplier.id,
                "support_reference": "DAI-2686",
                "target_item_id": second_order_item.id,
            },
        )
        targeted = database.session.execute(
            select(ImportLandedCostCharge).filter_by(concept="Arancel específico")
        ).scalar_one()
        target_row = database.session.execute(
            select(ImportLandedCostChargeTarget).filter_by(charge_id=targeted.id)
        ).scalar_one()
        assert target_row.import_landed_cost_item_id == second_landed_item.id

        first_receipt, first_receipt_item = _partial_receipt_for_landed_item(
            landed, original_item, supplier, warehouse, date(2026, 5, 15), Decimal("10"), Decimal("100")
        )
        second_receipt, second_receipt_item = _partial_receipt_for_landed_item(
            landed, second_landed_item, supplier, warehouse, date(2026, 5, 16), Decimal("10"), Decimal("100")
        )
        first_allocations, _first_total = _receipt_landed_cost_costs(first_receipt, [first_receipt_item])
        second_allocations, _second_total = _receipt_landed_cost_costs(second_receipt, [second_receipt_item])

    target_charge_id = str(targeted.id)
    assert all(str(row["source_rule_id"]) != target_charge_id for row in first_allocations)
    assert [
        (row["item_line_id"], Decimal(str(row["amount"])))
        for row in second_allocations
        if str(row["source_rule_id"]) == target_charge_id
    ] == [(str(second_receipt_item.id), Decimal("30.00"))]


def test_cierre_lo_aprueba_un_usuario_distinto(entorno_contable_aislado):
    """With the independent-approver policy, the preparer cannot post the closure."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        env.app.config["MODO_ESCRITORIO"] = False
        admin = database.session.get(User, ids["actor_id"])
        database.session.add(CacaoConfig(key="approval_require_different_approver_cacao", value="true"))
        database.session.commit()
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin.id)
            session["_auth_version"] = admin.auth_version
            session["_fresh"] = True

    prepared = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/charge/{ids['charge_id']}/closure",
        data={"posting_date": "2026-05-25"},
    )
    assert prepared.status_code == 302
    with env.app.app_context():
        closure = database.session.execute(select(ImportLandedCostChargeClosure).filter_by(docstatus=0)).scalar_one()
        assert str(closure.created_by) == str(admin.id)
        closure_id = closure.id

    response = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/closure/{closure_id}/approve",
        follow_redirects=True,
    )

    assert "usuario distinto" in response.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.get(ImportLandedCostChargeClosure, closure_id).docstatus == 0
        module = database.session.execute(select(Modules).filter_by(module="purchases")).scalar_one()
        role = Roles(name="cierre-aprobador", note="aprobación independiente")
        database.session.add(role)
        database.session.flush()
        database.session.add(RolesAccess(rol_id=role.id, module_id=module.id, access=True, view=True, edit=True, approve=True))
        approver = User(
            id="approver",
            user="approver",
            name="Aprobador Independiente",
            password=b"x",
            active=True,
            company="cacao",
            classification="user",
        )
        database.session.add(approver)
        database.session.flush()
        database.session.add_all(
            [
                RolesUser(user_id=approver.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=approver.id, company_code="cacao"),
            ]
        )
        database.session.commit()
        approver_id = approver.id
        approver_auth_version = approver.auth_version
        approver_name = approver.name

    g.pop("_login_user", None)
    approver_client = env.app.test_client()
    with approver_client.session_transaction() as session:
        session["_user_id"] = approver_id
        session["_auth_version"] = approver_auth_version
        session["_fresh"] = True
    approved = approver_client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/closure/{closure_id}/approve",
        follow_redirects=True,
    )
    assert approved.status_code == 200
    assert "contabilizado correctamente" in approved.get_data(as_text=True)
    with env.app.app_context():
        assert database.session.get(ImportLandedCostChargeClosure, closure_id).docstatus == 1
        entries = (
            database.session.execute(
                select(AuditTrail)
                .where(
                    AuditTrail.document_type == "import_landed_cost_charge_closure",
                    AuditTrail.document_id == closure_id,
                    AuditTrail.action.in_(["created", "approved"]),
                )
                .order_by(AuditTrail.timestamp)
            )
            .scalars()
            .all()
        )
        by_action = {entry.action: entry for entry in entries}
        assert set(by_action) == {"created", "approved"}
        assert by_action["created"].actor_name == admin.name
        assert by_action["approved"].actor_name == approver_name
        assert by_action["created"].actor_user_id != by_action["approved"].actor_user_id
        assert by_action["created"].actor_user_id == str(admin.id)


def test_detalle_muestra_costo_aplicado_y_pendiente(entorno_contable_aislado):
    """The shipment view shows the applied receipt share and what remains future."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True)
    with env.app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        with audit_actor(admin.id, admin.name), approved_execution(invoice, admin.id):
            submit_document(invoice)
        from cacao_accounting.audit_trail_service import log_submit

        with audit_actor(admin.id, "Admin QA"):
            log_submit(database.session.get(ImportLandedCost, ids["landed_cost_id"]))
        database.session.commit()
        charge_supplier_id = str(
            database.session.execute(
                select(ImportLandedCostCharge.supplier_id).filter_by(import_landed_cost_id=ids["landed_cost_id"])
            ).scalar_one()
        )
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin.id)
            session["_auth_version"] = admin.auth_version
            session["_fresh"] = True
    html = client.get(f"/buying/import-landed-cost/{ids['landed_cost_id']}").get_data(as_text=True)

    assert "Costo aplicado en recepciones" in html
    assert "Resumen por cargo" in html
    assert "Facturas del cargo (1)" in html
    assert "Admin QA" in html
    assert "Respaldo" in html
    assert "BL-2686" in html
    assert f"/buying/purchase-invoice/{ids['invoice_id']}" in html
    assert f"/buying/supplier/{charge_supplier_id}" in html
    assert f"/buying/purchase-receipt/{ids['receipt_id']}" in html
    assert f"#line-{ids['invoice_item_id']}" in html
    assert "Parcial" in html
    assert "NIO 100.00" in html
    assert html.count("NIO 50.00") >= 2


def test_detalle_distingue_prorrateo_original_y_ajuste_posterior(entorno_contable_aislado):
    """The applied cost table separates receipt proration from closure adjustments."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(closure)
        database.session.commit()
        closure_id = closure.id
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin.id)
            session["_auth_version"] = admin.auth_version
            session["_fresh"] = True
    html = client.get(f"/buying/import-landed-cost/{ids['landed_cost_id']}").get_data(as_text=True)

    assert "Prorrateo original" in html
    assert "Ajuste posterior" in html
    assert f'id="closure-{closure_id}"' in html
    assert f'href="#closure-{closure_id}"' in html
    assert "Cerrada" in html


def test_cierre_reduce_costo_cuando_la_factura_es_menor(entorno_contable_aislado):
    """A lower final invoice credits the service expense and preserves stock value."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("60"))
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert closure.adjustment_base_amount == Decimal("-40")
        post_charge_closure(closure)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        assert Decimal(str(stock.stock_value)) == Decimal("200")
        expense_entries = (
            database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id, account_id=ids["expense_account_id"]))
            .scalars()
            .all()
        )
        assert expense_entries
        assert all(entry.credit == Decimal("40") for entry in expense_entries)


def test_cierre_de_cargo_con_factura_en_borrador_exige_cierre_administrativo(entorno_contable_aislado):
    """A draft charge invoice is never silently treated as a final zero amount."""
    from cacao_accounting.compras.landed_cost_closure import prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, post_invoice=False)
    with env.app.app_context():
        pending_invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert pending_invoice.docstatus == 0
        with pytest.raises(ValueError, match="factura en borrador"):
            prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        database.session.rollback()
        assert (
            database.session.execute(select(ImportLandedCostChargeClosure).filter_by(charge_id=ids["charge_id"]))
            .scalars()
            .all()
            == []
        )
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
        ).scalar_one()
        assert Decimal(str(stock.stock_value)) == Decimal("200")


def test_aprobar_cierre_exige_autorizacion(entorno_contable_aislado):
    """A user allowed to edit but not to authorize cannot post a closure."""
    from cacao_accounting.compras.landed_cost_closure import prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        module = database.session.execute(select(Modules).filter_by(module="purchases")).scalar_one()
        role = Roles(name="cierre-limitado", note="solo edición")
        database.session.add(role)
        database.session.flush()
        database.session.add(
            RolesAccess(rol_id=role.id, module_id=module.id, access=True, view=True, edit=True, approve=False)
        )
        limited = User(
            id="limited",
            user="limited",
            name="Limitado",
            password=b"x",
            active=True,
            company="cacao",
            classification="user",
        )
        database.session.add(limited)
        database.session.flush()
        database.session.add_all(
            [
                RolesUser(user_id=limited.id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=limited.id, company_code="cacao"),
            ]
        )
        admin = database.session.get(User, ids["actor_id"])
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        closure.created_by = str(admin.id)
        database.session.commit()
        closure_id = closure.id
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = limited.id
            session["_fresh"] = True

    response = client.post(f"/buying/import-landed-cost/{ids['landed_cost_id']}/closure/{closure_id}/approve")

    assert response.status_code == 403
    with env.app.app_context():
        assert database.session.get(ImportLandedCostChargeClosure, closure_id).docstatus == 0


def test_prueba_mixta_flete_comun_y_arancel_dirigido_por_linea(entorno_contable_aislado):
    """Common freight is prorated by value while a tariff stays on its own line."""
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure
    from cacao_accounting.compras.services import _save_import_landed_cost_charge

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        first = database.session.execute(select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)).scalar_one()
        first_order = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        first_relation = database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed.id,
                DocumentRelation.target_item_id == first.id,
            )
        ).scalar_one()
        for row in (first, first_order, first_relation):
            row.rate = Decimal("100")
            row.amount = Decimal("1000")
        first.base_amount = Decimal("1000")

        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        second_order = PurchaseOrderItem(
            purchase_order_id=landed.purchase_order_id,
            item_code=first.item_code,
            item_name=first.item_name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=first.uom,
            rate=Decimal("100"),
            amount=Decimal("1000"),
        )
        database.session.add(second_order)
        database.session.flush()
        second = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=first.item_code,
            item_name=first.item_name,
            qty=Decimal("10"),
            uom=first.uom,
            rate=Decimal("100"),
            amount=Decimal("1000"),
            base_amount=Decimal("1000"),
            warehouse=warehouse.code,
        )
        database.session.add(second)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=second_order.id,
                target_type="import_landed_cost",
                target_id=landed.id,
                target_item_id=second.id,
                company="cacao",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom=first.uom,
                rate=Decimal("100"),
                amount=Decimal("1000"),
                relation_type="landed_cost",
                status="active",
            )
        )
        _save_import_landed_cost_charge(
            landed,
            {
                "concept": "Arancel no recuperable",
                "amount": "80",
                "charge_type": "charge",
                "accounting_treatment": "capitalizable_inventory_cost",
                "supplier_id": supplier.id,
                "support_reference": "DAI-MIX-2686",
                "target_item_id": first_order.id,
            },
        )
        tariff = database.session.execute(
            select(ImportLandedCostCharge).filter_by(concept="Arancel no recuperable")
        ).scalar_one()
        freight_id = str(ids["charge_id"])
        tariff_id = str(tariff.id)

        service = database.session.execute(select(Item).filter_by(code=ids["service_code"])).scalar_one()
        tariff_invoice = PurchaseInvoice(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            supplier_invoice_no="INV-TARIFF-2686",
            import_landed_cost_id=landed.id,
            document_type="purchase_invoice",
            posting_date=FECHA,
            docstatus=0,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(tariff_invoice)
        database.session.flush()
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=tariff_invoice.id,
                item_code=service.code,
                item_name=service.name,
                description=tariff.concept,
                qty=Decimal("1"),
                uom="UND",
                rate=Decimal("100"),
                amount=Decimal("100"),
                base_rate=Decimal("100"),
                base_amount=Decimal("100"),
                import_landed_cost_charge_id=tariff.id,
            )
        )
        database.session.commit()

        receipts = []
        for landed_item, order_item, qty, amount in (
            (first, first_order, Decimal("5"), Decimal("500")),
            (first, first_order, Decimal("5"), Decimal("500")),
            (second, second_order, Decimal("10"), Decimal("1000")),
        ):
            receipt, receipt_item = _partial_receipt_for_landed_item(
                landed, landed_item, supplier, warehouse, date(2026, 5, 15), qty, amount
            )
            database.session.add(
                DocumentRelation(
                    source_type="purchase_order",
                    source_id=landed.purchase_order_id,
                    source_item_id=order_item.id,
                    target_type="purchase_receipt",
                    target_id=receipt.id,
                    target_item_id=receipt_item.id,
                    company="cacao",
                    qty=qty,
                    qty_in_base_uom=qty,
                    uom="UND",
                    rate=Decimal("100"),
                    amount=amount,
                    relation_type="receipt",
                    status="active",
                )
            )
            receipt.docstatus = 1
            database.session.commit()
            with audit_actor(actor.id, actor.name), approved_execution(receipt, actor.id):
                post_purchase_receipt(receipt)
            database.session.commit()
            receipts.append((receipt, receipt_item))

        allocated: dict[tuple[str, str], Decimal] = {}
        goods: dict[str, Decimal] = {}
        for receipt, receipt_item in receipts:
            goods[str(receipt_item.id)] = Decimal(str(receipt_item.amount or "0"))
            costs, _total = _receipt_landed_cost_costs(receipt, [receipt_item])
            for row in costs:
                key = (str(receipt_item.id), str(row["source_rule_id"]))
                allocated[key] = allocated.get(key, Decimal("0")) + Decimal(str(row["amount"]))

        with audit_actor(actor.id, actor.name), approved_execution(tariff_invoice, actor.id):
            submit_document(tariff_invoice)
        database.session.commit()

        a_lines = {str(receipts[0][1].id), str(receipts[1][1].id)}
        b_line = str(receipts[2][1].id)
        assert [allocated.get((line, freight_id), Decimal("0")) for line in sorted(a_lines)] == [Decimal("25"), Decimal("25")]
        assert allocated[(b_line, freight_id)] == Decimal("50")
        assert [allocated.get((line, tariff_id), Decimal("0")) for line in sorted(a_lines)] == [Decimal("40"), Decimal("40")]
        assert allocated.get((b_line, tariff_id), Decimal("0")) == Decimal("0")
        total_a = sum(
            goods[line] + allocated.get((line, freight_id), Decimal("0")) + allocated.get((line, tariff_id), Decimal("0"))
            for line in a_lines
        )
        total_b = (
            goods[b_line]
            + allocated.get((b_line, freight_id), Decimal("0"))
            + allocated.get((b_line, tariff_id), Decimal("0"))
        )
        assert total_a == Decimal("1130")
        assert total_b == Decimal("1050")

        invoice_id = str(tariff_invoice.id)
        ap_before = ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id)
        closure = prepare_charge_closure(tariff_id, date(2026, 5, 26))
        assert closure.recognized_base_amount == Decimal("80")
        assert closure.invoiced_base_amount == Decimal("100")
        assert closure.adjustment_base_amount == Decimal("20")
        post_charge_closure(closure)
        database.session.commit()
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == ap_before == Decimal("100")
        adjustments = (
            database.session.execute(
                select(LandedCostAllocation).where(
                    LandedCostAllocation.document_type == LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                    LandedCostAllocation.document_id == closure.id,
                )
            )
            .scalars()
            .all()
        )
        assert adjustments
        adjusted_lines = {
            str(detail.get("receipt_item_id"))
            for row in adjustments
            for detail in json.loads(row.allocation_detail_json or "[]")
            if isinstance(detail, dict) and detail.get("receipt_item_id")
        }
        assert adjusted_lines
        assert adjusted_lines <= a_lines


def test_cierre_obsoleto_por_factura_nueva_se_rechaza_sin_efectos(entorno_contable_aislado):
    """Un cierre con facturas nuevas se rechaza y el reproceso aplica solo la diferencia real."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        stale = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        assert stale.adjustment_base_amount == Decimal("50")
        database.session.commit()

        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = ids["actor_id"]
            session["_auth_version"] = actor.auth_version
            session["_fresh"] = True
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        response = client.post(
            f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
            data={
                "supplier_id": str(charge.supplier_id),
                "supplier_invoice_no": "FRT-STALE-2686",
                "posting_date": FECHA.isoformat(),
                "transaction_currency": "NIO",
                "include_charge": ids["charge_id"],
                f"item_code_{ids['charge_id']}": ids["service_code"],
                f"amount_{ids['charge_id']}": "20",
            },
        )
        assert response.status_code == 302
        late = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FRT-STALE-2686")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(late, actor.id):
            submit_document(late)
        database.session.commit()

        with pytest.raises(ValueError, match="obsoleto"):
            post_charge_closure(stale)
        database.session.rollback()
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=stale.id)).scalars().all() == []
        assert database.session.get(ImportLandedCostChargeClosure, stale.id).docstatus == 0

        second = prepare_charge_closure(ids["charge_id"], date(2026, 5, 26))
        assert second.id != stale.id
        assert second.adjustment_base_amount == Decimal("70")
        post_charge_closure(second)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")


def test_cierre_preparado_antes_de_otro_posteado_se_rechaza(entorno_contable_aislado):
    """Un borrador anterior no puede contabilizarse después de un cierre posterior del mismo cargo."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        older = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        database.session.commit()

        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = ids["actor_id"]
            session["_auth_version"] = actor.auth_version
            session["_fresh"] = True
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        response = client.post(
            f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
            data={
                "supplier_id": str(charge.supplier_id),
                "supplier_invoice_no": "FRT-CHAIN-2686",
                "posting_date": date(2026, 5, 26).isoformat(),
                "transaction_currency": "NIO",
                "include_charge": ids["charge_id"],
                f"item_code_{ids['charge_id']}": ids["service_code"],
                f"amount_{ids['charge_id']}": "20",
            },
        )
        assert response.status_code == 302
        late = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FRT-CHAIN-2686")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(late, actor.id):
            submit_document(late)
        database.session.commit()

        newer = prepare_charge_closure(ids["charge_id"], date(2026, 5, 26))
        assert newer.previous_closure_id is None
        post_charge_closure(newer)
        database.session.commit()
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")

        with pytest.raises(ValueError, match="obsoleto"):
            post_charge_closure(older)
        database.session.rollback()
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=older.id)).scalars().all() == []
        assert database.session.get(ImportLandedCostChargeClosure, older.id).docstatus == 0


def test_cierre_preparado_se_rechaza_si_se_anula_su_predecesor(entorno_contable_aislado):
    """A successor draft is stale after its posted predecessor has been cancelled."""
    from cacao_accounting.compras.landed_cost_closure import (
        cancel_charge_closure,
        post_charge_closure,
        prepare_charge_closure,
    )

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        predecessor = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(predecessor)
        database.session.commit()

        stale = prepare_charge_closure(ids["charge_id"], date(2026, 5, 24))
        assert stale.previous_closure_id == predecessor.id
        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                predecessor,
                reason="Cancelación previa a la aprobación del borrador",
                cancellation_date=date(2026, 5, 25),
                actor_user_id=ids["actor_id"],
            )
        database.session.commit()

        with pytest.raises(ValueError, match="obsoleto"):
            post_charge_closure(stale)
        database.session.rollback()
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=stale.id)).scalars().all() == []
        assert database.session.get(ImportLandedCostChargeClosure, stale.id).docstatus == 0


def test_aprobacion_de_cierre_adquiere_bloqueo_del_expediente(entorno_contable_aislado, monkeypatch):
    """Closure posting serializes against every transition using the same shipment lock."""
    import importlib

    closure_service = importlib.import_module("cacao_accounting.compras.landed_cost_closure")

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        closure = closure_service.prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        lock_calls = []
        original_lock = closure_service.lock_document_flow_document

        def record_lock(document_type: str, document_id: str) -> None:
            lock_calls.append((document_type, document_id))
            original_lock(document_type, document_id)

        monkeypatch.setattr(closure_service, "lock_document_flow_document", record_lock)
        closure_service.post_charge_closure(closure)
        assert lock_calls == [("import_landed_cost", ids["landed_cost_id"])]
        database.session.rollback()


def test_factura_del_cargo_con_cierre_contabilizado_no_se_anula(entorno_contable_aislado):
    """La factura de un cargo incluido en un cierre contabilizado se anula solo tras anular el cierre."""
    from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document
    from cacao_accounting.compras.landed_cost_closure import (
        cancel_charge_closure,
        post_charge_closure,
        prepare_charge_closure,
    )

    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env)
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        closure = prepare_charge_closure(ids["charge_id"], date(2026, 5, 25))
        post_charge_closure(closure)
        database.session.commit()
        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        assert invoice.docstatus == 1

        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            with pytest.raises(PostingError, match="cierre"):
                cancel_document(invoice)
        database.session.rollback()
        assert database.session.get(PurchaseInvoice, ids["invoice_id"]).docstatus == 1
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                closure,
                reason="Reversa de prueba",
                cancellation_date=date(2026, 5, 25),
                actor_user_id=ids["actor_id"],
            )
        database.session.commit()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            cancel_document(
                invoice,
                reason="Reversa de prueba",
                cancellation_date=FECHA,
                actor_user_id=ids["actor_id"],
            )
        database.session.commit()
        assert database.session.get(PurchaseInvoice, ids["invoice_id"]).docstatus != 1


def test_recepcion_desde_orden_hereda_el_expediente_unico(entorno_contable_aislado):
    """Una recepción creada desde la OC hereda el único expediente aprobado."""
    from cacao_accounting.compras.services import _load_landed_cost_receipt_source

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        order_id = landed.purchase_order_id

        inherited = _load_landed_cost_receipt_source(None, None, order_id)
        assert inherited is not None and inherited.id == landed.id

        second = ImportLandedCost(
            company=landed.company,
            supplier_id=landed.supplier_id,
            supplier_name=landed.supplier_name,
            purchase_order_id=order_id,
            posting_date=landed.posting_date,
            document_date=landed.document_date,
            docstatus=1,
            allocation_method="by_value",
            transaction_currency=landed.transaction_currency,
            base_currency=landed.base_currency,
            exchange_rate=landed.exchange_rate,
        )
        database.session.add(second)
        database.session.flush()
        assert _load_landed_cost_receipt_source(None, None, order_id) is None

        second.docstatus = 0
        database.session.flush()
        assert _load_landed_cost_receipt_source(None, None, order_id).id == landed.id
        database.session.rollback()


def _receipt_post_data_for_order(env, landed_cost_id: str) -> dict[str, str]:
    """Build receipt form values for every line in the shipment's purchase order."""
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, landed_cost_id)
        order = database.session.get(PurchaseOrder, landed.purchase_order_id)
        order_items = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=order.id).order_by(PurchaseOrderItem.id)
        ).scalars()
        warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao")).scalars().first()
        values = {
            "from_order": str(order.id),
            "company": "cacao",
            "supplier_id": str(order.supplier_id),
            "currency": "NIO",
            "posting_date": FECHA.isoformat(),
            "to_warehouse": str(warehouse.code),
        }
        for index, order_item in enumerate(order_items):
            values.update(
                {
                    f"item_code_{index}": str(order_item.item_code),
                    f"item_name_{index}": order_item.item_name or "Artículo",
                    f"qty_{index}": str(order_item.qty),
                    f"uom_{index}": str(order_item.uom),
                    f"rate_{index}": str(order_item.rate),
                    f"amount_{index}": str(order_item.amount),
                    f"source_type_{index}": "purchase_order",
                    f"source_id_{index}": str(order.id),
                    f"source_item_id_{index}": str(order_item.id),
                }
            )
        return values


def _authenticated_issue_client(env):
    """Create an authenticated admin client for S2P route regressions."""
    with env.app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin.id)
            session["_auth_version"] = admin.auth_version
            session["_fresh"] = True
    return client


def test_alta_http_desde_orden_vincula_expediente_y_lineas(entorno_contable_aislado):
    """A receipt submitted from the PO inherits its only approved shipment."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    post_data = _receipt_post_data_for_order(env, ids["landed_cost_id"])
    client = _authenticated_issue_client(env)
    response = client.post(f"/buying/purchase-receipt/new?from_order={post_data['from_order']}", data=post_data)

    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        receipt = database.session.execute(
            select(PurchaseReceipt).filter_by(
                purchase_order_id=post_data["from_order"], import_landed_cost_id=ids["landed_cost_id"]
            )
        ).scalar_one()
        receipt_item = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)
        ).scalar_one()
        relation = database.session.execute(
            select(DocumentRelation.id).where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.source_id == ids["landed_cost_id"],
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.target_item_id == receipt_item.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one_or_none()
        assert receipt.docstatus == 0
        assert relation is not None


def test_aprobar_expediente_vincula_recepcion_ya_contabilizada_sin_reescribirla(entorno_contable_aislado):
    """Approval appends shipment-line links for receipts that predate the expediente."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        order = database.session.get(PurchaseOrder, landed.purchase_order_id)
        order_item = database.session.execute(select(PurchaseOrderItem).filter_by(purchase_order_id=order.id)).scalar_one()
        supplier = database.session.get(Party, order.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(company="cacao")).scalars().first()
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=order.id,
            posting_date=FECHA,
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            total=Decimal("100"),
            base_total=Decimal("100"),
            grand_total=Decimal("100"),
        )
        database.session.add(receipt)
        database.session.flush()
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id,
            item_code=order_item.item_code,
            item_name=order_item.item_name,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=order_item.uom,
            rate=Decimal("10"),
            amount=Decimal("100"),
            base_amount=Decimal("100"),
            warehouse=warehouse.code,
        )
        database.session.add(receipt_item)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=receipt_item.qty,
                qty_in_base_uom=receipt_item.qty,
                uom=receipt_item.uom,
                rate=receipt_item.rate,
                amount=receipt_item.amount,
                relation_type="receipt",
                status="active",
            )
        )
        database.session.flush()

        with audit_actor(admin.id, admin.name), approved_execution(landed, admin.id):
            assert not post_import_landed_cost(landed)
        database.session.flush()

        assert receipt.import_landed_cost_id is None
        linked_receipt_rows = _landed_cost_receipt_rows(landed, FECHA)
        assert len(linked_receipt_rows) == 1
        assert linked_receipt_rows[0][0].id == receipt.id
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=landed.id)).scalars().all() == []


def test_cierre_aplica_cargo_a_recepcion_contabilizada_antes_del_expediente(entorno_contable_aislado):
    """A real posted receipt predating its shipment file is included in a later charge closure."""
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure, prepare_charge_closure

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        order_item = database.session.execute(
            select(PurchaseOrderItem).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        order_item.qty = order_item.qty_in_base_uom = Decimal("8")
        order_item.rate = order_item.base_rate = Decimal("75")
        order_item.amount = order_item.base_amount = Decimal("600")
        landed_item.qty = Decimal("8")
        landed_item.rate = Decimal("75")
        landed_item.amount = landed_item.base_amount = Decimal("600")
        order_relation = database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one()
        order_relation.qty = order_relation.qty_in_base_uom = Decimal("8")
        order_relation.rate = Decimal("75")
        order_relation.amount = Decimal("600")
        second_order_item = PurchaseOrderItem(
            purchase_order_id=landed.purchase_order_id,
            item_code=order_item.item_code,
            item_name=order_item.item_name,
            qty=Decimal("2"),
            qty_in_base_uom=Decimal("2"),
            uom=order_item.uom,
            rate=Decimal("200"),
            amount=Decimal("400"),
            base_rate=Decimal("200"),
            base_amount=Decimal("400"),
        )
        database.session.add(second_order_item)
        database.session.flush()
        second_landed_item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=landed_item.item_code,
            item_name=landed_item.item_name,
            qty=Decimal("2"),
            uom=landed_item.uom,
            rate=Decimal("200"),
            amount=Decimal("400"),
            base_amount=Decimal("400"),
            warehouse=landed_item.warehouse,
        )
        database.session.add(second_landed_item)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=second_order_item.id,
                target_type="import_landed_cost",
                target_id=landed.id,
                target_item_id=second_landed_item.id,
                company=landed.company,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom=landed_item.uom,
                rate=Decimal("200"),
                amount=Decimal("400"),
                relation_type="landed_cost",
                status="active",
            )
        )
        landed.docstatus = 0
        database.session.commit()

    post_data = _receipt_post_data_for_order(env, ids["landed_cost_id"])
    client = _authenticated_issue_client(env)
    response = client.post(f"/buying/purchase-receipt/new?from_order={post_data['from_order']}", data=post_data)
    assert response.status_code == 302, response.get_data(as_text=True)
    with env.app.app_context():
        receipt = database.session.execute(
            select(PurchaseReceipt).filter_by(purchase_order_id=post_data["from_order"])
        ).scalar_one()
        assert receipt.docstatus == 0
        assert receipt.import_landed_cost_id is None

    response = client.post(f"/buying/purchase-receipt/{receipt.id}/submit")
    assert response.status_code == 302
    with env.app.app_context():
        receipt = database.session.get(PurchaseReceipt, receipt.id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert receipt.docstatus == 1
        assert receipt.import_landed_cost_id is None
        original_stock_entries = (
            database.session.execute(
                select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        )
        assert len(original_stock_entries) == 2
        original_gl_entries = database.session.execute(select(GLEntry).filter_by(voucher_id=receipt.id)).scalars().all()
        assert original_gl_entries
        receipt_item = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id).order_by(PurchaseReceiptItem.id).limit(1)
        ).scalar_one()
        original_stock_value = database.session.execute(
            select(StockBin.stock_value).filter_by(
                company=receipt.company,
                item_code=receipt_item.item_code,
                warehouse=receipt_item.warehouse,
            )
        ).scalar_one()

        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        landed.docstatus = 1
        with audit_actor(actor.id, actor.name), approved_execution(landed, actor.id):
            assert not post_import_landed_cost(landed)
        database.session.commit()

        linked_rows = _landed_cost_receipt_rows(landed, FECHA)
        assert len(linked_rows) == 2
        assert sum((Decimal(str(row[2].qty)) for row in linked_rows), Decimal("0")) == Decimal("10")

        invoice = database.session.get(PurchaseInvoice, ids["invoice_id"])
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        closure = prepare_charge_closure(ids["charge_id"], FECHA)
        assert closure.recognized_base_amount == Decimal("0")
        assert closure.invoiced_base_amount == Decimal("120")
        post_charge_closure(closure)
        database.session.commit()

        closure_entries = database.session.execute(select(GLEntry).filter_by(voucher_id=closure.id)).scalars().all()
        assert closure_entries
        ledger_totals = database.session.execute(
            select(GLEntry.ledger_id, func.sum(GLEntry.debit), func.sum(GLEntry.credit))
            .filter_by(voucher_id=closure.id)
            .group_by(GLEntry.ledger_id)
        ).all()
        assert all(Decimal(str(debit)) == Decimal(str(credit)) for _ledger, debit, credit in ledger_totals)
        adjustment_entries = (
            database.session.execute(
                select(StockLedgerEntry).filter_by(
                    voucher_type=LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                    voucher_id=closure.id,
                )
            )
            .scalars()
            .all()
        )
        assert sum((Decimal(str(entry.stock_value_difference)) for entry in adjustment_entries), Decimal("0")) == Decimal(
            "120"
        )
        allocations = database.session.execute(
            select(LandedCostAllocation).filter_by(
                document_type=LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
                document_id=closure.id,
            )
        ).scalars()
        shares_by_receipt_item = {
            json.loads(allocation.allocation_detail_json)[-1]["receipt_item_id"]: Decimal(str(allocation.base_amount))
            for allocation in allocations
        }
        receipt_items = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)
        ).scalars()
        shares_by_amount = {Decimal(str(item.base_amount)): shares_by_receipt_item[str(item.id)] for item in receipt_items}
        assert shares_by_amount == {Decimal("600"): Decimal("72"), Decimal("400"): Decimal("48")}
        final_stock_value = database.session.execute(
            select(StockBin.stock_value).filter_by(
                company=receipt.company,
                item_code=receipt_item.item_code,
                warehouse=receipt_item.warehouse,
            )
        ).scalar_one()
        assert Decimal(str(final_stock_value)) - Decimal(str(original_stock_value)) == Decimal("120")
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        stock_entries_after = (
            database.session.execute(
                select(StockLedgerEntry).filter_by(voucher_type="purchase_receipt", voucher_id=receipt.id)
            )
            .scalars()
            .all()
        )
        assert len(stock_entries_after) == len(original_stock_entries)
        assert (
            database.session.execute(select(GLEntry).filter_by(voucher_id=receipt.id)).scalars().all() == original_gl_entries
        )


def test_distribucion_del_cierre_respeta_el_objetivo_de_linea_del_cargo(entorno_contable_aislado):
    """The definitive amount stays on the shipment line explicitly targeted by its charge."""
    from cacao_accounting.compras.landed_cost_closure import _target_charge_allocations

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        first_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        first_item.qty = Decimal("8")
        first_item.rate = Decimal("75")
        first_item.amount = first_item.base_amount = Decimal("600")
        second_item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code=first_item.item_code,
            item_name=first_item.item_name,
            qty=Decimal("2"),
            uom=first_item.uom,
            rate=Decimal("200"),
            amount=Decimal("400"),
            base_amount=Decimal("400"),
            warehouse=first_item.warehouse,
        )
        database.session.add(second_item)
        database.session.flush()
        database.session.add(ImportLandedCostChargeTarget(charge_id=charge.id, import_landed_cost_item_id=second_item.id))
        first_receipt, first_receipt_item = _partial_receipt_for_landed_item(
            landed, first_item, supplier, warehouse, FECHA, Decimal("8"), Decimal("600")
        )
        second_receipt, second_receipt_item = _partial_receipt_for_landed_item(
            landed, second_item, supplier, warehouse, FECHA, Decimal("2"), Decimal("400")
        )
        first_relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="import_landed_cost", target_id=first_receipt.id, target_item_id=first_receipt_item.id
            )
        ).scalar_one()
        second_relation = database.session.execute(
            select(DocumentRelation).filter_by(
                source_type="import_landed_cost", target_id=second_receipt.id, target_item_id=second_receipt_item.id
            )
        ).scalar_one()
        allocations = _target_charge_allocations(
            [
                (first_receipt, first_receipt_item, first_relation, None),
                (second_receipt, second_receipt_item, second_relation, None),
            ],
            landed,
            charge,
            Decimal("120"),
            "NIO",
        )

        assert allocations == {str(second_receipt_item.id): Decimal("120.00")}


def test_factura_de_cargo_de_la_pantalla_se_contabiliza_sin_matching_de_mercancia(
    entorno_contable_aislado,
):
    """La factura del cargo creada por la pantalla se postea sin OC ni recepción."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        supplier_id = str(charge.supplier_id)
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
            "supplier_invoice_no": "FRT-2686-02",
            "posting_date": FECHA.isoformat(),
            "transaction_currency": "NIO",
            "include_charge": ids["charge_id"],
            f"item_code_{ids['charge_id']}": ids["service_code"],
            f"amount_{ids['charge_id']}": "100",
        },
    )

    assert response.status_code == 302
    with env.app.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="FRT-2686-02")).scalar_one()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        with audit_actor(actor.id, actor.name), approved_execution(invoice, actor.id):
            submit_document(invoice)
        database.session.commit()

        assert invoice.docstatus == 1
        entries = database.session.execute(select(GLEntry).filter_by(voucher_id=invoice.id)).scalars().all()
        pending_debits = {
            Decimal(str(entry.debit or "0"))
            for entry in entries
            if entry.account_id == ids["pending_account_id"] and Decimal(str(entry.debit or "0")) > 0
        }
        assert pending_debits == {Decimal("100.00")}
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=invoice.id)).scalars().all() == []


def test_recepcion_vinculada_relaciona_sus_lineas_con_el_expediente(entorno_contable_aislado):
    """La recepción heredada del expediente relaciona sus líneas una sola vez."""
    from cacao_accounting.compras.services import _link_receipt_lines_to_landed_cost

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=True)
    with env.app.app_context():
        receipt = database.session.get(PurchaseReceipt, ids["receipt_id"])
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        receipt_item = database.session.execute(
            select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)
        ).scalar_one()
        landed_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        order_item_id = database.session.execute(
            select(PurchaseOrderItem.id).filter_by(purchase_order_id=landed.purchase_order_id)
        ).scalar_one()
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=landed.purchase_order_id,
                source_item_id=order_item_id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=receipt_item.qty,
                qty_in_base_uom=receipt_item.qty,
                uom=receipt_item.uom,
                rate=receipt_item.rate,
                amount=receipt_item.amount,
                relation_type="receipt",
                status="active",
            )
        )
        database.session.flush()

        _link_receipt_lines_to_landed_cost(receipt, landed)
        _link_receipt_lines_to_landed_cost(receipt, landed)
        database.session.flush()

        relations = (
            database.session.execute(
                select(DocumentRelation).where(
                    DocumentRelation.source_type == "import_landed_cost",
                    DocumentRelation.target_type == "purchase_receipt",
                    DocumentRelation.target_item_id == receipt_item.id,
                )
            )
            .scalars()
            .all()
        )
        assert len(relations) == 1
        assert relations[0].source_item_id == landed_item.id
        database.session.rollback()


def test_factura_de_cargos_aplica_plantilla_explicita(entorno_contable_aislado):
    """#2740: la plantilla elegida se aplica y el total refleja su impuesto."""
    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        iva_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2105")).scalar_one()
        tax = Tax(
            name="IVA 15 cargos explícito",
            rate=Decimal("15"),
            tax_type="percentage",
            applies_to="purchase",
            account_id=iva_account.id,
            is_active=True,
        )
        database.session.add(tax)
        database.session.flush()
        template = TaxTemplate(
            name="IVA cargos explícito", company="cacao", template_type="buying", currency="NIO", is_active=True
        )
        database.session.add(template)
        database.session.flush()
        database.session.add(
            TaxTemplateItem(
                tax_template_id=template.id,
                tax_id=tax.id,
                sequence=10,
                calculation_base="net_document",
                behavior="additive",
            )
        )
        database.session.commit()
        supplier_id = str(charge.supplier_id)
        charge_amount = Decimal(str(charge.amount))
        template_id = str(template.id)
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id, auth_version = str(admin.id), admin.auth_version
        client = env.app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = admin_id
            session["_auth_version"] = auth_version
            session["_fresh"] = True

    response = client.post(
        f"/buying/import-landed-cost/{ids['landed_cost_id']}/invoice",
        data={
            "supplier_id": supplier_id,
            "supplier_invoice_no": "TAX-2740-01",
            "posting_date": FECHA.isoformat(),
            "transaction_currency": "NIO",
            "include_charge": ids["charge_id"],
            f"item_code_{ids['charge_id']}": ids["service_code"],
            f"amount_{ids['charge_id']}": str(charge_amount),
            "tax_template_id": template_id,
        },
    )

    assert response.status_code == 302
    with env.app.app_context():
        invoice = database.session.execute(select(PurchaseInvoice).filter_by(supplier_invoice_no="TAX-2740-01")).scalar_one()
        assert invoice.tax_template_id == template_id
        assert invoice.tax_total == Decimal("15.00")
        assert invoice.grand_total == Decimal("115.00")
        summary = database.session.execute(
            select(DocumentTaxSummary).filter_by(document_type="purchase_invoice", document_id=invoice.id)
        ).scalar_one()
        assert summary.document_tax_total == Decimal("15.00")


def test_linea_excluida_del_embarque_no_bloquea_el_prorrateo(entorno_contable_aislado):
    """Una línea no recibida del expediente no participa ni bloquea el embarque (#2741).

    La relación OC→ILC de la línea excluida queda revertida por la recepción;
    el prorrateo debe cubrir solo las líneas recibidas y dejar pendiente el
    cargo de la otra.
    """
    from cacao_accounting.accounting_engine.document_builders import _receipt_landed_cost_costs

    env = entorno_contable_aislado
    ids = _crear_flujo(env, con_recepcion=False)
    with env.app.app_context():
        landed = database.session.get(ImportLandedCost, ids["landed_cost_id"])
        assert landed is not None
        original_item = database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed.id)
        ).scalar_one()
        charge = database.session.get(ImportLandedCostCharge, ids["charge_id"])
        supplier = database.session.get(Party, landed.supplier_id)
        warehouse = database.session.execute(select(Warehouse).filter_by(code=ids["warehouse_code"])).scalar_one()
        assert charge is not None and supplier is not None and warehouse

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
                relation_type="shipment",
                status="reverted",
            )
        )
        receipt, receipt_item = _partial_receipt_for_landed_item(
            landed, original_item, supplier, warehouse, date(2026, 5, 15), Decimal("10"), Decimal("600")
        )
        allocations, total = _receipt_landed_cost_costs(receipt, [receipt_item])

    assert total > Decimal("0")
    assert {str(row["item_line_id"]) for row in allocations} == {str(receipt_item.id)}
