# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Prepare auditable snapshots for final billing of import charges."""

import json
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select

from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.database import (
    Accounts,
    ImportLandedCost,
    ImportLandedCostAdministrativeClosure,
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


def _is_credit_note_invoice(invoice: PurchaseInvoice) -> bool:
    """Return whether a posted charge invoice row is a supplier credit note."""
    return bool(getattr(invoice, "is_return", False) or getattr(invoice, "document_type", None) == "purchase_credit_note")


def _charge_invoice_rows(charge: ImportLandedCostCharge, shipment: ImportLandedCost, posting_date: date) -> list:
    """Read posted invoice and credit-note lines within the shipment boundary."""
    rows = database.session.execute(
        select(PurchaseInvoiceItem, PurchaseInvoice)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
        .where(
            PurchaseInvoiceItem.import_landed_cost_charge_id == charge.id,
            PurchaseInvoiceItem.is_superseded.is_(False),
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoice.document_type.in_(("purchase_invoice", "purchase_credit_note", "purchase_debit_note")),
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
    """Preserve signed invoice identities, currency rates and amounts in the closure."""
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
        is_credit_note = _is_credit_note_invoice(invoice)
        sign = Decimal("-1") if is_credit_note else Decimal("1")
        amount = Decimal(str(item.amount)) * sign
        base_amount = Decimal(str(item.base_amount)) * sign
        total += base_amount
        snapshot.append(
            {
                "invoice_id": str(invoice.id),
                "invoice_item_id": str(item.id),
                "document_type": str(getattr(invoice, "document_type", None) or "purchase_invoice"),
                "is_credit_note": is_credit_note,
                "posting_date": str(invoice.posting_date),
                "currency": str(invoice.transaction_currency),
                "base_currency": str(invoice.base_currency),
                "exchange_rate": str(invoice.exchange_rate),
                "amount": str(amount),
                "base_amount": str(base_amount),
            }
        )
    return snapshot, total


def _closure_snapshot_rows(closure: ImportLandedCostChargeClosure) -> list[dict]:
    """Read the JSON invoice snapshot of one closure without trusting its shape."""
    try:
        snapshot = json.loads(closure.invoice_lines_snapshot or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(snapshot, list):
        return []
    return [row for row in snapshot if isinstance(row, dict)]


def _snapshot_pending_total(rows: list[dict]) -> Decimal:
    """Return debit invoice total that reconciles the landed-cost pending account."""
    total = Decimal("0")
    for row in rows:
        if row.get("is_credit_note"):
            continue
        try:
            total += Decimal(str(row.get("base_amount", "0")))
        except Exception:  # nosec B110 - ignorar snapshots históricos con importes corruptos
            continue
    return total


def _closure_pending_invoiced_amount(closure: ImportLandedCostChargeClosure) -> Decimal:
    """Pending-account invoice total of a closure, excluding direct-expense credit notes."""
    rows = _closure_snapshot_rows(closure)
    if rows:
        return _snapshot_pending_total(rows)
    return Decimal(str(closure.invoiced_base_amount or "0"))


def _pending_charge_invoices(charge: ImportLandedCostCharge, shipment: ImportLandedCost) -> list[PurchaseInvoice]:
    """Return draft supplier invoices linked to a charge (never treated as zero)."""
    return list(
        database.session.execute(
            select(PurchaseInvoice)
            .join(PurchaseInvoiceItem, PurchaseInvoiceItem.purchase_invoice_id == PurchaseInvoice.id)
            .where(
                PurchaseInvoiceItem.import_landed_cost_charge_id == charge.id,
                PurchaseInvoiceItem.is_superseded.is_(False),
                PurchaseInvoice.import_landed_cost_id == shipment.id,
                PurchaseInvoice.docstatus == 0,
                PurchaseInvoice.is_return.is_(False),
            )
            .distinct()
            .order_by(PurchaseInvoice.id)
        )
        .scalars()
        .all()
    )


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


def prepare_charge_closure(
    charge_id: str,
    posting_date: date,
    *,
    allow_pending_invoices: bool = False,
) -> ImportLandedCostChargeClosure:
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
    if not allow_pending_invoices and _pending_charge_invoices(charge, shipment):
        raise ValueError(
            _(
                "Existe una factura en borrador del cargo; apruébela o cancélela antes de preparar el cierre "
                "o utilice el cierre administrativo."
            )
        )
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
    previous_total = _closure_pending_invoiced_amount(previous) if previous else recognized
    pending_invoiced = _snapshot_pending_total(snapshot)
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
        adjustment_base_amount=quantize_currency_amount(pending_invoiced - previous_total, currency),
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
        _closure_pending_invoiced_amount(previous),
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


def _expense_account_weights(
    closure: ImportLandedCostChargeClosure,
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
) -> dict[str, Decimal]:
    """Resolve service expense accounts for a billing reduction.

    Posted invoice and credit-note lines are preferred; a draft invoice is only
    inspected here when an explicit administrative closure authorized settling
    without a supplier bill. The company default expense account is the last
    fallback so missing item mappings still reject atomically.
    """
    from cacao_accounting.accounting_engine.document_builders import _company_defaults
    from cacao_accounting.contabilidad.posting_service import _account_id_for_item

    items = [item for item, _invoice in _charge_invoice_rows(charge, shipment, closure.posting_date)]
    if not items:
        items = list(
            database.session.execute(
                select(PurchaseInvoiceItem)
                .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
                .where(
                    PurchaseInvoiceItem.import_landed_cost_charge_id == charge.id,
                    PurchaseInvoiceItem.is_superseded.is_(False),
                    PurchaseInvoice.import_landed_cost_id == shipment.id,
                    PurchaseInvoice.docstatus == 0,
                    PurchaseInvoice.is_return.is_(False),
                )
                .order_by(PurchaseInvoice.id, PurchaseInvoiceItem.id)
            )
            .scalars()
            .all()
        )
    weights: dict[str, Decimal] = {}
    for item in items:
        account_id = _account_id_for_item(item, str(closure.company), "expense")
        if not account_id:
            raise ValueError(
                _("Falta la cuenta de gasto del artículo de servicio para registrar la diferencia de facturación.")
            )
        try:
            weight = abs(Decimal(str(getattr(item, "base_amount", None) or getattr(item, "amount", None) or "0")))
        except Exception:  # nosec B110 - un importe histórico inválido no invalida la cuenta resuelta
            weight = Decimal("0")
        weights[account_id] = weights.get(account_id, Decimal("0")) + (weight if weight > 0 else Decimal("1"))
    if weights:
        return weights
    defaults = _company_defaults(str(closure.company))
    fallback = getattr(defaults, "default_expense", None) if defaults is not None else None
    if fallback:
        return {str(fallback): Decimal("1")}
    raise ValueError(_("Falta la cuenta de gasto del artículo de servicio para registrar la diferencia de facturación."))


def _add_expense_adjustment(
    adjustments: dict[tuple[str, str, str], Decimal],
    closure: ImportLandedCostChargeClosure,
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
    pending_account: Accounts,
    amount: Decimal,
    currency: str,
) -> None:
    """Credit the service expense account and debit the pending account for a reduction."""
    if amount <= 0:
        return
    weights = _expense_account_weights(closure, shipment, charge)
    total_weight = sum(weights.values(), Decimal("0"))
    remaining = quantize_currency_amount(amount, currency)
    accounts = sorted(weights.items())
    for index, (account_id, weight) in enumerate(accounts):
        share = remaining if index == len(accounts) - 1 else quantize_currency_amount(amount * weight / total_weight, currency)
        remaining -= share
        if not share:
            continue
        key = (str(account_id), "credit", f"{charge.concept} - {_('Diferencia de factura final')}")
        adjustments[key] = adjustments.get(key, Decimal("0")) + share
    pending_key = (str(pending_account.id), "debit", f"{charge.concept} - {_('Diferencia de factura final')}")
    adjustments[pending_key] = adjustments.get(pending_key, Decimal("0")) + quantize_currency_amount(amount, currency)


def _closure_adjustment_lines(
    closure: ImportLandedCostChargeClosure,
    shipment: ImportLandedCost,
    charge: ImportLandedCostCharge,
    pending_account: Accounts,
    currency: str,
) -> tuple[dict[tuple[str, str, str], Decimal], list[dict]]:
    """Route a negative billing difference to expense and a positive one to stock/COGS."""
    from cacao_accounting.accounting_engine.document_builders import (
        _allocation_detail_amount,
        _append_landed_cost_warehouse_adjustments,
        _landed_cost_receipt_rows,
        _receipt_amount_in_functional_currency,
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
        _closure_pending_invoiced_amount(closure),
        currency,
    )
    previous_targets = _previous_closure_targets(closure, rows, shipment, charge, currency)
    line_shares: list[tuple] = []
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
        if share:
            line_shares.append((receipt, receipt_item, allocation, share))
    adjustments: dict[tuple[str, str, str], Decimal] = {}
    stock_adjustments: list[dict] = []
    total_adjustment = quantize_currency_amount(
        sum((share for _receipt, _item, _allocation, share in line_shares), Decimal("0")),
        currency,
    )
    if not total_adjustment:
        return adjustments, stock_adjustments
    if total_adjustment < 0:
        _add_expense_adjustment(adjustments, closure, shipment, charge, pending_account, abs(total_adjustment), currency)
        return adjustments, stock_adjustments
    for receipt, receipt_item, allocation, share in line_shares:
        if share < 0:
            _add_expense_adjustment(adjustments, closure, shipment, charge, pending_account, abs(share), currency)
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
            key = (str(cogs_account_id), "debit", f"{receipt_item.item_code} - {charge.concept}")
            adjustments[key] = adjustments.get(key, Decimal("0")) + abs(consumed)
        key = (
            str(pending_account.id),
            "credit",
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
    closure: ImportLandedCostChargeClosure,
    charge: ImportLandedCostCharge,
    shipment: ImportLandedCost,
    *,
    allow_pending_invoices: bool = False,
) -> None:
    """Reject a closure whose snapshot or predecessor no longer matches the ledger."""
    if not allow_pending_invoices and _pending_charge_invoices(charge, shipment):
        raise ValueError(
            _(
                "El cierre está obsoleto; existe una factura en borrador del cargo. "
                "Apruébela o cancélela, o utilice el cierre administrativo."
            )
        )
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
    *,
    allow_pending_invoices: bool = False,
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
    _assert_closure_is_current(
        closure,
        charge,
        shipment,
        allow_pending_invoices=allow_pending_invoices,
    )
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


def shipment_is_administratively_closed(landed_cost_id: str) -> bool:
    """Return whether the shipment already has a posted administrative closure."""
    return (
        database.session.execute(
            select(ImportLandedCostAdministrativeClosure.id)
            .where(
                ImportLandedCostAdministrativeClosure.import_landed_cost_id == landed_cost_id,
                ImportLandedCostAdministrativeClosure.docstatus == 1,
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def assert_shipment_allows_new_invoice(landed_cost_id: str) -> None:
    """Reject new charge invoices after an administrative closure."""
    if shipment_is_administratively_closed(landed_cost_id):
        raise ValueError(_("El expediente está cerrado administrativamente; no se pueden agregar nuevas facturas de cargos."))


def _shipment_charges(landed_cost_id: str) -> list[ImportLandedCostCharge]:
    """Load the charges of one shipment in deterministic order."""
    return list(
        database.session.execute(
            select(ImportLandedCostCharge)
            .where(ImportLandedCostCharge.import_landed_cost_id == landed_cost_id)
            .order_by(ImportLandedCostCharge.concept, ImportLandedCostCharge.id)
        )
        .scalars()
        .all()
    )


def _latest_charge_closure(charge: ImportLandedCostCharge, company: str) -> ImportLandedCostChargeClosure | None:
    """Return the latest posted billing closure of one charge."""
    return database.session.execute(
        select(ImportLandedCostChargeClosure)
        .where(
            ImportLandedCostChargeClosure.charge_id == charge.id,
            ImportLandedCostChargeClosure.company == company,
            ImportLandedCostChargeClosure.docstatus == 1,
        )
        .order_by(ImportLandedCostChargeClosure.posting_date.desc(), ImportLandedCostChargeClosure.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _draft_invoices_for_shipment(shipment: ImportLandedCost) -> list[PurchaseInvoice]:
    """List draft supplier invoices tied to the shipment or one of its charges."""
    charge_ids = select(ImportLandedCostCharge.id).where(ImportLandedCostCharge.import_landed_cost_id == shipment.id)
    charge_item_invoices = select(PurchaseInvoiceItem.purchase_invoice_id).where(
        PurchaseInvoiceItem.import_landed_cost_charge_id.in_(charge_ids)
    )
    return list(
        database.session.execute(
            select(PurchaseInvoice)
            .where(
                PurchaseInvoice.docstatus == 0,
                PurchaseInvoice.is_return.is_(False),
                or_(
                    PurchaseInvoice.import_landed_cost_id == shipment.id,
                    PurchaseInvoice.id.in_(charge_item_invoices),
                ),
            )
            .order_by(PurchaseInvoice.id)
        )
        .scalars()
        .all()
    )


def _shipment_obligations(shipment: ImportLandedCost, posting_date: date) -> dict:
    """Identify pending charges, draft bills and amounts before closing administratively."""
    currency = company_currency(shipment.company)
    if not currency or shipment.base_currency != currency:
        raise ValueError(_("El cierre administrativo requiere la moneda funcional de la compañía."))
    charges = _shipment_charges(str(shipment.id))
    charge_states: list[dict] = []
    draft_invoices = _draft_invoices_for_shipment(shipment)
    posted_invoice_ids: set[str] = set()
    for charge in charges:
        rows = _charge_invoice_rows(charge, shipment, posting_date)
        posted_invoice_ids.update(str(invoice.id) for _item, invoice in rows)
        snapshot, net_invoiced = _charge_invoice_snapshot(rows)
        pending_invoiced = _snapshot_pending_total(snapshot)
        recognized = _capitalized_receipt_charge_amount(charge, shipment, posting_date, currency)
        previous = _latest_charge_closure(charge, str(shipment.company))
        previous_total = _closure_pending_invoiced_amount(previous) if previous is not None else recognized
        pending_adjustment = quantize_currency_amount(pending_invoiced - previous_total, currency)
        drafts = _pending_charge_invoices(charge, shipment)
        charge_states.append(
            {
                "charge_id": str(charge.id),
                "concept": charge.concept,
                "recognized_base_amount": str(quantize_currency_amount(recognized, currency)),
                "invoiced_base_amount": str(quantize_currency_amount(net_invoiced, currency)),
                "adjustment_base_amount": str(pending_adjustment),
                "draft_invoice_ids": [str(invoice.id) for invoice in drafts],
                "has_posted_invoice": bool(pending_invoiced),
            }
        )
    requires_confirmation = bool(draft_invoices) or any(
        Decimal(row["adjustment_base_amount"]) != 0
        or (Decimal(row["recognized_base_amount"]) != 0 and not row["has_posted_invoice"])
        for row in charge_states
    )
    return {
        "company": shipment.company,
        "shipment_id": str(shipment.id),
        "posting_date": str(posting_date),
        "charges": charge_states,
        "draft_invoices": [
            {"id": str(invoice.id), "document_no": invoice.document_no or str(invoice.id)} for invoice in draft_invoices
        ],
        "posted_invoice_ids": sorted(posted_invoice_ids),
        "requires_confirmation": requires_confirmation,
    }


def inspect_administrative_closure(shipment: ImportLandedCost, posting_date: date | None = None) -> dict:
    """Describe the administrative closure state and pending obligations for the UI."""
    closure = database.session.execute(
        select(ImportLandedCostAdministrativeClosure)
        .where(ImportLandedCostAdministrativeClosure.import_landed_cost_id == shipment.id)
        .limit(1)
    ).scalar_one_or_none()
    effective_date = posting_date or date.today()
    obligations: dict = {
        "charges": [],
        "draft_invoices": [],
        "posted_invoice_ids": [],
        "requires_confirmation": False,
    }
    error: str | None = None
    if shipment.docstatus == 1:
        try:
            obligations = _shipment_obligations(shipment, effective_date)
        except ValueError as exc:
            error = str(exc)
    return {
        "administrative_closure": closure,
        "is_closed": closure is not None and closure.docstatus == 1,
        "pending_closure": closure is not None and closure.docstatus == 0,
        "obligations": obligations,
        "error": error,
    }


def prepare_administrative_closure(
    landed_cost_id: str,
    *,
    posting_date: date,
    reason: str,
    confirmed_no_obligation: bool,
    actor_user_id: str | None = None,
) -> tuple[ImportLandedCostAdministrativeClosure, bool]:
    """Prepare an explicit administrative closure without posting accounting yet."""
    shipment = database.session.get(ImportLandedCost, landed_cost_id)
    if shipment is None or shipment.docstatus != 1:
        raise ValueError(_("El cierre administrativo requiere un expediente de importación aprobado."))
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError(_("El cierre administrativo requiere un motivo."))
    lock_document_flow_document("import_landed_cost", shipment.id)
    shipment = database.session.execute(
        select(ImportLandedCost).where(ImportLandedCost.id == landed_cost_id).with_for_update()
    ).scalar_one()
    existing = database.session.execute(
        select(ImportLandedCostAdministrativeClosure)
        .where(ImportLandedCostAdministrativeClosure.import_landed_cost_id == shipment.id)
        .with_for_update()
    ).scalar_one_or_none()
    if existing is not None and existing.docstatus != 0:
        raise ValueError(_("El expediente ya está cerrado administrativamente."))
    obligations = _shipment_obligations(shipment, posting_date)
    if obligations["requires_confirmation"] and not confirmed_no_obligation:
        raise ValueError(
            _(
                "Existen obligaciones o cargos pendientes en el expediente; confirme expresamente que no habrá "
                "factura u obligación para cerrarlo administrativamente."
            )
        )
    currency = company_currency(shipment.company)
    snapshot_json = json.dumps(obligations, ensure_ascii=False, sort_keys=True)
    if existing is not None:
        closure = existing
        created = False
        closure.reason = clean_reason
        closure.confirmed_no_obligation = bool(confirmed_no_obligation)
        closure.obligations_snapshot = snapshot_json
        closure.posting_date = posting_date
        closure.document_date = posting_date
        closure.modified_by = actor_user_id
    else:
        closure = ImportLandedCostAdministrativeClosure(
            import_landed_cost_id=shipment.id,
            company=shipment.company,
            posting_date=posting_date,
            document_date=posting_date,
            transaction_currency=currency,
            base_currency=shipment.base_currency,
            exchange_rate=Decimal("1"),
            docstatus=0,
            is_reversal=False,
            reason=clean_reason,
            confirmed_no_obligation=bool(confirmed_no_obligation),
            obligations_snapshot=snapshot_json,
            closure_ids="[]",
            created_by=actor_user_id,
        )
        database.session.add(closure)
        created = True
    database.session.flush()
    return closure, created


def post_administrative_closure(
    closure: ImportLandedCostAdministrativeClosure,
    ledger_code: str | None = None,
    *,
    actor_user_id: str | None = None,
) -> ImportLandedCostAdministrativeClosure:
    """Post every pending charge adjustment and mark the shipment administratively closed."""
    shipment = database.session.get(ImportLandedCost, closure.import_landed_cost_id)
    if shipment is None:
        raise ValueError(_("El cierre administrativo no pertenece a un expediente de importación válido."))
    lock_document_flow_document("import_landed_cost", str(shipment.id))
    database.session.refresh(closure)
    database.session.refresh(shipment)
    if closure.docstatus != 0:
        raise ValueError(_("Solo se puede contabilizar un cierre administrativo en borrador."))
    if closure.company != shipment.company or shipment.docstatus != 1:
        raise ValueError(_("El cierre administrativo debe pertenecer a un expediente aprobado de la misma compañía."))
    obligations = _shipment_obligations(shipment, closure.posting_date)
    snapshot_json = json.dumps(obligations, ensure_ascii=False, sort_keys=True)
    if snapshot_json != closure.obligations_snapshot:
        raise ValueError(
            _("El cierre administrativo está obsoleto; prepárelo nuevamente con el estado actual del expediente.")
        )
    if obligations["requires_confirmation"] and not closure.confirmed_no_obligation:
        raise ValueError(
            _(
                "Existen obligaciones o cargos pendientes en el expediente; confirme expresamente que no habrá "
                "factura u obligación para cerrarlo administrativamente."
            )
        )
    closure_ids: list[str] = []
    for charge in _shipment_charges(str(shipment.id)):
        charge_closure = prepare_charge_closure(
            str(charge.id),
            closure.posting_date,
            allow_pending_invoices=True,
        )
        if charge_closure.docstatus == 0:
            post_charge_closure(
                charge_closure,
                ledger_code=ledger_code,
                allow_pending_invoices=True,
            )
        closure_ids.append(str(charge_closure.id))
    closure.closure_ids = json.dumps(closure_ids, ensure_ascii=False)
    closure.approved_by = actor_user_id
    closure.voucher_type = "import_landed_cost_administrative_closure"
    closure.voucher_id = closure.id
    closure.status = "closed"
    closure.docstatus = 1
    database.session.flush()
    return closure
