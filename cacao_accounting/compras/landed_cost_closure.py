# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Prepare auditable snapshots for final billing of import charges."""

import json
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.database import (
    Accounts,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    ImportLandedCostChargeTarget,
    ImportLandedCostItem,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    StockValuationLayer,
    database,
)
from cacao_accounting.document_flow import lock_document_flow_document
from cacao_accounting.document_flow.context import company_currency
from cacao_accounting.i18n import _


def _charge_invoice_rows(charge: ImportLandedCostCharge, shipment: ImportLandedCost, posting_date: date) -> list:
    """Read posted invoice lines while enforcing the shipment and supplier boundary."""
    rows = database.session.execute(
        select(PurchaseInvoiceItem, PurchaseInvoice)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
        .where(
            PurchaseInvoiceItem.import_landed_cost_charge_id == charge.id,
            PurchaseInvoiceItem.is_superseded.is_(False),
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoice.is_return.is_(False),
            PurchaseInvoice.posting_date <= posting_date,
        )
        .order_by(PurchaseInvoice.posting_date, PurchaseInvoice.id, PurchaseInvoiceItem.id)
    ).all()
    for _item, invoice in rows:
        if (
            invoice.company != shipment.company
            or invoice.import_landed_cost_id != shipment.id
            or invoice.supplier_id != charge.supplier_id
            or invoice.base_currency != shipment.base_currency
        ):
            raise ValueError(_("La factura del cargo no coincide con la compañía, el expediente o el proveedor."))
    return list(rows)


def _charge_invoice_snapshot(rows: list) -> tuple[list[dict[str, str]], Decimal]:
    """Preserve invoice identities, currency rates and amounts in the closure."""
    snapshot = []
    total = Decimal("0")
    for item, invoice in rows:
        if (
            not invoice.transaction_currency
            or not invoice.base_currency
            or Decimal(str(invoice.exchange_rate or "0")) <= 0
            or item.base_amount is None
            or item.amount is None
        ):
            raise ValueError(_("La factura del cargo no tiene una moneda o tasa válida para el cierre."))
        amount = Decimal(str(item.base_amount))
        total += amount
        snapshot.append(
            {
                "invoice_id": str(invoice.id),
                "invoice_item_id": str(item.id),
                "posting_date": str(invoice.posting_date),
                "currency": str(invoice.transaction_currency),
                "base_currency": str(invoice.base_currency),
                "exchange_rate": str(invoice.exchange_rate),
                "amount": str(item.amount),
                "base_amount": str(item.base_amount),
            }
        )
    return snapshot, total


def _capitalized_receipt_charge_amount(
    charge: ImportLandedCostCharge,
    shipment: ImportLandedCost,
    posting_date: date,
    currency: str,
) -> Decimal:
    """Return this charge's functional amount already materialized by posted receipts."""
    from cacao_accounting.accounting_engine.document_builders import (
        _allocation_detail_amount,
        _landed_cost_receipt_rows,
        _receipt_amount_in_functional_currency,
    )

    receipt_rows = _landed_cost_receipt_rows(shipment, posting_date)
    return sum(
        (
            _receipt_amount_in_functional_currency(
                receipt,
                _allocation_detail_amount(allocation, str(charge.id)),
                currency,
            )
            for receipt, _receipt_item, _relation, allocation in receipt_rows
        ),
        Decimal("0"),
    )


def prepare_charge_closure(charge_id: str, posting_date: date) -> ImportLandedCostChargeClosure:
    """Prepare a draft in the caller's transaction after the caller authorizes its company."""
    charge = database.session.get(ImportLandedCostCharge, charge_id)
    shipment = database.session.get(ImportLandedCost, charge.import_landed_cost_id) if charge else None
    if charge is None or shipment is None or shipment.docstatus != 1:
        raise ValueError(_("El cargo debe pertenecer a un expediente de importación aprobado."))
    lock_document_flow_document("import_landed_cost", shipment.id)
    charge = database.session.execute(
        select(ImportLandedCostCharge).where(ImportLandedCostCharge.id == charge_id).with_for_update()
    ).scalar_one()
    currency = company_currency(shipment.company)
    if not currency or shipment.base_currency != currency:
        raise ValueError(_("El cierre del cargo requiere la moneda funcional de la compañía."))
    rows = _charge_invoice_rows(charge, shipment, posting_date)
    snapshot, invoiced = _charge_invoice_snapshot(rows)
    recognized = _capitalized_receipt_charge_amount(charge, shipment, posting_date, currency)
    previous = database.session.execute(
        select(ImportLandedCostChargeClosure)
        .where(
            ImportLandedCostChargeClosure.charge_id == charge.id,
            ImportLandedCostChargeClosure.company == shipment.company,
            ImportLandedCostChargeClosure.docstatus == 1,
        )
        .order_by(ImportLandedCostChargeClosure.posting_date.desc(), ImportLandedCostChargeClosure.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    snapshot_json = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    if previous and previous.posting_date <= posting_date and previous.invoice_lines_snapshot == snapshot_json:
        return previous
    previous_id = previous.id if previous else None
    draft = database.session.execute(
        select(ImportLandedCostChargeClosure)
        .where(
            ImportLandedCostChargeClosure.charge_id == charge.id,
            ImportLandedCostChargeClosure.company == shipment.company,
            ImportLandedCostChargeClosure.docstatus == 0,
            ImportLandedCostChargeClosure.previous_closure_id == previous_id,
            ImportLandedCostChargeClosure.posting_date == posting_date,
            ImportLandedCostChargeClosure.invoice_lines_snapshot == snapshot_json,
            ImportLandedCostChargeClosure.recognized_base_amount == quantize_currency_amount(recognized, currency),
        )
        .order_by(ImportLandedCostChargeClosure.id)
        .limit(1)
    ).scalar_one_or_none()
    if draft:
        return draft
    previous_total = Decimal(str(previous.invoiced_base_amount)) if previous else recognized
    closure = ImportLandedCostChargeClosure(
        company=shipment.company,
        charge_id=charge.id,
        previous_closure_id=previous_id,
        posting_date=posting_date,
        document_date=posting_date,
        transaction_currency=currency,
        base_currency=currency,
        exchange_rate=Decimal("1"),
        invoice_lines_snapshot=snapshot_json,
        recognized_base_amount=quantize_currency_amount(recognized, currency),
        invoiced_base_amount=quantize_currency_amount(invoiced, currency),
        adjustment_base_amount=quantize_currency_amount(invoiced - previous_total, currency),
        docstatus=0,
    )
    database.session.add(closure)
    database.session.flush()
    return closure


def _closure_item_contexts(rows, shipment: ImportLandedCost, charge: ImportLandedCostCharge, currency: str):
    """Build landed-cost engine inputs for receipt lines targeted by one charge."""
    landed_items = {
        str(item.id): item
        for item in database.session.execute(
            select(ImportLandedCostItem).filter_by(import_landed_cost_id=shipment.id)
        ).scalars()
    }
    target_item_id = database.session.execute(
        select(ImportLandedCostChargeTarget.import_landed_cost_item_id).filter_by(charge_id=charge.id)
    ).scalar_one_or_none()
    contexts = []
    for receipt, receipt_item, relation, _allocation in rows:
        if target_item_id and str(relation.source_item_id) != str(target_item_id):
            continue
        landed_item = landed_items.get(str(relation.source_item_id))
        contexts.append(_closure_receipt_item_context(receipt, receipt_item, relation, landed_item, currency))
    return contexts


def _closure_receipt_item_context(receipt, receipt_item, relation, landed_item, currency):
    """Build one engine item context from a posted receipt line and its shipment line."""
    from cacao_accounting.accounting_engine.common.context import ItemContext
    from cacao_accounting.accounting_engine.document_builders import _receipt_amount_in_functional_currency

    quantity = Decimal(str(relation.qty_in_base_uom or receipt_item.qty_in_base_uom or receipt_item.qty or "0"))
    goods_amount = _receipt_amount_in_functional_currency(
        receipt,
        Decimal(str(receipt_item.base_amount or receipt_item.amount or "0")),
        currency,
    )
    return ItemContext(
        line_id=str(receipt_item.id),
        item_id=str(receipt_item.item_code),
        description=receipt_item.item_name or str(receipt_item.item_code),
        quantity=quantity,
        unit_price=goods_amount / quantity if quantity else Decimal("0"),
        gross_amount=goods_amount,
        net_amount=goods_amount,
        uom=receipt_item.uom or "unit",
        weight=Decimal(str(landed_item.weight or "0")) if landed_item else Decimal("0"),
        volume=Decimal(str(landed_item.volume or "0")) if landed_item else Decimal("0"),
    )


def _closure_allocation_amounts(result, charge: ImportLandedCostCharge) -> dict[str, Decimal]:
    """Read the charge's apportioned amount from each engine result line."""
    return {
        allocation.item_line_id: sum(
            (
                Decimal(str(rule["amount"]))
                for rule in allocation.allocated_costs
                if str(rule.get("source_rule_id")) == str(charge.id)
            ),
            Decimal("0"),
        )
        for allocation in result.allocations
    }


def _target_charge_allocations(
    rows: list[tuple],
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
    amount: Decimal,
    currency: str,
) -> dict[str, Decimal]:
    """Allocate the definitive charge to received lines with the landed-cost engine."""
    from cacao_accounting.accounting_engine.landed_cost.engine import LandedCostEngine

    contexts = _closure_item_contexts(rows, shipment, charge, currency)
    if not contexts:
        if amount:
            raise ValueError(_("El cierre requiere una recepción contabilizada del expediente."))
        return {}
    result = LandedCostEngine().calculate(
        contexts,
        [],
        [
            {
                "source_rule_id": str(charge.id),
                "concept": charge.concept,
                "amount": amount,
                "allocation_method": charge.allocation_method or shipment.allocation_method,
            }
        ],
        allocation_method=shipment.allocation_method or "by_value",
    )
    if result.errors:
        raise ValueError("; ".join(result.errors))
    return _closure_allocation_amounts(result, charge)


def _previous_closure_targets(
    closure: ImportLandedCostChargeClosure,
    rows: list[tuple],
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
    currency: str,
) -> dict[str, Decimal] | None:
    """Return the preceding posted closure's line allocations, when one exists."""
    if not closure.previous_closure_id:
        return None
    previous = database.session.get(ImportLandedCostChargeClosure, closure.previous_closure_id)
    if previous is None or previous.docstatus != 1:
        return None
    return _target_charge_allocations(
        rows,
        shipment,
        charge,
        Decimal(str(previous.invoiced_base_amount or "0")),
        currency,
    )


def _require_full_receipt(shipment: ImportLandedCost, rows: list[tuple]) -> None:
    """Reject a final billing closure while any planned quantity is unreceived."""
    from cacao_accounting.accounting_engine.document_builders import _landed_cost_order_item_relations

    landed_items, relation_by_item = _landed_cost_order_item_relations(shipment)
    received: dict[str, Decimal] = {}
    for _receipt, _receipt_item, relation, _allocation in rows:
        key = str(relation.source_item_id)
        received[key] = received.get(key, Decimal("0")) + Decimal(str(relation.qty_in_base_uom or "0"))
    for landed_item in landed_items:
        planned = Decimal(str(relation_by_item[str(landed_item.id)].qty_in_base_uom or "0"))
        if received.get(str(landed_item.id), Decimal("0")) < planned:
            raise ValueError(_("El cierre requiere recibir la totalidad de la mercancía del expediente."))


def _closure_consumed_ratio(
    receipt,
    receipt_item,
    allocation,
    posting_date: date,
    currency: str,
) -> tuple[Decimal, dict[str, Decimal]]:
    """Measure how much of the received layer left each warehouse."""
    from cacao_accounting.accounting_engine.document_builders import (
        _receipt_amount_in_functional_currency,
        _receipt_item_consumed_quantity_ratio,
    )
    from cacao_accounting.contabilidad.posting_service import (
        _decimal_value,
        _landed_cost_consumption,
        _remaining_receipt_landed_costs,
    )

    layer = database.session.get(StockValuationLayer, allocation.stock_valuation_layer_id) if allocation else None
    if layer is None or _decimal_value(layer.stock_value_difference) <= 0:
        return _receipt_item_consumed_quantity_ratio(receipt, receipt_item, posting_date), {}
    if _decimal_value(layer.qty) > 0:
        basis = _receipt_amount_in_functional_currency(receipt, _decimal_value(allocation.allocated_amount), currency)
        if basis > 0:
            remaining_by_warehouse = _remaining_receipt_landed_costs(layer, posting_date)
            remaining = sum(remaining_by_warehouse.values(), Decimal("0"))
            ratio = min(max(Decimal("1") - remaining / basis, Decimal("0")), Decimal("1"))
            return ratio, remaining_by_warehouse
        return _receipt_item_consumed_quantity_ratio(receipt, receipt_item, posting_date), {}
    consumed, _consumers = _landed_cost_consumption(layer)
    basis = _decimal_value(layer.stock_value_difference)
    if consumed > 0 and basis > 0:
        return min(max(consumed / basis, Decimal("0")), Decimal("1")), {}
    return _receipt_item_consumed_quantity_ratio(receipt, receipt_item, posting_date), {}


def _closure_adjustment_lines(
    closure: ImportLandedCostChargeClosure,
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
    pending_account: Accounts,
    currency: str,
) -> tuple[dict[tuple[str, str, str], Decimal], list[dict]]:
    """Split the incremental billing difference between stock and cost of sales."""
    from cacao_accounting.accounting_engine.document_builders import (
        _append_landed_cost_warehouse_adjustments,
        _landed_cost_receipt_rows,
    )
    from cacao_accounting.contabilidad.posting_service import _account_id_for_item

    rows = _landed_cost_receipt_rows(shipment, closure.posting_date)
    _require_full_receipt(shipment, rows)
    if not rows:
        raise ValueError(_("El cierre requiere una recepción contabilizada del expediente."))
    target_allocations = _target_charge_allocations(
        rows,
        shipment,
        charge,
        Decimal(str(closure.invoiced_base_amount or "0")),
        currency,
    )
    previous_targets = _previous_closure_targets(closure, rows, shipment, charge, currency)
    adjustments: dict[tuple[str, str, str], Decimal] = {}
    stock_adjustments: list[dict] = []
    from cacao_accounting.accounting_engine.document_builders import (
        _allocation_detail_amount,
        _receipt_amount_in_functional_currency,
    )

    for receipt, receipt_item, _relation, allocation in rows:
        if previous_targets is not None:
            recognized = previous_targets.get(str(receipt_item.id), Decimal("0"))
        else:
            recognized = _receipt_amount_in_functional_currency(
                receipt,
                _allocation_detail_amount(allocation, str(charge.id)),
                currency,
            )
        share = quantize_currency_amount(target_allocations.get(str(receipt_item.id), Decimal("0")) - recognized, currency)
        if not share:
            continue
        consumed_ratio, remaining_by_warehouse = _closure_consumed_ratio(
            receipt, receipt_item, allocation, closure.posting_date, currency
        )
        consumed = quantize_currency_amount(share * consumed_ratio, currency)
        inventory = share - consumed
        if inventory:
            _append_landed_cost_warehouse_adjustments(
                closure,
                receipt_item,
                charge,
                inventory,
                remaining_by_warehouse,
                currency,
                adjustments,
                stock_adjustments,
            )
        if consumed:
            cogs_account_id = _account_id_for_item(receipt_item, str(closure.company), "cogs")
            if not cogs_account_id:
                raise ValueError(_("Falta la cuenta de costo del artículo para ajustar unidades ya consumidas."))
            side = "debit" if consumed > 0 else "credit"
            key = (str(cogs_account_id), side, f"{receipt_item.item_code} - {charge.concept}")
            adjustments[key] = adjustments.get(key, Decimal("0")) + abs(consumed)
        offset_side = "credit" if share > 0 else "debit"
        key = (
            str(pending_account.id),
            offset_side,
            f"{receipt_item.item_code} - {charge.concept} - {_('Ajuste de costo facturado')}",
        )
        adjustments[key] = adjustments.get(key, Decimal("0")) + abs(share)
    return adjustments, stock_adjustments


def _closure_invoice_ids(closure: ImportLandedCostChargeClosure) -> set[str]:
    """Invoice identifiers recorded in a closure snapshot."""
    try:
        snapshot = json.loads(closure.invoice_lines_snapshot or "[]")
    except (TypeError, json.JSONDecodeError):
        return set()
    if not isinstance(snapshot, list):
        return set()
    return {str(row.get("invoice_id")) for row in snapshot if isinstance(row, dict) and row.get("invoice_id")}


def _charge_invoice_closure_ids(invoice_id: str) -> list[str]:
    """Return the posted closures including one of this invoice's charge lines."""
    charge_ids = {
        str(charge_id)
        for charge_id in database.session.execute(
            select(PurchaseInvoiceItem.import_landed_cost_charge_id).where(
                PurchaseInvoiceItem.purchase_invoice_id == invoice_id,
                PurchaseInvoiceItem.is_superseded.is_(False),
            )
        ).scalars()
        if charge_id
    }
    if not charge_ids:
        return []
    closures = (
        database.session.execute(
            select(ImportLandedCostChargeClosure).where(
                ImportLandedCostChargeClosure.charge_id.in_(charge_ids),
                ImportLandedCostChargeClosure.docstatus == 1,
            )
        )
        .scalars()
        .all()
    )
    return [closure.id for closure in closures if invoice_id in _closure_invoice_ids(closure)]


def _assert_closure_is_current(
    closure: ImportLandedCostChargeClosure, charge: ImportLandedCostCharge, shipment: ImportLandedCost
) -> None:
    """Reject a closure whose snapshot or predecessor no longer matches the ledger."""
    current_rows = _charge_invoice_rows(charge, shipment, closure.posting_date)
    current_snapshot, _current_total = _charge_invoice_snapshot(current_rows)
    current_snapshot_json = json.dumps(current_snapshot, ensure_ascii=False, sort_keys=True)
    if current_snapshot_json != closure.invoice_lines_snapshot:
        raise ValueError(_("El cierre está obsoleto; prepárelo nuevamente con las facturas vigentes."))
    currency = company_currency(closure.company)
    current_recognized = _capitalized_receipt_charge_amount(charge, shipment, closure.posting_date, currency)
    if quantize_currency_amount(current_recognized, currency) != closure.recognized_base_amount:
        raise ValueError(_("El cierre está obsoleto; cambiaron los importes capitalizados en las recepciones."))
    latest_posted = database.session.execute(
        select(ImportLandedCostChargeClosure)
        .where(
            ImportLandedCostChargeClosure.charge_id == closure.charge_id,
            ImportLandedCostChargeClosure.company == closure.company,
            ImportLandedCostChargeClosure.docstatus == 1,
            ImportLandedCostChargeClosure.id != closure.id,
        )
        .order_by(ImportLandedCostChargeClosure.posting_date.desc(), ImportLandedCostChargeClosure.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    latest_posted_id = str(latest_posted.id) if latest_posted is not None else None
    if closure.previous_closure_id != latest_posted_id:
        raise ValueError(_("El cierre está obsoleto; cambió el cierre contabilizado anterior del cargo."))


def post_charge_closure(
    closure: ImportLandedCostChargeClosure,
    ledger_code: str | None = None,
) -> ImportLandedCostChargeClosure:
    """Post one prepared closure as new GL and stock evidence."""
    from cacao_accounting.accounting_engine.document_builders import (
        _company_defaults,
        _validated_landed_cost_pending_account,
    )
    from cacao_accounting.contabilidad.posting_service import (
        GLEntryParams,
        _add_entries,
        _create_gl_entry,
        _document_contexts,
        _group_landed_cost_invoice_adjustments,
        _persist_landed_cost_invoice_adjustment,
    )

    charge = database.session.get(ImportLandedCostCharge, closure.charge_id)
    shipment = database.session.get(ImportLandedCost, charge.import_landed_cost_id) if charge else None
    if charge is None or shipment is None:
        raise ValueError(_("El cierre no pertenece a un expediente de importación válido."))
    lock_document_flow_document("import_landed_cost", str(shipment.id))
    database.session.refresh(closure)
    database.session.refresh(charge)
    database.session.refresh(shipment)
    if closure.docstatus != 0:
        raise ValueError(_("Solo se puede contabilizar un cierre en borrador."))
    if closure.company != shipment.company or shipment.docstatus != 1:
        raise ValueError(_("El cierre debe pertenecer a un expediente aprobado de la misma compañía."))
    currency = company_currency(closure.company)
    if not currency or closure.base_currency != currency:
        raise ValueError(_("El cierre requiere la moneda funcional de la compañía."))
    _assert_closure_is_current(closure, charge, shipment)
    pending_account = _validated_landed_cost_pending_account(_company_defaults(closure.company), closure.company)
    adjustments, stock_adjustments = _closure_adjustment_lines(closure, shipment, charge, pending_account, currency)
    closure.voucher_type = "import_landed_cost"
    closure.voucher_id = closure.id
    entries = []
    for context in _document_contexts(closure, ledger_code=ledger_code):
        for (account_id, side, description), amount in adjustments.items():
            entries.append(
                _create_gl_entry(
                    context=context,
                    params=GLEntryParams(
                        account_id=account_id,
                        debit=amount if side == "debit" else Decimal("0"),
                        credit=amount if side == "credit" else Decimal("0"),
                        entry_remarks=description,
                    ),
                )
            )
    _add_entries(entries)
    grouped = _group_landed_cost_invoice_adjustments(stock_adjustments)
    for (receipt_item_id, warehouse), payload in grouped.items():
        _persist_landed_cost_invoice_adjustment(closure, receipt_item_id, warehouse, payload)
    closure.docstatus = 1
    database.session.flush()
    return closure


def cancel_charge_closure(
    closure: ImportLandedCostChargeClosure,
    *,
    reason: str,
    cancellation_date: date,
    actor_user_id: str | None = None,
) -> ImportLandedCostChargeClosure:
    """Reverse a posted closure through the audited cancellation service."""
    from cacao_accounting.contabilidad.posting_service import cancel_document

    if closure.docstatus != 1:
        raise ValueError(_("Solo se puede anular un cierre contabilizado."))
    charge = database.session.get(ImportLandedCostCharge, closure.charge_id)
    if charge is None:
        raise ValueError(_("El cierre no pertenece a un expediente de importación válido."))
    lock_document_flow_document("import_landed_cost", str(charge.import_landed_cost_id))
    cancel_document(
        closure,
        reason=reason,
        actor_user_id=actor_user_id,
        cancellation_date=cancellation_date,
    )
    return closure
