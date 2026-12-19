# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Prepare auditable snapshots for final billing of import charges."""

import json
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.database import (
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    PurchaseInvoice,
    PurchaseInvoiceItem,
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
    if charge.base_amount is not None:
        recognized = Decimal(str(charge.base_amount))
    elif shipment.transaction_currency == currency:
        recognized = Decimal(str(charge.amount))
    elif shipment.exchange_rate and Decimal(str(shipment.exchange_rate)) > 0:
        recognized = Decimal(str(charge.amount)) * Decimal(str(shipment.exchange_rate))
    else:
        raise ValueError(_("El cargo requiere una tasa de cambio válida para el cierre."))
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
