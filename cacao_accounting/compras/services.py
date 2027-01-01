# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Compras."""

import json

from datetime import date

from decimal import Decimal, InvalidOperation

from logging import getLogger

from typing import Any, Mapping, Sequence, cast

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm.exc import StaleDataError

from cacao_accounting.exceptions import flash_error
from cacao_accounting.accounting_engine.common.fiscal import affects_inventory_from_treatment
from cacao_accounting.numbers import coerce_decimal, quantize_base_rate, quantize_exchange_rate, quantize_scale
from cacao_accounting.currency_precision import quantize_currency_amount
from cacao_accounting.form_lines import form_line_items

from flask import Blueprint, abort, flash, redirect, request, url_for


from flask_login import current_user


from cacao_accounting.compras.purchase_sourcing_service import (
    PurchaseSourcingError,
    get_purchase_sourcing_config,
    is_purchase_manager,
)

from cacao_accounting.database import (
    Accounts,
    CompanyParty,
    Currency,
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    ImportLandedCostChargeTarget,
    ImportLandedCostItem,
    Item,
    LandedCostAllocation,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceReceiptAllocation,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseQuotation,
    PurchaseQuotationAward,
    PurchaseQuotationAwardItem,
    PurchaseNegotiationRound,
    PurchaseQuotationItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReceiptReturnAllocation,
    PurchaseRequest,
    PurchaseRequestItem,
    SupplierQuotation,
    SupplierQuotationItem,
    TaxTemplate,
    UOM,
    PaymentReference,
    WithholdingCertificate,
    database,
)

from ulid import ULID

from cacao_accounting.audit_trail_service import log_create, log_create_snapshot, log_update

from cacao_accounting.contabilidad.posting import PostingError


from cacao_accounting.database.helpers import get_active_naming_series

from cacao_accounting.company_context import explicit_company_grants
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.auth.permisos import Permisos

from cacao_accounting.decorators import (  # noqa: F401
    exige_acceso_compania,
    exige_acceso_compania_cualquiera,
    modulo_activo,
    verifica_acceso as verifica_acceso,
    verifica_permiso,
)

from cacao_accounting.document_flow import (
    DocumentFlowError,
    lock_document_flow_document,
    assert_relation_same_party,
    create_document_relation,
    get_target_line_source,
    refresh_source_caches_for_target,
    require_line_relations,
    revert_relations_for_target,
)

from cacao_accounting.document_flow.context import company_currency, effective_currency, validate_immutable_header

from cacao_accounting.document_flow.repository import (
    consumed_qty_for_source,
    next_relation_revision,
    recompute_line_flow_state,
)

from cacao_accounting.document_flow.service import (
    _audit,
    _current_user_id,
    _lock_document_flow_source,
    _relation_qty_in_base_uom,
    _update_source_cache,
    pending_qty,
    source_qty_in_base_uom,
)


from cacao_accounting.database.utc import utcnow
from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier

from cacao_accounting.fiscal_persistence_service import (
    calculate_document_total_with_taxes,
    document_item_category_subtotals,
    persist_document_fiscal_snapshot,
)

from cacao_accounting.list_filters import apply_list_filters

from cacao_accounting.party_management import (  # noqa: F401
    apply_party_group,
    apply_party_profile,
    authorize_party_write,
    build_party_detail_context,
    create_party_address,
    create_party_contact,
    deactivate_party_address,
    deactivate_party_contact,
    generate_party_code,
    partial_party_update_values,
    party_audit_snapshot,
    toggle_party_customer_role,
    toggle_party_supplier_role as toggle_party_supplier_role,  # noqa: F401
    validated_party_name,
    validated_party_tax_id,
    PartyRoleToggleError,
    update_party_address,
    update_party_contact,
)

from cacao_accounting.party_settings import (
    _request_values,
    upsert_party_company_settings_rows,
)


from cacao_accounting.logistics import copy_logistics, logistics_values

from cacao_accounting.i18n import LazyText, _, _l

EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC = (
    "El documento fue modificado por otro usuario. Recargue la página e intente nuevamente."
)
LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG = "La compañía requiere una moneda funcional configurada."


logger = getLogger(__name__)

compras = Blueprint("compras", __name__, template_folder="templates")

PURCHASE_INVOICE = "purchase_invoice"

PURCHASE_DEBIT_NOTE = "purchase_debit_note"

PURCHASE_CREDIT_NOTE = "purchase_credit_note"


FACTURA_DE_COMPRA = _l("Factura de Compra")

COMPRAS_IMPORT_LANDED_COST_ENDPOINT = "compras.compras_import_landed_cost"

ROUTE_COMPRAS_PROVEEDOR = "compras.compras_proveedor"

COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT = "compras.compras_comparativo_ofertas"

DOCUMENT_REQUIRES_LINE_MSG = _l("El documento requiere al menos una línea.")

SOLICITUD_CANCELACION_PENDIENTE_MSG = _l("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación).")

_IDEMPOTENCY_KEY_LENGTH_ERROR = _l("La clave de idempotencia debe contener entre 1 y 128 caracteres.")
_IDEMPOTENCY_KEY_REUSE_ERROR = _l("La clave de idempotencia ya se usó con datos distintos.")
_IDEMPOTENCY_CREATED_PREFIX = "created|"


COMPRAS_FACTURA_COMPRA_DEVOLUCION_LISTA_HTML = "compras/factura_compra_devolucion_lista.html"

COMPRAS_PROVEEDOR_NUEVO_TEMPLATE = "compras/proveedor_nuevo.html"

COMPRAS_COMPRAS_FACTURA_COMPRA_NUEVO = "compras.compras_factura_compra_nuevo"

COMPRAS_COMPRAS_ORDEN_COMPRA = "compras.compras_orden_compra"

COMPRAS_COMPRAS_RECEPCION = "compras.compras_recepcion"

COMPRAS_COMPRAS_FACTURA_COMPRA = "compras.compras_factura_compra"

FORMKEY_PURCHASE_REQUEST = "purchases.purchase_request"

FORMKEY_SUPPLIER_QUOTATION = "purchases.supplier_quotation"

FORMKEY_PURCHASE_ORDER = "purchases.purchase_order"

FORMKEY_PURCHASE_QUOTATION = "purchases.purchase_quotation"

FORMKEY_PURCHASE_RECEIPT = "purchases.purchase_receipt"

FORMKEY_PURCHASE_INVOICE = "purchases.purchase_invoice"

ROUTE_COMPRAS_SOLICITUD_COMPRA = "compras.compras_solicitud_compra"

ROUTE_COMPRAS_SOLICITUD_COTIZACION = "compras.compras_solicitud_cotizacion"

ROUTE_COMPRAS_COTIZACION_PROVEEDOR = "compras.compras_cotizacion_proveedor"


LABEL_SOLICITUD_COMPRA = _l("Solicitud de Compra")

LABEL_SOLICITUD_COTIZACION = _l("Solicitud de Cotización")

LABEL_ORDEN_COMPRA = _l("Orden de Compra")

LABEL_FACTURA_COMPRA_LONG = FACTURA_DE_COMPRA

IMPORT_LANDED_COST = "import_landed_cost"

IMPORT_LANDED_COST_LABEL = _l("Costo de Importación")

DOCUMENT_TYPE_LABELS: dict[str, LazyText] = {
    PURCHASE_INVOICE: FACTURA_DE_COMPRA,
    PURCHASE_DEBIT_NOTE: "Nota de Débito de Compra",
    PURCHASE_CREDIT_NOTE: "Nota de Crédito de Compra",
    IMPORT_LANDED_COST: IMPORT_LANDED_COST_LABEL,
}


def _logistics_values(source: Any = None, form: Any = None) -> dict[str, Any]:
    """Obtiene datos logísticos desde un documento o un formulario."""
    return logistics_values(source, form, terms_field="purchase_terms")


def _copy_logistics(target: Any, source: Any = None, form: Any = None) -> None:
    """Copia datos logísticos a un documento destino."""
    copy_logistics(target, source, form, terms_field="purchase_terms")


def _landed_cost_snapshot(form: Any = None, source: Any = None) -> str | None:
    """Valida y serializa los cargos landed cost estimados."""
    raw = form.get("landed_cost_estimates_json") if form is not None else None
    if not raw and source is not None:
        raw = getattr(source, "landed_cost_estimates_json", None)
    if not raw:
        return None
    try:
        charges = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(_("Los landed costs estimados deben ser un JSON válido.")) from exc
    if not isinstance(charges, list):
        raise ValueError(_("Los landed costs estimados deben ser una lista."))
    for charge in charges:
        if not isinstance(charge, dict) or not charge.get("concept"):
            raise ValueError(_("Cada landed cost estimado requiere un concepto."))
        try:
            amount = Decimal(str(charge.get("amount", "0")))
        except Exception as exc:
            raise ValueError(_("El importe de un landed cost estimado no es válido.")) from exc
        if amount < 0:
            raise ValueError(_("Los landed costs estimados no pueden ser negativos."))
    return json.dumps(charges, ensure_ascii=False, separators=(",", ":"))


def parse_landed_cost_estimates(raw: str | None) -> list[dict[str, str]]:
    """Read informational estimates without trusting historical JSON content."""
    if not raw:
        return []
    try:
        rows = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(rows, list):
        return []
    estimates = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("concept"):
            continue
        estimate: dict[str, Any] = {
            "concept": str(row["concept"]),
            "amount": str(row.get("amount", "0")),
            "currency": str(row.get("currency") or ""),
        }
        if row.get("discarded"):
            estimate["discarded"] = True
            estimate["reason"] = str(row.get("discard_reason") or "")
        estimates.append(estimate)
    return estimates


def compare_landed_cost_amounts(
    estimates: list[dict[str, str]],
    charges: list[ImportLandedCostCharge],
    invoices: Sequence[tuple[PurchaseInvoiceItem, PurchaseInvoice, ImportLandedCostCharge]],
    currency: str,
    *,
    confirmed: bool,
) -> list[dict[str, Any]]:
    """Compare informational budgets with confirmed and invoiced amounts by currency."""
    totals: dict[tuple[str, str], dict[str, Any]] = {}

    def add(concept: str, currency_code: str, field: str, amount: Any) -> None:
        try:
            value = Decimal(str(amount))
        except (InvalidOperation, ValueError, TypeError):
            return
        if not value.is_finite():
            return
        key = (concept.strip().casefold(), currency_code)
        row = totals.setdefault(
            key,
            {
                "concept": concept.strip(),
                "currency": currency_code,
                "budget": Decimal("0"),
                "confirmed": Decimal("0"),
                "billed": Decimal("0"),
            },
        )
        row[field] += value

    for estimate in estimates:
        if estimate.get("discarded"):
            continue
        add(estimate["concept"], estimate["currency"] or currency, "budget", estimate["amount"])
    if confirmed:
        for charge in charges:
            add(charge.concept, getattr(charge, "currency", None) or currency, "confirmed", charge.amount)
    for item, invoice, charge in invoices:
        add(charge.concept, invoice.transaction_currency or currency, "billed", item.amount)
    return list(totals.values())


def discard_landed_cost_estimate(order: PurchaseOrder, index: int, reason: str) -> None:
    """Mark one informational estimate as discarded while keeping its original values."""
    reason = (reason or "").strip()
    if not reason:
        raise ValueError(_("Indique el motivo para descartar el estimado."))
    try:
        rows = json.loads(order.landed_cost_estimates_json or "[]")
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(_("Los estimados de la orden no se pueden leer.")) from exc
    if not isinstance(rows, list) or index < 0 or index >= len(rows) or not isinstance(rows[index], dict):
        raise ValueError(_("El estimado indicado no existe."))
    before = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    rows[index]["discarded"] = True
    rows[index]["discard_reason"] = reason
    from cacao_accounting.internal_control_service import landed_cost_estimate_discard_scope

    with landed_cost_estimate_discard_scope(str(order.id)):
        order.landed_cost_estimates_json = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        log_update(
            order,
            before={"landed_cost_estimates_json": before},
            after={"landed_cost_estimates_json": order.landed_cost_estimates_json},
        )
        # El guardia se evalúa en before_flush y la historia del atributo
        # persiste hasta expirarlo: el alcance cubre el flush y se limpia la
        # historia antes de que la ruta confirme la transacción.
        database.session.flush()
        database.session.expire(order, ["landed_cost_estimates_json"])


def _landed_cost_allocation_details(allocation: LandedCostAllocation) -> list[dict[str, Any]]:
    """Read one allocation's audit details without trusting historical JSON."""
    try:
        details = json.loads(allocation.allocation_detail_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(details, list):
        return []
    return [detail for detail in details if isinstance(detail, dict)]


def _landed_cost_allocation_entries(allocation) -> list[tuple[str, Decimal, str]]:
    """Extract the funded charge details stored in one landed-cost allocation."""
    entries = []
    for detail in _landed_cost_allocation_details(allocation):
        charge_id = str(detail.get("source_rule_id") or "")
        amount = Decimal(str(detail.get("amount") or "0"))
        if charge_id and amount:
            entries.append((charge_id, amount, f"{detail.get('concept') or charge_id}: {amount}"))
    return entries


def _landed_cost_receipt_applied_row(allocation, receipt, applied_by_charge: dict[str, Decimal]) -> dict[str, Any]:
    """Build one applied-cost row for a posted receipt and update charge totals."""
    rate = Decimal(str(receipt.exchange_rate or "1"))
    entries = _landed_cost_allocation_entries(allocation)
    for charge_id, amount, _label in entries:
        applied_by_charge[charge_id] = applied_by_charge.get(charge_id, Decimal("0")) + amount * rate
    return {
        "origin": _("Prorrateo original"),
        "reference": receipt.document_no or receipt.id,
        "target_kind": "purchase_receipt",
        "target_id": str(receipt.id),
        "posting_date": receipt.posting_date,
        "item_code": allocation.item_code,
        "warehouse": allocation.warehouse,
        "amount": Decimal(str(allocation.allocated_amount or "0")),
        "currency": receipt.transaction_currency or "",
        "breakdown": "; ".join(label for _charge_id, _amount, label in entries),
    }


def _landed_cost_adjustment_applied_row(allocation, closure) -> dict[str, Any]:
    """Build one applied-cost row for a posted closure adjustment."""
    entries = _landed_cost_allocation_entries(allocation)
    return {
        "origin": _("Ajuste posterior"),
        "reference": closure.document_no or closure.id,
        "target_kind": "charge_closure",
        "target_id": str(closure.id),
        "posting_date": allocation.posting_date,
        "item_code": allocation.item_code,
        "warehouse": allocation.warehouse,
        "amount": sum((amount for _charge_id, amount, _label in entries), Decimal("0")),
        "currency": closure.base_currency or "",
        "breakdown": "; ".join(label for _charge_id, _amount, label in entries),
    }


def _landed_cost_charge_summary_row(charge: ImportLandedCostCharge, applied_by_charge: dict[str, Decimal]) -> dict[str, Any]:
    """Build one confirmed-versus-applied summary row for a charge."""
    confirmed = Decimal(str(charge.base_amount if charge.base_amount is not None else charge.amount or "0"))
    applied = applied_by_charge.get(str(charge.id), Decimal("0"))
    return {
        "concept": charge.concept,
        "confirmed": confirmed,
        "applied": applied,
        "pending": max(confirmed - applied, Decimal("0")),
    }


def landed_cost_applied_summary(
    landed_cost_id: str,
    company: str,
    charges: Sequence[ImportLandedCostCharge],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Summarize receipt shares, later adjustments and the pending future share per charge."""
    from cacao_accounting.contabilidad.posting_service import LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE

    receipt_rows = database.session.execute(
        database.select(LandedCostAllocation, PurchaseReceipt)
        .join(PurchaseReceipt, PurchaseReceipt.id == LandedCostAllocation.document_id)
        .where(
            LandedCostAllocation.company == company,
            LandedCostAllocation.document_type == "purchase_receipt",
            or_(
                PurchaseReceipt.import_landed_cost_id == landed_cost_id,
                PurchaseReceipt.id.in_(
                    database.select(DocumentRelation.target_id).where(
                        DocumentRelation.source_type == "import_landed_cost",
                        DocumentRelation.source_id == landed_cost_id,
                        DocumentRelation.target_type == "purchase_receipt",
                        DocumentRelation.status == "active",
                    )
                ),
            ),
            PurchaseReceipt.company == company,
        )
        .order_by(PurchaseReceipt.posting_date, PurchaseReceipt.id, LandedCostAllocation.id)
    ).all()
    adjustment_rows = database.session.execute(
        database.select(LandedCostAllocation, ImportLandedCostChargeClosure)
        .join(ImportLandedCostChargeClosure, ImportLandedCostChargeClosure.id == LandedCostAllocation.document_id)
        .join(ImportLandedCostCharge, ImportLandedCostCharge.id == ImportLandedCostChargeClosure.charge_id)
        .where(
            LandedCostAllocation.company == company,
            LandedCostAllocation.document_type == LANDED_COST_INVOICE_ADJUSTMENT_VOUCHER_TYPE,
            ImportLandedCostCharge.import_landed_cost_id == landed_cost_id,
        )
        .order_by(LandedCostAllocation.posting_date, LandedCostAllocation.id)
    ).all()
    applied_by_charge: dict[str, Decimal] = {}
    applied_rows = [
        _landed_cost_receipt_applied_row(allocation, receipt, applied_by_charge) for allocation, receipt in receipt_rows
    ]
    applied_rows.extend(_landed_cost_adjustment_applied_row(allocation, closure) for allocation, closure in adjustment_rows)
    summary = [_landed_cost_charge_summary_row(charge, applied_by_charge) for charge in charges]
    return applied_rows, summary


def _parse_date(value: str | None) -> date | None:
    """Parsea una fecha en formato ISO."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _series_choices(entity_type: str, company: str | None) -> list[tuple[str, str]]:
    """Construye las opciones de series activas para un doctype y compania."""
    if not company:
        return [("", "")]

    return [("", "")] + [
        (str(series.id), f"{series.name} ({series.prefix_template})")
        for series in get_active_naming_series(entity_type=entity_type, company=company)
    ]


def _party_or_404(party_id: str) -> Party:
    """Obtiene un tercero por tipo o aborta."""
    party = database.session.execute(database.select(Party).filter_by(id=party_id, is_supplier=True)).scalar_one_or_none()
    if not party:
        abort(404)
    return party


def _authorized_companies(access_modules: tuple[str, ...]) -> set[str]:
    """Return companies the current user may consult in the given modules."""
    companies: set[str] = set()
    for module in access_modules:
        module_id = obtener_id_modulo_por_nombre(module)
        permissions = Permisos(modulo=module_id, usuario=current_user.id)
        if not permissions.consultar:
            continue
        if is_desktop_mode():
            companies.update(permissions.obtener_companias_autorizadas())
        else:
            # En Cloud la clasificación admin no reemplaza las asignaciones
            # explícitas de compañía (#1828).
            companies.update(explicit_company_grants())
    return companies


def _apply_company_scope(base_query: Any, model: Any, access_modules: tuple[str, ...]) -> Any:
    """Apply the requested or authorized company scope to a list query."""
    if not hasattr(model, "company"):
        return base_query
    company = request.args.get("company")
    if company:
        exige_acceso_compania_cualquiera(access_modules, company, "consultar")
        return base_query.filter(model.company == company)
    if is_desktop_mode() and getattr(current_user, "classification", None) == "admin":
        return base_query
    companies = _authorized_companies(access_modules)
    return base_query.where(model.company.in_(companies)) if companies else base_query.where(database.false())


def _period_company_for_query(access_modules: tuple[str, ...]) -> str | None:
    """Resolve the sole authorized company across every access module."""
    from cacao_accounting.list_filters import period_company_from_request

    period_company = request.args.get("company")
    if period_company:
        return period_company
    if getattr(current_user, "classification", None) == "admin" and is_desktop_mode():
        return None
    return period_company_from_request(access_modules, current_user=current_user)


def _apply_period_scope(base_query: Any, model: Any, access_modules: tuple[str, ...]) -> Any:
    """Apply accounting period filters when the model supports posting dates."""
    from cacao_accounting.list_filters import apply_period_filter, require_period_company

    if not hasattr(model, "posting_date"):
        return base_query
    period_from = request.args.get("accounting_period_from") or request.args.get("period_from")
    period_to = request.args.get("accounting_period_to") or request.args.get("period_to")
    period_company = _period_company_for_query(access_modules)
    if not (period_from or period_to or period_company):
        return base_query
    return apply_period_filter(
        base_query,
        model,
        require_period_company(access_modules, current_user=current_user, default_company=period_company),
        period_from,
        period_to,
        default_when_missing=True,
    )


def _paginate_list(model, search_fields, query=None, *, include_status: bool = True, access_modules=("purchases",)):
    """Pagina un listado aplicando los filtros GET comunes."""
    from cacao_accounting.list_filters import attach_period_picker

    base_query = query if query is not None else database.select(model)
    base_query = _apply_company_scope(base_query, model, access_modules)
    base_query = _apply_period_scope(base_query, model, access_modules)
    filtered_query = apply_list_filters(base_query, model, search_fields, include_status=include_status)
    paginated = database.paginate(
        filtered_query,
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    attach_period_picker(paginated, model, access_modules, current_user=current_user)
    return paginated


def purchase_order_source_request_ids(order_id: str) -> list[str]:
    """Devuelve todas las solicitudes activas que originaron una orden."""
    return list(
        database.session.execute(
            database.select(DocumentRelation.source_id)
            .where(
                DocumentRelation.source_type == "purchase_request",
                DocumentRelation.target_type == "purchase_order",
                DocumentRelation.target_id == order_id,
                DocumentRelation.status == "active",
            )
            .distinct()
            .order_by(DocumentRelation.source_id)
        )
        .scalars()
        .all()
    )


def purchase_order_source_request_id(order_id: str) -> str | None:
    """Devuelve la primera solicitud de compra activa que originó una orden."""
    request_ids = purchase_order_source_request_ids(order_id)
    return request_ids[0] if request_ids else None


def purchase_order_has_closed_source_request(order_id: str) -> bool:
    """Indica si alguna solicitud de compra origen de la orden está cerrada."""
    request_ids = purchase_order_source_request_ids(order_id)
    if not request_ids:
        return False
    statuses = database.session.execute(
        database.select(PurchaseRequest.status)
        .where(PurchaseRequest.id.in_(request_ids))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    return any(status == "closed" for status in statuses)


def _require_purchase_document_access(document: Any, action: str = "consultar") -> None:
    """Require company-scoped access before exposing a purchase document."""
    company = getattr(document, "company", None)
    if not company:
        abort(404)
    if action == "consultar" and isinstance(document, (PurchaseOrder, PurchaseReceipt)):
        exige_acceso_compania_cualquiera(("purchases", "inventory"), str(company), action)
        return
    module = "inventory" if isinstance(document, PurchaseReceipt) else "purchases"
    exige_acceso_compania(module, str(company), action)


def _require_requested_purchase_company_access(document: Any, action: str = "editar") -> None:
    """Validate access when an edit attempts to move a document to another company."""
    requested_company = request.form.get("company")
    if requested_company and requested_company != getattr(document, "company", None):
        module = "inventory" if isinstance(document, PurchaseReceipt) else "purchases"
        exige_acceso_compania(module, requested_company, action)


def _can_manage_purchase_receipts() -> bool:
    """Return whether the current user has Inventory write permission."""
    module_id = obtener_id_modulo_por_nombre("inventory")
    permissions = Permisos(modulo=module_id, usuario=current_user.id)
    return bool(permissions.crear)


def _supplier_quotation_origin_ids() -> tuple[str | None, str | None]:
    """Obtiene los identificadores de origen para la cotizacion de proveedor."""
    from_request_id = request.args.get("from_request") or request.form.get("from_request")
    from_rfq_id = request.args.get("from_rfq") or request.form.get("from_rfq")
    return from_request_id, from_rfq_id


def _validate_supplier_quotation_supplier(source: Any, supplier_id: str | None) -> None:
    """Exige el mismo proveedor cuando el documento origen lo declara.

    Cubre el vínculo directo RFQ → cotización, que no pasa por
    ``create_document_relation`` (#1496).
    """
    source_supplier_id = getattr(source, "supplier_id", None) if source else None
    if source_supplier_id and supplier_id != source_supplier_id:
        raise DocumentFlowError(_("La cotización debe pertenecer al mismo proveedor del documento origen."), 400)


def _validated_supplier_negotiation_round_id(round_id: str | None, rfq_id: str | None) -> str | None:
    """Rechaza una ronda cerrada, inexistente o ajena a la RFQ."""
    if not round_id:
        return None
    negotiation_round = database.session.get(PurchaseNegotiationRound, round_id)
    if not negotiation_round or negotiation_round.purchase_quotation_id != rfq_id or negotiation_round.status != "open":
        raise DocumentFlowError(
            _("La ronda de negociación seleccionada ya no está abierta; abra una nueva ronda."),
            409,
        )
    return round_id


def _create_supplier_quotation_from_request():
    """Crea una cotizacion de proveedor a partir del formulario enviado."""
    try:
        from_request_id, from_rfq_id = _supplier_quotation_origin_ids()
        if from_request_id and from_rfq_id:
            raise DocumentFlowError(_("No se pueden combinar dos documentos origen."), 400)
        source = _supplier_quotation_origin(from_request_id, from_rfq_id)
        company, transaction_currency = _validate_supplier_quotation_header(source)
        exige_acceso_compania("purchases", company, "crear")
        negotiation_round_id = _validated_supplier_negotiation_round_id(
            request.form.get("negotiation_round_id") or None,
            from_rfq_id,
        )
        supplier_id = request.form.get("supplier_id") or None
        _validate_supplier_quotation_supplier(source, supplier_id)
        supplier = database.session.get(Party, supplier_id) if supplier_id else None
        posting_date = _parse_date(request.form.get("posting_date"))
        cotizacion = SupplierQuotation(
            supplier_id=supplier_id,
            supplier_name=supplier.name if supplier else None,
            purchase_quotation_id=from_rfq_id or None,
            negotiation_round_id=negotiation_round_id,
            company=company,
            transaction_currency=transaction_currency,
            base_currency=company_currency(company),
            posting_date=posting_date,
            remarks=request.form.get("remarks"),
            docstatus=0,
        )
        _copy_logistics(cotizacion, source, request.form)
        cotizacion.landed_cost_estimates_json = _landed_cost_snapshot(form=request.form, source=source)
        database.session.add(cotizacion)
        database.session.flush()
        assign_document_identifier(
            document=cotizacion,
            entity_type="supplier_quotation",
            posting_date_raw=posting_date,
            naming_series_id=request.form.get("naming_series") or None,
        )
        _qty, total = _save_supplier_quotation_items(cotizacion.id)
        _set_purchase_document_totals(cotizacion, total)
        log_create(cotizacion)
        database.session.commit()
        flash(_("Cotización de proveedor creada correctamente."), "success")
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=cotizacion.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return None


def _supplier_quotation_origin(
    from_request_id: str | None, from_rfq_id: str | None
) -> PurchaseRequest | PurchaseQuotation | None:
    """Load and authorize the approved source of a supplier quotation."""
    source = database.session.get(PurchaseRequest, from_request_id) if from_request_id else None
    source = database.session.get(PurchaseQuotation, from_rfq_id) if from_rfq_id else source
    _validate_supplier_quotation_origin(source)
    return source


def _validate_supplier_quotation_origin(source: PurchaseRequest | PurchaseQuotation | None) -> None:
    """Require an approved, company-accessible source when one is supplied."""
    if source is None:
        return
    if source.docstatus != 1:
        raise DocumentFlowError(_("El documento origen debe estar aprobado."), 400)
    _require_purchase_document_access(source, "consultar")


def _validate_supplier_quotation_header(source: PurchaseRequest | PurchaseQuotation | None) -> tuple[str | None, str | None]:
    """Resolve immutable company and currency values from a quotation source."""
    _validate_supplier_quotation_origin(source)
    return _validate_purchase_flow_header(source)


def _supplier_quotation_selected_company(choices: list[tuple[str, str]]) -> str | None:
    """Resuelve la compañía seleccionada para la cotización de proveedor."""
    return request.values.get("company") or (choices[0][0] if choices else None)


def _purchase_quotation_selected_company(choices: list[tuple[str, str]]) -> str | None:
    """Resuelve la compañía seleccionada para la solicitud de cotización."""
    return request.values.get("company") or (choices[0][0] if choices else None)


def _supplier_quotation_catalogs() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Carga catálogos reutilizados por la cotización de proveedor."""
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [
        {"code": uom[0].code, "name": uom[0].name} for uom in database.session.execute(database.select(UOM)).all()
    ]
    return items_disponibles, uoms_disponibles


def _supplier_quotation_transaction_config(
    *,
    form_key: str,
    items: list[dict[str, str | None]],
    uoms: list[dict[str, str]],
    initial_source_type: str,
    initial_header: dict[str, str] | None = None,
    initial_lines: list[dict[str, str]] | None = None,
    available_source_types: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    """Construye la configuración transaccional compartida de cotización."""
    transaction_config: dict[str, object] = {
        "formKey": form_key,
        "viewKey": "draft",
        "items": items,
        "uoms": uoms,
        "availableSourceTypes": available_source_types
        or [
            {"value": "purchase_request", "label": _(LABEL_SOLICITUD_COMPRA)},
            {"value": "purchase_quotation", "label": _(LABEL_SOLICITUD_COTIZACION)},
        ],
        "initialSourceType": initial_source_type,
    }
    if initial_header:
        transaction_config["initialHeader"] = initial_header
    if initial_lines:
        transaction_config["initialLines"] = initial_lines
    return transaction_config


def _supplier_quotation_initial_source_type(from_request_id: str | None, from_rfq_id: str | None) -> str:
    """Resolve the initial source type for supplier quotations."""
    if from_request_id:
        return "purchase_request"
    if from_rfq_id:
        return "purchase_quotation"
    return ""


def _supplier_quotation_sources(
    from_request_id: str | None,
    from_rfq_id: str | None,
) -> tuple[PurchaseRequest | None, PurchaseQuotation | None]:
    """Resuelve los documentos origen de la cotización de proveedor."""
    solicitud_origen = database.session.get(PurchaseRequest, from_request_id) if from_request_id else None
    rfq_origen = database.session.get(PurchaseQuotation, from_rfq_id) if from_rfq_id else None
    return solicitud_origen, rfq_origen


def _handle_supplier_quotation_update(registro: SupplierQuotation, form: dict, quotation_id: str):
    """Maneja la actualizacion de una cotizacion de proveedor desde el formulario POST."""
    if _check_optimistic_version(registro):
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    try:
        before_state = _capture_purchase_state(registro)
        supplier_id = form.get("supplier_id") or None
        supplier = database.session.get(Party, supplier_id) if supplier_id else None
        registro.supplier_id = supplier_id
        registro.supplier_name = supplier.name if supplier else None
        requested_company = form.get("company") or registro.company
        if requested_company != registro.company:
            database.session.rollback()
            flash(_("La compañía de una cotización existente no puede cambiarse."), "danger")
            return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
        if registro.purchase_quotation_id:
            source = database.session.get(PurchaseQuotation, registro.purchase_quotation_id)
            if source and source.company != requested_company:
                database.session.rollback()
                flash(_("La compañía debe coincidir con la solicitud de cotización origen."), "danger")
                return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
        registro.company = requested_company
        registro.posting_date = _parse_date(form.get("posting_date"))
        registro.remarks = form.get("remarks")
        _copy_logistics(registro, form=form)
        registro.landed_cost_estimates_json = _landed_cost_snapshot(form=form)
        for item in database.session.execute(
            database.select(SupplierQuotationItem).filter_by(supplier_quotation_id=registro.id)
        ).scalars():
            database.session.delete(item)
        _qty, total = _save_supplier_quotation_items(registro.id)
        _set_purchase_document_totals(registro, total)
        after_state = _capture_purchase_state(registro)
        log_update(registro, before=before_state, after=after_state)
        database.session.commit()
    except StaleDataError:
        database.session.rollback()
        flash(_(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC), "danger")
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    flash(_("Cotizacion de proveedor actualizada correctamente."), "success")
    return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))


def create_supplier(
    form: Mapping[str, Any],
    *,
    selected_company: str | None,
) -> Party:
    """Create a supplier master record from explicit data.

    Authorization uses the current trusted actor; the caller controls the
    transaction, cache invalidation, and user-facing responses.
    """
    authorize_party_write("purchases", "crear", _request_values(form, "company"), selected_company=selected_company)
    proveedor = Party(
        code=str(ULID()),
        is_supplier=True,
        name=validated_party_name(form),
        comercial_name=form.get("comercial_name"),
        tax_id=validated_party_tax_id(form),
        is_active=form.get("is_active") is not None,
    )
    database.session.add(proveedor)
    apply_party_group(proveedor, form.get("party_group_id") or None, role="supplier")
    apply_party_profile(proveedor, form)
    database.session.flush()
    proveedor.code = generate_party_code(proveedor.id, selected_company, "supplier")
    upsert_party_company_settings_rows(proveedor.id, "supplier", form)
    log_create_snapshot(proveedor, party_audit_snapshot(proveedor))
    return proveedor


def update_supplier(
    proveedor: Party,
    form: Mapping[str, Any],
    *,
    partial: bool = False,
) -> Party:
    """Update an existing supplier master record from explicit data.

    Authorization uses the current trusted actor; the caller controls the
    transaction, cache invalidation, and user-facing responses.
    """
    if not proveedor.is_supplier:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    company_values = form
    update_companies = not partial or "company" in form
    authorize_party_write(
        "purchases", "editar", _request_values(form, "company"), party=proveedor, replace_companies=not partial
    )
    before = party_audit_snapshot(proveedor)
    if partial:
        form = partial_party_update_values(proveedor, form)
    proveedor.name = validated_party_name(form)
    proveedor.comercial_name = form.get("comercial_name") or None
    proveedor.tax_id = validated_party_tax_id(form, exclude_party_id=proveedor.id)
    proveedor.is_active = form.get("is_active") is not None
    if not partial or "party_group_id" in company_values:
        apply_party_group(proveedor, form.get("party_group_id") or None, role="supplier")
    apply_party_profile(proveedor, form)
    if update_companies:
        upsert_party_company_settings_rows(proveedor.id, "supplier", company_values, partial=partial)
    log_update(proveedor, before=before, after=party_audit_snapshot(proveedor))
    return proveedor


def _comparison_item_key(item: PurchaseOrderItem) -> tuple[str | None, ...]:
    """Build the commercial identity used to match repeated order lines."""
    return (
        item.item_code,
        item.uom,
        str(item.qty_in_base_uom) if item.qty_in_base_uom is not None else None,
        item.warehouse,
        item.description,
    )


def _award_lines_by_supplier(award_id: str) -> dict[str, list[PurchaseQuotationAwardItem]]:
    """Group awarded lines by supplier quotation."""
    award_lines = (
        database.session.execute(database.select(PurchaseQuotationAwardItem).filter_by(award_id=award_id)).scalars().all()
    )
    if not award_lines:
        raise PurchaseSourcingError(_("La adjudicación no contiene líneas."))
    groups: dict[str, list[PurchaseQuotationAwardItem]] = {}
    for line in award_lines:
        groups.setdefault(line.supplier_quotation_id, []).append(line)
    return groups


def _add_award_order_lines(order: PurchaseOrder, lines: list[PurchaseQuotationAwardItem]) -> tuple[Decimal, Decimal]:
    """Create order lines and source relations for one supplier quotation."""
    award = database.session.get(PurchaseQuotationAward, order.purchase_award_id)
    if award is None:
        raise PurchaseSourcingError(_("La adjudicación de la orden ya no está disponible."))
    total_qty = Decimal("0")
    total = Decimal("0")
    for award_line in lines:
        source = database.session.get(SupplierQuotationItem, award_line.supplier_quotation_item_id)
        quotation = database.session.get(SupplierQuotation, award_line.supplier_quotation_id)
        rfq_line = database.session.get(PurchaseQuotationItem, award_line.purchase_quotation_item_id)
        if (
            source is None
            or quotation is None
            or rfq_line is None
            or quotation.purchase_quotation_id != award.purchase_quotation_id
            or source.supplier_quotation_id != quotation.id
            or source.item_code != award_line.item_code
            or rfq_line.item_code != award_line.item_code
            or not source.uom
        ):
            raise PurchaseSourcingError(_("La línea de oferta adjudicada ya no está disponible."))
        amount = quantize_currency_amount(award_line.amount, order.transaction_currency)
        exchange_rate = Decimal(str(order.exchange_rate or "1"))
        line = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=award_line.item_code,
            item_name=source.item_name or award_line.item_code,
            qty=award_line.qty,
            uom=source.uom if source else None,
            rate=award_line.rate,
            amount=amount,
            base_rate=quantize_base_rate(Decimal(str(award_line.rate or 0)) * exchange_rate),
            base_amount=quantize_currency_amount(amount * exchange_rate, order.base_currency),
        )
        line.qty_in_base_uom = _award_line_base_quantity(award_line, source, _award_decimal(award_line.qty))
        database.session.add(line)
        database.session.flush()
        create_document_relation(
            source_type="supplier_quotation",
            source_id=award_line.supplier_quotation_id,
            source_item_id=award_line.supplier_quotation_item_id,
            target_type="purchase_order",
            target_id=order.id,
            target_item_id=line.id,
            qty=award_line.qty,
            uom=line.uom,
            qty_in_base_uom=line.qty_in_base_uom,
            rate=award_line.rate,
            amount=amount,
        )
        total_qty += award_line.qty
        total += amount
    return total_qty, total


def _create_purchase_orders_from_award(award: PurchaseQuotationAward) -> list[PurchaseOrder]:
    """Create one draft purchase order per supplier from an award."""
    award_items = _award_items(award)
    _lock_award_consumption(award, award_items)
    if _award_has_active_manual_orders(award.id):
        raise PurchaseSourcingError(_("La adjudicación ya tiene órdenes registradas."))
    claimed = database.session.execute(
        update(PurchaseQuotationAward)
        .where(PurchaseQuotationAward.id == award.id, PurchaseQuotationAward.status == "finalized")
        .values(status="used")
    )
    if getattr(claimed, "rowcount", 0) != 1:
        raise PurchaseSourcingError(_("Solo un comparativo finalizado puede colocar Órdenes de Compra."))
    groups = _award_lines_by_supplier(award.id)
    orders: list[PurchaseOrder] = []
    rfq = database.session.get(PurchaseQuotation, award.purchase_quotation_id)
    for supplier_quotation_id, lines in groups.items():
        quotation = database.session.get(SupplierQuotation, supplier_quotation_id)
        if not quotation:
            raise PurchaseSourcingError(_("La cotización adjudicada ya no existe."))
        order = PurchaseOrder(
            supplier_id=quotation.supplier_id,
            supplier_name=quotation.supplier_name,
            company=award.company,
            posting_date=date.today(),
            purchase_award_id=award.id,
            transaction_currency=quotation.transaction_currency,
            base_currency=company_currency(award.company),
            docstatus=0,
        )
        _copy_logistics(order, quotation or rfq)
        order.landed_cost_estimates_json = _landed_cost_snapshot(source=quotation or rfq)
        order.exchange_rate = _purchase_exchange_rate(order.company, order.posting_date, order.transaction_currency)
        database.session.add(order)
        database.session.flush()
        assign_document_identifier(
            document=order,
            entity_type="purchase_order",
            posting_date_raw=order.posting_date,
            naming_series_id=None,
        )
        total_qty, total = _add_award_order_lines(order, lines)
        order.total_qty = total_qty
        order.total = total
        order.net_total = total
        order.grand_total = total
        order.base_total = quantize_currency_amount(total * order.exchange_rate, order.base_currency)
        log_create(order)
        orders.append(order)
    return orders


def _form_decimal(
    field_name: str,
    default: str = "0",
    *,
    max_fractional_digits: int = 9,
    values: Mapping[str, Any] | None = None,
) -> Decimal:
    """Convierte un valor de formulario a Decimal finito acotado a la escala de columna.

    Por defecto se usa la escala 9 de cantidades y tasas de cambio; los campos
    que se persisten en columnas de escala 8 (tarifas e importes) pasan su tope.
    """
    value = _purchase_form(values).get(field_name)
    raw_value = value if value not in (None, "") else default
    return coerce_decimal(raw_value, field_name, max_fractional_digits=max_fractional_digits)


def _line_amount(index: int, values: Mapping[str, Any] | None = None) -> Decimal:
    """Calcula el monto de una línea con datos confiables del servidor."""
    return _form_decimal(f"qty_{index}", "1", values=values) * _form_decimal(
        f"rate_{index}", "0", max_fractional_digits=8, values=values
    )


def _partial_mcp_invoice_relation(
    source_type: str | None,
    source_id: str | None,
    source_item_id: str | None,
    target_type: str,
    qty: Decimal,
    uom: str | None,
    amount: Decimal,
    qty_in_base_uom: Decimal | None,
) -> tuple[Decimal, Decimal, Decimal] | None:
    """Cap only MCP invoice links at the receipt's remaining quantity."""
    if source_type != "purchase_receipt" or target_type != PURCHASE_INVOICE:
        return None
    if not source_id or not source_item_id:
        return None
    _lock_document_flow_source(source_type, source_id, source_item_id, target_type)
    source_item = database.session.get(PurchaseReceiptItem, source_item_id)
    if source_item is None:
        raise DocumentFlowError(_("La cantidad relacionada excede el pendiente disponible."), 409)
    requested_base_qty = qty_in_base_uom if qty_in_base_uom is not None else _relation_qty_in_base_uom(source_item, qty, uom)
    available_base_qty = pending_qty(source_type, source_id, source_item_id, target_type)
    if requested_base_qty <= available_base_qty:
        return None
    if available_base_qty <= 0:
        raise DocumentFlowError(_("La cantidad relacionada excede el pendiente disponible."), 409)
    partial_ratio = available_base_qty / requested_base_qty
    return (
        quantize_scale(qty * partial_ratio, 9),
        available_base_qty,
        quantize_scale(amount * partial_ratio, 8),
    )


def _create_line_relation(
    index: int,
    target_type: str,
    target_id: str,
    target_item_id: str,
    qty: Decimal,
    uom: str | None,
    rate: Decimal,
    amount: Decimal,
    qty_in_base_uom: Decimal | None = None,
    values: Mapping[str, Any] | None = None,
    allow_partial_source_quantity: bool = False,
) -> None:
    """Crea relacion documental para una linea importada desde un origen."""
    form = _purchase_form(values)
    source_type = form.get(f"source_type_{index}")
    source_id = form.get(f"source_id_{index}")
    source_item_id = form.get(f"source_item_id_{index}")
    if not (source_type and source_id and source_item_id):
        return
    allowed_source_types = {
        "purchase_order": {"purchase_request", "purchase_quotation", "supplier_quotation"},
        "purchase_quotation": {"purchase_request"},
        "supplier_quotation": {"purchase_request", "purchase_quotation"},
        "purchase_receipt": {"purchase_order", "purchase_receipt", "import_landed_cost"},
        "purchase_invoice": {"purchase_order", "purchase_receipt", "purchase_invoice"},
    }
    if source_type not in allowed_source_types.get(target_type, set()):
        raise DocumentFlowError(_("El tipo de documento origen no es válido para este flujo."), 400)
    target_models = {
        "purchase_order": PurchaseOrder,
        "purchase_quotation": PurchaseQuotation,
        "supplier_quotation": SupplierQuotation,
        "purchase_receipt": PurchaseReceipt,
        "purchase_invoice": PurchaseInvoice,
        "import_landed_cost": ImportLandedCost,
    }
    source_models = {
        "purchase_request": (PurchaseRequest, PurchaseRequestItem, "purchase_request_id"),
        "purchase_quotation": (PurchaseQuotation, PurchaseQuotationItem, "purchase_quotation_id"),
        "supplier_quotation": (SupplierQuotation, SupplierQuotationItem, "supplier_quotation_id"),
        "purchase_order": (PurchaseOrder, PurchaseOrderItem, "purchase_order_id"),
        "purchase_receipt": (PurchaseReceipt, PurchaseReceiptItem, "purchase_receipt_id"),
        "purchase_invoice": (PurchaseInvoice, PurchaseInvoiceItem, "purchase_invoice_id"),
        "import_landed_cost": (ImportLandedCost, ImportLandedCostItem, "import_landed_cost_id"),
    }
    target = database.session.get(target_models[target_type], target_id)
    source_model, source_item_model, source_parent_field = source_models[source_type]
    source = database.session.get(source_model, source_id)
    source_item = database.session.get(source_item_model, source_item_id)
    if not target or not source or not source_item or getattr(source, "docstatus", 0) != 1:
        raise DocumentFlowError(_("El documento origen y su línea deben existir y estar aprobados."), 400)
    if getattr(source_item, source_parent_field) != source.id:
        raise DocumentFlowError(_("La línea origen no pertenece al documento indicado."), 400)
    if source.company != target.company:
        raise DocumentFlowError(_("El documento origen debe pertenecer a la misma compañía."), 400)
    source_supplier_id = getattr(source, "supplier_id", None)
    if source_supplier_id and source_supplier_id != getattr(target, "supplier_id", None):
        raise DocumentFlowError(_("El documento origen debe pertenecer al mismo proveedor."), 400)
    if effective_currency(source) != effective_currency(target):
        raise DocumentFlowError(_("El documento origen y destino deben usar la misma moneda."), 400)
    relation_qty = qty
    relation_qty_in_base_uom = qty_in_base_uom
    relation_amount = amount
    if allow_partial_source_quantity:
        partial_relation = _partial_mcp_invoice_relation(
            source_type,
            source_id,
            source_item_id,
            target_type,
            qty,
            uom,
            amount,
            qty_in_base_uom,
        )
        if partial_relation is not None:
            relation_qty, relation_qty_in_base_uom, relation_amount = partial_relation
    create_document_relation(
        source_type=source_type,
        source_id=source_id,
        source_item_id=source_item_id,
        target_type=target_type,
        target_id=target_id,
        target_item_id=target_item_id,
        qty=relation_qty,
        uom=uom,
        qty_in_base_uom=relation_qty_in_base_uom,
        rate=rate,
        amount=relation_amount,
    )
    if target_type == "purchase_receipt" and source_type == "import_landed_cost":
        upstream = database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == source.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == source.id,
                DocumentRelation.target_item_id == source_item_id,
                DocumentRelation.status == "active",
            )
        ).scalar_one_or_none()
        if upstream is None or not upstream.source_item_id:
            raise DocumentFlowError(_("La línea del expediente no está vinculada a la orden de compra."), 409)
        create_document_relation(
            source_type="purchase_order",
            source_id=source.purchase_order_id,
            source_item_id=upstream.source_item_id,
            target_type="purchase_receipt",
            target_id=target_id,
            target_item_id=target_item_id,
            qty=relation_qty,
            uom=uom,
            qty_in_base_uom=relation_qty_in_base_uom,
            rate=rate,
            amount=relation_amount,
        )


def _create_purchase_request_relation_from_supplier_quotation(
    source_id: str | None,
    source_item_id: str | None,
    target_id: str,
    target_item_id: str,
    qty: Decimal,
    uom: str | None,
    rate: Decimal,
    amount: Decimal,
) -> None:
    """Propagate a supplier quotation line relation back to its purchase request."""
    if not source_id or not source_item_id:
        return
    supplier_relation = database.session.execute(
        database.select(DocumentRelation).filter_by(
            source_type="purchase_quotation",
            target_type="supplier_quotation",
            target_id=source_id,
            target_item_id=source_item_id,
        )
    ).scalar_one_or_none()
    if not supplier_relation:
        return
    request_relation = database.session.execute(
        database.select(DocumentRelation).filter_by(
            source_type="purchase_request",
            target_type="purchase_quotation",
            target_id=supplier_relation.source_id,
            target_item_id=supplier_relation.source_item_id,
        )
    ).scalar_one_or_none()
    if not request_relation:
        return
    create_document_relation(
        source_type="purchase_request",
        source_id=request_relation.source_id,
        source_item_id=request_relation.source_item_id,
        target_type="purchase_order",
        target_id=target_id,
        target_item_id=target_item_id,
        qty=qty,
        uom=uom,
        rate=rate,
        amount=amount,
    )


def _msg_cantidad_item(item_code: str) -> str:
    """Mensaje para cantidad de item no positiva."""
    return _("La cantidad del item %(item_code)s debe ser mayor a cero.") % {"item_code": item_code}


def _msg_item_inexistente(item_code: str) -> str:
    """Mensaje para item inexistente."""
    return _("El item %(item_code)s no existe.") % {"item_code": item_code}


def _msg_item_no_comprable(item_code: str) -> str:
    """Mensaje para item no habilitado para compra."""
    return _("El item %(item_code)s no está habilitado para compra.") % {"item_code": item_code}


def _discounted_order_amount(gross: Decimal, percentage: Decimal, discount: Decimal) -> Decimal:
    """Aplica el descuento comercial antes del redondeo de la moneda."""
    if percentage > 0:
        return gross * (Decimal("100") - percentage) / Decimal("100")
    return max(gross - discount, Decimal("0")) if discount > 0 else gross


def _save_purchase_order_line(
    order: Any,
    i: int,
    item_code: str,
    award_items: list[Any],
    award_source: Any,
    exchange_rate: Decimal,
) -> tuple[Decimal, Decimal]:
    """Valida y persiste una línea de orden de compra."""
    qty = _form_decimal(f"qty_{i}", "1")
    if qty <= 0:
        raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
    item_obj = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if not item_obj:
        raise DocumentFlowError(_msg_item_inexistente(item_code), 400)
    if not item_obj.is_active or not item_obj.is_purchase_item:
        raise DocumentFlowError(_msg_item_no_comprable(item_code), 400)
    rate = _form_decimal(f"rate_{i}", "0")
    uom = request.form.get(f"uom_{i}") or None
    if award_items:
        source_item_id = request.form.get(f"source_item_id_{i}") or ""
        award_line = _award_line_for_request(item_code, source_item_id, award_items, award_source)
        if award_line is None or not _award_conditions_match(award_line, uom or "", rate):
            raise DocumentFlowError(_("La línea debe conservar la UOM y el precio adjudicados."), 400)
        quotation_line = database.session.get(SupplierQuotationItem, award_line.supplier_quotation_item_id)
        qty_in_base_uom = _award_line_base_quantity(award_line, quotation_line, qty)
        rate = _award_decimal(award_line.rate)
        uom = quotation_line.uom
    else:
        qty_in_base_uom = _relation_qty_in_base_uom(item_obj, qty, uom)
    discount_percentage = _form_decimal(f"discount_percentage_{i}", "0", max_fractional_digits=4)
    discount_amount = _form_decimal(f"discount_amount_{i}", "0", max_fractional_digits=8)
    if not (Decimal("0") <= discount_percentage <= Decimal("100")) or discount_amount < 0:
        raise DocumentFlowError(_("El descuento de la línea no es válido."), 400)
    raw_amount = (qty * rate) if award_items else _line_amount(i)
    raw_amount = _discounted_order_amount(raw_amount, discount_percentage, discount_amount)
    amount = quantize_currency_amount(raw_amount, order.transaction_currency)
    linea = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code=item_code,
        item_name=request.form.get(f"item_name_{i}", ""),
        description=request.form.get(f"description_{i}"),
        qty=qty,
        uom=uom,
        rate=rate,
        amount=amount,
        discount_percentage=discount_percentage or None,
        discount_amount=discount_amount or None,
    )
    linea.qty_in_base_uom = qty_in_base_uom
    linea.base_amount, linea.base_rate = _compute_base_amounts(amount, exchange_rate, order.base_currency)
    database.session.add(linea)
    database.session.flush()
    _create_line_relation(
        i,
        "purchase_order",
        order.id,
        linea.id,
        qty,
        uom,
        rate,
        amount,
        qty_in_base_uom if award_items else None,
    )
    _create_purchase_request_relation_from_supplier_quotation(
        request.form.get(f"source_id_{i}"),
        request.form.get(f"source_item_id_{i}"),
        order.id,
        linea.id,
        qty,
        uom,
        rate,
        amount,
    )
    return qty, amount


def _save_purchase_order_items(order_id: str, award_source: Any = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una orden de compra desde el formulario."""
    order = database.session.get(PurchaseOrder, order_id)
    if order is None:
        raise DocumentFlowError(_("La orden de compra no existe."), 404)
    exchange_rate = _purchase_exchange_rate(order.company, order.posting_date, order.transaction_currency)
    award_items = (
        _award_items(database.session.get(PurchaseQuotationAward, order.purchase_award_id)) if order.purchase_award_id else []
    )
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    for i, item_code in form_line_items(request.form, "item_code"):
        if not item_code.strip():
            continue
        qty, amount = _save_purchase_order_line(order, i, item_code, award_items, award_source, exchange_rate)
        total_qty += qty
        total += amount
        line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_purchase_quotation_items(quotation_id: str) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una solicitud de cotización de compra desde el formulario."""
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    for i, item_code in form_line_items(request.form, "item_code"):
        if item_code.strip():
            qty = _form_decimal(f"qty_{i}", "1")
            if qty <= 0:
                raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
            uom = request.form.get(f"uom_{i}") or None
            linea = PurchaseQuotationItem(
                purchase_quotation_id=quotation_id,
                item_code=item_code,
                item_name=request.form.get(f"item_name_{i}", ""),
                description=request.form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=Decimal("0"),
                amount=Decimal("0"),
            )
            linea.qty_in_base_uom = _relation_qty_in_base_uom(linea, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "purchase_quotation", quotation_id, linea.id, qty, uom, Decimal("0"), Decimal("0"))
            total_qty += qty
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_purchase_request_items(request_id: str, values: Mapping[str, Any] | None = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una solicitud de compra desde el formulario."""
    form = _purchase_form(values)
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    for i, item_code in form_line_items(form, "item_code"):
        if item_code.strip():
            qty = _form_decimal(f"qty_{i}", "1", values=form)
            if qty <= 0:
                raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
            linea = PurchaseRequestItem(
                purchase_request_id=request_id,
                item_code=item_code,
                item_name=form.get(f"item_name_{i}", ""),
                description=form.get(f"description_{i}"),
                qty=qty,
                uom=form.get(f"uom_{i}") or None,
                rate=Decimal("0"),
                amount=Decimal("0"),
            )
            linea.qty_in_base_uom = _relation_qty_in_base_uom(linea, qty, linea.uom)
            database.session.add(linea)
            total_qty += qty
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _save_supplier_quotation_items(quotation_id: str) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una cotización de proveedor desde el formulario."""
    quotation = database.session.get(SupplierQuotation, quotation_id)
    currency = getattr(quotation, "transaction_currency", None)
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    for i, item_code in form_line_items(request.form, "item_code"):
        if item_code.strip():
            qty = _form_decimal(f"qty_{i}", "1")
            if qty <= 0:
                raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
            item_obj = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
            if not item_obj:
                raise DocumentFlowError(_msg_item_inexistente(item_code), 400)
            if not item_obj.is_active or not item_obj.is_purchase_item:
                raise DocumentFlowError(_msg_item_no_comprable(item_code), 400)
            rate = _form_decimal(f"rate_{i}", "0", max_fractional_digits=8)
            amount = quantize_currency_amount(_line_amount(i), currency) if currency else _line_amount(i)
            uom = request.form.get(f"uom_{i}") or None
            linea = SupplierQuotationItem(
                supplier_quotation_id=quotation_id,
                item_code=item_code,
                item_name=request.form.get(f"item_name_{i}", ""),
                description=request.form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
            )
            linea.qty_in_base_uom = _relation_qty_in_base_uom(linea, qty, uom)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(i, "supplier_quotation", quotation_id, linea.id, qty, uom, rate, amount)
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _active_receipt_items(receipt_id: str) -> list[PurchaseReceiptItem]:
    """Devuelve solo las líneas vigentes de una recepción de compra."""
    return list(
        database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt_id, is_superseded=False)
        )
        .scalars()
        .all()
    )


def _active_invoice_items(invoice_id: str) -> list[PurchaseInvoiceItem]:
    """Devuelve solo las líneas vigentes de una factura de compra."""
    return list(
        database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
        )
        .scalars()
        .all()
    )


def _purchase_invoice_line_warehouse(
    index: int,
    item_code: str,
    values: Mapping[str, Any] | None,
) -> str | None:
    """Resolve a purchase invoice line warehouse, inheriting receipt provenance."""
    form = _purchase_form(values)
    if form.get(f"source_type_{index}") != "purchase_receipt":
        warehouse_code = str(form.get(f"warehouse_{index}") or "").strip() or None
        if warehouse_code:
            from cacao_accounting.database import Warehouse

            selected_warehouse = database.session.execute(
                database.select(Warehouse).filter_by(code=warehouse_code, company=form.get("company"))
            ).scalar_one_or_none()
            if selected_warehouse is None or not selected_warehouse.is_active:
                raise DocumentFlowError(_("La bodega seleccionada no pertenece a la compañía o está inactiva."), 400)
        return warehouse_code
    receipt_id = form.get(f"source_id_{index}")
    receipt_item_id = form.get(f"source_item_id_{index}")
    receipt_item = database.session.get(PurchaseReceiptItem, receipt_item_id) if receipt_item_id else None
    if (
        receipt_item is None
        or receipt_item.purchase_receipt_id != receipt_id
        or receipt_item.item_code != item_code
        or receipt_item.is_superseded
    ):
        return None
    return receipt_item.warehouse


def _purchase_receipt_source_rate(
    index: int,
    receipt: PurchaseReceipt | None,
    item_code: str,
    qty: Decimal,
    line_base_qty: Decimal,
    values: Mapping[str, Any] | None = None,
) -> Decimal | None:
    """Resolve a sourced line's rate in the presentation UOM of the new line."""
    form = _purchase_form(values)
    source_type = form.get(f"source_type_{index}")
    source_id = form.get(f"source_id_{index}")
    source_item_id = form.get(f"source_item_id_{index}")
    is_return = bool(receipt and receipt.is_return)
    if is_return:
        if source_type != "purchase_receipt" or source_id != receipt.reversal_of:
            raise DocumentFlowError(_("La devolución debe usar la recepción original como origen."), 400)
        source_spec = (PurchaseReceipt, PurchaseReceiptItem, "purchase_receipt_id")
    elif source_type == "purchase_order":
        source_spec = (PurchaseOrder, PurchaseOrderItem, "purchase_order_id")
    else:
        return None
    source_model, source_item_model, source_parent_field = source_spec
    source = database.session.get(source_model, source_id) if source_id else None
    source_item = database.session.get(source_item_model, source_item_id) if source_item_id else None
    if not source or not source_item or source.docstatus != 1 or getattr(source, "is_return", False):
        raise DocumentFlowError(_("El documento origen y su línea deben existir y estar aprobados."), 400)
    if getattr(source_item, source_parent_field) != source.id or getattr(source_item, "is_superseded", False):
        raise DocumentFlowError(_("La línea origen no pertenece al documento indicado."), 400)
    if source.company != (receipt.company if receipt else None):
        raise DocumentFlowError(_("El documento origen debe pertenecer a la misma compañía."), 400)
    if source_item.item_code != item_code:
        raise DocumentFlowError(_("El artículo debe coincidir con la línea del documento origen."), 400)
    return _sourced_line_rate(source_item, qty, line_base_qty)


def _sourced_line_rate(source_item: Any, qty: Decimal, line_base_qty: Decimal) -> Decimal:
    """Deriva la tarifa destino desde el valor por unidad base de la línea origen."""
    source_rate = coerce_decimal(source_item.rate or 0, field_name=_("tarifa"), non_negative=True)
    source_qty = coerce_decimal(getattr(source_item, "qty", 0) or 0, field_name=_("Cantidad"), non_negative=True)
    source_base_qty = coerce_decimal(
        getattr(source_item, "qty_in_base_uom", None) or source_qty,
        field_name=_("Cantidad"),
        non_negative=True,
    )
    source_amount = coerce_decimal(
        getattr(source_item, "amount", None) or source_rate * source_qty,
        field_name=_("Importe"),
        non_negative=True,
    )
    if source_base_qty <= 0 or qty <= 0 or line_base_qty <= 0:
        raise DocumentFlowError(_("No se puede convertir la tarifa del documento origen a la UOM de la devolución."), 400)
    # La línea origen fija el valor por unidad base; la tarifa destino se deriva
    # de esa misma unidad para que amount = qty * rate no mezcle presentaciones.
    if getattr(source_item, "discount_percentage", None) or getattr(source_item, "discount_amount", None):
        # La tarifa de una línea con descuento comercial es la referencia bruta
        # antes del descuento; usar el importe neto la aplicaría dos veces.
        base_rate = source_rate * source_qty / source_base_qty
    else:
        base_rate = source_amount / source_base_qty
    # La tarifa se persiste en columnas Numeric(24, 8): el cociente se ajusta a
    # la escala de la columna en esta frontera; el importe de la línea se
    # recalcula y cuantiza por moneda aguas abajo.
    return quantize_scale(base_rate * line_base_qty / qty, 8)


_PURCHASE_SOURCE_LINE_MODELS: dict[str, tuple[type[Any], str]] = {
    "purchase_order": (PurchaseOrderItem, "purchase_order_id"),
    "purchase_receipt": (PurchaseReceiptItem, "purchase_receipt_id"),
    "purchase_invoice": (PurchaseInvoiceItem, "purchase_invoice_id"),
}


def _discount_source_item(source_type: str, source_id: str, source_item_id: str) -> Any:
    """Resuelve la línea de compra que respalda el descuento comercial."""
    model_data = _PURCHASE_SOURCE_LINE_MODELS.get(source_type)
    if model_data is not None:
        source_item = database.session.get(model_data[0], source_item_id)
        if source_item is None or getattr(source_item, model_data[1]) != source_id:
            return None
        return source_item
    if source_type == "import_landed_cost":
        return _landed_cost_discount_source_line(source_id, source_item_id)
    return None


def _landed_cost_discount_source_line(landed_cost_id: str, landed_cost_item_id: str) -> Any:
    """Sigue la relación OC/factura → costo de importación hasta la línea con descuento.

    La línea del costo de importación no conserva el descuento comercial, pero
    la relación documental creada al generarla sí apunta a la línea de origen.
    """
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                target_type="import_landed_cost",
                target_id=landed_cost_id,
                target_item_id=landed_cost_item_id,
                status="active",
            )
            .where(DocumentRelation.source_type.in_(("purchase_order", "purchase_invoice")))
            .order_by(DocumentRelation.id.desc())
        )
        .scalars()
        .first()
    )
    if relation is None:
        return None
    model_data = _PURCHASE_SOURCE_LINE_MODELS.get(relation.source_type)
    if model_data is None:
        return None
    source_item = database.session.get(model_data[0], relation.source_item_id)
    if source_item is None or getattr(source_item, model_data[1]) != relation.source_id:
        return None
    return source_item


def _purchase_source_line_discount(
    index: int,
    gross_amount: Decimal,
    currency: str,
    values: Mapping[str, Any] | None = None,
) -> tuple[Decimal | None, Decimal | None, Decimal] | None:
    """Resuelve el descuento comercial de la línea de compra de origen."""
    form = _purchase_form(values)
    source_type = form.get(f"source_type_{index}")
    source_id = form.get(f"source_id_{index}")
    source_item_id = form.get(f"source_item_id_{index}")
    if not (source_type and source_id and source_item_id):
        return None
    source_item: Any = _discount_source_item(str(source_type), source_id, source_item_id)
    if source_item is None:
        return None
    percentage = Decimal(str(getattr(source_item, "discount_percentage", None) or "0"))
    if percentage:
        amount = quantize_currency_amount(gross_amount * percentage / Decimal("100"), currency)
    else:
        source_gross = Decimal(str(getattr(source_item, "qty", 0) or 0)) * Decimal(str(getattr(source_item, "rate", 0) or 0))
        stored_discount = Decimal(str(getattr(source_item, "discount_amount", None) or "0"))
        amount = (
            quantize_currency_amount(gross_amount * stored_discount / source_gross, currency) if source_gross else Decimal("0")
        )
    if amount > gross_amount:
        raise DocumentFlowError(_("El descuento de línea no puede exceder el importe bruto."), 400)
    return percentage or None, amount or None, gross_amount - amount


def _purchase_form_line_discount(
    index: int,
    gross_amount: Decimal,
    currency: str,
    values: Mapping[str, Any] | None = None,
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """Valida y calcula el descuento comercial capturado en la grilla."""
    percentage = _form_decimal(f"discount_percentage_{index}", "0", max_fractional_digits=4, values=values)
    amount = _form_decimal(f"discount_amount_{index}", "0", max_fractional_digits=8, values=values)
    if not (Decimal("0") <= percentage <= Decimal("100")) or amount < 0:
        raise DocumentFlowError(_("El descuento de la línea no es válido."), 400)
    if amount > gross_amount:
        raise DocumentFlowError(_("El descuento de línea no puede exceder el importe bruto."), 400)
    if percentage > 0:
        amount = quantize_currency_amount(gross_amount * percentage / Decimal("100"), currency)
    return percentage or None, amount or None, gross_amount - amount


def _purchase_line_discount(
    index: int,
    gross_amount: Decimal,
    currency: str,
    values: Mapping[str, Any] | None = None,
) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """Resuelve descuento y neto de una línea de compra con fuente autoritativa."""
    gross_amount = quantize_currency_amount(gross_amount, currency)
    discount = _purchase_source_line_discount(index, gross_amount, currency, values) or _purchase_form_line_discount(
        index, gross_amount, currency, values
    )
    percentage, amount, net = discount
    if amount is not None:
        amount = quantize_currency_amount(amount, currency)
        net = gross_amount - amount
    return percentage, amount or None, quantize_currency_amount(net, currency)


def _purchase_receipt_exchange_rate(receipt: PurchaseReceipt) -> Decimal:
    """Resuelve la tasa de la recepción o la vigente para su moneda."""
    if receipt.exchange_rate:
        return Decimal(str(receipt.exchange_rate))
    return _purchase_exchange_rate(receipt.company, receipt.posting_date, receipt.transaction_currency)


def _build_purchase_receipt_item(
    receipt: PurchaseReceipt,
    receipt_id: str,
    index: int,
    item_code: str,
    form: Mapping[str, Any],
    exchange_rate: Decimal,
) -> PurchaseReceiptItem | None:
    """Construye y persiste una línea de recepción desde el formulario.

    Devuelve ``None`` cuando la línea se excluye dejando la cantidad en cero.
    """
    qty = _form_decimal(f"qty_{index}", "1", values=form)
    if qty < 0:
        raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
    if qty == 0:
        # #2741: una línea del embarque puede excluirse dejándola en cero.
        return None
    uom = form.get(f"uom_{index}") or None
    warehouse_code = form.get("to_warehouse") or form.get("warehouse") or form.get(f"warehouse_{index}") or None
    _validate_receipt_warehouse(warehouse_code, item_code, receipt.company)
    linea = PurchaseReceiptItem(
        purchase_receipt_id=receipt_id,
        item_code=item_code,
        item_name=form.get(f"item_name_{index}", ""),
        description=form.get(f"description_{index}"),
        qty=qty,
        uom=uom,
        rate=Decimal("0"),
        amount=Decimal("0"),
        warehouse=warehouse_code,
        batch_id=form.get(f"batch_id_{index}") or None,
        serial_no=form.get(f"serial_no_{index}") or None,
    )
    linea.qty_in_base_uom = _relation_qty_in_base_uom(linea, qty, uom)
    source_rate = _purchase_receipt_source_rate(index, receipt, item_code, qty, linea.qty_in_base_uom, values=form)
    rate = (
        source_rate if source_rate is not None else _form_decimal(f"rate_{index}", "0", max_fractional_digits=8, values=form)
    )
    gross_amount = quantize_currency_amount(qty * rate, receipt.transaction_currency)
    discount_percentage, discount_amount, amount = _purchase_line_discount(
        index, gross_amount, receipt.transaction_currency, form
    )
    linea.rate = rate
    linea.amount = amount
    linea.discount_percentage = discount_percentage
    linea.discount_amount = discount_amount
    linea.base_amount, _base_rate = _compute_base_amounts(linea.amount, exchange_rate, receipt.base_currency)
    database.session.add(linea)
    database.session.flush()
    _create_line_relation(index, "purchase_receipt", receipt_id, linea.id, qty, uom, rate, amount, values=form)
    return linea


def _save_purchase_receipt_items(receipt_id: str, values: Mapping[str, Any] | None = None) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una recepción de compra desde el formulario."""
    receipt = database.session.get(PurchaseReceipt, receipt_id)
    if receipt is None:
        raise DocumentFlowError(_("La recepción no existe."), 404)
    exchange_rate = _purchase_receipt_exchange_rate(receipt)
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    form = _purchase_form(values)
    for index, item_code in form_line_items(form, "item_code"):
        if not item_code.strip():
            continue
        linea = _build_purchase_receipt_item(receipt, receipt_id, index, item_code, form, exchange_rate)
        if linea is None:
            continue
        total_qty += linea.qty
        total += linea.amount
        line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _validate_receipt_warehouse(warehouse_code: str | None, item_code: str | None = None, company: str | None = None) -> None:
    """Valida la bodega indicada en una recepción."""
    item = (
        database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none() if item_code else None
    )
    if not warehouse_code and item is not None and item.is_stock_item:
        raise DocumentFlowError(
            _("El item de inventario '%(item_code)s' requiere una bodega.") % {"item_code": item_code}, 400
        )
    if not warehouse_code:
        return
    from cacao_accounting.database import Warehouse

    warehouse = database.session.execute(database.select(Warehouse).filter_by(code=warehouse_code)).scalar_one_or_none()
    if warehouse is None:
        raise DocumentFlowError(_("Almacén '%(warehouse_code)s' no encontrado.") % {"warehouse_code": warehouse_code}, 404)
    if not warehouse.is_active:
        raise DocumentFlowError(_("Almacén '%(warehouse_code)s' está inactivo.") % {"warehouse_code": warehouse_code}, 409)
    if company and warehouse.company != company:
        raise DocumentFlowError(
            _("Almacén '%(warehouse_code)s' no pertenece a la compañía de la recepción.") % {"warehouse_code": warehouse_code},
            400,
        )


def _line_landed_cost_charge_id(
    invoice: PurchaseInvoice | None,
    index: int,
    form: Mapping[str, Any],
    item_code: str,
) -> str | None:
    """Inherit the landed-cost charge reference from the source invoice line."""
    if invoice is None or invoice.document_type not in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
        return None
    if form.get(f"source_type_{index}") != "purchase_invoice":
        return None
    source_item_id = form.get(f"source_item_id_{index}")
    if not source_item_id:
        return None
    source_item = database.session.get(PurchaseInvoiceItem, source_item_id)
    if source_item is None or source_item.item_code != item_code:
        return None
    source_invoice_id = form.get(f"source_id_{index}")
    if source_invoice_id and source_item.purchase_invoice_id != source_invoice_id:
        return None
    return source_item.import_landed_cost_charge_id


def _save_purchase_invoice_items(
    invoice_id: str,
    values: Mapping[str, Any] | None = None,
    *,
    allow_partial_source_quantity: bool = False,
) -> tuple[Decimal, Decimal]:
    """Guarda las líneas de una factura de compra desde el formulario."""
    invoice = database.session.get(PurchaseInvoice, invoice_id)
    exchange_rate = _purchase_exchange_rate(
        invoice.company if invoice else None,
        invoice.posting_date if invoice else None,
        invoice.transaction_currency if invoice else None,
    )
    target_type = PURCHASE_INVOICE
    total_qty = Decimal("0")
    total = Decimal("0")
    line_count = 0
    form = _purchase_form(values)
    for i, item_code in form_line_items(form, "item_code"):
        if item_code.strip():
            qty = _form_decimal(f"qty_{i}", "1", values=form)
            if qty <= 0:
                raise DocumentFlowError(_msg_cantidad_item(item_code), 400)
            item_obj = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
            if not item_obj:
                raise DocumentFlowError(_msg_item_inexistente(item_code), 400)
            if not item_obj.is_active or not item_obj.is_purchase_item:
                raise DocumentFlowError(_msg_item_no_comprable(item_code), 400)
            rate = _form_decimal(f"rate_{i}", "0", max_fractional_digits=8, values=form)
            gross_amount = quantize_currency_amount(qty * rate, invoice.transaction_currency)
            discount_percentage, discount_amount, amount = _purchase_line_discount(
                i, gross_amount, invoice.transaction_currency, form
            )
            uom = form.get(f"uom_{i}") or None
            linea = PurchaseInvoiceItem(
                purchase_invoice_id=invoice_id,
                item_code=item_code,
                item_name=form.get(f"item_name_{i}", ""),
                description=form.get(f"description_{i}"),
                qty=qty,
                uom=uom,
                rate=rate,
                amount=amount,
                discount_percentage=discount_percentage,
                discount_amount=discount_amount,
                warehouse=_purchase_invoice_line_warehouse(i, item_code, form),
                batch_id=form.get(f"batch_id_{i}") or None,
                serial_no=form.get(f"serial_no_{i}") or None,
                import_landed_cost_charge_id=_line_landed_cost_charge_id(invoice, i, form, item_code),
            )
            linea.qty_in_base_uom = _relation_qty_in_base_uom(linea, qty, uom)
            linea.amount = amount
            linea.base_amount, linea.base_rate = _compute_base_amounts(amount, exchange_rate, invoice.base_currency)
            database.session.add(linea)
            database.session.flush()
            _create_line_relation(
                i,
                target_type,
                invoice_id,
                linea.id,
                qty,
                uom,
                rate,
                amount,
                values=form,
                allow_partial_source_quantity=allow_partial_source_quantity,
            )
            total_qty += qty
            total += amount
            line_count += 1
    if line_count == 0:
        raise DocumentFlowError(DOCUMENT_REQUIRES_LINE_MSG, 400)
    return total_qty, total


def _persist_purchase_invoice_fiscal_snapshot(invoice: PurchaseInvoice, values: Mapping[str, Any] | None = None) -> None:
    """Persist the editable fiscal snapshot captured in the form."""
    items = list(
        database.session.execute(
            database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice.id, is_superseded=False)
        ).scalars()
    )
    subtotal = sum((Decimal(str(item.amount or "0")) for item in items), Decimal("0"))
    form = _purchase_form(values)
    persist_document_fiscal_snapshot(
        company=str(invoice.company or ""),
        document_type=invoice.document_type or PURCHASE_INVOICE,
        document_id=invoice.id,
        currency=effective_currency(invoice),
        tax_lines=form.get("tax_lines_payload"),
        tax_summary=form.get("tax_summary_payload"),
        server_subtotal=subtotal,
        server_total=Decimal(str(invoice.grand_total or "0")),
        category_subtotals=document_item_category_subtotals(items),
        document=invoice,
    )


def _build_purchase_order_transaction_config(items_disponibles, uoms_disponibles, source_origen, initial_source_type):
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_ORDER,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "columns": [{"field": "discount_percentage", "label": _("Descuento %"), "visible": True}],
        "availableSourceTypes": [
            {"value": "purchase_request", "label": _(LABEL_SOLICITUD_COMPRA)},
            {"value": "purchase_quotation", "label": _(LABEL_SOLICITUD_COTIZACION)},
            {"value": "supplier_quotation", "label": _("Cotización de Proveedor")},
        ],
        "initialSourceType": initial_source_type,
    }
    if source_origen:
        from cacao_accounting.document_flow.hydration import prepare_derived_document

        source_type = initial_source_type or str(
            getattr(source_origen, "document_type", "") or type(source_origen).__tablename__
        )
        proposal = prepare_derived_document(
            source_type,
            str(source_origen.id),
            "purchase_order",
            purpose="order",
            company=source_origen.company,
            include_lines=False,
            allow_draft=True,
        )
        header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
        header["posting_date"] = str(date.today())
        transaction_config["initialHeader"] = header
    return transaction_config


def _purchase_order_source_type(request_id: str | None, rfq_id: str | None, quotation_id: str | None) -> str:
    """Resuelve el tipo de documento fuente de una orden de compra."""
    if request_id:
        return "purchase_request"
    if rfq_id:
        return "purchase_quotation"
    if quotation_id:
        return "supplier_quotation"
    return ""


def _purchase_order_selected_company(default_company: str | None) -> str | None:
    """Resuelve la compañía seleccionada para la orden de compra."""
    return request.values.get("company") or default_company


def _purchase_order_catalogs() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Carga catálogos reutilizados por órdenes de compra."""
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    return items_disponibles, uoms_disponibles


def _purchase_order_transaction_config(
    *,
    registro: PurchaseOrder,
    items: list[dict[str, str | None]],
    uoms: list[dict[str, str]],
    columns: list[dict[str, str | bool | int]] | None = None,
) -> dict[str, object]:
    """Construye la configuración transaccional para la edición de órdenes de compra."""
    lineas = database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=registro.id)).scalars()
    return {
        "formKey": FORMKEY_PURCHASE_ORDER,
        "viewKey": "draft",
        "items": items,
        "uoms": uoms,
        "columns": columns or [{"field": "discount_percentage", "label": _("Descuento %"), "visible": True}],
        "availableSourceTypes": [
            {"value": "purchase_request", "label": _(LABEL_SOLICITUD_COMPRA)},
            {"value": "supplier_quotation", "label": _("Cotización de Proveedor")},
        ],
        "initialHeader": {
            "company": registro.company or "",
            "transaction_currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.supplier_id or "",
            "party_label": registro.supplier_name or "",
            **_logistics_values(registro),
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                **get_target_line_source("purchase_order", item.id),
            }
            for item in lineas
        ],
    }


def _purchase_order_source(form: dict) -> Any:
    """Resolve the first purchase-flow source document supplied by the form."""
    for model, key in (
        (PurchaseRequest, "from_request"),
        (PurchaseQuotation, "from_rfq"),
        (SupplierQuotation, "from_supplier_quotation"),
    ):
        source_id = form.get(key)
        if source_id:
            return database.session.get(model, source_id)
    return None


def _purchase_order_edit_source(registro: PurchaseOrder) -> Any:
    """Resolve the active source of an existing order for award validation."""
    source = _purchase_order_source(request.form)
    if source is not None:
        return source
    relation = database.session.execute(
        database.select(DocumentRelation)
        .where(
            DocumentRelation.target_type == "purchase_order",
            DocumentRelation.target_id == registro.id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    if relation is None:
        return None
    source_models = {
        "purchase_request": PurchaseRequest,
        "purchase_quotation": PurchaseQuotation,
        "supplier_quotation": SupplierQuotation,
    }
    model = source_models.get(relation.source_type)
    return database.session.get(model, relation.source_id) if model else None


def _validate_purchase_order_sourcing(
    sourcing_config: Any, source: Any, award_id: str | None, exception_reason: str | None
) -> bool:
    """Validate comparison or authorized exception requirements for an order."""
    direct_supplier_quotation = isinstance(source, SupplierQuotation) and bool(source.purchase_quotation_id)
    normalized_reason = (exception_reason or "").strip()
    if sourcing_config.require_comparison and not award_id:
        if not direct_supplier_quotation and not (is_purchase_manager(current_user.id) and normalized_reason):
            flash_error(
                PurchaseSourcingError(
                    _("La Orden de Compra debe originarse en un comparativo o incluir una excepción autorizada.")
                )
            )
            return False
    return True


def _award_status_allows_edit(award: PurchaseQuotationAward, current_order_id: str | None) -> bool:
    """Allow a used award only while editing the order it originally generated."""
    if award.status == "finalized":
        return True
    if award.status != "used" or not current_order_id:
        return False
    return (
        database.session.execute(
            database.select(PurchaseOrder.id).where(
                PurchaseOrder.id == current_order_id,
                PurchaseOrder.purchase_award_id == award.id,
            )
        ).scalar_one_or_none()
        is not None
    )


def _validate_purchase_order_award(
    award_id: str | None,
    company: str | None,
    *,
    source: Any = None,
    supplier_id: str | None = None,
    form: Any = None,
    current_order_id: str | None = None,
) -> Any:
    """Load an applicable award and verify company, source, supplier and lines."""
    award = database.session.get(PurchaseQuotationAward, award_id) if award_id else None
    if award_id and (not award or not _award_status_allows_edit(award, current_order_id)):
        flash_error(PurchaseSourcingError(_("La adjudicación seleccionada no es válida.")))
        return None, False
    if award and award.company != company:
        flash_error(PurchaseSourcingError(_("La adjudicación no pertenece a la compañía seleccionada.")))
        return None, False
    if award is None:
        return None, True
    if not supplier_id:
        flash_error(PurchaseSourcingError(_("La adjudicación requiere un proveedor seleccionado.")))
        return None, False
    if not _award_matches_source(award, source):
        flash_error(PurchaseSourcingError(_("La adjudicación no corresponde al origen seleccionado.")))
        return None, False
    try:
        award, award_items = _lock_and_reload_award(award)
    except DBAPIError:
        database.session.rollback()
        flash_error(DocumentFlowError(_("Otra orden está usando esta adjudicación. Intente nuevamente."), 409))
        return None, False
    if not _award_still_valid(award, company, source, current_order_id):
        flash_error(PurchaseSourcingError(_("La adjudicación seleccionada no es válida.")))
        return None, False
    try:
        matches_order = _award_matches_supplier_and_lines(
            award, supplier_id, form, source, current_order_id, award_items=award_items
        )
    except DocumentFlowError as exc:
        database.session.rollback()
        flash_error(exc)
        return None, False
    if not matches_order:
        database.session.rollback()
        flash_error(PurchaseSourcingError(_("La adjudicación no corresponde al proveedor o líneas de la orden.")))
        return None, False
    return award, True


def _award_still_valid(
    award: PurchaseQuotationAward | None,
    company: str | None,
    source: Any,
    current_order_id: str | None = None,
) -> bool:
    """Recheck the reloaded award before any quantity is accepted."""
    return bool(
        award is not None
        and _award_status_allows_edit(award, current_order_id)
        and award.company == company
        and _award_matches_source(award, source)
    )


def _lock_and_reload_award(
    award: PurchaseQuotationAward,
) -> tuple[PurchaseQuotationAward | None, list[PurchaseQuotationAwardItem]]:
    """Serialize the award and read its confirmed header and lines under lock.

    Una lectura normal posterior al bloqueo puede seguir viendo la instantánea
    anterior al commit rival. La cabecera y las líneas se recargan con
    ``FOR UPDATE`` y ``populate_existing`` para que la validación
    observe el estado realmente confirmado.
    """
    _lock_award_consumption(award, _award_items(award))
    current_award = _fetch_award_locked(str(award.id))
    if current_award is None:
        return None, []
    return current_award, _award_items(current_award, for_update=True)


def _fetch_award_locked(award_id: str) -> PurchaseQuotationAward | None:
    """Return the award as currently committed, refreshing the identity map."""
    return database.session.execute(
        database.select(PurchaseQuotationAward)
        .where(PurchaseQuotationAward.id == award_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _award_matches_source(award: PurchaseQuotationAward, source: Any) -> bool:
    """Return whether the award belongs to the purchase-flow source."""
    if isinstance(source, PurchaseQuotation):
        return award.purchase_quotation_id == source.id
    if isinstance(source, SupplierQuotation):
        return bool(source.purchase_quotation_id) and award.purchase_quotation_id == source.purchase_quotation_id
    return False


def _award_decimal(value: Any) -> Decimal:
    """Convierte un valor de formulario o modelo a Decimal seguro."""
    try:
        result = Decimal(str(value or "0"))
        return result if result.is_finite() else Decimal("0")
    except (ArithmeticError, ValueError):
        return Decimal("0")


def _award_matches_supplier_and_lines(
    award: PurchaseQuotationAward,
    supplier_id: str | None,
    form: Any,
    source: Any,
    current_order_id: str | None = None,
    *,
    award_items: list[PurchaseQuotationAwardItem] | None = None,
) -> bool:
    """Return whether award items cover the selected supplier and submitted lines."""
    award_items = award_items if award_items is not None else _award_items(award)
    if not award_items:
        return False
    if form is None:
        return False
    requested = _order_form_lines(form)
    if not requested:
        return False
    accumulated: dict[str, Decimal] = {}
    for item_code, qty, source_item_id, uom, rate in requested:
        if not qty.is_finite() or qty <= 0:
            return False
        candidate = _award_line_for_request(item_code, source_item_id, award_items, source)
        if (
            candidate is None
            or not _award_line_matches_supplier(candidate, supplier_id)
            or not _award_conditions_match(candidate, uom, rate)
        ):
            return False
        accumulated[candidate.id] = accumulated.get(candidate.id, Decimal("0")) + qty
    awarded_by_id = {line.id: _award_decimal(line.qty) for line in award_items}
    award_lines_by_id = {line.id: line for line in award_items}
    for line_id, requested_qty in accumulated.items():
        award_line = award_lines_by_id.get(line_id)
        quotation_line = (
            database.session.get(SupplierQuotationItem, award_line.supplier_quotation_item_id) if award_line else None
        )
        if award_line is None or requested_qty > awarded_by_id[line_id]:
            return False
        requested_base = _award_line_base_quantity(award_line, quotation_line, requested_qty)
        award_base = _award_line_base_quantity(award_line, quotation_line, awarded_by_id[line_id])
        consumed_base = _award_consumed_base_quantity(award, award_line, current_order_id)
        if consumed_base + requested_base > award_base:
            return False
    return True


def _award_items(award: PurchaseQuotationAward, *, for_update: bool = False) -> list[PurchaseQuotationAwardItem]:
    """Return the persisted lines of an award, optionally as a current read."""
    query = database.select(PurchaseQuotationAwardItem).filter_by(award_id=award.id)
    if for_update:
        query = query.with_for_update()
    return list(database.session.execute(query.execution_options(populate_existing=for_update)).scalars())


def _lock_award_consumption(award: PurchaseQuotationAward, award_items: list[PurchaseQuotationAwardItem]) -> None:
    """Serialize availability checks and order creation for each awarded line."""
    for award_line in sorted(award_items, key=lambda line: line.id):
        _lock_document_flow_source("purchase_award", award.id, award_line.id, "purchase_order")


def _award_has_active_manual_orders(award_id: str) -> bool:
    """Return whether active purchase-order relations already use the award."""
    return (
        database.session.execute(
            database.select(DocumentRelation.id)
            .join(PurchaseOrder, PurchaseOrder.id == DocumentRelation.target_id)
            .where(
                PurchaseOrder.purchase_award_id == award_id,
                DocumentRelation.target_type == "purchase_order",
                DocumentRelation.status == "active",
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _award_consumed_base_quantity(
    award: PurchaseQuotationAward,
    award_line: PurchaseQuotationAwardItem,
    current_order_id: str | None,
) -> Decimal:
    """Sum active base quantities previously ordered from one canonical award line."""
    source_match = or_(
        and_(
            DocumentRelation.source_type == "supplier_quotation",
            DocumentRelation.source_id == award_line.supplier_quotation_id,
            DocumentRelation.source_item_id == award_line.supplier_quotation_item_id,
        ),
        and_(
            DocumentRelation.source_type == "purchase_quotation",
            DocumentRelation.source_id == award.purchase_quotation_id,
            DocumentRelation.source_item_id == award_line.purchase_quotation_item_id,
        ),
    )
    query = (
        database.select(DocumentRelation.qty_in_base_uom)
        .join(PurchaseOrder, PurchaseOrder.id == DocumentRelation.target_id)
        .where(
            PurchaseOrder.purchase_award_id == award.id,
            DocumentRelation.target_type == "purchase_order",
            DocumentRelation.status == "active",
            source_match,
        )
    )
    if current_order_id:
        query = query.where(PurchaseOrder.id != current_order_id)
    if database.session.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    cantidades = database.session.execute(query).scalars().all()
    return sum((_award_decimal(cantidad) for cantidad in cantidades), Decimal("0"))


def _award_line_matches_supplier(award_line: PurchaseQuotationAwardItem, supplier_id: str | None) -> bool:
    """Return whether one awarded line belongs to the selected supplier."""
    quotation = database.session.get(SupplierQuotation, award_line.supplier_quotation_id)
    return bool(quotation and supplier_id and quotation.supplier_id == supplier_id)


def _order_form_lines(form: Any) -> list[tuple[str, Decimal, str, str, Decimal]]:
    """Return the item, quantity, source row, unit and price submitted for an order."""
    lines: list[tuple[str, Decimal, str, str, Decimal]] = []
    for index, raw_item_code in form_line_items(form, "item_code"):
        item_code = raw_item_code.strip()
        if item_code:
            lines.append(
                (
                    item_code,
                    _award_decimal(form.get(f"qty_{index}")),
                    str(form.get(f"source_item_id_{index}") or ""),
                    str(form.get(f"uom_{index}") or ""),
                    _award_decimal(form.get(f"rate_{index}")) if form.get(f"rate_{index}") not in (None, "") else None,
                )
            )
    return lines


def _award_line_for_request(
    item_code: str,
    source_item_id: str,
    award_items: list[PurchaseQuotationAwardItem],
    source: Any,
) -> PurchaseQuotationAwardItem | None:
    """Resolve one submitted source row to its canonical awarded line."""
    if not source_item_id:
        return None
    source_field = "supplier_quotation_item_id" if isinstance(source, SupplierQuotation) else "purchase_quotation_item_id"
    candidates = [
        item for item in award_items if item.item_code == item_code and getattr(item, source_field) == source_item_id
    ]
    return candidates[0] if len(candidates) == 1 else None


def _award_conditions_match(award_line: PurchaseQuotationAwardItem, uom: str, rate: Decimal | None) -> bool:
    """Require the submitted order line to retain awarded unit and price."""
    quotation_line = database.session.get(SupplierQuotationItem, award_line.supplier_quotation_item_id)
    return bool(
        quotation_line and uom and quotation_line.uom == uom and rate is not None and rate == _award_decimal(award_line.rate)
    )


def _award_line_base_quantity(
    award_line: PurchaseQuotationAwardItem,
    quotation_line: SupplierQuotationItem | None,
    qty: Decimal,
) -> Decimal:
    """Scale the supplier line's persisted base quantity for a partial award use."""
    if quotation_line is None:
        raise DocumentFlowError(_("La línea de oferta adjudicada ya no está disponible."), 400)
    source_qty = _award_decimal(quotation_line.qty)
    source_base_qty = _award_decimal(quotation_line.qty_in_base_uom)
    awarded_qty = _award_decimal(award_line.qty)
    if source_qty <= 0 or source_base_qty <= 0 or qty <= 0 or qty > awarded_qty:
        raise DocumentFlowError(_("La línea de oferta adjudicada no conserva una cantidad base válida."), 400)
    return (qty * source_base_qty / source_qty).quantize(Decimal("0.000000001"))


def _purchase_order_comparison_open(source: Any) -> bool:
    """Return whether the source supplier quotation still lacks a finalized award."""
    if not isinstance(source, SupplierQuotation) or not source.purchase_quotation_id:
        return False
    return (
        database.session.execute(
            database.select(PurchaseQuotationAward.id)
            .where(PurchaseQuotationAward.purchase_quotation_id == source.purchase_quotation_id)
            .where(PurchaseQuotationAward.status.in_(("finalized", "used", "closed")))
        ).scalar_one_or_none()
        is None
    )


def _purchase_order_exception_audit(
    *, source: Any, award_id: str | None, exception_reason: str | None, require_comparison: bool
) -> tuple[str | None, str | None]:
    """Normaliza la justificación y resuelve el aprobador cuando se usa la excepción."""
    normalized = (exception_reason or "").strip() or None
    direct_quotation = isinstance(source, SupplierQuotation) and bool(source.purchase_quotation_id)
    used = bool(normalized and require_comparison and not award_id and not direct_quotation)
    approver = None
    if used:
        user_id = getattr(current_user, "id", None)
        approver = str(user_id) if user_id else None
    return (normalized if used else None), approver


def _purchase_order_context(form: dict):
    """Validate sourcing data and resolve the context for a purchase order."""
    award_id = form.get("purchase_award_id") or None
    exception_reason = form.get("comparison_exception_reason") or None
    sourcing_config = get_purchase_sourcing_config()
    source = _purchase_order_source(form)
    if not _validate_purchase_order_sourcing(sourcing_config, source, award_id, exception_reason):
        return None
    audited_reason, audited_approver = _purchase_order_exception_audit(
        source=source,
        award_id=award_id,
        exception_reason=exception_reason,
        require_comparison=bool(sourcing_config.require_comparison),
    )
    valid_award = _validate_purchase_order_award(
        award_id,
        form.get("company") or None,
        source=source,
        supplier_id=form.get("supplier_id") or None,
        form=form,
    )[1]
    if not valid_award:
        return None
    supplier_id = form.get("supplier_id") or None
    posting_date = _parse_date(form.get("posting_date"))
    comparison_open = _purchase_order_comparison_open(source)
    company, transaction_currency = _validate_purchase_flow_header(source, form)
    transaction_currency = transaction_currency or form.get("transaction_currency") or form.get("currency") or None
    supplier = _validated_purchase_supplier(supplier_id, company)
    return (
        award_id,
        supplier_id,
        supplier,
        posting_date,
        company,
        transaction_currency,
        comparison_open,
        audited_reason,
        audited_approver,
    )


def _create_purchase_order_from_request(form: dict):
    """Crea una orden de compra desde el formulario enviado."""
    try:
        context = _purchase_order_context(form)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None
    if context is None:
        return None
    (
        award_id,
        supplier_id,
        supplier,
        posting_date,
        company,
        transaction_currency,
        comparison_open,
        exception_reason,
        exception_approved_by,
    ) = context
    exige_acceso_compania("purchases", company, "crear")
    orden = PurchaseOrder(
        supplier_id=supplier_id,
        supplier_name=supplier.name if supplier else None,
        company=company,
        posting_date=posting_date,
        remarks=form.get("remarks"),
        transaction_currency=transaction_currency,
        base_currency=company_currency(company),
        purchase_award_id=award_id,
        comparison_exception_reason=exception_reason,
        comparison_exception_approved_by=exception_approved_by,
        docstatus=0,
    )
    source = None
    for model, key in (
        (PurchaseRequest, "from_request"),
        (PurchaseQuotation, "from_rfq"),
        (SupplierQuotation, "from_supplier_quotation"),
    ):
        if form.get(key):
            source = database.session.get(model, form.get(key))
            break
    _copy_logistics(orden, source, form)
    orden.landed_cost_estimates_json = _landed_cost_snapshot(form=form, source=source)
    try:
        database.session.add(orden)
        database.session.flush()
        assign_document_identifier(
            document=orden,
            entity_type="purchase_order",
            posting_date_raw=posting_date,
            naming_series_id=form.get("naming_series") or None,
        )
        total_qty, total = _save_purchase_order_items(orden.id, award_source=source)
        if source:
            source_type = {
                PurchaseRequest: "purchase_request",
                PurchaseQuotation: "purchase_quotation",
                SupplierQuotation: "supplier_quotation",
            }[type(source)]
            order_items = (
                database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=orden.id))
                .scalars()
                .all()
            )
            _validate_purchase_source_link(orden, source_type, source.id, order_items)
        orden.total_qty = total_qty
        orden.total = total
        orden.net_total = total
        orden.grand_total = total
        orden.exchange_rate = _purchase_exchange_rate(company, posting_date, transaction_currency)
        orden.base_total = quantize_currency_amount(total * orden.exchange_rate, orden.base_currency)
        log_create(orden)
        database.session.commit()
        flash(_("Orden de compra creada correctamente."), "success")
        if comparison_open:
            flash(
                _("Advertencia: la orden se creó desde una cotización de proveedor mientras el comparativo sigue abierto."),
                "warning",
            )
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=orden.id))
    except (IdentifierConfigurationError, DocumentFlowError, ValueError) as exc:
        database.session.rollback()
        flash_error(exc)
        return None


def _check_optimistic_version(registro: Any) -> str | None:
    """Rechaza ediciones sin versión válida o con una versión obsoleta (#1680)."""
    raw_version = request.form.get("version")
    try:
        if raw_version in (None, ""):
            raise ValueError("missing version")
        submitted = int(raw_version)
    except (TypeError, ValueError):
        submitted = -1
    current = int(getattr(registro, "version", 0) or 0)
    if submitted != current:
        database.session.rollback()
        flash(
            _(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC),
            "danger",
        )
        return "stale"
    return None


def _update_purchase_order_from_request(registro: PurchaseOrder):
    """Actualiza una orden de compra desde el formulario enviado."""
    if _check_optimistic_version(registro):
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))
    has_source = (
        bool(registro.purchase_award_id)
        or database.session.execute(
            database.select(DocumentRelation.id)
            .where(
                DocumentRelation.target_type == "purchase_order",
                DocumentRelation.target_id == registro.id,
                DocumentRelation.status == "active",
            )
            .limit(1)
        ).scalar_one_or_none()
    )
    before_state = _capture_purchase_state(registro)
    source = None
    if registro.purchase_award_id:
        source = _purchase_order_edit_source(registro)
        valid_award = _validate_purchase_order_award(
            registro.purchase_award_id,
            registro.company,
            source=source,
            supplier_id=request.form.get("supplier_id") or None,
            form=request.form,
            current_order_id=registro.id,
        )[1]
        if not valid_award:
            return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))
    revert_relations_for_target("purchase_order", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("purchase_order", registro.id)
    supplier_id = request.form.get("supplier_id") or None
    requested_company = request.form.get("company") or registro.company
    requested_currency = (
        request.form.get("transaction_currency") or request.form.get("currency") or registro.transaction_currency
    )
    if has_source and (requested_company != registro.company or requested_currency != registro.transaction_currency):
        database.session.rollback()
        flash(_("La compañía y moneda de una orden derivada no pueden cambiarse."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))
    try:
        supplier = _validated_purchase_supplier(supplier_id, requested_company)
    except ValueError as error:
        database.session.rollback()
        flash_error(error)
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))
    registro.supplier_id = supplier_id
    registro.supplier_name = supplier.name if supplier else None
    registro.company = requested_company
    registro.posting_date = _parse_date(request.form.get("posting_date"))
    registro.remarks = request.form.get("remarks")
    _copy_logistics(registro, form=request.form)
    registro.landed_cost_estimates_json = _landed_cost_snapshot(form=request.form)
    registro.transaction_currency = requested_currency
    for item in database.session.execute(
        database.select(PurchaseOrderItem).filter_by(purchase_order_id=registro.id)
    ).scalars():
        database.session.delete(item)
    try:
        total_qty, total = _save_purchase_order_items(registro.id, award_source=source)
        if registro.purchase_award_id:
            source_type = "supplier_quotation" if isinstance(source, SupplierQuotation) else "purchase_quotation"
            items = (
                database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=registro.id))
                .scalars()
                .all()
            )
            _validate_purchase_source_link(registro, source_type, source.id, items)
    except ValueError as error:
        # #1544: una tarifa/cantidad no finita o inválida se presenta como
        # validación; el rollback restaura relaciones y líneas ya marcadas y
        # conserva la orden intacta.
        database.session.rollback()
        flash_error(error)
        return None
    registro.total_qty = total_qty
    registro.total = total
    registro.net_total = total
    registro.grand_total = total
    registro.exchange_rate = _purchase_exchange_rate(registro.company, registro.posting_date, registro.transaction_currency)
    registro.base_total = quantize_currency_amount(total * registro.exchange_rate, registro.base_currency)
    after_state = _capture_purchase_state(registro)
    log_update(registro, before=before_state, after=after_state)
    try:
        database.session.commit()
    except StaleDataError:
        database.session.rollback()
        flash(_("El documento fue modificado por otro usuario. Recargue la p?gina e intente nuevamente."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))
    flash(_("Orden de compra actualizada correctamente."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=registro.id))


def _validate_purchase_flow_header(source: object | None, form_data: Any | None = None) -> tuple[str | None, str | None]:
    """Validate immutable company/currency values for a downstream purchase document."""
    values = form_data or request.form
    company = values.get("company") or None
    currency = values.get("currency") or values.get("transaction_currency") or None
    return validate_immutable_header(source, company, currency)


def _purchase_quotation_origin_id() -> str | None:
    """Obtiene el documento origen para una solicitud de cotización."""
    return request.args.get("from_request") or request.form.get("from_request")


def _purchase_quotation_catalogs() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Carga los catálogos de ítems y unidades usados en solicitudes de cotización."""
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items = transaction_form_item_catalog()
    uoms = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    return items, uoms


def _purchase_quotation_transaction_config(
    *,
    items: list[dict[str, str | None]],
    uoms: list[dict[str, str]],
    initial_source_type: str,
    initial_header: dict[str, str] | None = None,
    columns: list[dict[str, str | bool | int]] | None = None,
) -> dict[str, Any]:
    """Construye la configuración transaccional para solicitudes de cotización."""
    transaction_config: dict[str, Any] = {
        "formKey": FORMKEY_PURCHASE_QUOTATION,
        "viewKey": "draft",
        "items": items,
        "uoms": uoms,
        "showPricing": False,
        "columns": columns or [],
        "availableSourceTypes": [{"value": "purchase_request", "label": _(LABEL_SOLICITUD_COMPRA)}],
        "initialSourceType": initial_source_type,
    }
    if initial_header:
        transaction_config["initialHeader"] = initial_header
    return transaction_config


def _create_purchase_quotation_from_request():
    """Crea una solicitud de cotización a partir del formulario enviado."""
    try:
        supplier_id = request.form.get("supplier_id") or None
        posting_date = _parse_date(request.form.get("posting_date"))
        from_request_id = _purchase_quotation_origin_id()
        source = database.session.get(PurchaseRequest, from_request_id) if from_request_id else None
        company, transaction_currency = _validate_purchase_flow_header(source)
        exige_acceso_compania("purchases", company, "crear")
        supplier = _validated_purchase_supplier(supplier_id, company)
        cotizacion = PurchaseQuotation(
            supplier_id=supplier_id,
            supplier_name=supplier.name if supplier else None,
            company=company,
            transaction_currency=transaction_currency,
            base_currency=company_currency(company),
            posting_date=posting_date,
            remarks=request.form.get("remarks"),
            docstatus=0,
        )
        _copy_logistics(cotizacion, form=request.form)
        database.session.add(cotizacion)
        database.session.flush()
        assign_document_identifier(
            document=cotizacion,
            entity_type="purchase_quotation",
            posting_date_raw=posting_date,
            naming_series_id=request.form.get("naming_series") or None,
        )
        _qty, total = _save_purchase_quotation_items(cotizacion.id)
        if source:
            quotation_items = (
                database.session.execute(database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=cotizacion.id))
                .scalars()
                .all()
            )
            _validate_purchase_source_link(cotizacion, "purchase_request", source.id, quotation_items)
        _set_purchase_document_totals(cotizacion, total)
        log_create(cotizacion)
        database.session.commit()
        flash(_("Solicitud de cotización creada correctamente."), "success")
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=cotizacion.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return None


def _handle_purchase_quotation_edit_post(registro):
    if _check_optimistic_version(registro):
        return redirect(url_for("compras.compras_solicitud_cotizacion", quotation_id=registro.id))
    before_state = _capture_purchase_state(registro)
    try:
        revert_relations_for_target("purchase_quotation", registro.id, reason="draft_edited")
        refresh_source_caches_for_target("purchase_quotation", registro.id)
        supplier_id = request.form.get("supplier_id") or None
        requested_company = request.form.get("company") or registro.company
        supplier = _validated_purchase_supplier(supplier_id, requested_company)
        registro.supplier_id = supplier_id
        registro.supplier_name = supplier.name if supplier else None
        source_relation = database.session.execute(
            database.select(DocumentRelation)
            .where(
                DocumentRelation.target_type == "purchase_quotation",
                DocumentRelation.target_id == registro.id,
                DocumentRelation.source_type == "purchase_request",
                DocumentRelation.status == "active",
            )
            .limit(1)
        ).scalar_one_or_none()
        source = database.session.get(PurchaseRequest, source_relation.source_id) if source_relation else None
        if requested_company != registro.company or (source and source.company != requested_company):
            raise DocumentFlowError(_("La compañía debe permanecer alineada con el documento origen."), 400)
        registro.company = requested_company
        registro.posting_date = _parse_date(request.form.get("posting_date"))
        registro.remarks = request.form.get("remarks")
        _copy_logistics(registro, form=request.form)
        for item in database.session.execute(
            database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=registro.id)
        ).scalars():
            database.session.delete(item)
        _qty, total = _save_purchase_quotation_items(registro.id)
        _set_purchase_document_totals(registro, total)
        after_state = _capture_purchase_state(registro)
        log_update(registro, before=before_state, after=after_state)
        database.session.commit()
    except StaleDataError:
        database.session.rollback()
        flash(_(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC), "danger")
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=registro.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=registro.id))
    flash(_("Solicitud de cotizacion actualizada correctamente."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=registro.id))


def _resolve_receipt_creation_source(
    from_receipt: str | None,
    from_order: str | None,
) -> tuple[PurchaseReceipt | PurchaseOrder | None, str | None]:
    """Resuelve la fuente única de una recepción o devolución manual."""
    receipt_source = database.session.get(PurchaseReceipt, from_receipt) if from_receipt else None
    order_source = database.session.get(PurchaseOrder, from_order) if from_order else None
    if from_receipt and from_order:
        if receipt_source is None or order_source is None:
            raise ValueError(_("El documento origen indicado no existe."))
        if receipt_source.purchase_order_id != order_source.id:
            raise ValueError(_("La recepción de origen no pertenece a la orden indicada."))
        from_order = None
    return receipt_source or order_source, from_order


def _validate_purchase_return_supplier(
    source: PurchaseReceipt | None,
    supplier_id: str | None,
    company: str | None = None,
) -> None:
    """Exige que una devolución conserve compañía y proveedor de la recepción origen.

    La misma invariante se valida al postear; aplicarla en el borrador evita
    preparar un documento que siempre será rechazado (#1755).
    """
    if source is None:
        return
    if source.supplier_id != supplier_id:
        raise ValueError(_("La devolución y la recepción original deben compartir compañía y proveedor."))
    if company and source.company != company:
        raise ValueError(_("La devolución y la recepción original deben compartir compañía y proveedor."))


def _create_purchase_receipt_from_form():
    """Crea una recepción de compra desde el formulario."""
    try:
        receipt = _build_purchase_receipt_from_values(request.form)
        log_create(receipt)
        database.session.commit()
        flash(_("Recepción de compra creada correctamente."), "success")
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None


def _purchase_receipt_source_context(form: Mapping[str, Any]) -> tuple[Any, str | None, Any, str, str]:
    """Resuelve fuente documental, compañía y moneda de la recepción."""
    from_receipt = form.get("from_receipt") or None
    from_order = form.get("from_order") or None
    from_landed_cost_id = form.get("from_landed_cost") or None
    landed_cost_source = _load_landed_cost_receipt_source(from_landed_cost_id, from_receipt, from_order)
    if landed_cost_source is not None:
        from_order = landed_cost_source.purchase_order_id
    source, from_order = _resolve_receipt_creation_source(from_receipt, from_order)
    company, transaction_currency = _validate_purchase_flow_header(source, form_data=form)
    _validate_landed_cost_receipt_source(landed_cost_source, source, company, transaction_currency)
    return source, from_order, landed_cost_source, company, transaction_currency


def _purchase_receipt_base_currency(company: str) -> str:
    """Exige una moneda funcional configurada para la compañía."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    base_currency = company_functional_currency(company)
    if not base_currency:
        raise ValueError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    return base_currency


def _purchase_receipt_supplier(
    form: Mapping[str, Any],
    source: Any,
    company: str,
) -> tuple[str | None, Party | None]:
    """Resuelve y autoriza el proveedor de la recepción."""
    supplier_id = form.get("supplier_id") or None
    supplier_id = supplier_id or getattr(source, "supplier_id", None)
    if form.get("from_receipt"):
        _validate_purchase_return_supplier(source, supplier_id, company)
    supplier = database.session.get(Party, supplier_id) if supplier_id else None
    # The S2P receipt remains an Inventory operation and enforces inventory.create.
    exige_acceso_compania("inventory", company, "crear")
    _validate_supplier_company_membership(supplier_id, company)
    return supplier_id, supplier


def _new_purchase_receipt(
    *,
    source: Any,
    from_order: str | None,
    landed_cost_source: Any,
    company: str,
    supplier_id: str | None,
    supplier: Party | None,
    form: Mapping[str, Any],
    posting_date: Any,
    transaction_currency: str,
    base_currency: str,
) -> PurchaseReceipt:
    """Construye, numera y persiste el encabezado de la recepción."""
    from_receipt = bool(form.get("from_receipt"))
    receipt = PurchaseReceipt(
        supplier_id=supplier_id,
        supplier_name=supplier.name if supplier else None,
        company=company,
        posting_date=posting_date,
        purchase_order_id=getattr(source, "purchase_order_id", None) if from_receipt else from_order,
        import_landed_cost_id=landed_cost_source.id if landed_cost_source is not None else None,
        remarks=form.get("remarks"),
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=(
            Decimal(str(getattr(landed_cost_source or source, "exchange_rate", None)))
            if getattr(landed_cost_source or source, "exchange_rate", None)
            else _purchase_exchange_rate(company, posting_date, transaction_currency)
        ),
        is_return=from_receipt,
        reversal_of=source.id if from_receipt else None,
        docstatus=0,
    )
    _copy_logistics(receipt, source, form)
    receipt.landed_cost_estimates_json = _landed_cost_snapshot(source=source, form=form)
    database.session.add(receipt)
    database.session.flush()
    assign_document_identifier(
        document=receipt,
        entity_type="purchase_receipt",
        posting_date_raw=posting_date,
        naming_series_id=form.get("naming_series") or None,
    )
    return receipt


def _finalize_purchase_receipt(receipt: PurchaseReceipt, landed_cost_source: Any, total: Decimal) -> None:
    """Valida vínculos de origen, cierra remanentes y fija totales."""
    if receipt.purchase_order_id and not receipt.is_return:
        receipt_items = _active_receipt_items(receipt.id)
        _validate_purchase_source_link(receipt, "purchase_order", receipt.purchase_order_id, receipt_items)
    if landed_cost_source is not None and not receipt.is_return:
        _link_receipt_lines_to_landed_cost(receipt, landed_cost_source)
        _close_unreceived_landed_cost_relations(receipt, landed_cost_source)
    _set_purchase_receipt_totals(receipt, total)


def _build_purchase_receipt_from_values(values: Mapping[str, Any]) -> PurchaseReceipt:
    """Build a receipt draft through the same S2P validations as the web flow."""
    form = _purchase_form(values)
    posting_date = _parse_date(form.get("posting_date"))
    source, from_order, landed_cost_source, company, transaction_currency = _purchase_receipt_source_context(form)
    base_currency = _purchase_receipt_base_currency(company)
    supplier_id, supplier = _purchase_receipt_supplier(form, source, company)
    receipt = _new_purchase_receipt(
        source=source,
        from_order=from_order,
        landed_cost_source=landed_cost_source,
        company=company,
        supplier_id=supplier_id,
        supplier=supplier,
        form=form,
        posting_date=posting_date,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
    )
    _total_qty, total = _save_purchase_receipt_items(receipt.id, form)
    _finalize_purchase_receipt(receipt, landed_cost_source, total)
    return receipt


def _planned_relation_base_qty(relation: DocumentRelation) -> Decimal:
    """Resolve the full planned shipment quantity of an OC→ILC relation."""
    if relation.metadata_json:
        try:
            metadata = json.loads(relation.metadata_json)
            if isinstance(metadata, dict) and metadata.get("planned_qty_in_base_uom"):
                planned = Decimal(str(metadata["planned_qty_in_base_uom"]))
                if planned > 0:
                    return planned
        except (TypeError, json.JSONDecodeError, InvalidOperation):
            pass
    return Decimal(str(relation.qty_in_base_uom or 0))


def _partial_shipment_metadata(relation: DocumentRelation, planned: Decimal) -> str:
    """Preserve the planned shipment quantity on a partial receipt relation."""
    metadata: dict[str, Any] = {}
    if relation.metadata_json:
        try:
            loaded = json.loads(relation.metadata_json)
            if isinstance(loaded, dict):
                metadata = loaded
        except (TypeError, json.JSONDecodeError):
            metadata = {}
    metadata["planned_qty_in_base_uom"] = str(planned)
    return json.dumps(metadata)


def _close_unreceived_landed_cost_relations(receipt: PurchaseReceipt, landed_cost: ImportLandedCost) -> None:
    """Libera el remanente OC→ILC de las líneas que no llegaron en la recepción.

    La relación original nunca se borra: se revierte y, si hubo recepción
    parcial, se agrega una revisión nueva por la cantidad efectivamente
    recibida. Así un segundo embarque puede tomar el remanente.
    """
    from cacao_accounting.internal_control_service import flow_evidence_transition

    received = {
        str(item_id): Decimal(str(qty or 0))
        for item_id, qty in database.session.execute(
            database.select(
                DocumentRelation.source_item_id,
                database.func.coalesce(database.func.sum(DocumentRelation.qty_in_base_uom), 0),
            )
            .where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.source_id == landed_cost.id,
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.status == "active",
            )
            .group_by(DocumentRelation.source_item_id)
        ).all()
    }
    relations = (
        database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_id == landed_cost.purchase_order_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed_cost.id,
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .all()
    )
    for relation in relations:
        planned = _planned_relation_base_qty(relation)
        received_qty = received.get(str(relation.target_item_id), Decimal("0"))
        if planned <= 0 or received_qty >= planned:
            continue
        before = {"status": relation.status, "qty": str(relation.qty)}
        with flow_evidence_transition(relation):
            relation.status = "reverted"
            relation.reversed_at = utcnow()
            relation.reversed_by = _current_user_id()
            relation.reversal_reason = "unreceived_shipment_remainder"
            database.session.flush()
        if relation.source_item_id:
            recompute_line_flow_state(
                relation.source_type,
                relation.source_id,
                relation.source_item_id,
                relation.target_type,
                relation.company,
            )
            _update_source_cache(
                relation.source_type,
                relation.source_id,
                relation.source_item_id,
                relation.target_type,
            )
        _audit(
            "document_relation",
            relation.id,
            "revert",
            before,
            {"status": relation.status, "reason": relation.reversal_reason},
        )
        if received_qty <= 0:
            continue
        proportion = received_qty / planned
        replacement = DocumentRelation(
            source_type=relation.source_type,
            source_id=relation.source_id,
            source_item_id=relation.source_item_id,
            target_type=relation.target_type,
            target_id=relation.target_id,
            target_item_id=relation.target_item_id,
            company=relation.company,
            qty=received_qty,
            qty_in_base_uom=received_qty,
            uom=relation.uom,
            rate=relation.rate,
            amount=(Decimal(str(relation.amount or 0)) * proportion if relation.amount is not None else None),
            relation_type=relation.relation_type,
            status="active",
            metadata_json=_partial_shipment_metadata(relation, planned),
        )
        replacement.revision = next_relation_revision(replacement)
        database.session.add(replacement)
        database.session.flush()
        if replacement.source_item_id:
            recompute_line_flow_state(
                replacement.source_type,
                replacement.source_id,
                replacement.source_item_id,
                replacement.target_type,
                replacement.company,
            )
            _update_source_cache(
                replacement.source_type,
                replacement.source_id,
                replacement.source_item_id,
                replacement.target_type,
            )
        _audit(
            "document_relation",
            replacement.id,
            "create",
            None,
            {
                "status": replacement.status,
                "qty": str(replacement.qty),
                "qty_in_base_uom": str(replacement.qty_in_base_uom),
                "reason": "received_shipment_quantity",
            },
        )


def _link_receipt_lines_to_landed_cost(receipt: PurchaseReceipt, landed_cost: ImportLandedCost) -> None:
    """Relaciona cada línea de la recepción con su línea del expediente.

    Una recepción creada desde la OC hereda el expediente único aprobado, pero
    sus líneas nacen vinculadas solo a la orden. El motor de costos exige que
    cada línea pertenezca también al expediente para aplicar los cargos. La
    función es idempotente: la ruta desde el expediente ya crea estas
    relaciones y no se duplican.
    """
    from cacao_accounting.document_flow import create_document_relation

    for receipt_item in _active_receipt_items(receipt.id):
        exists = database.session.execute(
            database.select(DocumentRelation.id).where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.source_id == landed_cost.id,
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.target_item_id == receipt_item.id,
                DocumentRelation.status == "active",
            )
        ).first()
        if exists:
            continue
        order_item_id = database.session.execute(
            database.select(DocumentRelation.source_item_id).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.target_item_id == receipt_item.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one_or_none()
        landed_item_id = None
        if order_item_id:
            landed_item_id = database.session.execute(
                database.select(DocumentRelation.target_item_id).where(
                    DocumentRelation.source_type == "purchase_order",
                    DocumentRelation.source_item_id == order_item_id,
                    DocumentRelation.target_type == "import_landed_cost",
                    DocumentRelation.target_id == landed_cost.id,
                    DocumentRelation.status == "active",
                )
            ).scalar_one_or_none()
        if landed_item_id is None:
            raise ValueError(_("La línea de la recepción no pertenece al expediente."))
        create_document_relation(
            source_type="import_landed_cost",
            source_id=landed_cost.id,
            source_item_id=landed_item_id,
            target_type="purchase_receipt",
            target_id=receipt.id,
            target_item_id=receipt_item.id,
            qty=receipt_item.qty,
            uom=receipt_item.uom,
            rate=receipt_item.rate,
            amount=receipt_item.amount,
        )


def link_existing_receipts_to_landed_cost(landed_cost: ImportLandedCost) -> None:
    """Link previously posted PO receipts when this is the order's only approved shipment."""
    if not landed_cost.purchase_order_id:
        return

    approved_ids = list(
        database.session.execute(
            database.select(ImportLandedCost.id).where(
                ImportLandedCost.purchase_order_id == landed_cost.purchase_order_id,
                ImportLandedCost.docstatus == 1,
            )
        ).scalars()
    )
    if approved_ids != [landed_cost.id]:
        return

    receipts = database.session.execute(
        database.select(PurchaseReceipt).where(
            PurchaseReceipt.purchase_order_id == landed_cost.purchase_order_id,
            PurchaseReceipt.docstatus == 1,
            PurchaseReceipt.is_return.is_(False),
            or_(PurchaseReceipt.import_landed_cost_id.is_(None), PurchaseReceipt.import_landed_cost_id == landed_cost.id),
        )
    ).scalars()
    for receipt in receipts:
        _link_existing_receipt_lines_to_landed_cost(receipt, landed_cost)


def _link_existing_receipt_lines_to_landed_cost(receipt: PurchaseReceipt, landed_cost: ImportLandedCost) -> None:
    """Append relations for matching receipt lines without rewriting posted receipts."""
    from cacao_accounting.document_flow import create_document_relation

    receipt_lines = _active_receipt_items(receipt.id)
    for receipt_item in receipt_lines:
        order_relation = database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.target_item_id == receipt_item.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one_or_none()
        if order_relation is None or not order_relation.source_item_id:
            continue
        landed_item_id = database.session.execute(
            database.select(DocumentRelation.target_item_id).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.source_item_id == order_relation.source_item_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == landed_cost.id,
                DocumentRelation.status == "active",
            )
        ).scalar_one_or_none()
        if landed_item_id is None:
            continue
        existing_shipment_link = database.session.execute(
            database.select(DocumentRelation.id).where(
                DocumentRelation.source_type == "import_landed_cost",
                DocumentRelation.target_type == "purchase_receipt",
                DocumentRelation.target_id == receipt.id,
                DocumentRelation.target_item_id == receipt_item.id,
                DocumentRelation.status == "active",
            )
        ).first()
        if existing_shipment_link:
            continue
        create_document_relation(
            source_type="import_landed_cost",
            source_id=landed_cost.id,
            source_item_id=str(landed_item_id),
            target_type="purchase_receipt",
            target_id=receipt.id,
            target_item_id=receipt_item.id,
            qty=receipt_item.qty,
            uom=receipt_item.uom,
            rate=receipt_item.rate,
            amount=receipt_item.amount,
        )


def _unique_approved_landed_cost_id(purchase_order_id: str) -> str | None:
    """Return the order's only approved shipment, or None when ambiguous.

    A purchase order may have several shipments, so the receipt created from
    the order can only inherit the expediente automatically when there is
    exactly one approved candidate. With zero or many, the receipt must be
    created from the expediente screen, which carries the explicit selection.
    """
    ids = (
        database.session.execute(
            database.select(ImportLandedCost.id).where(
                ImportLandedCost.purchase_order_id == purchase_order_id,
                ImportLandedCost.docstatus == 1,
            )
        )
        .scalars()
        .all()
    )
    return ids[0] if len(ids) == 1 else None


def _load_landed_cost_receipt_source(
    landed_cost_id: str | None,
    from_receipt: str | None,
    from_order: str | None,
) -> ImportLandedCost | None:
    """Validate and load an approved shipment expediente selected for receipt."""
    if not landed_cost_id and from_order and not from_receipt:
        landed_cost_id = _unique_approved_landed_cost_id(from_order)
    if not landed_cost_id:
        return None
    landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
    if landed_cost is None:
        raise ValueError(_("El expediente de costos de importación indicado no existe."))
    if from_receipt or landed_cost.docstatus != 1 or not landed_cost.purchase_order_id:
        raise ValueError(_("El expediente aprobado de una orden debe ser la fuente de la recepción."))
    if from_order and from_order != landed_cost.purchase_order_id:
        raise ValueError(_("El expediente no pertenece a la orden de compra indicada."))
    return landed_cost


def _validate_landed_cost_receipt_source(
    landed_cost: ImportLandedCost | None,
    source: Any,
    company: str,
    transaction_currency: str,
) -> None:
    """Keep the receipt and its approved shipment in the same S2P context."""
    if landed_cost is None:
        return
    if (
        landed_cost.company != company
        or landed_cost.supplier_id != getattr(source, "supplier_id", None)
        or landed_cost.transaction_currency != transaction_currency
    ):
        raise ValueError(_("La recepción y el expediente deben compartir compañía, proveedor y moneda."))


def _handle_purchase_receipt_edit_post(registro):
    """Edita una recepción y convierte los errores de validación en feedback."""
    try:
        return _apply_purchase_receipt_edit(registro)
    except StaleDataError:
        database.session.rollback()
        flash(_(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=registro.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=registro.id))


def _apply_purchase_receipt_edit(registro):
    """Aplica los cambios del formulario sobre una recepción en borrador."""
    if _check_optimistic_version(registro):
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=registro.id))
    before_state = _capture_purchase_state(registro)
    revert_relations_for_target("purchase_receipt", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("purchase_receipt", registro.id)
    supplier_id = request.form.get("supplier_id") or None
    supplier = database.session.get(Party, supplier_id) if supplier_id else None
    registro.supplier_id = supplier_id
    registro.supplier_name = supplier.name if supplier else None
    registro.company = request.form.get("company") or None
    if registro.is_return and registro.reversal_of:
        _validate_purchase_return_supplier(
            database.session.get(PurchaseReceipt, registro.reversal_of),
            registro.supplier_id,
            registro.company,
        )
    registro.posting_date = _parse_date(request.form.get("posting_date"))
    registro.remarks = request.form.get("remarks")
    requested_currency = (request.form.get("transaction_currency") or request.form.get("currency") or "").strip()
    if requested_currency and requested_currency != registro.transaction_currency:
        currency = database.session.execute(database.select(Currency).filter_by(code=requested_currency)).scalar_one_or_none()
        if currency is None or currency.active is False:
            raise ValueError(_("La moneda seleccionada no existe o no está activa."))
        registro.transaction_currency = requested_currency
        registro.exchange_rate = None

    for item in _active_receipt_items(registro.id):
        item.is_superseded = True
    _total_qty, total = _save_purchase_receipt_items(registro.id)
    _set_purchase_receipt_totals(registro, total)
    after_state = _capture_purchase_state(registro)
    log_update(registro, before=before_state, after=after_state)
    database.session.commit()
    flash(_("Recepción de compra actualizada correctamente."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=registro.id))


def _set_purchase_receipt_totals(receipt: PurchaseReceipt, total: Decimal) -> None:
    """Recalcula importes transaccionales y funcionales de una recepción."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency
    from cacao_accounting.currency_precision import quantize_currency_amount

    if not receipt.transaction_currency:
        raise ValueError(_("La recepción requiere una moneda transaccional explicita antes de recalcular totales."))
    base_currency_value = company_functional_currency(receipt.company)
    if not base_currency_value:
        raise ValueError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    receipt.base_currency = base_currency_value
    if not receipt.exchange_rate:
        receipt.exchange_rate = _purchase_exchange_rate(receipt.company, receipt.posting_date, receipt.transaction_currency)
    receipt.total = receipt.grand_total = quantize_currency_amount(total, receipt.transaction_currency)
    receipt.base_total = quantize_currency_amount(receipt.total * receipt.exchange_rate, base_currency_value)


def _set_purchase_document_totals(document: Any, total: Decimal) -> None:
    """Recalcula totales transaccionales y funcionales de documentos de compras."""
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency
    from cacao_accounting.numbers import coerce_decimal
    from cacao_accounting.currency_precision import quantize_currency_amount

    total = coerce_decimal(total, "total")
    document.total = total
    if hasattr(document, "grand_total"):
        document.grand_total = total
    if not document.transaction_currency:
        raise ValueError(_("El documento de compras requiere una moneda transaccional explicita antes de recalcular totales."))
    base_currency_value = company_functional_currency(document.company)
    if not base_currency_value:
        raise ValueError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    document.base_currency = base_currency_value
    document.exchange_rate = _purchase_exchange_rate(document.company, document.posting_date, document.transaction_currency)
    exchange_rate = coerce_decimal(document.exchange_rate, "tipo_cambio")
    total = quantize_currency_amount(total, document.transaction_currency)
    document.total = total
    if hasattr(document, "grand_total"):
        document.grand_total = total
    document.base_total = quantize_currency_amount(total * exchange_rate, base_currency_value)


def _validate_purchase_source_link(
    document: Any,
    source_type: str,
    source_id: str,
    items: Sequence[Any] | None = None,
    *,
    enforce_order_link: bool = True,
) -> Any:
    """Valida estado, compañía, proveedor y relaciones de un origen S2P."""
    source_models = {
        "purchase_request": PurchaseRequest,
        "purchase_quotation": PurchaseQuotation,
        "supplier_quotation": SupplierQuotation,
        "purchase_order": PurchaseOrder,
        "purchase_receipt": PurchaseReceipt,
        "purchase_invoice": PurchaseInvoice,
    }
    source_model = source_models.get(source_type)
    source = database.session.get(source_model, source_id) if source_model else None
    if not source:
        raise ValueError(_("El documento origen '%(source)s' no existe.") % {"source": source_id})
    if source.docstatus != 1:
        raise ValueError(_("El documento origen '%(source)s' debe estar aprobado.") % {"source": source_id})
    if source.company != document.company:
        raise ValueError(_("El documento origen y el documento destino deben pertenecer a la misma compañía."))
    supplier_id = getattr(source, "supplier_id", None)
    if supplier_id and supplier_id != getattr(document, "supplier_id", None):
        raise ValueError(_("El documento origen y el documento destino deben pertenecer al mismo proveedor."))
    target_currency = getattr(document, "transaction_currency", None)
    if target_currency and effective_currency(source) != target_currency:
        raise ValueError(_("El documento origen y el documento destino deben usar la misma moneda."))
    if enforce_order_link and source_type == "purchase_receipt" and getattr(document, "purchase_order_id", None):
        if getattr(source, "purchase_order_id", None) != document.purchase_order_id:
            raise ValueError(_("La recepción no pertenece a la orden de compra indicada."))
    if items is not None:
        # Solo PurchaseInvoice persiste document_type; el resto de destinos se
        # resuelven por su clase.
        target_types = {
            PurchaseQuotation: "purchase_quotation",
            PurchaseOrder: "purchase_order",
            PurchaseReceipt: "purchase_receipt",
            PurchaseInvoice: PURCHASE_INVOICE,
        }
        require_line_relations(
            target_type=target_types[type(document)],
            target_id=document.id,
            source_type=source_type,
            source_id=source_id,
            items=list(items),
        )
    return source


def _lock_receipt_purchase_orders(receipt_id: str, purchase_order_id: str | None, is_return: bool = False) -> None:
    """Serialize receipt approval against every purchase order it consumes."""
    if is_return:
        return
    po_ids = {purchase_order_id} if purchase_order_id else set()
    po_ids.update(
        relation.source_id
        for relation in database.session.execute(
            database.select(DocumentRelation).filter_by(target_type="purchase_receipt", target_id=receipt_id, status="active")
        ).scalars()
        if relation.source_type == "purchase_order"
    )
    for po_id in sorted(filter(None, po_ids)):
        lock_document_flow_document("purchase_order", po_id)


def _validate_return_receipt_against_original(receipt: PurchaseReceipt) -> None:
    """Valida una devolución física contra su recepción original (#2283).

    Las devoluciones conservan ``purchase_order_id`` pero no crean relaciones
    de línea con la OC: su origen es la recepción original y el consumo se
    registra con ``PurchaseReceiptReturnAllocation``. Por eso se revalida la
    cabecera contra esa recepción, sin exigir relaciones directas, y se
    comprueba que la cantidad devuelta no exceda lo recibido. La cabecera se
    bloquea para serializar devoluciones concurrentes sobre la misma origen.
    """
    from cacao_accounting.compras.purchase_reconciliation_service import (
        get_active_return_allocations_for_update,
        get_purchase_receipt_for_update,
    )

    if not receipt.reversal_of:
        raise ValueError(_("La devolución requiere una recepción original."))
    original = get_purchase_receipt_for_update(receipt.reversal_of)
    if original is None or original.docstatus != 1:
        raise ValueError(_("La recepción original debe estar aprobada."))
    _validate_purchase_source_link(receipt, "purchase_receipt", original.id)

    by_code: dict[str, list[PurchaseReceiptItem]] = {}
    for item in _active_receipt_items(original.id):
        by_code.setdefault(item.item_code or "", []).append(item)
    return_item_ids = {str(item.id) for item in _active_receipt_items(receipt.id)}
    for item in _active_receipt_items(receipt.id):
        candidates = by_code.get(item.item_code or "", [])
        if len(candidates) != 1:
            raise ValueError(_("La línea de devolución no corresponde de forma unívoca a la recepción original."))
        original_item = candidates[0]
        already_returned = sum(
            (relation.qty_in_base_uom or Decimal("0"))
            for relation in get_active_return_allocations_for_update(original_item.id)
            if str(relation.return_receipt_item_id) not in return_item_ids
        )
        returned_qty = item.qty_in_base_uom or Decimal("0")
        received_qty = original_item.qty_in_base_uom or Decimal("0")
        if returned_qty + already_returned > received_qty:
            raise ValueError(_("La devolución excede la cantidad recibida original."))


def _validate_receipt_quantities_against_po(receipt_id: str) -> None:
    """Valida que las cantidades recibidas no excedan las ordenadas en la OC."""
    receipt = database.session.get(PurchaseReceipt, receipt_id)
    if receipt and receipt.is_return:
        _validate_return_receipt_against_original(receipt)
        return
    if receipt and receipt.purchase_order_id:
        receipt_items = _active_receipt_items(receipt_id)
        _validate_purchase_source_link(receipt, "purchase_order", receipt.purchase_order_id, receipt_items)
        # #2098: serializar la validación contra la OC y sus líneas: sin
        # bloqueo, dos recepciones concurrentes leen consumo 0 y exceden la
        # cantidad ordenada del mismo ítem. El consumo además se relee bajo lock
        # para no usar la instantánea anterior al commit rival.
        database.session.execute(
            database.select(PurchaseOrder)
            .filter_by(id=receipt.purchase_order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        database.session.execute(
            database.select(PurchaseOrderItem)
            .filter_by(purchase_order_id=receipt.purchase_order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        purchase_order = database.session.get(PurchaseOrder, receipt.purchase_order_id)
        if purchase_order and purchase_order.supplier_id != receipt.supplier_id:
            raise ValueError(_("El proveedor de la recepción no coincide con el proveedor de la orden de compra."))
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type="purchase_receipt",
            target_id=receipt_id,
            status="active",
        )
    ).scalars()
    for rel in relations:
        if rel.source_type != "purchase_order" or not rel.source_item_id:
            continue
        po_item = database.session.get(PurchaseOrderItem, rel.source_item_id)
        if not po_item:
            continue
        consumed = consumed_qty_for_source(
            "purchase_order",
            rel.source_id,
            rel.source_item_id,
            "purchase_receipt",
            exclude_draft_targets=True,
            include_target_id=receipt_id,
            for_update=True,
        )
        ordered = source_qty_in_base_uom(po_item)
        if consumed > ordered:
            raise ValueError(
                _("Sobre-recepción: cantidad recibida {} excede la ordenada {} para el artículo {}.").format(
                    consumed, ordered, po_item.item_code
                )
            )


def _validate_purchase_order_source_capacity(order_id: str) -> None:
    """Rechaza aprobar una orden que excede la capacidad de su documento origen."""
    source_models = {
        "purchase_request": PurchaseRequestItem,
        "purchase_quotation": PurchaseQuotationItem,
        "supplier_quotation": SupplierQuotationItem,
    }
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type="purchase_order",
            target_id=order_id,
            status="active",
        )
    ).scalars()
    for relation in relations:
        model = source_models.get(relation.source_type)
        if model is None or not relation.source_item_id:
            continue
        source_item = database.session.get(model, relation.source_item_id)
        if source_item is None:
            continue
        consumed = consumed_qty_for_source(
            relation.source_type,
            relation.source_id,
            relation.source_item_id,
            "purchase_order",
            exclude_draft_targets=True,
            include_target_id=order_id,
            for_update=True,
        )
        available = source_qty_in_base_uom(source_item)
        if consumed > available:
            raise ValueError(
                _("La cantidad aprobada (%(consumed)s) excede la capacidad disponible del origen (%(available)s).")
                % {"consumed": consumed, "available": available}
            )


def _invoice_receipt_source_ids(invoice: PurchaseInvoice) -> set[str]:
    """Recepciones activas vinculadas a la factura por línea o por cabecera."""
    receipt_ids = {
        str(receipt_id)
        for receipt_id in database.session.execute(
            database.select(DocumentRelation.source_id).where(
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.target_type == PURCHASE_INVOICE,
                DocumentRelation.target_id == invoice.id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if receipt_id
    }
    if invoice.purchase_receipt_id:
        receipt_ids.add(str(invoice.purchase_receipt_id))
    return receipt_ids


def _invoice_items_linked_to_receipt(invoice_id: str, receipt_id: str, items: Sequence[Any]) -> list[Any]:
    """Líneas de la factura que conservan una relación activa con la recepción."""
    item_ids = {str(item.id) for item in items}
    linked_ids = {
        str(relation.target_item_id)
        for relation in database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.target_type == PURCHASE_INVOICE,
                DocumentRelation.target_id == invoice_id,
                DocumentRelation.source_type == "purchase_receipt",
                DocumentRelation.source_id == receipt_id,
                DocumentRelation.status == "active",
            )
        ).scalars()
        if relation.target_item_id
    }
    return [item for item in items if str(item.id) in linked_ids & item_ids]


def _validate_purchase_invoice_receipt_sources(invoice: PurchaseInvoice, items: Sequence[Any]) -> None:
    """Valida cada recepción vinculada contra sus propias líneas de factura."""
    receipt_ids = _invoice_receipt_source_ids(invoice)
    if not receipt_ids:
        return
    covered: set[str] = set()
    for receipt_id in sorted(receipt_ids):
        linked = _invoice_items_linked_to_receipt(invoice.id, receipt_id, items)
        _validate_purchase_source_link(
            invoice,
            "purchase_receipt",
            receipt_id,
            linked,
            enforce_order_link=len(receipt_ids) == 1,
        )
        covered.update(str(item.id) for item in linked)
    if any(str(item.id) not in covered for item in items):
        raise ValueError(
            _("Cada línea debe conservar una relación activa con el documento origen (%(source_type)s:%(source_id)s).")
            % {"source_type": "purchase_receipt", "source_id": ", ".join(sorted(receipt_ids))}
        )


def _validate_invoice_quantities_against_receipt(invoice_id: str) -> None:
    """Valida que las cantidades facturadas no excedan las recibidas/recepcionadas (3-way match).

    Cuando la factura se vincula directamente a una OC (sin recepción),
    valida contra la cantidad ordenada en la OC.
    """
    invoice = database.session.get(PurchaseInvoice, invoice_id)
    target_type = PURCHASE_INVOICE
    if invoice:
        invoice_items = _active_invoice_items(invoice_id)
        if invoice.document_type in {"purchase_credit_note", "purchase_debit_note"}:
            # Financial adjustments reverse an invoice balance; they do not
            # consume receipt/order quantities or require a receipt line link.
            return
        receipt_ids = _invoice_receipt_source_ids(invoice)
        if receipt_ids:
            _validate_purchase_invoice_receipt_sources(invoice, invoice_items)
        elif invoice.purchase_order_id:
            _validate_purchase_source_link(invoice, "purchase_order", invoice.purchase_order_id, invoice_items)
    relations = database.session.execute(
        database.select(DocumentRelation).filter_by(
            target_type=target_type,
            target_id=invoice_id,
            status="active",
        )
    ).scalars()
    for rel in relations:
        if rel.source_item_id:
            _validate_purchase_invoice_relation(rel, invoice_id=invoice_id, target_type=target_type)


def _validate_purchase_invoice_relation(
    relation: DocumentRelation,
    invoice_id: str | None = None,
    target_type: str = PURCHASE_INVOICE,
) -> None:
    """Valida una relación de factura de compra contra su fuente."""
    sources = {"purchase_receipt": (PurchaseReceiptItem, "recibida"), "purchase_order": (PurchaseOrderItem, "ordenada")}
    source = sources.get(relation.source_type)
    if not source or not relation.source_item_id:
        return
    item: Any = database.session.get(source[0], relation.source_item_id)
    if not item:
        return
    consumed = consumed_qty_for_source(
        relation.source_type,
        relation.source_id,
        relation.source_item_id,
        target_type,
        exclude_draft_targets=True,
        include_target_id=invoice_id,
    )
    available = source_qty_in_base_uom(item)
    if consumed > available:
        raise ValueError(
            _("Sobre-facturación: cantidad facturada {} excede la {} para el artículo {}.").format(
                consumed, source[1], item.item_code
            )
        )


def _validate_invoice_requires_supplier_link(invoice_id: str) -> None:
    """Exige vínculo a recepción/orden según la configuración del proveedor.

    Si el proveedor no permite facturar sin recepción (o sin orden), la
    factura debe estar vinculada explícitamente, de lo contrario se omite
    la validación de 3-way match y se podrían facturar cantidades sin control.
    """
    invoice = database.session.get(PurchaseInvoice, invoice_id)
    if not invoice or not invoice.supplier_id:
        return
    if invoice.import_landed_cost_id:
        landed_cost = database.session.get(ImportLandedCost, invoice.import_landed_cost_id)
        if (
            landed_cost is None
            or landed_cost.docstatus != 1
            or not landed_cost.purchase_order_id
            or landed_cost.company != invoice.company
        ):
            raise ValueError(_("La factura de cargos debe estar vinculada a un expediente aprobado de la misma compañía."))
        invoice_items = _active_invoice_items(invoice.id)
        charge_ids = [str(item.import_landed_cost_charge_id or "") for item in invoice_items]
        charges = (
            database.session.execute(
                database.select(ImportLandedCostCharge).where(
                    ImportLandedCostCharge.import_landed_cost_id == landed_cost.id,
                    ImportLandedCostCharge.id.in_(charge_ids),
                    ImportLandedCostCharge.supplier_id == invoice.supplier_id,
                )
            )
            .scalars()
            .all()
        )
        if not invoice_items or len(charges) != len(invoice_items) or len(set(charge_ids)) != len(charge_ids):
            raise ValueError(_("Cada línea de la factura debe corresponder a un cargo único del expediente."))
        return
    if invoice.document_type in {"purchase_credit_note", "purchase_debit_note"} and invoice.reversal_of:
        # A financial note reverses its source invoice; that invoice already
        # carries the receipt/order link required by the supplier policy.
        return
    target_type = PURCHASE_INVOICE
    cp = database.session.execute(
        database.select(CompanyParty).filter_by(party_id=invoice.supplier_id, company=invoice.company)
    ).scalar_one_or_none()
    if not cp:
        return
    relations = (
        database.session.execute(
            database.select(DocumentRelation).filter_by(target_type=target_type, target_id=invoice_id, status="active")
        )
        .scalars()
        .all()
    )
    has_receipt_link = any(r.source_type == "purchase_receipt" for r in relations)
    has_order_link = any(r.source_type == "purchase_order" for r in relations)
    if not cp.allow_purchase_invoice_without_receipt and not has_receipt_link:
        raise ValueError(_("La factura debe estar vinculada a una recepción de compra según la configuración del proveedor."))
    if not cp.allow_purchase_invoice_without_order and not has_receipt_link and not has_order_link:
        raise ValueError(
            _("La factura debe estar vinculada a una orden o recepción de compra según la configuración del proveedor.")
        )


def _purchase_invoice_selected_company(choices: list[tuple[str, str]]) -> str | None:
    """Resuelve la compañía seleccionada dentro del alcance autorizado."""
    requested = request.values.get("company")
    authorized = [code for code, _label in choices if code]
    if not requested:
        return None
    return requested if requested in authorized else None


def _purchase_invoice_source_ids() -> dict[str, str | None]:
    """Get the source identifiers used by the purchase invoice."""
    return {
        "from_order_id": request.args.get("from_order") or request.form.get("from_order"),
        "from_receipt_id": request.args.get("from_receipt") or request.form.get("from_receipt"),
        "from_invoice_id": (
            request.args.get("from_invoice")
            or request.form.get("from_invoice")
            or request.args.get("from_return")
            or request.form.get("from_return")
        ),
    }


def _purchase_invoice_document_type(source_ids: dict[str, str | None], requested: str | None = None) -> str:
    """Resolve the document type for the purchase invoice.

    El ``document_type`` explicito (form/query) tiene precedencia; los
    heuristicos por origen aplican solo cuando no se solicita un tipo valido.
    """
    if requested in {PURCHASE_INVOICE, PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE}:
        return requested
    if requested == "purchase_return":
        raise ValueError(_("Las devoluciones físicas se crean como recepción de compra, no como factura."))
    doc_type = PURCHASE_INVOICE
    if request.args.get("is_return") in ("true", "True", "1", True) or request.form.get("is_return") in (
        "true",
        "True",
        "1",
        True,
    ):
        raise ValueError(_("Las devoluciones físicas se crean como recepción de compra, no como factura."))
    if source_ids.get("from_invoice_id"):
        doc_type = PURCHASE_CREDIT_NOTE
    return doc_type


def _purchase_invoice_sources(
    source_ids: dict[str, str | None],
) -> tuple[PurchaseOrder | None, PurchaseReceipt | None, PurchaseInvoice | None]:
    """Load the source documents for the purchase invoice."""
    orden_origen = database.session.get(PurchaseOrder, source_ids["from_order_id"]) if source_ids["from_order_id"] else None
    recepcion_origen = (
        database.session.get(PurchaseReceipt, source_ids["from_receipt_id"]) if source_ids["from_receipt_id"] else None
    )
    factura_origen = (
        database.session.get(PurchaseInvoice, source_ids["from_invoice_id"]) if source_ids["from_invoice_id"] else None
    )
    for origen in (orden_origen, recepcion_origen, factura_origen):
        if origen is not None:
            _require_purchase_document_access(origen, "consultar")
    return orden_origen, recepcion_origen, factura_origen


def _purchase_invoice_catalogs() -> tuple[list[dict[str, str | None]], list[dict[str, str]]]:
    """Load the catalogs reused by purchase invoices."""
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    return items_disponibles, uoms_disponibles


def _purchase_invoice_transaction_config(
    *,
    items: list[dict[str, str | None]],
    uoms: list[dict[str, str]],
    company_id: str | None = None,
    document_type: str | None = None,
) -> dict[str, object]:
    """Build the transaction configuration for purchase invoices."""
    return {
        "formKey": FORMKEY_PURCHASE_INVOICE,
        "documentType": document_type or "purchase_invoice",
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items,
        "uoms": uoms,
        "warehouses": _purchase_invoice_warehouses(company_id),
        "showLineWarehouse": True,
        "singleSourceDocumentTypes": [],
        "columns": [
            {"field": "warehouse", "label": _("Almacén"), "visible": True, "width": 2, "searchSelect": True},
            {"field": "discount_percentage", "label": _("Descuento %"), "visible": True},
        ],
        "availableSourceTypes": [
            {"value": "purchase_order", "label": _(LABEL_ORDEN_COMPRA)},
            {"value": "purchase_receipt", "label": _("Recepción de Compra")},
            {"value": "purchase_invoice", "label": _(LABEL_FACTURA_COMPRA_LONG)},
        ],
        "initialHeader": {
            "company": company_id or "",
            "posting_date": str(date.today()),
        },
    }


def _purchase_invoice_warehouses(company_id: str | None) -> list[dict[str, str]]:
    """Return active warehouses available to the purchase invoice company."""
    from cacao_accounting.database import Warehouse

    if not company_id:
        return []
    return [
        {"code": warehouse.code, "name": warehouse.name}
        for (warehouse,) in database.session.execute(
            database.select(Warehouse).filter_by(company=company_id, is_active=True).order_by(Warehouse.name)
        ).all()
    ]


def _compute_base_amounts(amount: Decimal, exchange_rate: Decimal | None, base_currency: str) -> tuple[Decimal, Decimal]:
    """S2P-09: Calcula monto base aplicando tipo de cambio. Retorna (base_amount, effective_rate)."""
    rate = exchange_rate if exchange_rate and exchange_rate > 0 else Decimal("1")
    return quantize_currency_amount(amount * rate, base_currency), quantize_base_rate(rate)


def _purchase_exchange_rate(company: str | None, posting_date: Any, transaction_currency: str | None) -> Decimal:
    """S2P-09: Resuelve tipo de cambio para documento de compra.

    Devuelve ``Decimal("1")`` únicamente para documentos sin moneda extranjera.
    """
    if not company or not transaction_currency:
        return Decimal("1")
    from cacao_accounting.database import Entity

    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalars().first()
    if not entity or not entity.currency:
        return Decimal("1")
    if transaction_currency == entity.currency:
        return Decimal("1")
    from cacao_accounting.contabilidad.posting import _lookup_exchange_rate

    try:
        exchange_rate = _lookup_exchange_rate(transaction_currency, entity.currency, posting_date)
    except PostingError as exc:  # type: ignore[misc]
        raise ValueError(
            _("No existe tipo de cambio para %(source)s -> %(target)s en %(date)s.")
            % {"source": transaction_currency, "target": entity.currency, "date": posting_date}
        ) from exc
    if exchange_rate <= 0:
        raise ValueError(
            _("El tipo de cambio para %(source)s -> %(target)s debe ser positivo.")
            % {"source": transaction_currency, "target": entity.currency}
        )
    return quantize_exchange_rate(exchange_rate)


PURCHASE_AUDIT_FIELDS = (
    "requested_by",
    "supplier_id",
    "supplier_name",
    "company",
    "posting_date",
    "total",
    "remarks",
    "supplier_invoice_no",
    "tax_template_id",
    "transaction_currency",
    "base_currency",
    "exchange_rate",
    "base_total",
    "tax_total",
    "grand_total",
    "base_grand_total",
    "outstanding_amount",
    "base_outstanding_amount",
    "document_type",
    "credit_note_type",
    "is_return",
    "incoterm_code",
    "incoterm_version",
    "delivery_date",
    "delivery_place",
    "purchase_terms",
    "landed_cost_estimates_json",
    "purchase_request_id",
    "purchase_quotation_id",
    "supplier_quotation_id",
    "purchase_award_id",
    "purchase_request_comparison_id",
    "purchase_order_id",
    "purchase_receipt_id",
)


def _purchase_snapshot_value(value: Any) -> Any:
    """Serializa valores de cabecera para comparar snapshots de auditoría."""
    if isinstance(value, (date, Decimal)):
        return str(value)
    return value


def _capture_purchase_source_relations(registro: Any, target_type: str) -> list[dict[str, Any]]:
    """Captura las relaciones activas de origen de un documento de compras (#2137)."""
    relations = database.session.execute(
        database.select(DocumentRelation)
        .filter_by(target_type=target_type, target_id=registro.id, status="active")
        .order_by(
            DocumentRelation.source_type,
            DocumentRelation.source_id,
            DocumentRelation.source_item_id,
            DocumentRelation.target_item_id,
        )
    ).scalars()
    return [
        {
            "id": relation.id,
            "revision": relation.revision,
            "relation_type": relation.relation_type,
            "source_type": relation.source_type,
            "source_id": relation.source_id,
            "source_item_id": relation.source_item_id or "",
            "target_item_id": relation.target_item_id or "",
            "qty": _purchase_snapshot_value(relation.qty),
            "qty_in_base_uom": _purchase_snapshot_value(relation.qty_in_base_uom),
            "uom": relation.uom,
            "rate": _purchase_snapshot_value(relation.rate),
            "amount": _purchase_snapshot_value(relation.amount),
        }
        for relation in relations
    ]


def _capture_purchase_state(registro: Any) -> dict[str, Any]:
    """CROSS-01: Captura estado de documento de compras para auditoría."""
    state = {
        field: _purchase_snapshot_value(getattr(registro, field))
        for field in PURCHASE_AUDIT_FIELDS
        if hasattr(registro, field)
    }

    from cacao_accounting.database import (
        PurchaseRequest,
        PurchaseRequestItem,
        PurchaseQuotation,
        PurchaseQuotationItem,
        SupplierQuotation,
        SupplierQuotationItem,
        PurchaseOrder,
        PurchaseOrderItem,
        PurchaseReceipt,
        PurchaseReceiptItem,
        PurchaseInvoice,
        PurchaseInvoiceItem,
        DocumentTaxLine,
        DocumentTaxSummary,
    )

    document_types = {
        PurchaseRequest: "purchase_request",
        PurchaseQuotation: "purchase_quotation",
        SupplierQuotation: "supplier_quotation",
        PurchaseOrder: "purchase_order",
        PurchaseReceipt: "purchase_receipt",
        PurchaseInvoice: "purchase_invoice",
    }
    mapping = {
        PurchaseRequest: (PurchaseRequestItem, "purchase_request_id"),
        PurchaseQuotation: (PurchaseQuotationItem, "purchase_quotation_id"),
        SupplierQuotation: (SupplierQuotationItem, "supplier_quotation_id"),
        PurchaseOrder: (PurchaseOrderItem, "purchase_order_id"),
        PurchaseReceipt: (PurchaseReceiptItem, "purchase_receipt_id"),
        PurchaseInvoice: (PurchaseInvoiceItem, "purchase_invoice_id"),
    }

    cls = type(registro)
    if cls in mapping:
        item_cls, fk_name = mapping[cls]
        from cacao_accounting.audit_trail_service import capture_lines_snapshot

        state["items"] = capture_lines_snapshot(registro, item_cls, fk_name)
        state["source_relations"] = _capture_purchase_source_relations(registro, document_types[cls])

    if cls is PurchaseInvoice:
        document_type = str(getattr(registro, "document_type", None) or "purchase_invoice")
        summary = database.session.execute(
            database.select(DocumentTaxSummary).filter_by(document_type=document_type, document_id=registro.id)
        ).scalar_one_or_none()
        if summary is None:
            state["tax_summary"] = None
            state["tax_lines"] = []
        else:
            state["tax_summary"] = {
                column.name: _purchase_snapshot_value(getattr(summary, column.name))
                for column in summary.__table__.columns
                if column.name not in {"id", "created", "modified"}
            }
            lines = database.session.execute(
                database.select(DocumentTaxLine)
                .filter_by(document_tax_summary_id=summary.id)
                .order_by(DocumentTaxLine.line_index)
            ).scalars()
            state["tax_lines"] = [
                {
                    column.name: _purchase_snapshot_value(getattr(line, column.name))
                    for column in line.__table__.columns
                    if column.name not in {"id", "document_tax_summary_id", "created", "modified"}
                }
                for line in lines
            ]

    return state


def _validate_supplier_invoice_flags(
    supplier_id: str | None,
    company: str | None,
    purchase_order_id: str | None,
    purchase_receipt_id: str | None,
    document_type: str | None = None,
    import_landed_cost_id: str | None = None,
) -> None:
    """S2P-08: Valida flags del proveedor antes de crear/aprobar factura.

    Una factura de cargos de un expediente aprobado se controla contra el
    propio expediente (vínculos, importes y duplicados), no contra el matching
    de mercancía: un servicio de flete no tiene recepción de compra asociada.
    """
    if import_landed_cost_id:
        return
    if not supplier_id or not company:
        return
    from cacao_accounting.database import CompanyParty

    settings = database.session.execute(
        database.select(CompanyParty).filter_by(party_id=supplier_id, company=company)
    ).scalar_one_or_none()
    if settings is None:
        # S2P-09: Validar strictamente cuando CompanyParty es None
        raise PostingError(_("No se encontró configuración de flags para el proveedor en la compañía."))  # type: ignore[misc]
    has_order = bool(purchase_order_id)
    has_receipt = bool(purchase_receipt_id)
    if not has_order and not settings.allow_purchase_invoice_without_order:
        raise ValueError(_("El proveedor no permite crear facturas de compra sin orden de compra."))
    if not has_receipt and not settings.allow_purchase_invoice_without_receipt:
        raise ValueError(_("El proveedor no permite crear facturas de compra sin recepción."))

    if not has_order and document_type not in {PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE}:
        from cacao_accounting.compras.purchase_reconciliation_service import get_matching_config

        matching_config = get_matching_config(company)
        if matching_config.require_purchase_order:
            raise ValueError(_("La configuración de la compañía requiere una orden de compra para las facturas de compra."))


def _validated_purchase_supplier(supplier_id: str | None, company: str | None) -> Party | None:
    """Valida proveedor y membresía releyéndolos bajo el lock de vigencia."""
    if not supplier_id:
        return None
    supplier = database.session.execute(
        database.select(Party).where(Party.id == supplier_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if supplier is None:
        raise ValueError(_("El tercero no existe."))
    if not supplier.is_active or not supplier.is_supplier:
        raise ValueError(_("El tercero seleccionado no está habilitado como proveedor."))
    _validate_supplier_company_membership(supplier_id, company)
    return supplier


def _validate_supplier_company_membership(supplier_id: str | None, company: str | None) -> None:
    """Require an active supplier-company relationship for purchase documents."""
    if not supplier_id or not company:
        return
    settings = database.session.execute(
        database.select(CompanyParty)
        .filter_by(party_id=supplier_id, company=company, is_active=True)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if settings is None:
        raise ValueError(_("El proveedor no está habilitado para la compañía seleccionada."))


def _resolve_purchase_tax_template(
    *,
    company: str,
    supplier_id: str | None,
    explicit_template_id: str | None,
    transaction_currency: str | None,
) -> str | None:
    """Resuelve la plantilla documental o la configurada para el proveedor."""
    template_id = explicit_template_id
    if not template_id and supplier_id:
        template_id = database.session.execute(
            database.select(CompanyParty.tax_template_id).filter_by(
                company=company,
                party_id=supplier_id,
                is_active=True,
            )
        ).scalar_one_or_none()
    _validate_purchase_tax_template(company, template_id, transaction_currency)
    return template_id


def _validate_purchase_tax_template(company: str, template_id: str | None, currency: str | None) -> None:
    """Validate a purchase tax template before storing it on the invoice."""
    if not template_id:
        return
    template = database.session.get(TaxTemplate, template_id)
    if template is None or not template.is_active:
        raise ValueError(_("La plantilla de impuestos seleccionada no existe o está inactiva."))
    if template.company not in (None, company):
        raise ValueError(_("La plantilla de impuestos debe pertenecer a la misma compañía."))
    if template.template_type != "buying":
        raise ValueError(_("La plantilla seleccionada no corresponde a compras."))
    if template.currency and currency and template.currency != currency:
        raise ValueError(_("La moneda de la plantilla no coincide con la moneda de la factura."))


def _validate_duplicate_supplier_invoice(
    supplier_id: str | None, supplier_invoice_no: str | None, exclude_id: str | None = None
) -> None:
    """S2P-24: Valida la duplicidad de supplier_invoice_no para un mismo proveedor.

    Valida que no exista otra factura de compra activa (no cancelada, docstatus != 2)
    con el mismo supplier_id y supplier_invoice_no.
    """
    if not supplier_id or not supplier_invoice_no:
        return
    supplier_invoice_no_cleaned = supplier_invoice_no.strip()
    if not supplier_invoice_no_cleaned:
        return

    supplier = database.session.get(Party, supplier_id, with_for_update=True)
    if supplier is None:
        raise ValueError(_("El proveedor indicado no existe."))

    # #1433: filas históricas duplicadas quedan con supplier_invoice_key NULL
    # para revisión manual. Aun así, nuevas altas no deben ampliar el grupo.
    stmt = database.select(PurchaseInvoice).filter(
        PurchaseInvoice.supplier_id == supplier_id,
        database.or_(
            PurchaseInvoice.supplier_invoice_key == supplier_invoice_no_cleaned,
            PurchaseInvoice.supplier_invoice_key.is_(None),
        ),
        PurchaseInvoice.docstatus != 2,
    )
    if exclude_id:
        stmt = stmt.filter(PurchaseInvoice.id != exclude_id)

    candidates = database.session.execute(stmt).scalars().all()
    exists = any(
        invoice.supplier_invoice_key == supplier_invoice_no_cleaned
        or (
            invoice.supplier_invoice_key is None
            and str(invoice.supplier_invoice_no or "").strip() == supplier_invoice_no_cleaned
        )
        for invoice in candidates
    )
    if exists:
        raise ValueError(
            _("El número de factura del proveedor '{}' ya está registrado para este proveedor en otra factura activa.").format(
                supplier_invoice_no_cleaned
            )
        )


def _load_reversal_source(reversal_of: str, lock_source: bool) -> PurchaseInvoice:
    """Load the source purchase invoice of a reversal, optionally locking it."""
    source_query = database.select(PurchaseInvoice).where(PurchaseInvoice.id == reversal_of)
    if lock_source:
        source_query = source_query.with_for_update()
    source = database.session.execute(source_query).scalar_one_or_none()
    if not source:
        raise ValueError(_("La factura origen '%(source)s' no existe.") % {"source": reversal_of})
    return source


def _validate_reversal_source(
    source: PurchaseInvoice,
    supplier_id: str | None,
    company: str | None,
    reversal_of: str,
) -> None:
    """Validate approval, supplier and company of the source invoice."""
    if source.docstatus != 1:
        raise ValueError(_("La factura origen '%(source)s' no está aprobada.") % {"source": reversal_of})
    if supplier_id and source.supplier_id != supplier_id:
        raise ValueError(_("La factura origen '%(source)s' no pertenece al mismo proveedor.") % {"source": reversal_of})
    if company and source.company != company:
        raise ValueError(_("La factura origen '%(source)s' no pertenece a la misma compañía.") % {"source": reversal_of})


def _assert_no_issued_withholding(source: PurchaseInvoice) -> None:
    """Reject reversing an invoice that already has an issued withholding."""
    issued_withholding = database.session.execute(
        database.select(WithholdingCertificate.id)
        .join(PaymentReference, PaymentReference.payment_id == WithholdingCertificate.payment_id)
        .where(
            PaymentReference.reference_id == source.id,
            PaymentReference.reference_type.in_(("purchase_invoice", "purchase_credit_note")),
            WithholdingCertificate.status == "issued",
            WithholdingCertificate.docstatus == 1,
        )
        .limit(1)
    ).scalar_one_or_none()
    if issued_withholding is not None:
        raise ValueError(
            _(
                "No se puede revertir una factura con retención emitida; "
                "ajuste o cancele primero el certificado de retención."
            )
        )


def _compute_credit_capacity(source: PurchaseInvoice) -> Decimal:
    """Return the remaining amount that can still be credited against the invoice.

    A credit note is a commercial reversal of the invoice, so its capacity is
    independent of payments already applied to the source. Payments affect the
    supplier's cash settlement, not the amount that can be credited back after
    a physical return, so only approved credit and debit notes are considered.
    """
    active_relations = database.session.execute(
        database.select(DocumentRelation).where(
            DocumentRelation.source_type == "purchase_invoice",
            DocumentRelation.source_id == source.id,
            DocumentRelation.target_type.in_(("purchase_credit_note", "purchase_debit_note")),
            DocumentRelation.relation_type == "invoice_reversal",
            DocumentRelation.status == "active",
        )
    ).scalars()
    credited = Decimal("0")
    debited = Decimal("0")
    for relation in active_relations:
        target = database.session.get(PurchaseInvoice, relation.target_id)
        if target is None or target.docstatus != 1:
            continue
        amount = Decimal(str(relation.amount or target.grand_total or "0"))
        if target.document_type == "purchase_credit_note":
            credited += amount
        elif target.document_type == "purchase_debit_note":
            debited += amount
    invoice_total = Decimal(str(source.grand_total or "0"))
    return max(invoice_total + debited - credited, Decimal("0"))


def _assert_credit_note_within_capacity(note_amount: Decimal, credit_capacity: Decimal) -> None:
    """Reject a credit note that exceeds the remaining source credit."""
    if note_amount > credit_capacity:
        raise ValueError(
            _(
                "La nota de crédito (%(note_amount)s) excede el crédito disponible de la factura origen "
                "(%(credit_capacity)s)."
            )
            % {"note_amount": note_amount, "credit_capacity": credit_capacity}
        )


def _validate_purchase_reversal_of(
    reversal_of: str,
    supplier_id: str | None,
    company: str | None,
    *,
    note_amount: Decimal | None = None,
    document_type: str | None = None,
    posting_date: date | None = None,
    lock_source: bool = False,
    transaction_currency: str | None = None,
    order_id: str | None = None,
    receipt_id: str | None = None,
) -> None:
    """Valida origen, moneda, enlaces y limite acumulado de una nota de compra."""
    del posting_date
    source = _load_reversal_source(reversal_of, lock_source)
    _validate_reversal_source(source, supplier_id, company, reversal_of)
    if transaction_currency:
        validate_immutable_header(source, source.company, transaction_currency)
    if order_id or receipt_id:
        order = database.session.get(PurchaseOrder, order_id) if order_id else None
        receipt = database.session.get(PurchaseReceipt, receipt_id) if receipt_id else None
        _validate_purchase_note_source_links(
            source,
            order,
            receipt,
            order_id=order_id,
            receipt_id=receipt_id,
        )
    if document_type == "purchase_credit_note":
        _assert_no_issued_withholding(source)
        if note_amount is not None:
            _assert_credit_note_within_capacity(note_amount, _compute_credit_capacity(source))


def _persist_purchase_reversal_relation(invoice: PurchaseInvoice) -> None:
    """Persist the invoice-to-credit-note relation used by AP outstanding."""
    if invoice.document_type not in {"purchase_credit_note", "purchase_debit_note"} or not invoice.reversal_of:
        return
    target_type = invoice.document_type
    relation = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(
                source_type="purchase_invoice",
                source_id=invoice.reversal_of,
                target_type=target_type,
                target_id=invoice.id,
                relation_type="invoice_reversal",
            )
            .order_by(DocumentRelation.revision.desc())
        )
        .scalars()
        .first()
    )
    amount = Decimal(str(invoice.grand_total or "0"))
    if relation:
        _update_purchase_reversal_relation(relation, invoice, amount)
        return

    amount = _applied_purchase_credit_amount(invoice, amount)
    new_relation = _new_purchase_reversal_relation(invoice, target_type, amount)
    new_relation.revision = next_relation_revision(new_relation)
    database.session.add(new_relation)
    database.session.flush()
    _refresh_purchase_reversal_source(invoice)


def _applied_purchase_credit_amount(invoice: PurchaseInvoice, amount: Decimal) -> Decimal:
    """Limita lo aplicado contra la factura origen a su saldo aún abierto.

    Una nota de crédito puede emitirse por el valor comercial completo de la
    factura aunque ya existan pagos aplicados (el proveedor puede deber un
    reembolso). Sin embargo, la aplicación documental solo puede consumir el
    saldo que sigue abierto en la factura: el excedente debe permanecer como
    crédito abierto de la nota para no desaparecer de los reportes AR/AP.
    """
    if invoice.document_type != "purchase_credit_note":
        return amount
    source = database.session.get(PurchaseInvoice, invoice.reversal_of)
    if source is None:
        return amount
    from cacao_accounting.document_flow.payment import compute_outstanding_amount

    return min(amount, compute_outstanding_amount(source))


def _refresh_purchase_reversal_source(invoice: PurchaseInvoice) -> None:
    """Actualiza el saldo derivado de la factura origen después de una reversión."""
    from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

    refresh_outstanding_amount_cache(invoice)
    source = database.session.get(PurchaseInvoice, invoice.reversal_of)
    if source:
        refresh_outstanding_amount_cache(source)


def _update_purchase_reversal_relation(relation: DocumentRelation, invoice: PurchaseInvoice, amount: Decimal) -> None:
    """Keep prior figures immutable and append a new relation revision."""
    is_credit = relation.target_type == "purchase_credit_note"
    if relation.status == "active" and relation.qty == Decimal("1") and relation.amount == amount and not is_credit:
        _refresh_purchase_reversal_source(invoice)
        return
    if relation.status == "active":
        from cacao_accounting.internal_control_service import flow_evidence_transition

        with flow_evidence_transition(relation):
            relation.status = "reverted"
            relation.reversed_at = utcnow()
            relation.reversal_reason = "reversal_document_revised"
            database.session.flush()
    # La revisión anterior ya no está activa: el saldo disponible se recalcula
    # y el excedente de la nota permanece abierto en ella.
    amount = _applied_purchase_credit_amount(invoice, amount)
    replacement = _new_purchase_reversal_relation(invoice, relation.target_type, amount)
    replacement.revision = next_relation_revision(replacement)
    database.session.add(replacement)
    _refresh_purchase_reversal_source(invoice)


def _new_purchase_reversal_relation(invoice: PurchaseInvoice, target_type: str, amount: Decimal) -> DocumentRelation:
    """Construye la relación persistible entre la factura y su nota."""
    assert_relation_same_party("purchase_invoice", invoice.reversal_of, target_type, invoice.id)
    return DocumentRelation(
        source_type="purchase_invoice",
        source_id=invoice.reversal_of,
        source_item_id=None,
        target_type=target_type,
        target_id=invoice.id,
        target_item_id=None,
        company=invoice.company,
        qty=Decimal("1"),
        uom=None,
        rate=amount,
        amount=amount,
        relation_type="invoice_reversal",
        status="active",
    )


def _has_active_purchase_reversal_notes(invoice_id: str) -> bool:
    """Indica si una factura tiene notas de crédito/débito aprobadas downstream."""
    active_note = (
        database.select(DocumentRelation.id)
        .join(PurchaseInvoice, PurchaseInvoice.id == DocumentRelation.target_id)
        .where(
            DocumentRelation.source_type == "purchase_invoice",
            DocumentRelation.source_id == invoice_id,
            DocumentRelation.target_type.in_(("purchase_credit_note", "purchase_debit_note")),
            DocumentRelation.status == "active",
            PurchaseInvoice.docstatus == 1,
        )
    )
    return database.session.execute(active_note).scalar_one_or_none() is not None


def _invoice_for_physical_return(receipt_id: str) -> str | None:
    """Resolve the unique invoice settled by a receipt or physical return."""
    receipt = database.session.get(PurchaseReceipt, receipt_id)
    if receipt is None:
        return None
    if receipt.is_return:
        if not receipt.reversal_of:
            return None
        original_item_ids = database.select(PurchaseReceiptReturnAllocation.original_receipt_item_id).where(
            PurchaseReceiptReturnAllocation.return_receipt_item_id.in_(
                database.select(PurchaseReceiptItem.id).filter_by(purchase_receipt_id=receipt_id, is_superseded=False)
            ),
            PurchaseReceiptReturnAllocation.status == "active",
        )
    else:
        original_item_ids = database.select(PurchaseReceiptItem.id).filter_by(
            purchase_receipt_id=receipt_id, is_superseded=False
        )
    invoice_ids = (
        database.session.execute(
            database.select(PurchaseInvoice.id)
            .join(PurchaseInvoiceItem, PurchaseInvoiceItem.purchase_invoice_id == PurchaseInvoice.id)
            .join(
                PurchaseInvoiceReceiptAllocation,
                PurchaseInvoiceReceiptAllocation.invoice_item_id == PurchaseInvoiceItem.id,
            )
            .where(
                PurchaseInvoiceReceiptAllocation.receipt_item_id.in_(original_item_ids),
                PurchaseInvoiceReceiptAllocation.status == "active",
                PurchaseInvoice.docstatus == 1,
                PurchaseInvoice.is_return.is_(False),
            )
            .distinct()
        )
        .scalars()
        .all()
    )
    if len(invoice_ids) > 1:
        raise ValueError(_("La devolución física está asociada a más de una factura; seleccione la factura origen."))
    return str(invoice_ids[0]) if invoice_ids else None


def _read_source_request(values: Mapping[str, Any] | None = None) -> tuple[Any, Any, Any, Any]:
    """Read the source document ids from the request, inferring the order from the receipt."""
    form = _purchase_form(values)
    from_order = form.get("from_order") or None
    from_receipt = form.get("from_receipt") or None
    if from_receipt and not from_order:
        receipt = database.session.get(PurchaseReceipt, from_receipt)
        if receipt:
            from_order = receipt.purchase_order_id
    from_invoice = form.get("from_invoice") or form.get("from_return") or None
    requested_type = form.get("document_type")
    if requested_type is None and values is None:
        requested_type = request.args.get("document_type")
    if from_invoice and not requested_type:
        requested_type = PURCHASE_CREDIT_NOTE
    return from_order, from_receipt, from_invoice, requested_type


def _backfill_invoice_for_physical_return(source_receipt, source_ids: dict[str, Any]) -> tuple[Any, Any]:
    """Resolve the original invoice behind a receipt that is a physical return."""
    from_invoice = _invoice_for_physical_return(source_receipt.id)
    source_ids["from_invoice_id"] = from_invoice
    source_invoice = database.session.get(PurchaseInvoice, from_invoice) if from_invoice else None
    return from_invoice, source_invoice


def _purchase_invoice_uses_receipt(invoice: PurchaseInvoice, receipt: PurchaseReceipt) -> bool:
    """Return whether a posted receipt belongs to an invoice's active flow."""
    if invoice.purchase_receipt_id == receipt.id:
        return True
    if receipt.is_return:
        return _invoice_for_physical_return(receipt.id) == invoice.id
    relation_id = database.session.execute(
        database.select(DocumentRelation.id)
        .where(
            DocumentRelation.source_type == "purchase_receipt",
            DocumentRelation.source_id == receipt.id,
            DocumentRelation.target_type == "purchase_invoice",
            DocumentRelation.target_id == invoice.id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    if relation_id is not None:
        return True
    allocation_id = database.session.execute(
        database.select(PurchaseInvoiceReceiptAllocation.id)
        .join(PurchaseInvoiceItem, PurchaseInvoiceItem.id == PurchaseInvoiceReceiptAllocation.invoice_item_id)
        .join(PurchaseReceiptItem, PurchaseReceiptItem.id == PurchaseInvoiceReceiptAllocation.receipt_item_id)
        .where(
            PurchaseInvoiceItem.purchase_invoice_id == invoice.id,
            PurchaseReceiptItem.purchase_receipt_id == receipt.id,
            PurchaseInvoiceReceiptAllocation.status == "active",
            PurchaseInvoiceItem.is_superseded.is_(False),
            PurchaseReceiptItem.is_superseded.is_(False),
        )
        .limit(1)
    ).scalar_one_or_none()
    return allocation_id is not None


def _purchase_invoice_uses_order(
    invoice: PurchaseInvoice,
    order: PurchaseOrder,
    receipt: PurchaseReceipt | None,
) -> bool:
    """Return whether an order is directly or through an allocated receipt linked to an invoice."""
    if invoice.purchase_order_id == order.id:
        return True
    if receipt is not None and receipt.purchase_order_id == order.id and _purchase_invoice_uses_receipt(invoice, receipt):
        return True
    if invoice.purchase_receipt_id:
        invoice_receipt = database.session.get(PurchaseReceipt, invoice.purchase_receipt_id)
        if invoice_receipt is not None and invoice_receipt.purchase_order_id == order.id:
            return True
    relation_id = database.session.execute(
        database.select(DocumentRelation.id)
        .where(
            DocumentRelation.source_type == "purchase_order",
            DocumentRelation.source_id == order.id,
            DocumentRelation.target_type == "purchase_invoice",
            DocumentRelation.target_id == invoice.id,
            DocumentRelation.status == "active",
        )
        .limit(1)
    ).scalar_one_or_none()
    if relation_id is not None:
        return True
    allocation_id = database.session.execute(
        database.select(PurchaseInvoiceReceiptAllocation.id)
        .join(PurchaseInvoiceItem, PurchaseInvoiceItem.id == PurchaseInvoiceReceiptAllocation.invoice_item_id)
        .join(PurchaseReceiptItem, PurchaseReceiptItem.id == PurchaseInvoiceReceiptAllocation.receipt_item_id)
        .join(PurchaseReceipt, PurchaseReceipt.id == PurchaseReceiptItem.purchase_receipt_id)
        .where(
            PurchaseInvoiceItem.purchase_invoice_id == invoice.id,
            PurchaseReceipt.purchase_order_id == order.id,
            PurchaseInvoiceReceiptAllocation.status == "active",
            PurchaseInvoiceItem.is_superseded.is_(False),
            PurchaseReceiptItem.is_superseded.is_(False),
        )
        .limit(1)
    ).scalar_one_or_none()
    return allocation_id is not None


def _validate_purchase_note_source_links(
    invoice: PurchaseInvoice,
    order: PurchaseOrder | None,
    receipt: PurchaseReceipt | None,
    *,
    order_id: str | None,
    receipt_id: str | None,
) -> None:
    """Reject note source links outside the invoice's active purchase flow."""
    invalid_order = order_id and (
        order is None
        or order.docstatus != 1
        or order.company != invoice.company
        or (order.supplier_id and order.supplier_id != invoice.supplier_id)
        or not _purchase_invoice_uses_order(invoice, order, receipt)
    )
    if invalid_order:
        raise ValueError(_("La orden indicada no pertenece al flujo de la factura origen."))
    invalid_receipt = receipt_id and (
        receipt is None
        or receipt.docstatus != 1
        or receipt.company != invoice.company
        or (receipt.supplier_id and receipt.supplier_id != invoice.supplier_id)
        or not _purchase_invoice_uses_receipt(invoice, receipt)
    )
    if invalid_receipt:
        raise ValueError(_("La recepción indicada no pertenece al flujo de la factura origen."))


def _apply_note_source_defaults(
    document_type: str,
    source_invoice: PurchaseInvoice | None,
    source_order: PurchaseOrder | None,
    source_receipt: PurchaseReceipt | None,
    from_order: Any,
    from_receipt: Any,
) -> dict[str, Any]:
    """Approve note types only with an approved source invoice, and inherit its order/receipt."""
    if source_invoice is None and document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
        raise ValueError(_("La nota de compra requiere una factura origen aprobada."))
    if source_invoice is not None and document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
        from_order = from_order or source_invoice.purchase_order_id
        from_receipt = from_receipt or source_invoice.purchase_receipt_id
        source_order = source_order or (database.session.get(PurchaseOrder, from_order) if from_order else None)
        source_receipt = source_receipt or (database.session.get(PurchaseReceipt, from_receipt) if from_receipt else None)
        _validate_purchase_note_source_links(
            source_invoice,
            source_order,
            source_receipt,
            order_id=from_order,
            receipt_id=from_receipt,
        )
    return {"from_order": from_order, "from_receipt": from_receipt}


def _purchase_form(values: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Return supplied service values or the current browser form."""
    return values if values is not None else request.form


def _purchase_invoice_source_context(values: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve source documents and document type for a purchase invoice."""
    form = _purchase_form(values)
    posting_date = _parse_date(form.get("posting_date"))
    supplier_id = form.get("supplier_id") or None
    from_order, from_receipt, from_invoice, requested_type = _read_source_request(values)
    source_ids = {"from_order_id": from_order, "from_receipt_id": from_receipt, "from_invoice_id": from_invoice}
    document_type = _purchase_invoice_document_type(source_ids, requested_type)
    source_order, source_receipt, source_invoice = _purchase_invoice_sources(source_ids)
    if document_type == PURCHASE_CREDIT_NOTE and source_invoice is None and source_receipt is not None:
        from_invoice, source_invoice = _backfill_invoice_for_physical_return(source_receipt, source_ids)
    note_sources = _apply_note_source_defaults(
        document_type,
        source_invoice,
        source_order,
        source_receipt,
        from_order,
        from_receipt,
    )
    from_order = note_sources["from_order"]
    from_receipt = note_sources["from_receipt"]
    return {
        "posting_date": posting_date,
        "supplier_id": supplier_id,
        "from_order": from_order,
        "from_receipt": from_receipt,
        "from_invoice": from_invoice,
        "document_type": document_type,
        "source": (
            source_invoice if document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE) else source_order or source_receipt
        ),
    }


def _note_landed_cost_id(document_type: str | None, source: Any) -> str | None:
    """Return the landed-cost id inherited by a purchase note."""
    if document_type not in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
        return None
    return getattr(source, "import_landed_cost_id", None)


def _purchase_invoice_creation_context(values: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Validate source, supplier and reversal data for a purchase invoice."""
    form = _purchase_form(values)
    context = _purchase_invoice_source_context(values)
    if context["document_type"] == PURCHASE_CREDIT_NOTE:
        credit_note_type = form.get("credit_note_type") or "commercial_adjustment"
        if credit_note_type not in {"commercial_adjustment", "physical_return"}:
            raise ValueError(_("El tipo de nota de crédito no es válido."))
        if credit_note_type == "physical_return":
            receipt = database.session.get(PurchaseReceipt, context["from_receipt"]) if context["from_receipt"] else None
            if receipt is None or not receipt.is_return:
                raise ValueError(_("La nota por devolución física requiere una devolución de recepción."))
        context["credit_note_type"] = credit_note_type
    else:
        context["credit_note_type"] = None
    source = context["source"]
    company, transaction_currency = _validate_purchase_flow_header(source, form_data=form)
    company = cast(str, company)
    exige_acceso_compania("purchases", company, "crear")
    supplier_id = context["supplier_id"] or getattr(source, "supplier_id", None)
    tax_template_id = _resolve_purchase_tax_template(
        company=company,
        supplier_id=supplier_id,
        explicit_template_id=form.get("tax_template_id") or getattr(source, "tax_template_id", None),
        transaction_currency=transaction_currency,
    )
    supplier = database.session.get(Party, supplier_id) if supplier_id else None
    transaction_currency = transaction_currency or form.get("transaction_currency") or None
    _validate_supplier_company_membership(supplier_id, company)
    _validate_supplier_invoice_flags(
        supplier_id,
        company,
        context["from_order"],
        context["from_receipt"],
        context["document_type"],
        import_landed_cost_id=_note_landed_cost_id(context["document_type"], source),
    )
    _validate_duplicate_supplier_invoice(supplier_id, form.get("supplier_invoice_no"))
    reversal_of = context["from_invoice"] if context["document_type"] in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE) else None
    if reversal_of:
        _validate_purchase_reversal_of(
            reversal_of,
            supplier_id,
            company,
            transaction_currency=transaction_currency,
            order_id=context["from_order"],
            receipt_id=context["from_receipt"],
        )
    context.update(
        company=company,
        supplier_id=supplier_id,
        supplier=supplier,
        tax_template_id=tax_template_id,
        transaction_currency=transaction_currency,
        reversal_of=reversal_of,
    )
    return context


def _build_purchase_invoice(context: dict[str, Any], values: Mapping[str, Any] | None = None) -> PurchaseInvoice:
    """Materialize a draft purchase invoice from its validated context."""
    form = _purchase_form(values)
    factura = PurchaseInvoice(
        supplier_id=context["supplier_id"],
        supplier_name=(context["supplier"].name if context["supplier"] else getattr(context["source"], "supplier_name", None)),
        company=context["company"],
        posting_date=context["posting_date"],
        supplier_invoice_no=form.get("supplier_invoice_no"),
        document_type=context["document_type"],
        purchase_order_id=context["from_order"],
        purchase_receipt_id=context["from_receipt"],
        import_landed_cost_id=_note_landed_cost_id(context["document_type"], context["source"]),
        tax_template_id=context["tax_template_id"],
        is_return=context["document_type"] == PURCHASE_CREDIT_NOTE,
        credit_note_type=context["credit_note_type"],
        reversal_of=context["reversal_of"],
        remarks=form.get("remarks"),
        transaction_currency=context["transaction_currency"],
        base_currency=company_currency(context["company"]),
        docstatus=0,
    )
    _copy_logistics(factura, context["source"], form)
    factura.landed_cost_estimates_json = _landed_cost_snapshot(source=context["source"], form=form)
    database.session.add(factura)
    database.session.flush()
    assign_document_identifier(
        document=factura,
        entity_type="purchase_invoice",
        posting_date_raw=context["posting_date"],
        naming_series_id=form.get("naming_series") or None,
    )
    return factura


def _validate_purchase_invoice_source(factura: PurchaseInvoice, items: Sequence[Any]) -> None:
    """Validate the active upstream relation for a non-reversal invoice."""
    if factura.document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
        return
    if _invoice_receipt_source_ids(factura):
        _validate_purchase_invoice_receipt_sources(factura, items)
    elif factura.purchase_order_id:
        _validate_purchase_source_link(factura, "purchase_order", factura.purchase_order_id, items)


def _finalize_purchase_invoice(
    factura: PurchaseInvoice,
    total: Decimal,
    context: dict[str, Any],
    values: Mapping[str, Any] | None = None,
    audit_comment: str | None = None,
) -> None:
    """Calculate totals, validate reversal limits and persist invoice evidence."""
    from cacao_accounting.currency_precision import quantize_currency_amount

    # S2P-09: Aplicar tipo de cambio si transaction_currency está definida
    fx_rate = _purchase_exchange_rate(factura.company, factura.posting_date, factura.transaction_currency)
    factura.exchange_rate = fx_rate
    total = quantize_currency_amount(total, factura.transaction_currency)
    base_total, _base = _compute_base_amounts(total, fx_rate, factura.base_currency)
    base_total = quantize_currency_amount(base_total, factura.base_currency)
    items = _active_invoice_items(factura.id)
    form = _purchase_form(values)
    grand_total = calculate_document_total_with_taxes(
        factura,
        total,
        items,
        form.get("tax_summary_payload"),
        form.get("tax_lines_payload"),
    )
    grand_total = quantize_currency_amount(grand_total, factura.transaction_currency)
    base_grand_total, _base2 = _compute_base_amounts(grand_total, fx_rate, factura.base_currency)
    base_grand_total = quantize_currency_amount(base_grand_total, factura.base_currency)
    factura.total = total
    factura.base_total = base_total
    factura.tax_total = quantize_currency_amount(grand_total - total, factura.transaction_currency)
    factura.grand_total = grand_total
    factura.base_grand_total = base_grand_total
    factura.outstanding_amount = grand_total
    factura.base_outstanding_amount = base_grand_total
    if context["reversal_of"]:
        _validate_purchase_reversal_of(
            context["reversal_of"],
            factura.supplier_id,
            factura.company,
            note_amount=grand_total,
            document_type=context["document_type"],
            posting_date=factura.posting_date,
            transaction_currency=factura.transaction_currency,
            order_id=factura.purchase_order_id,
            receipt_id=factura.purchase_receipt_id,
        )
    _persist_purchase_invoice_fiscal_snapshot(factura, form)
    log_create(factura, comment=audit_comment)


def _create_purchase_invoice_from_request():
    """Create a purchase invoice from the submitted form."""
    try:
        context = _purchase_invoice_creation_context()
        factura = _build_purchase_invoice(context)
        _total_qty, total = _save_purchase_invoice_items(factura.id)
        invoice_items = _active_invoice_items(factura.id)
        _validate_purchase_invoice_source(factura, invoice_items)
        _finalize_purchase_invoice(factura, total, context)
        database.session.commit()
        success_message = {
            PURCHASE_DEBIT_NOTE: _("Nota de débito de compra creada correctamente."),
            PURCHASE_CREDIT_NOTE: _("Nota de crédito de compra creada correctamente."),
        }.get(factura.document_type, _("Factura de compra creada correctamente."))
        flash(success_message, "success")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=factura.id))
    except (ValueError, DocumentFlowError) as exc:
        database.session.rollback()
        flash_error(exc)
    return None


def _validate_invoice_charge_currency(
    landed_cost: ImportLandedCost,
    charges: Sequence[ImportLandedCostCharge],
    requested_currency: str,
) -> str:
    """Derive and validate the invoice currency from its selected charges (#2782)."""
    charge_currencies = {effective_charge_currency(charge, landed_cost) for charge in charges}
    if len(charge_currencies) != 1:
        raise ValueError(_("Los cargos seleccionados tienen monedas distintas; seleccione cargos de una sola moneda."))
    charge_currency = charge_currencies.pop()
    if requested_currency and requested_currency != charge_currency:
        raise ValueError(_("La moneda de la factura debe coincidir con la moneda de los cargos seleccionados."))
    currency = database.session.execute(database.select(Currency).filter_by(code=charge_currency)).scalar_one_or_none()
    if currency is None or currency.active is False:
        raise ValueError(_("La moneda de la factura no existe o no está activa."))
    return charge_currency


def _create_import_landed_cost_invoice_from_request(landed_cost: ImportLandedCost):
    """Create a regular supplier invoice linked to the confirmed shipment charges."""
    from cacao_accounting.compras.landed_cost_closure import assert_shipment_allows_new_invoice

    assert_shipment_allows_new_invoice(str(landed_cost.id))
    supplier_id = request.form.get("supplier_id", "").strip()
    supplier_invoice_no = request.form.get("supplier_invoice_no", "").strip()
    posting_date = _parse_date(request.form.get("posting_date"))
    transaction_currency = request.form.get("transaction_currency", "").strip()
    selected_charge_ids = set(request.form.getlist("include_charge"))
    if landed_cost.docstatus != 1 or not landed_cost.purchase_order_id:
        raise ValueError(_("Se requiere un expediente aprobado y vinculado a una orden para facturar los cargos."))
    if not supplier_id or not supplier_invoice_no or not posting_date or not transaction_currency:
        raise ValueError(_("Proveedor, número de factura, fecha y moneda son obligatorios."))
    if not selected_charge_ids:
        raise ValueError(_("Seleccione al menos un cargo para esta factura."))
    exige_acceso_compania("purchases", landed_cost.company, "crear")
    supplier = _validated_purchase_supplier(supplier_id, landed_cost.company)
    _validate_duplicate_supplier_invoice(supplier_id, supplier_invoice_no)
    currency = database.session.execute(database.select(Currency).filter_by(code=transaction_currency)).scalar_one_or_none()
    if currency is None or currency.active is False:
        raise ValueError(_("La moneda de la factura no existe o no está activa."))
    _validate_supplier_company_membership(supplier_id, landed_cost.company)
    lock_document_flow_document("import_landed_cost", landed_cost.id)
    charges = list(
        database.session.execute(
            database.select(ImportLandedCostCharge)
            .where(
                ImportLandedCostCharge.id.in_(selected_charge_ids),
                ImportLandedCostCharge.import_landed_cost_id == landed_cost.id,
                ImportLandedCostCharge.supplier_id == supplier_id,
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )
    if {str(charge.id) for charge in charges} != selected_charge_ids:
        raise ValueError(_("La factura solo puede incluir cargos vigentes del proveedor seleccionado."))
    transaction_currency = _validate_invoice_charge_currency(landed_cost, charges, transaction_currency)
    exchange_rate = _purchase_exchange_rate(landed_cost.company, posting_date, transaction_currency)
    base_currency = company_currency(landed_cost.company)
    if not base_currency:
        raise ValueError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    # #2737/#2740: los cargos ya llevan su tratamiento fiscal y sus importes
    # pueden incluir el impuesto; no se reaplica la plantilla del proveedor.
    # El selector explícito de la pantalla sí permite aplicarla y persiste su
    # resumen fiscal por el flujo normal de la factura.
    explicit_template_id = request.form.get("tax_template_id") or None
    tax_template_id = (
        _resolve_purchase_tax_template(
            company=landed_cost.company,
            supplier_id=supplier_id,
            explicit_template_id=explicit_template_id,
            transaction_currency=transaction_currency,
        )
        if explicit_template_id
        else None
    )
    invoice = PurchaseInvoice(
        supplier_id=supplier_id,
        supplier_name=supplier.name if supplier else None,
        supplier_invoice_no=supplier_invoice_no,
        company=landed_cost.company,
        posting_date=posting_date,
        document_type="purchase_invoice",
        import_landed_cost_id=landed_cost.id,
        tax_template_id=tax_template_id,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=exchange_rate,
        remarks=request.form.get("remarks"),
        docstatus=0,
    )
    _copy_logistics(invoice, landed_cost, request.form)
    database.session.add(invoice)
    database.session.flush()
    assign_document_identifier(
        document=invoice,
        entity_type="purchase_invoice",
        posting_date_raw=posting_date,
        naming_series_id=request.form.get("naming_series") or None,
    )
    total = Decimal("0")
    for charge in charges:
        item_code = request.form.get(f"item_code_{charge.id}", "").strip()
        item = database.session.execute(
            database.select(Item).where(
                Item.code == item_code,
                Item.is_active.is_(True),
                Item.is_purchase_item.is_(True),
                Item.item_type == "service",
            )
        ).scalar_one_or_none()
        if item is None:
            raise ValueError(_("Cada cargo requiere un servicio de compra activo del catálogo."))
        amount = coerce_decimal(
            request.form.get(f"amount_{charge.id}", ""),
            field_name=_("importe facturado"),
            non_negative=True,
        )
        amount = quantize_currency_amount(amount, transaction_currency)
        if amount <= 0:
            raise ValueError(_("El importe facturado debe ser mayor que cero."))
        base_amount = quantize_currency_amount(amount * exchange_rate, base_currency)
        database.session.add(
            PurchaseInvoiceItem(
                purchase_invoice_id=invoice.id,
                item_code=item.code,
                item_name=item.name,
                description=charge.concept,
                qty=Decimal("1"),
                uom=item.default_uom,
                rate=amount,
                amount=amount,
                base_rate=quantize_base_rate(amount * exchange_rate),
                base_amount=base_amount,
                import_landed_cost_charge_id=charge.id,
            )
        )
        total += amount
    context = {
        "from_order": None,
        "from_receipt": None,
        "reversal_of": None,
        "document_type": "purchase_invoice",
    }
    _finalize_purchase_invoice(invoice, total, context)
    if tax_template_id:
        from cacao_accounting.fiscal_persistence_service import persist_document_fiscal_snapshot
        from cacao_accounting.fiscal_resolution_service import active_rule_ids

        rule_ids = active_rule_ids(
            invoice,
            [],
            company=str(invoice.company),
            applies_to="purchase",
            event_type="purchase_invoice_confirmed",
        )
        persist_document_fiscal_snapshot(
            company=str(invoice.company),
            document_type=invoice.document_type or "purchase_invoice",
            document_id=str(invoice.id),
            currency=invoice.transaction_currency,
            tax_lines=[{"source_rule_id": rule_id} for rule_id in sorted(rule_ids)],
            tax_summary={},
            server_subtotal=total,
            document=invoice,
        )
    database.session.commit()
    flash(_("Factura de costos de importación creada correctamente."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice.id))


def create_purchase_invoice_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an S2P supplier invoice draft from structured MCP input.

    The caller must establish the authenticated Cacao user as ``current_user``
    and enforce the company's MCP feature flag before invoking this service.
    Existing purchase validation, source relations, fiscal calculation,
    document identifiers, and audit trail remain authoritative.
    """
    try:
        return _create_purchase_invoice_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_purchase_invoice_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Perform the MCP invoice draft transaction after its rollback guard."""
    from hashlib import sha256

    from cacao_accounting.internal_control_service import audit_actor
    from cacao_accounting.config_values import get_or_create_config_value, set_config_value

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la factura deben ser un objeto."))
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))

    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    company = _required_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    supplier_id = _required_mcp_text(payload.get("supplier_id"), "supplier_id", maximum=26)
    supplier_invoice_no = _required_mcp_text(payload.get("supplier_invoice_no"), "supplier_invoice_no", maximum=140)
    posting_date = _required_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    order_id = _required_mcp_text(payload.get("purchase_order_id"), "purchase_order_id", maximum=26)
    receipt_id = _required_mcp_text(payload.get("purchase_receipt_id"), "purchase_receipt_id", maximum=26)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La factura debe tener entre 1 y 500 líneas."))

    safe_payload: dict[str, Any] = {
        "company_id": company,
        "supplier_id": supplier_id,
        "supplier_invoice_no": supplier_invoice_no,
        "posting_date": posting_date,
        "purchase_order_id": order_id,
        "purchase_receipt_id": receipt_id,
        "transaction_currency": payload.get("transaction_currency"),
        "remarks": payload.get("remarks"),
        "tax_lines": payload.get("tax_lines"),
        "tax_summary": payload.get("tax_summary"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    idempotency_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:41]
    config_key = f"mcp_i_{idempotency_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_purchase_invoice(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))

    values: dict[str, Any] = {
        "company": company,
        "supplier_id": supplier_id,
        "supplier_invoice_no": supplier_invoice_no,
        "posting_date": posting_date,
        "from_order": order_id,
        "from_receipt": receipt_id,
        "transaction_currency": payload.get("transaction_currency"),
        "remarks": payload.get("remarks"),
        "tax_lines_payload": (
            json.dumps(payload.get("tax_lines"), separators=(",", ":")) if payload.get("tax_lines") is not None else None
        ),
        "tax_summary_payload": (
            json.dumps(payload.get("tax_summary"), separators=(",", ":")) if payload.get("tax_summary") is not None else None
        ),
    }
    _validate_mcp_purchase_sources(company, supplier_id, order_id, receipt_id)
    for index, line in enumerate(lines):
        if not isinstance(line, Mapping):
            raise ValueError(_("Cada línea de factura debe ser un objeto."))
        _validate_mcp_invoice_line(line, index, receipt_id, values)

    try:
        context = _purchase_invoice_creation_context(values)
        if context["document_type"] != PURCHASE_INVOICE:
            raise ValueError(_("MCP solo puede crear facturas de compra estándar como borrador."))
        factura = _build_purchase_invoice(context, values)
        factura.created_by = user_id
        factura.modified_by = user_id
        _total_qty, total = _save_purchase_invoice_items(factura.id, values, allow_partial_source_quantity=True)
        _validate_purchase_invoice_source(factura, _active_invoice_items(factura.id))
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{factura.id}|{fingerprint}")
        with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
            _finalize_purchase_invoice(
                factura,
                total,
                context,
                values,
                audit_comment=f"source=mcp; operation=create_draft; idempotency_sha256={idempotency_digest}",
            )
            database.session.flush()
            database.session.commit()
        return _mcp_purchase_invoice_result(factura)
    except Exception:
        database.session.rollback()
        raise


def _required_mcp_text(value: Any, field: str, *, maximum: int) -> str:
    """Validate a required MCP string without coercing arbitrary JSON values."""
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(
            _("El campo %(field)s debe ser texto de hasta %(maximum)s caracteres.") % {"field": field, "maximum": maximum}
        )
    return value.strip()


def _validate_mcp_purchase_sources(company: str, supplier_id: str, order_id: str, receipt_id: str) -> None:
    """Require the receipt and order to form one valid three-way match source."""
    order = database.session.get(PurchaseOrder, order_id)
    receipt = database.session.get(PurchaseReceipt, receipt_id)
    if not order or not receipt or order.docstatus != 1 or receipt.docstatus != 1:
        raise ValueError(_("La orden y la recepción deben existir y estar aprobadas."))
    if order.company != company or receipt.company != company or receipt.purchase_order_id != order.id:
        raise ValueError(_("La orden y la recepción no pertenecen al flujo indicado de la compañía."))
    if order.supplier_id != supplier_id or receipt.supplier_id != supplier_id or receipt.is_return:
        raise ValueError(_("La orden, la recepción y la factura deben corresponder al mismo proveedor."))


def _validate_mcp_invoice_line(line: Mapping[str, Any], index: int, receipt_id: str, values: dict[str, Any]) -> None:
    """Validate and flatten one invoice line for the existing S2P creation flow."""
    item_code = _required_mcp_text(line.get("item_code"), "item_code", maximum=26)
    receipt_item_id = _required_mcp_text(line.get("receipt_item_id"), "receipt_item_id", maximum=26)
    qty = line.get("qty")
    rate = line.get("rate")
    if isinstance(qty, bool) or not isinstance(qty, (str, int, float, Decimal)):
        raise ValueError(_("La cantidad de cada línea debe ser numérica."))
    if isinstance(rate, bool) or not isinstance(rate, (str, int, float, Decimal)):
        raise ValueError(_("La tarifa de cada línea debe ser numérica."))
    values.update(
        {
            f"item_code_{index}": item_code,
            f"qty_{index}": str(qty),
            f"rate_{index}": str(rate),
            f"uom_{index}": line.get("uom"),
            f"description_{index}": line.get("description"),
            f"source_type_{index}": "purchase_receipt",
            f"source_id_{index}": receipt_id,
            f"source_item_id_{index}": receipt_item_id,
        }
    )


def _mcp_purchase_invoice_result(invoice: PurchaseInvoice) -> dict[str, Any]:
    """Return the stable result shape for a created MCP invoice draft."""
    return {
        "id": str(invoice.id),
        "document_no": invoice.document_no,
        "company_id": invoice.company,
        "supplier_id": invoice.supplier_id,
        "supplier_invoice_no": invoice.supplier_invoice_no,
        "purchase_order_id": invoice.purchase_order_id,
        "purchase_receipt_id": invoice.purchase_receipt_id,
        "posting_date": invoice.posting_date.isoformat() if invoice.posting_date else None,
        "transaction_currency": invoice.transaction_currency,
        "grand_total": str(invoice.grand_total or 0),
        "docstatus": int(invoice.docstatus or 0),
        "status": "draft" if int(invoice.docstatus or 0) == 0 else str(invoice.status or ""),
    }


def _existing_mcp_purchase_invoice(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return a prior invoice only for the same idempotent request payload."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    invoice = database.session.get(PurchaseInvoice, parts[1])
    if invoice is None:
        raise ValueError(_("La solicitud de creación ya fue consumida; contacte a un administrador."))
    return _mcp_purchase_invoice_result(invoice)


def create_purchase_receipt_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create a draft receipt for an approved PO through the S2P service."""
    try:
        return _create_purchase_receipt_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_purchase_receipt_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Validate, reserve, build, audit and commit one idempotent receipt draft."""
    from hashlib import sha256

    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la recepción deben ser un objeto."))
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    company = _required_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    order_id = _required_mcp_text(payload.get("purchase_order_id"), "purchase_order_id", maximum=26)
    posting_date = _required_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La recepción debe tener entre 1 y 500 líneas."))

    safe_payload = {
        "company_id": company,
        "purchase_order_id": order_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_r_i_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_purchase_receipt(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))

    values: dict[str, Any] = {
        "company": company,
        "from_order": order_id,
        "posting_date": posting_date,
        "remarks": payload.get("remarks"),
    }
    order = database.session.get(PurchaseOrder, order_id)
    if not order or order.docstatus != 1 or order.company != company:
        raise ValueError(_("La orden de compra debe existir, estar aprobada y pertenecer a la compañía indicada."))
    for index, line in enumerate(lines):
        if not isinstance(line, Mapping):
            raise ValueError(_("Cada línea de recepción debe ser un objeto."))
        _validate_mcp_receipt_line(line, index, order, values)

    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        receipt = _build_purchase_receipt_from_values(values)
        receipt.created_by = user_id
        receipt.modified_by = user_id
        log_create(
            receipt,
            comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}",
        )
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{receipt.id}|{fingerprint}")
        database.session.flush()
        database.session.commit()
    return _mcp_purchase_receipt_result(receipt)


def _validate_mcp_receipt_line(line: Mapping[str, Any], index: int, order: PurchaseOrder, values: dict[str, Any]) -> None:
    """Map a PO line reference to the existing receipt-form input contract."""
    item_id = _required_mcp_text(line.get("purchase_order_item_id"), "purchase_order_item_id", maximum=26)
    quantity = line.get("qty")
    if isinstance(quantity, bool) or not isinstance(quantity, (int, float, str, Decimal)):
        raise ValueError(_("La cantidad de cada línea debe ser numérica."))
    source_item = database.session.get(PurchaseOrderItem, item_id)
    if source_item is None or source_item.purchase_order_id != order.id:
        raise ValueError(_("La línea indicada no pertenece a la orden de compra."))
    warehouse = _required_mcp_text(line.get("warehouse"), "warehouse", maximum=26)
    values.update(
        {
            f"item_code_{index}": source_item.item_code,
            f"item_name_{index}": source_item.item_name or "",
            f"qty_{index}": str(quantity),
            f"uom_{index}": line.get("uom") or source_item.uom,
            f"warehouse_{index}": warehouse,
            f"description_{index}": line.get("description") or source_item.description,
            f"source_type_{index}": "purchase_order",
            f"source_id_{index}": order.id,
            f"source_item_id_{index}": source_item.id,
        }
    )
    if _form_decimal(f"qty_{index}", values=values) <= 0:
        raise ValueError(_("La cantidad de cada línea debe ser mayor que cero."))


def _mcp_purchase_receipt_result(receipt: PurchaseReceipt) -> dict[str, Any]:
    """Return the stable result shape for one draft receipt."""
    lines = database.session.execute(database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=receipt.id)).scalars()
    total_qty = sum((Decimal(str(line.qty or 0)) for line in lines), Decimal("0"))
    return {
        "id": str(receipt.id),
        "document_no": receipt.document_no,
        "company_id": receipt.company,
        "supplier_id": receipt.supplier_id,
        "purchase_order_id": receipt.purchase_order_id,
        "posting_date": receipt.posting_date.isoformat() if receipt.posting_date else None,
        "transaction_currency": receipt.transaction_currency,
        "total_qty": str(total_qty),
        "docstatus": int(receipt.docstatus or 0),
        "status": "draft" if int(receipt.docstatus or 0) == 0 else str(receipt.status or ""),
    }


def _existing_mcp_purchase_receipt(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return the prior receipt only when request payload and actor match."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    receipt = database.session.get(PurchaseReceipt, parts[1])
    if receipt is None:
        raise ValueError(_("La solicitud de creación ya fue consumida; contacte a un administrador."))
    return _mcp_purchase_receipt_result(receipt)


def _validated_purchase_invoice_currency(current_currency: str | None) -> str | None:
    """Valida la moneda enviada o conservada antes de editar una factura."""
    requested_currency = request.form.get("transaction_currency") or request.form.get("currency") or current_currency
    currency = (
        database.session.execute(database.select(Currency).filter_by(code=requested_currency)).scalar_one_or_none()
        if requested_currency
        else None
    )
    if requested_currency and (currency is None or currency.active is not True):
        raise ValueError(_("La moneda seleccionada no existe o no está activa."))
    return requested_currency


def _validate_purchase_invoice_edit_supplier(
    supplier_id: str | None,
    requested_company: str | None,
    current_company: str | None,
) -> None:
    """Revalidate the selected supplier against the company retained by the draft."""
    company = requested_company if requested_company else current_company
    _validated_purchase_supplier(supplier_id, company)


def _handle_purchase_invoice_edit_post(registro):
    if _check_optimistic_version(registro):
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=registro.id))
    try:
        supplier_id = request.form.get("supplier_id") or None
        company = request.form.get("company") or None
        _validate_purchase_invoice_edit_supplier(supplier_id, company, registro.company)
        before_state = _capture_purchase_state(registro)
        target_type = PURCHASE_INVOICE
        revert_relations_for_target(target_type, registro.id, reason="draft_edited")
        refresh_source_caches_for_target(target_type, registro.id)
        registro.supplier_id = supplier_id
        registro.company = company
        # La moneda base es la funcional de la compañía; al cambiar de compañía
        # o con un snapshot obsoleto debe refrescarse antes de recalcular (#1822).
        registro.base_currency = company_currency(registro.company) or registro.base_currency
        if registro.document_type == PURCHASE_CREDIT_NOTE:
            credit_note_type = request.form.get("credit_note_type") or registro.credit_note_type or "commercial_adjustment"
            if credit_note_type not in {"commercial_adjustment", "physical_return"}:
                raise ValueError(_("El tipo de nota de crédito no es válido."))
            registro.credit_note_type = credit_note_type
        purchase_order_id = request.form.get("from_order") or getattr(registro, "purchase_order_id", None)
        purchase_receipt_id = request.form.get("from_receipt") or getattr(registro, "purchase_receipt_id", None)
        if registro.document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
            registro.purchase_order_id = purchase_order_id
            registro.purchase_receipt_id = purchase_receipt_id
        _validate_supplier_invoice_flags(
            registro.supplier_id,
            registro.company,
            purchase_order_id,
            purchase_receipt_id,
            getattr(registro, "document_type", None),
            import_landed_cost_id=getattr(registro, "import_landed_cost_id", None),
        )
        _validate_duplicate_supplier_invoice(
            registro.supplier_id,
            request.form.get("supplier_invoice_no") or registro.supplier_invoice_no,
            exclude_id=registro.id,
        )
        registro.posting_date = _parse_date(request.form.get("posting_date"))
        registro.supplier_invoice_no = request.form.get("supplier_invoice_no") or registro.supplier_invoice_no
        if "tax_template_id" in request.form:
            registro.tax_template_id = request.form.get("tax_template_id") or None
        registro.transaction_currency = _validated_purchase_invoice_currency(registro.transaction_currency)
        if registro.document_type in (PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE):
            _validate_purchase_reversal_of(
                registro.reversal_of or "",
                registro.supplier_id,
                registro.company,
                document_type=registro.document_type,
                posting_date=registro.posting_date,
                transaction_currency=registro.transaction_currency,
                order_id=registro.purchase_order_id,
                receipt_id=registro.purchase_receipt_id,
            )
        _validate_purchase_tax_template(
            registro.company,
            registro.tax_template_id,
            registro.transaction_currency,
        )
        registro.remarks = request.form.get("remarks")
        _copy_logistics(registro, form=request.form)
        for item in _active_invoice_items(registro.id):
            item.is_superseded = True
        _total_qty, total = _save_purchase_invoice_items(registro.id)
        items = _active_invoice_items(registro.id)
        _validate_purchase_invoice_source(registro, items)
        fx_rate = _purchase_exchange_rate(registro.company, registro.posting_date, registro.transaction_currency)
        registro.exchange_rate = fx_rate
        from cacao_accounting.currency_precision import quantize_currency_amount

        total = quantize_currency_amount(total, registro.transaction_currency)
        base_total, _base = _compute_base_amounts(total, fx_rate, registro.base_currency)
        base_total = quantize_currency_amount(base_total, registro.base_currency)
        grand_total = calculate_document_total_with_taxes(
            registro,
            total,
            items,
            request.form.get("tax_summary_payload"),
            request.form.get("tax_lines_payload"),
        )
        grand_total = quantize_currency_amount(grand_total, registro.transaction_currency)
        base_grand_total, _base2 = _compute_base_amounts(grand_total, fx_rate, registro.base_currency)
        base_grand_total = quantize_currency_amount(base_grand_total, registro.base_currency)
        registro.total = total
        registro.base_total = base_total
        registro.grand_total = grand_total
        registro.base_grand_total = base_grand_total
        registro.outstanding_amount = grand_total
        registro.base_outstanding_amount = base_grand_total
        _persist_purchase_invoice_fiscal_snapshot(registro)
        after_state = _capture_purchase_state(registro)
        log_update(registro, before=before_state, after=after_state)
        database.session.commit()
        flash(_("Factura de compra actualizada correctamente."), "success")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=registro.id))
    except StaleDataError:
        database.session.rollback()
        flash(_(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=registro.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=registro.id))


def _resolve_supplier_from_invoice(from_invoice_id: str | None) -> tuple[str | None, str | None]:
    """Resuelve proveedor y nombre desde una factura de compra referenciada."""
    if not from_invoice_id:
        return None, None
    invoice = database.session.get(PurchaseInvoice, from_invoice_id)
    if not invoice:
        return None, None
    return invoice.supplier_id, invoice.supplier_name


def _parse_grid_rows_from_form(prefix: str, fields: list[str]) -> dict[str, dict[str, Any]]:
    """Parsea filas de una grilla HTML agrupadas por prefijo e índice."""
    grouped: dict[str, dict[str, Any]] = {}
    for key, value in request.form.items():
        for field in fields:
            prefixed_token = f"{prefix}_{field}_"
            token = f"{field}_"
            if key.startswith(prefixed_token):
                idx = key[len(prefixed_token) :]
            elif key.startswith(token):
                idx = key[len(token) :]
            else:
                continue
            grouped.setdefault(idx, {})[field] = value
            break
    return grouped


def _validate_import_landed_cost_item(item_code: str, qty: Decimal, rate: Decimal) -> Item:
    """Valida cantidad y catálogo antes de persistir una línea de landed cost."""
    if qty <= 0:
        raise ValueError(_("La cantidad debe ser mayor que cero."))
    if rate < 0:
        raise ValueError(_("La cantidad y la tarifa de un costo de importación no pueden ser negativas."))
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None:
        raise ValueError(_msg_item_inexistente(item_code))
    if not item.is_active or not item.is_purchase_item or not item.is_stock_item:
        raise ValueError(_msg_item_no_comprable(item_code))
    return item


def _validated_landed_cost_item_uom(raw_uom: str | None) -> str | None:
    """Normaliza y valida la UOM principal de una línea de landed cost (#2382).

    La columna es nullable: un valor ausente o vacío se persiste como ``None``.
    Un código enviado debe existir y estar activo antes de tocar la FK.
    """
    uom = str(raw_uom or "").strip()
    if not uom:
        return None
    record = database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none()
    if record is None:
        raise ValueError(_("La unidad de medida seleccionada no existe."))
    if not record.is_active:
        raise ValueError(_("La unidad de medida seleccionada no está activa."))
    return uom


def _landed_cost_item_warehouse(
    registro: ImportLandedCost,
    data: dict[str, Any],
    item: Item,
) -> str | None:
    """Resuelve la bodega efectiva de una línea de costo de importación.

    La grilla conserva la bodega heredada de la orden de compra aunque la
    columna no sea visible; cuando el navegador no la envía, se hereda de la
    línea de la orden relacionada y, en su defecto, del artículo.
    """
    explicit = str(data.get("warehouse") or "").strip()
    if explicit:
        return explicit
    source_item_id = str(data.get("source_item_id") or "").strip()
    source_type = str(data.get("source_type") or "").strip().lower()
    if source_type == "purchase_order" and source_item_id:
        source_item = database.session.get(PurchaseOrderItem, source_item_id)
        if (
            source_item is not None
            and source_item.purchase_order_id == registro.purchase_order_id
            and source_item.item_code == item.code
            and source_item.warehouse
        ):
            return source_item.warehouse
    if source_type == "purchase_invoice" and source_item_id:
        source_item = database.session.get(PurchaseInvoiceItem, source_item_id)
        if (
            source_item is not None
            and source_item.purchase_invoice_id == registro.purchase_invoice_id
            and source_item.item_code == item.code
            and source_item.warehouse
        ):
            return source_item.warehouse
    return item.default_warehouse_id or None


def _save_import_landed_cost_items(registro: ImportLandedCost) -> Decimal:
    """Guarda las lineas de items del costo de importacion desde el formulario."""
    items_agrupados = _parse_grid_rows_from_form(
        "item",
        [
            "item_code",
            "item_name",
            "qty",
            "uom",
            "rate",
            "amount",
            "warehouse",
            "source_type",
            "source_id",
            "source_item_id",
            "weight_uom",
            "weight",
            "volume_uom",
            "volume",
        ],
    )
    total = Decimal("0")
    weight_uoms: set[str] = set()
    volume_uoms: set[str] = set()
    for data in items_agrupados.values():
        if not data.get("item_code", "").strip():
            continue
        amount, weight, weight_uom, volume, volume_uom = _save_import_landed_cost_item(registro, data)
        total += amount
        if weight > 0:
            weight_uoms.add(weight_uom)
        if volume > 0:
            volume_uoms.add(volume_uom)
    if len(weight_uoms) > 1:
        raise ValueError(_("Todas las líneas deben usar la misma unidad de peso."))
    if len(volume_uoms) > 1:
        raise ValueError(_("Todas las líneas deben usar la misma unidad de volumen."))
    return total


def _save_import_landed_cost_item(
    registro: ImportLandedCost,
    data: dict[str, Any],
) -> tuple[Decimal, Decimal, str, Decimal, str]:
    """Validate and persist one import shipment item and its source link."""
    item_code = data.get("item_code", "").strip()
    qty = coerce_decimal(data.get("qty", "1"), field_name=_("cantidad"), non_negative=True, max_fractional_digits=9)
    rate = coerce_decimal(data.get("rate", "0"), field_name=_("tarifa"), non_negative=True, max_fractional_digits=8)
    item = _validate_import_landed_cost_item(item_code, qty, rate)
    uom = _validated_landed_cost_item_uom(data.get("uom"))
    weight, weight_uom = _landed_cost_dimension(data, item, "weight")
    volume, volume_uom = _landed_cost_dimension(data, item, "volume")
    amount = quantize_currency_amount(qty * rate, registro.transaction_currency)
    exchange_rate = Decimal(str(registro.exchange_rate or "1"))
    landed_cost_item = ImportLandedCostItem(
        import_landed_cost_id=registro.id,
        item_code=item_code,
        item_name=data.get("item_name", ""),
        qty=qty,
        uom=uom,
        rate=rate,
        amount=amount,
        base_rate=quantize_base_rate(rate * exchange_rate),
        base_amount=quantize_currency_amount(amount * exchange_rate, registro.base_currency),
        warehouse=_landed_cost_item_warehouse(registro, data, item),
        weight=weight,
        weight_uom=weight_uom or None,
        volume=volume,
        volume_uom=volume_uom or None,
    )
    database.session.add(landed_cost_item)
    database.session.flush()
    _link_landed_cost_item_source(registro, landed_cost_item, data, qty, uom, rate, amount)
    return amount, weight, weight_uom, volume, volume_uom


def _link_landed_cost_item_source(
    registro: ImportLandedCost,
    landed_cost_item: ImportLandedCostItem,
    data: dict[str, Any],
    qty: Decimal,
    uom: str,
    rate: Decimal,
    amount: Decimal,
) -> None:
    """Persist the source document relation for an imported item line."""
    source_type = str(data.get("source_type") or "").strip()
    source_id = str(data.get("source_id") or "").strip()
    source_item_id = str(data.get("source_item_id") or "").strip()
    if not source_type and not source_id and not source_item_id:
        if registro.purchase_invoice_id or registro.purchase_order_id:
            raise ValueError(_("Cada línea debe estar vinculada al documento origen seleccionado."))
        return
    expected_sources = {
        "purchase_order": registro.purchase_order_id,
        "purchase_invoice": registro.purchase_invoice_id,
    }
    if not source_type or not source_id or not source_item_id:
        raise ValueError(_("Cada línea del documento origen debe conservar su referencia."))
    if expected_sources.get(source_type) != source_id:
        raise ValueError(_("La línea debe pertenecer al documento origen del expediente."))
    from cacao_accounting.document_flow import create_document_relation

    create_document_relation(
        source_type=source_type,
        source_id=source_id,
        source_item_id=source_item_id,
        target_type="import_landed_cost",
        target_id=registro.id,
        target_item_id=landed_cost_item.id,
        qty=qty,
        uom=uom,
        rate=rate,
        amount=amount,
    )


def _landed_cost_dimension(
    data: dict[str, Any],
    item: Item | None,
    field: str,
) -> tuple[Decimal, str]:
    """Resuelve el valor y la UOM de una dimensión, usando el catálogo como respaldo."""
    raw_value = data.get(field)
    raw_uom = data.get(f"{field}_uom")
    label = "peso" if field == "weight" else "volumen"
    value = coerce_decimal(
        raw_value if raw_value not in (None, "") else getattr(item, field, 0) or 0,
        field_name=_("peso") if field == "weight" else _("volumen"),
        non_negative=True,
        max_fractional_digits=9,
    )
    uom = str(raw_uom or getattr(item, f"{field}_uom", "") or "").strip()
    if value > 0 and not uom:
        raise ValueError(_("El %(field)s de una línea requiere una unidad de medida.") % {"field": label})
    if uom and database.session.execute(database.select(UOM).filter_by(code=uom)).scalar_one_or_none() is None:
        raise ValueError(_("La unidad de %(field)s no existe.") % {"field": label})
    return value, uom


def effective_charge_currency(charge: ImportLandedCostCharge, shipment: ImportLandedCost | None = None) -> str:
    """Devuelve la moneda del cargo, o la del expediente para registros previos (#2782)."""
    currency = getattr(charge, "currency", None)
    if currency:
        return str(currency)
    if shipment is not None:
        return str(shipment.transaction_currency or "")
    return ""


def _validate_charge_currency(currency: str | None) -> str:
    """Valida que la moneda declarada para un cargo exista y esté activa."""
    code = str(currency or "").strip()
    if not code:
        raise ValueError(_("El cargo de importación requiere una moneda explícita."))
    row = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if row is None or row.active is False:
        raise ValueError(_("La moneda del cargo de importación no existe o no está activa."))
    return code


def _resolve_charge_currency(registro: ImportLandedCost, raw_currency: Any) -> str:
    """Resuelve la moneda del cargo, usando la del expediente cuando se omite."""
    code = str(raw_currency or "").strip() or str(registro.transaction_currency or "")
    return _validate_charge_currency(code)


def _manual_charge_rate(raw_rate: Any) -> Decimal | None:
    """Interpreta una tasa manual opcional y valida que sea positiva."""
    text = str(raw_rate if raw_rate is not None else "").strip()
    if not text:
        return None
    return quantize_exchange_rate(coerce_decimal(text, field_name=_("tasa de cambio del cargo"), positive=True))


def _resolve_charge_exchange_rate(
    registro: ImportLandedCost,
    charge_currency: str,
    raw_rate: Any,
) -> tuple[Decimal, date | None, str]:
    """Resuelve (tasa, fecha, fuente) del par cargo -> moneda funcional.

    Reutiliza ``lookup_conversion_rate_details`` para obtener tasas directas o
    inversas vigentes a la fecha del expediente. Una tasa manual admitida
    queda identificada y validada contra el par de monedas efectivo.
    """
    from cacao_accounting.document_flow.currency_resolver import CurrencyResolverError, lookup_conversion_rate_details

    base_currency = str(registro.base_currency or company_currency(registro.company) or "")
    if not base_currency:
        raise ValueError(_(LA_COMPANIA_REQUIERE_UNA_MONEDA_FUNCIONAL_CONFIG))
    manual = _manual_charge_rate(raw_rate)
    if charge_currency == base_currency:
        if manual is not None and manual != Decimal("1"):
            raise ValueError(_("La tasa de cambio no aplica cuando el cargo está en la moneda funcional."))
        return Decimal("1"), None, "same_currency"
    if manual is not None:
        return manual, registro.posting_date, "manual"
    try:
        rate, rate_date = lookup_conversion_rate_details(charge_currency, base_currency, registro.posting_date)
    except CurrencyResolverError as exc:
        raise ValueError(str(exc)) from exc
    return quantize_exchange_rate(rate), rate_date or registro.posting_date, "lookup"


def _save_import_landed_cost_charges(registro: ImportLandedCost) -> Decimal:
    """Guarda los cargos del costo de importacion desde el formulario."""
    cargos_agrupados = _parse_grid_rows_from_form(
        "charge",
        [
            "concept",
            "currency",
            "amount",
            "exchange_rate",
            "charge_type",
            "accounting_treatment",
            "account_id",
            "supplier_id",
            "support_reference",
            "target_item_id",
            "allocation_method",
        ],
    )
    total = Decimal("0")
    for data in cargos_agrupados.values():
        if not data.get("concept", "").strip():
            continue
        total += _save_import_landed_cost_charge(registro, data)
    return total


def _save_import_landed_cost_charge(registro: ImportLandedCost, data: dict[str, Any]) -> Decimal:
    """Validate and persist one supplier charge in the import shipment."""
    charge_currency = _resolve_charge_currency(registro, data.get("currency"))
    amount = coerce_decimal(data.get("amount", "0"), field_name=_("importe del cargo de importación"), non_negative=True)
    if amount <= 0:
        raise ValueError(_("El monto debe ser mayor que cero."))
    amount = quantize_currency_amount(amount, charge_currency)
    if amount <= 0:
        raise ValueError(_("El monto debe ser mayor que cero después de aplicar la precisión de la moneda."))

    account_id = data.get("account_id") or None
    account = database.session.get(Accounts, account_id) if account_id else None
    if account_id and (account is None or account.entity != registro.company):
        raise ValueError(_("La cuenta contable indicada no existe para la compañía."))
    treatment = str(data.get("accounting_treatment") or "")
    _validate_import_charge_treatment(treatment, account)

    supplier_id = data.get("supplier_id") or None
    support_reference = str(data.get("support_reference") or "").strip() or None
    target_item_id = _resolve_landed_cost_charge_target(registro, data.get("target_item_id"))
    if supplier_id:
        _validated_purchase_supplier(supplier_id, registro.company)
    if registro.purchase_order_id and (not supplier_id or not support_reference):
        raise ValueError(_("Los cargos de una importación requieren proveedor y referencia de respaldo."))

    exchange_rate, rate_date, rate_source = _resolve_charge_exchange_rate(registro, charge_currency, data.get("exchange_rate"))
    base_currency = str(registro.base_currency or company_currency(registro.company) or "")
    allocation_method = _resolve_charge_allocation_method(data.get("allocation_method"))
    charge = ImportLandedCostCharge(
        import_landed_cost_id=registro.id,
        concept=data["concept"].strip(),
        charge_type=data.get("charge_type", "charge"),
        currency=charge_currency,
        amount=amount,
        base_amount=quantize_currency_amount(amount * exchange_rate, base_currency),
        exchange_rate=exchange_rate,
        exchange_rate_pair=f"{charge_currency}/{base_currency}",
        exchange_rate_date=rate_date,
        exchange_rate_source=rate_source,
        allocation_method=allocation_method,
        accounting_treatment=treatment,
        account_id=account_id,
        supplier_id=supplier_id,
        support_reference=support_reference,
    )
    database.session.add(charge)
    database.session.flush()
    if target_item_id:
        database.session.add(
            ImportLandedCostChargeTarget(
                charge_id=charge.id,
                import_landed_cost_item_id=target_item_id,
            )
        )
    return amount


def _resolve_charge_allocation_method(value: Any) -> str | None:
    """Validate the optional per-charge allocation method."""
    allocation_method = str(value or "").strip() or None
    if not allocation_method:
        return None
    from cacao_accounting.accounting_engine.landed_cost.engine import validate_allocation_method

    return validate_allocation_method(allocation_method)


def _resolve_landed_cost_charge_target(registro: ImportLandedCost, source_item_id: Any) -> str | None:
    """Map an optional order line to its shipment line; reject foreign lines."""
    source_item_id = str(source_item_id or "").strip()
    if not source_item_id:
        return None
    relation = database.session.execute(
        database.select(DocumentRelation).where(
            DocumentRelation.source_type == "purchase_order",
            DocumentRelation.source_id == registro.purchase_order_id,
            DocumentRelation.target_type == "import_landed_cost",
            DocumentRelation.target_id == registro.id,
            DocumentRelation.source_item_id == source_item_id,
            DocumentRelation.status == "active",
        )
    ).scalar_one_or_none()
    if relation is None:
        raise ValueError(_("La línea seleccionada no pertenece a la orden del expediente."))
    return str(relation.target_item_id)


def _validate_import_charge_treatment(treatment: str, account: Accounts | None) -> None:
    """Require a valid treatment and a detail account for non-capitalized charges."""
    if not treatment:
        raise ValueError(_("Seleccione el tratamiento contable del cargo de importación."))
    if treatment not in {"capitalizable_inventory_cost", "separate_tax_account"}:
        raise ValueError(_("El tratamiento contable del cargo de importación no es válido."))
    if treatment == "separate_tax_account" and (account is None or not account.active or not account.enabled or account.group):
        raise ValueError(_("El cargo no capitalizable requiere una cuenta contable activa de detalle de la misma compañía."))


def _landed_cost_charge_in_document_currency(charge: ImportLandedCostCharge, registro: ImportLandedCost) -> Decimal:
    """Expresa un cargo en la moneda del expediente usando la base común (#2782)."""
    if charge.base_amount is None:
        return quantize_currency_amount(Decimal(str(charge.amount or "0")), registro.transaction_currency)
    rate = Decimal(str(registro.exchange_rate or "1"))
    if rate <= 0:
        rate = Decimal("1")
    return quantize_currency_amount(Decimal(str(charge.base_amount)) / rate, registro.transaction_currency)


def _landed_cost_charge_total(registro: ImportLandedCost, *, capitalizable_only: bool = False) -> Decimal:
    """Suma cargos convertidos a la moneda del expediente sin mezclar monedas."""
    charges = _get_import_landed_cost_charges(registro.id)
    return sum(
        (
            _landed_cost_charge_in_document_currency(charge, registro)
            for charge in charges
            if not capitalizable_only or affects_inventory_from_treatment(charge.accounting_treatment)
        ),
        Decimal("0"),
    )


def _capitalizable_landed_cost_charge_total(registro: ImportLandedCost) -> Decimal:
    """Return only charges that belong in the inventory value of a shipment."""
    return _landed_cost_charge_total(registro, capitalizable_only=True)


def _landed_cost_currency_context(
    source_document: Any | None,
    company: str,
    posting_date: date,
) -> tuple[str | None, str | None, Decimal]:
    """Resolve the transaction currency and functional rate at the shipment date."""
    base_currency = company_currency(company)
    transaction_currency = effective_currency(source_document) if source_document else base_currency
    if not transaction_currency or transaction_currency == base_currency:
        return transaction_currency, base_currency, Decimal("1")
    # #2782: el expediente se valora con la tasa vigente en su propia fecha,
    # igual que resuelve Document Flow, sin heredar la del documento origen.
    return transaction_currency, base_currency, _purchase_exchange_rate(company, posting_date, transaction_currency)


def _create_import_landed_cost_from_request():
    """Crea un documento de costo de importacion desde el formulario."""
    from cacao_accounting.accounting_engine.landed_cost.engine import validate_allocation_method

    company = request.form.get("company", "").strip()
    posting_date = _parse_date(request.form.get("posting_date"))
    from_invoice_id = request.form.get("from_invoice", "").strip()
    from_order_id = request.form.get("from_order", "").strip()
    allocation_method = request.form.get("allocation_method", "by_value")
    remarks = request.form.get("remarks", "").strip()

    if not company or not posting_date:
        flash(_("Compañía y fecha son obligatorios."), "danger")
        return None
    if bool(from_invoice_id) == bool(from_order_id):
        raise ValueError(_("Seleccione una sola factura u orden de compra como origen del expediente."))
    try:
        allocation_method = validate_allocation_method(allocation_method)
    except ValueError as exc:
        flash(str(exc), "danger")
        return None

    exige_acceso_compania("purchases", company, "crear")

    source_document = _approved_landed_cost_source(company, from_invoice_id, from_order_id)
    if source_document is None:
        return None

    supplier_id = getattr(source_document, "supplier_id", None)
    supplier_name = getattr(source_document, "supplier_name", None)
    transaction_currency, base_currency, exchange_rate = _landed_cost_currency_context(
        source_document,
        company,
        posting_date,
    )

    registro = ImportLandedCost(
        company=company,
        posting_date=posting_date,
        document_date=posting_date,
        document_type=IMPORT_LANDED_COST,
        allocation_method=allocation_method,
        purchase_invoice_id=from_invoice_id or None,
        purchase_order_id=from_order_id or getattr(source_document, "purchase_order_id", None),
        supplier_id=supplier_id,
        supplier_name=supplier_name,
        remarks=remarks,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=exchange_rate,
    )
    database.session.add(registro)
    database.session.flush()

    assign_document_identifier(
        document=registro,
        entity_type="import_landed_cost",
        posting_date_raw=registro.posting_date,
        naming_series_id=request.form.get("naming_series") or None,
    )
    database.session.flush()

    total_item_amount = _save_import_landed_cost_items(registro)
    total_item_base_amount = sum(
        (
            Decimal(str(item.base_amount or "0"))
            for item in database.session.execute(
                database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=registro.id)
            ).scalars()
        ),
        Decimal("0"),
    )
    registro.total_base_amount = total_item_base_amount
    registro.grand_total = total_item_amount

    _save_import_landed_cost_charges(registro)
    total_charges = _landed_cost_charge_total(registro)
    registro.total_base_amount = total_item_base_amount
    registro.total_charges_amount = total_charges
    registro.total_inventory_value = total_item_amount + _capitalizable_landed_cost_charge_total(registro)
    registro.grand_total = total_item_amount + total_charges

    # #1751: el evento de creación se registra antes del commit para que
    # quede persistido junto con el documento; log_create solo agrega al
    # session y una eliminación de sesión posterior perdería la fila.
    log_create(registro)
    database.session.commit()
    flash(_("Costo de importacion creado exitosamente."), "success")
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


def _approved_landed_cost_source(
    company: str,
    invoice_id: str,
    order_id: str,
) -> PurchaseInvoice | PurchaseOrder | None:
    """Load the approved purchase invoice or order that originates a shipment."""
    if invoice_id:
        source = database.session.get(PurchaseInvoice, invoice_id)
        if source is None:
            flash(_("La factura de compra seleccionada no existe."), "danger")
            return None
        if source.company != company:
            flash(_("La factura de compra no pertenece a la compañía indicada."), "danger")
            return None
        if source.docstatus != 1 or source.document_type != "purchase_invoice":
            flash(_("La factura de compra debe estar aprobada para asociar costos de importación."), "danger")
            return None
        return source
    source = database.session.get(PurchaseOrder, order_id)
    if source is None:
        flash(_("La orden de compra seleccionada no existe."), "danger")
        return None
    if source.company != company:
        flash(_("La orden de compra no pertenece a la compañía indicada."), "danger")
        return None
    if source.docstatus != 1:
        flash(_("La orden de compra debe estar aprobada para asociar costos de importación."), "danger")
        return None
    return source


def _update_import_landed_cost_from_request(registro: ImportLandedCost):
    """Actualiza un costo de importación y controla conflictos de versión."""
    try:
        return _apply_import_landed_cost_edit(registro)
    except StaleDataError:
        database.session.rollback()
        flash(_(EL_DOCUMENTO_FUE_MODIFICADO_POR_OTRO_USUARIO_REC), "danger")
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))
    except ValueError as exc:
        # #2382: una línea o cargo inválido revierte la recreación completa;
        # la ruta responde con el formulario y conserva el borrador original.
        database.session.rollback()
        flash_error(exc)
        return None


def _apply_import_landed_cost_edit(registro: ImportLandedCost):
    """Actualiza un costo de importación en borrador desde el formulario.

    Reemplaza líneas y cargos y recalcula totales, conservando identidad,
    numeración y vínculo con la factura (#1752). Solo aplica a borradores.
    """
    from cacao_accounting.accounting_engine.landed_cost.engine import validate_allocation_method

    if getattr(registro, "docstatus", 0) != 0:
        flash(_("Solo se puede editar un costo de importación en borrador."), "danger")
        return None
    if _check_optimistic_version(registro):
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))
    company = request.form.get("company", "").strip() or registro.company
    if company != registro.company:
        flash(_("La compañía de un costo de importación no puede cambiarse."), "danger")
        return None
    posting_date = _parse_date(request.form.get("posting_date")) or registro.posting_date
    allocation_method = request.form.get("allocation_method", registro.allocation_method or "by_value")
    try:
        allocation_method = validate_allocation_method(allocation_method)
    except ValueError as exc:
        flash(str(exc), "danger")
        return None
    exige_acceso_compania("purchases", company, "editar")

    from cacao_accounting.document_flow import refresh_source_caches_for_target, revert_relations_for_target

    # #1752: las líneas se recrean, así que las relaciones activas de la
    # factura fuente deben revertirse y regenerarse con las nuevas líneas.
    revert_relations_for_target("import_landed_cost", registro.id, reason="draft_edited")
    refresh_source_caches_for_target("import_landed_cost", registro.id)

    before_state = {
        "posting_date": registro.posting_date,
        "allocation_method": registro.allocation_method,
        "remarks": registro.remarks,
    }
    registro.posting_date = posting_date
    registro.document_date = posting_date
    registro.allocation_method = allocation_method
    registro.remarks = request.form.get("remarks", "").strip()

    for item in database.session.execute(
        database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=registro.id)
    ).scalars():
        database.session.delete(item)
    for charge in database.session.execute(
        database.select(ImportLandedCostCharge).filter_by(import_landed_cost_id=registro.id)
    ).scalars():
        database.session.delete(charge)
    database.session.flush()

    total_item_amount = _save_import_landed_cost_items(registro)
    total_item_base_amount = sum(
        (
            Decimal(str(item.base_amount or "0"))
            for item in database.session.execute(
                database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=registro.id)
            ).scalars()
        ),
        Decimal("0"),
    )
    _save_import_landed_cost_charges(registro)
    total_charges = _landed_cost_charge_total(registro)
    registro.total_base_amount = total_item_base_amount
    registro.total_charges_amount = total_charges
    registro.total_inventory_value = total_item_amount + _capitalizable_landed_cost_charge_total(registro)
    registro.grand_total = total_item_amount + total_charges

    log_update(
        registro,
        before=before_state,
        after={
            "posting_date": registro.posting_date,
            "allocation_method": registro.allocation_method,
            "remarks": registro.remarks,
        },
    )
    database.session.commit()
    flash(_("Costo de importación actualizado correctamente."), "success")
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


def _get_import_landed_cost_items(landed_cost_id: str):
    """Devuelve las lineas de item de un costo de importacion."""
    return (
        database.session.execute(database.select(ImportLandedCostItem).filter_by(import_landed_cost_id=landed_cost_id))
        .scalars()
        .all()
    )


def _get_import_landed_cost_charges(landed_cost_id: str):
    """Devuelve los cargos de un costo de importacion."""
    return (
        database.session.execute(database.select(ImportLandedCostCharge).filter_by(import_landed_cost_id=landed_cost_id))
        .scalars()
        .all()
    )


def _group_items_by_budget_dimensions(items: Any, company: str, supplier_id: str | None) -> dict[tuple, Decimal]:
    """Agrupa montos por cuenta, centro y dimensiones analíticas."""
    from cacao_accounting.contabilidad.budget_service import BudgetService

    budget_service = BudgetService()
    groups: dict[tuple, Decimal] = {}
    for item in items:
        item_code = getattr(item, "item_code", None) or ""
        amount = getattr(item, "base_amount", None) or getattr(item, "amount", None) or Decimal("0")
        acc = budget_service.resolve_expense_account(item_code, company)
        cc = budget_service.resolve_cost_center(item_code, company, supplier_id)
        key = (
            acc.id if acc else "",
            cc.id if cc else "",
            getattr(item, "business_unit_id", None),
            getattr(item, "project_id", None),
        )
        groups[key] = groups.get(key, Decimal("0")) + Decimal(str(amount))
    return groups


def _resolve_document_no_for_budget(document_type: str, document_id: str) -> str | None:
    """Resuelve el numero de documento para el registro de auditoria presupuestaria."""
    model_map = {
        "purchase_request": "PurchaseRequest",
        "purchase_order": "PurchaseOrder",
    }
    model_name = model_map.get(document_type)
    if not model_name:
        return None
    from cacao_accounting.database import PurchaseOrder, PurchaseRequest

    model_classes = {"PurchaseRequest": PurchaseRequest, "PurchaseOrder": PurchaseOrder}
    doc = database.session.get(model_classes[model_name], document_id)
    return doc.document_no if doc else None


def _build_budget_exceeded_message(result: dict, action_policy: str) -> str:
    """Construye el mensaje de exceso de presupuesto segun la politica."""
    base = (
        f"El monto solicitado excede el presupuesto disponible.\n\n"
        f"Presupuesto:\n{result['budget']:,.2f}\n\n"
        f"Disponible:\n{result['available']:,.2f}\n\n"
        f"Solicitud:\n{result['requested']:,.2f}\n\n"
        f"Exceso:\n{result['excess']:,.2f}"
    )
    if action_policy == "block":
        return f"No es posible aprobar el documento.\n\n{base}"
    if action_policy == "notify":
        return f"{base}\n\nLa aprobacion continuara de acuerdo con la configuracion de la compania."
    return base


def _log_budget_exceeded(
    company: str,
    document_type: str,
    document_id: str,
    doc_no: str | None,
    posting_date: Any,
    acc_id: str,
    cc_id: str,
    result: dict,
    action_policy: str,
) -> None:
    """Registra un evento de exceso de presupuesto en la auditoria."""
    import json

    from cacao_accounting.database import AuditTrail
    from flask_login import current_user

    user_id = None
    user_name = "System"
    if current_user and current_user.is_authenticated:
        user_id = current_user.id
        user_name = getattr(current_user, "name", "") or current_user.user

    action_label = "Approval allowed" if action_policy != "block" else "Approval rejected"
    comment_str = f"Budget exceeded\n\nMode:\n{action_policy}\n\nAction:\n{action_label}"

    log_entry = AuditTrail(
        document_type=document_type,
        document_id=document_id,
        document_no=doc_no,
        company=company,
        action="budget_exceeded",
        actor_user_id=user_id,
        actor_name=user_name,
        comment=comment_str,
        timestamp=utcnow(),
        changes_json=json.dumps(
            {
                "date": str(posting_date),
                "user": user_name,
                "company": company,
                "document": doc_no or document_id,
                "account_id": acc_id,
                "cost_center_id": cc_id,
                "budget": str(Decimal(str(result["budget"]))),
                "available": str(Decimal(str(result["available"]))),
                "requested": str(Decimal(str(result["requested"]))),
                "excess": str(Decimal(str(result["excess"]))),
                "action_executed": action_policy,
            },
            ensure_ascii=False,
        ),
    )
    database.session.add(log_entry)


def _execute_budget_policy(action_policy: str, message: str) -> None:
    """Ejecuta la politica de control presupuestario (block/notify/do_nothing)."""
    if action_policy == "block":
        raise ValueError(message)
    if action_policy == "notify":
        flash(message, "warning")


def create_purchase_request_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an idempotent internal purchase request draft through Cacao."""
    try:
        return _create_purchase_request_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_purchase_request_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an S2P starting document with the official request line service."""
    import json
    from hashlib import sha256

    from cacao_accounting.config_values import get_or_create_config_value, set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la solicitud de compra deben ser un objeto."))
    allowed_fields = {"company_id", "posting_date", "transaction_currency", "remarks", "lines"}
    if set(payload) - allowed_fields:
        raise ValueError(_("El payload contiene campos no permitidos para la solicitud MCP."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    posting_date_text = _required_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    currency = _required_mcp_text(payload.get("transaction_currency"), "transaction_currency", maximum=3)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La solicitud de compra debe tener entre 1 y 500 líneas."))
    safe_lines = [_normalize_purchase_request_line(line) for line in lines]
    safe_payload = {
        "company_id": company,
        "posting_date": posting_date_text,
        "transaction_currency": currency,
        "remarks": payload.get("remarks"),
        "lines": safe_lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_pr_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_purchase_request(reservation, fingerprint)
    if reservation != f"pending|{fingerprint}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))

    posting_date = _parse_date(posting_date_text)
    if posting_date is None:
        raise ValueError(_("La fecha de la solicitud de compra debe ser válida."))
    exige_acceso_compania("purchases", company, "crear")
    resolved_company, resolved_currency = validate_immutable_header(None, company, currency)
    if not resolved_company or not resolved_currency:
        raise ValueError(_("La compañía y la moneda de la solicitud de compra son obligatorias."))
    company, currency = resolved_company, resolved_currency
    request_document = PurchaseRequest(
        requested_by=getattr(current_user, "user", None) or user_id,
        company=company,
        transaction_currency=currency,
        base_currency=company_currency(company),
        posting_date=posting_date,
        remarks=payload.get("remarks"),
        docstatus=0,
        created_by=user_id,
        modified_by=user_id,
    )
    form_values = _purchase_request_form_values(safe_lines)
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        database.session.add(request_document)
        database.session.flush()
        assign_document_identifier(
            document=request_document, entity_type="purchase_request", posting_date_raw=posting_date, naming_series_id=None
        )
        total_qty, total = _save_purchase_request_items(request_document.id, form_values)
        _set_purchase_document_totals(request_document, total)
        log_create(request_document, comment=f"source=mcp; operation=create_draft; idempotency_sha256={key_digest}")
        set_config_value(config_key, f"{_IDEMPOTENCY_CREATED_PREFIX}{request_document.id}|{fingerprint}")
        database.session.commit()
    return _mcp_purchase_request_result(request_document, total_qty)


def _normalize_purchase_request_line(line: Any) -> dict[str, Any]:
    """Validate the structured fields accepted for a purchase request line."""
    if not isinstance(line, Mapping) or set(line) - {"item_code", "qty", "uom", "description"}:
        raise ValueError(_("Cada línea de la solicitud debe usar el esquema permitido."))
    return {
        "item_code": _required_mcp_text(line.get("item_code"), "item_code", maximum=26),
        "qty": str(coerce_decimal(line.get("qty"), "cantidad", positive=True)),
        "uom": _optional_mcp_text(line.get("uom"), "uom", maximum=20),
        "description": _optional_mcp_text(line.get("description"), "description", maximum=500),
    }


def _optional_mcp_text(value: Any, field: str, *, maximum: int) -> str:
    """Return bounded optional MCP text without accepting non-text values."""
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.strip()) > maximum:
        raise ValueError(_("El campo %(field)s supera el límite permitido.") % {"field": field})
    return value.strip()


def _purchase_request_form_values(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Adapt MCP line objects to the official indexed request-line service."""
    values: dict[str, Any] = {}
    for index, line in enumerate(lines):
        for field in ("item_code", "qty", "uom", "description"):
            values[f"{field}_{index}"] = line[field]
    return values


def _mcp_purchase_request_result(document: PurchaseRequest, total_qty: Decimal) -> dict[str, Any]:
    """Return a stable summary of a created internal purchase request."""
    return {
        "id": document.id,
        "document_no": getattr(document, "document_no", None),
        "company_id": document.company,
        "posting_date": document.posting_date.isoformat() if document.posting_date else None,
        "transaction_currency": document.transaction_currency,
        "total_qty": str(total_qty),
        "grand_total": str(getattr(document, "grand_total", None) or getattr(document, "total", 0)),
        "docstatus": int(document.docstatus or 0),
        "status": str(document.status or ""),
    }


def _existing_mcp_purchase_request(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return a previous request only for an identical idempotent retry."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    document = database.session.get(PurchaseRequest, parts[1])
    if document is None:
        raise ValueError(_("La solicitud de compra asociada a la clave ya no existe."))
    total_qty = sum(
        (
            Decimal(str(line.qty or 0))
            for line in database.session.execute(
                database.select(PurchaseRequestItem).filter_by(purchase_request_id=document.id)
            ).scalars()
        ),
        Decimal("0"),
    )
    return _mcp_purchase_request_result(document, total_qty)


MCP_PURCHASE_ORDER_LINE_DISCOUNTS = True


def create_purchase_order_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Create an idempotent S2P purchase-order draft through Cacao validations."""
    try:
        return _create_purchase_order_draft_via_mcp(payload, idempotency_key=idempotency_key)
    except Exception:
        database.session.rollback()
        raise


def _create_purchase_order_draft_via_mcp(payload: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
    """Validate, save, and audit a purchase-order draft without submitting it."""
    context = _prepare_mcp_purchase_order(payload, idempotency_key)
    reservation = context["reservation"]
    if reservation.startswith(_IDEMPOTENCY_CREATED_PREFIX):
        return _existing_mcp_purchase_order(reservation, context["fingerprint"])
    if reservation != f"pending|{context['fingerprint']}":
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    order, base_currency, exchange_rate = _create_mcp_purchase_order(context)
    total_qty, total = _add_mcp_purchase_order_lines(order, context, base_currency, exchange_rate)
    return _finalize_mcp_purchase_order(order, context, base_currency, exchange_rate, total_qty, total)


def _prepare_mcp_purchase_order(payload: Mapping[str, Any], idempotency_key: str) -> dict[str, Any]:
    """Validate a purchase-order draft payload and reserve its idempotency key."""
    import json
    from hashlib import sha256

    from cacao_accounting.config_values import get_or_create_config_value

    if not isinstance(payload, Mapping):
        raise ValueError(_("Los datos de la orden de compra deben ser un objeto."))
    user_id = str(getattr(current_user, "id", "") or "")
    if not user_id or not getattr(current_user, "is_authenticated", False):
        abort(403)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise ValueError(str(_IDEMPOTENCY_KEY_LENGTH_ERROR))
    company = _required_mcp_text(payload.get("company_id"), "company_id", maximum=10)
    supplier_id = _required_mcp_text(payload.get("supplier_id"), "supplier_id", maximum=26)
    posting_date = _required_mcp_text(payload.get("posting_date"), "posting_date", maximum=10)
    currency = _required_mcp_text(payload.get("transaction_currency"), "transaction_currency", maximum=3)
    lines = payload.get("lines")
    if not isinstance(lines, list) or not lines or len(lines) > 500:
        raise ValueError(_("La orden de compra debe tener entre 1 y 500 líneas."))
    safe_payload = {
        "company_id": company,
        "supplier_id": supplier_id,
        "posting_date": posting_date,
        "transaction_currency": currency,
        "remarks": payload.get("remarks"),
        "lines": lines,
    }
    fingerprint = sha256(json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    key_digest = sha256(f"{user_id}\0{company}\0{idempotency_key}".encode()).hexdigest()[:40]
    config_key = f"mcp_po_{key_digest}"
    reservation = get_or_create_config_value(config_key, lambda: f"pending|{fingerprint}")
    return {
        "user_id": user_id,
        "company": company,
        "supplier_id": supplier_id,
        "posting_date": posting_date,
        "currency": currency,
        "remarks": payload.get("remarks"),
        "lines": lines,
        "fingerprint": fingerprint,
        "key_digest": key_digest,
        "config_key": config_key,
        "reservation": reservation,
    }


def _create_mcp_purchase_order(context: Mapping[str, Any]) -> tuple[PurchaseOrder, str | None, Decimal]:
    """Create the purchase-order header after Cacao policy checks."""
    company = str(context["company"])
    supplier_id = str(context["supplier_id"])
    posting_date = _parse_date(str(context["posting_date"]))
    if posting_date is None:
        raise ValueError(_("La fecha de la orden de compra debe ser válida."))
    if get_purchase_sourcing_config().require_comparison:
        raise ValueError(_("La política de Compras exige una adjudicación; no se puede crear una orden sin comparativo."))
    exige_acceso_compania("purchases", company, "crear")
    supplier = _validated_purchase_supplier(supplier_id, company)
    resolved_company, resolved_currency = validate_immutable_header(None, company, str(context["currency"]))
    if not resolved_company or not resolved_currency:
        raise ValueError(_("La compañía y la moneda de la orden de compra son obligatorias."))
    company, currency = resolved_company, resolved_currency
    base_currency = company_currency(company)
    exchange_rate = _purchase_exchange_rate(company, posting_date, currency)
    order = PurchaseOrder(
        supplier_id=supplier_id,
        supplier_name=supplier.name if supplier else None,
        company=company,
        posting_date=posting_date,
        created_by=str(context["user_id"]),
        modified_by=str(context["user_id"]),
        remarks=context["remarks"],
        transaction_currency=currency,
        base_currency=base_currency,
        docstatus=0,
    )
    database.session.add(order)
    database.session.flush()
    assign_document_identifier(
        document=order, entity_type="purchase_order", posting_date_raw=posting_date, naming_series_id=None
    )
    return order, base_currency, exchange_rate


def _add_mcp_purchase_order_lines(
    order: PurchaseOrder, context: Mapping[str, Any], base_currency: str | None, exchange_rate: Decimal
) -> tuple[Decimal, Decimal]:
    """Validate and persist purchase-order lines, returning quantity and total."""
    total_qty = Decimal("0")
    total = Decimal("0")
    for line in context["lines"]:
        quantity, amount = _add_mcp_purchase_order_line(order, line, base_currency, exchange_rate)
        total_qty += quantity
        total += amount
    return total_qty, total


def _add_mcp_purchase_order_line(
    order: PurchaseOrder, line: Any, base_currency: str | None, exchange_rate: Decimal
) -> tuple[Decimal, Decimal]:
    """Validate and persist one purchase-order line."""
    from cacao_accounting.database import Warehouse

    if not isinstance(line, Mapping):
        raise ValueError(_("Cada línea de la orden de compra debe ser un objeto."))
    item_code = _required_mcp_text(line.get("item_code"), "item_code", maximum=50)
    item = database.session.execute(database.select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None or not item.is_active or not item.is_purchase_item:
        raise ValueError(_("El artículo %(item)s no está habilitado para Compras.") % {"item": item_code})
    qty = coerce_decimal(line.get("qty"), _("cantidad"), positive=True)
    rate = coerce_decimal(line.get("rate"), _("precio"), non_negative=True, max_fractional_digits=8)
    uom = str(line.get("uom") or item.default_uom or "").strip() or None
    percentage = coerce_decimal(line.get("discount_percentage", 0), _("descuento"), non_negative=True, max_fractional_digits=4)
    discount = coerce_decimal(line.get("discount_amount", 0), _("descuento"), non_negative=True, max_fractional_digits=8)
    if percentage > 100 or (percentage and discount) or discount > qty * rate:
        raise ValueError(_("El descuento de la línea no es válido."))
    gross = _discounted_order_amount(qty * rate, percentage, discount)
    amount = quantize_currency_amount(gross, str(order.transaction_currency))
    base_amount, base_rate = _compute_base_amounts(amount, exchange_rate, base_currency)
    warehouse = str(line.get("warehouse") or "").strip() or None
    if warehouse:
        selected_warehouse = database.session.execute(
            database.select(Warehouse).filter_by(code=warehouse, company=order.company)
        ).scalar_one_or_none()
        if selected_warehouse is None:
            raise ValueError(_("La bodega %(warehouse)s no pertenece a la compañía.") % {"warehouse": warehouse})
    database.session.add(
        PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code=item_code,
            item_name=item.name,
            description=line.get("description"),
            qty=qty,
            uom=uom,
            qty_in_base_uom=_relation_qty_in_base_uom(item, qty, uom),
            rate=rate,
            discount_percentage=percentage or None,
            discount_amount=discount or None,
            amount=amount,
            base_rate=base_rate,
            base_amount=base_amount,
            warehouse=warehouse,
        )
    )
    return qty, amount


def _editable_order(company: str, identifier: str, version: int) -> PurchaseOrder:
    """Bloquea una orden independiente sin compromisos ni aprobación en curso."""
    from cacao_accounting.database import ApprovalRequest

    exige_acceso_compania("purchases", company, "editar")
    order = database.session.execute(
        database.select(PurchaseOrder)
        .filter_by(company=company, id=identifier, docstatus=0, version=version)
        .execution_options(populate_existing=True)
        .with_for_update()
    ).scalar_one_or_none()
    if (
        order is None
        or order.purchase_award_id
        or order.tax_template_id
        or order.tax_total
        or order.landed_cost_estimates_json
    ):
        raise ValueError(_("La orden no admite esta edición o cambió de versión."))
    approval = database.select(ApprovalRequest.id).filter_by(company_id=company, document_id=identifier)
    relations = (
        database.select(DocumentRelation.id)
        .filter_by(company=company, status="active")
        .where((DocumentRelation.source_id == identifier) | (DocumentRelation.target_id == identifier))
    )
    if database.session.scalar(approval.limit(1)) or database.session.scalar(relations.limit(1)):
        raise ValueError(_("No se puede sustituir líneas de una orden vinculada o en aprobación."))
    _validated_purchase_supplier(order.supplier_id, company)
    return order


def update_purchase_order_draft_via_mcp(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Sustituye líneas sin confirmar la transacción reservada por el conector."""
    from cacao_accounting.internal_control_service import audit_actor

    lines = payload.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 500:
        raise ValueError(_("La orden de compra debe tener entre 1 y 500 líneas."))
    order = _editable_order(payload["company_id"], payload["order_id"], payload["expected_version"])
    before = _capture_purchase_state(order)
    items = database.select(PurchaseOrderItem).filter_by(purchase_order_id=order.id)
    for item in database.session.scalars(items):
        database.session.delete(item)
    rate = _purchase_exchange_rate(order.company, order.posting_date, order.transaction_currency)
    qty, total = _add_mcp_purchase_order_lines(order, payload, order.base_currency, rate)
    order.total_qty = qty
    order.total = order.net_total = order.grand_total = total
    order.exchange_rate = rate
    order.base_total = order.base_grand_total = quantize_currency_amount(total * rate, order.base_currency)
    order.remarks = payload.get("remarks", order.remarks)
    order.modified_by = str(current_user.id)
    order.version += 1
    database.session.flush()
    with audit_actor(str(current_user.id), str(current_user.name or current_user.id)):
        log_update(order, before=before, after=_capture_purchase_state(order), comment="source=mcp; operation=edit_draft")
    fields = (
        "id",
        "item_code",
        "qty",
        "uom",
        "rate",
        "discount_amount",
        "discount_percentage",
        "amount",
        "warehouse",
        "description",
    )
    return {
        **_mcp_purchase_order_result(order),
        "version": order.version,
        "tax_total": str(order.tax_total or 0),
        "lines": [
            {key: str(getattr(item, key)) if getattr(item, key) is not None else None for key in fields}
            for item in database.session.scalars(items.order_by(PurchaseOrderItem.id))
        ],
    }


def _finalize_mcp_purchase_order(
    order: PurchaseOrder,
    context: Mapping[str, Any],
    base_currency: str | None,
    exchange_rate: Decimal,
    total_qty: Decimal,
    total: Decimal,
) -> dict[str, Any]:
    """Set totals, record the MCP provenance, and commit one draft."""
    from cacao_accounting.config_values import set_config_value
    from cacao_accounting.internal_control_service import audit_actor

    order.total_qty = total_qty
    order.total = order.net_total = order.grand_total = total
    order.exchange_rate = exchange_rate
    order.base_total = quantize_currency_amount(total * exchange_rate, base_currency)
    order.base_grand_total = order.base_total
    set_config_value(str(context["config_key"]), f"{_IDEMPOTENCY_CREATED_PREFIX}{order.id}|{context['fingerprint']}")
    user_id = str(context["user_id"])
    with audit_actor(user_id, str(getattr(current_user, "name", None) or user_id)):
        log_create(order, comment=f"source=mcp; operation=create_draft; idempotency_sha256={context['key_digest']}")
    database.session.flush()
    database.session.commit()
    return _mcp_purchase_order_result(order)


def _mcp_purchase_order_result(order: PurchaseOrder) -> dict[str, Any]:
    """Return a stable summary for one purchase-order draft."""
    return {
        "id": str(order.id),
        "document_no": order.document_no,
        "company_id": order.company,
        "supplier_id": order.supplier_id,
        "posting_date": order.posting_date.isoformat() if order.posting_date else None,
        "transaction_currency": order.transaction_currency,
        "total_qty": str(order.total_qty or 0),
        "grand_total": str(order.grand_total or 0),
        "docstatus": int(order.docstatus or 0),
        "status": "draft" if int(order.docstatus or 0) == 0 else str(order.status or ""),
    }


def _existing_mcp_purchase_order(reservation: str, fingerprint: str) -> dict[str, Any]:
    """Return an earlier purchase order only for the same idempotent payload."""
    parts = reservation.split("|", 2)
    if len(parts) != 3 or parts[2] != fingerprint:
        raise ValueError(str(_IDEMPOTENCY_KEY_REUSE_ERROR))
    order = database.session.get(PurchaseOrder, parts[1])
    if order is None:
        raise ValueError(_("La orden de compra asociada a la clave de idempotencia ya no existe."))
    return _mcp_purchase_order_result(order)


def check_budget_control(
    company: str, posting_date: Any, supplier_id: str | None, document_id: str, document_type: str, items: Any
) -> None:
    """Valida el control presupuestario de las lineas del documento segun la politica de la compania."""
    from cacao_accounting.setup.repository import get_setup_value
    from cacao_accounting.contabilidad.budget_service import BudgetService

    enabled = get_setup_value(f"budget_control_enabled_{company}", "0") == "1"
    if not enabled:
        return

    action_policy = get_setup_value(f"budget_control_action_{company}", "notify")
    groups = _group_items_by_budget_dimensions(items, company, supplier_id)
    budget_service = BudgetService()

    for (acc_id, cc_id, business_unit_id, project_id), total_requested in groups.items():
        if not acc_id:
            continue

        result = budget_service.validate_transaction(
            company=company,
            date_val=posting_date,
            account_id=acc_id,
            cost_center_id=cc_id,
            amount=total_requested,
            document_id=document_id,
            document_type=document_type,
            business_unit_id=business_unit_id,
            project_id=project_id,
        )

        if not result["exceeded"]:
            continue

        doc_no = _resolve_document_no_for_budget(document_type, document_id)
        _log_budget_exceeded(company, document_type, document_id, doc_no, posting_date, acc_id, cc_id, result, action_policy)
        message = _build_budget_exceeded_message(result, action_policy)
        _execute_budget_policy(action_policy, message)
