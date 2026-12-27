# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Compras."""

import json
from typing import Any, NamedTuple

from datetime import date

from decimal import Decimal

from sqlalchemy import and_

from logging import getLogger


from cacao_accounting.exceptions import flash_error
from cacao_accounting.cache import invalidate_cache
from cacao_accounting.currency_precision import quantize_currency_amount

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from sqlalchemy.exc import SQLAlchemyError

from flask_login import current_user, login_required

from cacao_accounting.compras.purchase_reconciliation_service import (
    ensure_physical_return_is_approved,
    get_purchase_order_status_report,
    get_purchase_reconciliation_panel_groups,
    get_purchase_reconciliation_pending,
    get_unlinked_purchase_invoices,
    get_unlinked_purchase_receipts_summary,
)

from cacao_accounting.compras.purchase_request_comparison_service import (
    comparison_line_base_unit_rate,
    comparison_recommendations,
    create_purchase_orders_from_comparison,
    create_purchase_request_comparison,
    finalize_purchase_request_comparison,
    purchase_request_is_ready_to_close,
    purchase_request_line_closure_reasons,
    save_purchase_request_comparison_draft,
    supplier_quotations_for_comparison,
    supplier_quotations_for_request,
)

from cacao_accounting.compras.purchase_sourcing_service import (
    PurchaseSourcingError,
    close_purchase_quotation_comparison,
    create_purchase_quotation_award,
    current_negotiation_round,
    get_purchase_sourcing_config,
    is_purchase_manager,
    is_purchase_sourcing_authorizer,
    open_negotiation_round,
    offer_line_for_item,
    submitted_supplier_quotations,
)

from cacao_accounting.database import (
    Accounts,
    CompanyParty,
    Currency,
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostAdministrativeClosure,
    ImportLandedCostCharge,
    ImportLandedCostChargeClosure,
    ImportLandedCostChargeTarget,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseQuotation,
    PurchaseQuotationAward,
    PurchaseQuotationAwardItem,
    PurchaseQuotationItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseRequest,
    PurchaseRequestComparison,
    PurchaseRequestComparisonOffer,
    PurchaseRequestComparisonLine,
    PurchaseRequestItem,
    PaymentEntry,
    PaymentReference,
    SupplierQuotation,
    SupplierQuotationItem,
    UOM,
    database,
)


from cacao_accounting.audit_trail_service import (
    format_document_timeline,
    log_approve,
    log_cancel,
    log_create,
    log_line_closure,
    log_submit,
    log_update,
)

from cacao_accounting.contabilidad.posting import (
    PostingError,
    assert_purchase_receipt_cancellation_allowed,
    cancel_document,
    submit_document,
)

from cacao_accounting.contabilidad.budget_service import BudgetError


from cacao_accounting.decorators import (  # noqa: F401
    exige_acceso_compania,
    exige_acceso_compania_cualquiera,
    modulo_activo,
    resolve_required_company,
    verifica_acceso as verifica_acceso,
    verifica_permiso,
)

from cacao_accounting.fiscal_persistence_service import calculate_document_total_with_taxes
from cacao_accounting.document_flow import (
    DocumentFlowError,
    assert_relation_same_party,
    close_document_balances,
    get_target_line_source,
    get_create_actions,
    lock_document_flow_document,
    refresh_source_caches_for_target,
    revert_relations_for_target,
    validate_submit_prerequisites,
)

from cacao_accounting.document_flow.context import company_currency, effective_currency, ensure_company

from cacao_accounting.document_flow.repository import has_active_source_relations


from cacao_accounting.document_identifiers import IdentifierConfigurationError, assign_document_identifier


from cacao_accounting.party_management import (  # noqa: F401
    apply_party_group,
    apply_party_profile,
    build_party_detail_context,
    companias_autorizadas_por_accion,
    create_party_address,
    create_party_contact,
    deactivate_party_address,
    deactivate_party_contact,
    exigir_companias_tercero,
    generate_party_code,
    party_group_label,
    requiere_edicion_tercero,
    toggle_party_customer_role,
    toggle_party_supplier_role as toggle_party_supplier_role,  # noqa: F401
    PartyRoleToggleError,
    update_party_address,
    update_party_contact,
)

from cacao_accounting.party_settings import (
    draft_party_company_settings_rows,
    party_company_settings_rows,
    upsert_party_company_settings_rows,
)

from cacao_accounting.version import APPNAME
from cacao_accounting.document_versioning import check_document_version, commit_document_edit

from cacao_accounting.compras.services import (
    _authorized_companies,
    _logistics_values,
    _copy_logistics,
    _landed_cost_snapshot,
    _parse_date,
    _series_choices,
    _party_or_404,
    _paginate_list,
    _require_purchase_document_access,
    purchase_order_has_closed_source_request,
    purchase_order_source_request_ids,
    _require_requested_purchase_company_access,
    _can_manage_purchase_receipts,
    _supplier_quotation_origin_ids,
    _create_supplier_quotation_from_request,
    _validate_supplier_quotation_origin,
    _supplier_quotation_selected_company,
    _purchase_quotation_selected_company,
    _supplier_quotation_catalogs,
    _supplier_quotation_transaction_config,
    _supplier_quotation_initial_source_type,
    _supplier_quotation_sources,
    _handle_supplier_quotation_update,
    create_supplier,
    update_supplier,
    _create_purchase_orders_from_award,
    _save_purchase_request_items,
    _build_purchase_order_transaction_config,
    _purchase_order_source_type,
    _purchase_order_selected_company,
    _purchase_order_catalogs,
    _purchase_order_transaction_config,
    _create_purchase_order_from_request,
    _update_purchase_order_from_request,
    _purchase_quotation_origin_id,
    _purchase_quotation_catalogs,
    _purchase_quotation_transaction_config,
    _create_purchase_quotation_from_request,
    _handle_purchase_quotation_edit_post,
    _create_purchase_receipt_from_form,
    _handle_purchase_receipt_edit_post,
    _set_purchase_document_totals,
    _set_purchase_receipt_totals,
    _validate_receipt_quantities_against_po,
    _lock_receipt_purchase_orders,
    _validate_purchase_order_source_capacity,
    _validate_invoice_quantities_against_receipt,
    _validate_invoice_requires_supplier_link,
    _purchase_invoice_selected_company,
    _purchase_invoice_source_ids,
    _purchase_invoice_document_type,
    _purchase_invoice_sources,
    _purchase_invoice_catalogs,
    _purchase_invoice_transaction_config,
    _capture_purchase_state,
    _validate_supplier_invoice_flags,
    _validated_purchase_supplier,
    _validate_duplicate_supplier_invoice,
    _validate_purchase_reversal_of,
    _persist_purchase_reversal_relation,
    _has_active_purchase_reversal_notes,
    _create_purchase_invoice_from_request,
    _handle_purchase_invoice_edit_post,
    _create_import_landed_cost_from_request,
    _create_import_landed_cost_invoice_from_request,
    _update_import_landed_cost_from_request,
    _get_import_landed_cost_items,
    _get_import_landed_cost_charges,
    check_budget_control,
)

from cacao_accounting.i18n import LazyText, _, _l

logger = getLogger(__name__)

compras = Blueprint("compras", __name__, template_folder="templates")

PURCHASE_INVOICE = "purchase_invoice"

PURCHASE_DEBIT_NOTE = "purchase_debit_note"

PURCHASE_CREDIT_NOTE = "purchase_credit_note"


FACTURA_COMPRA_LABEL = _l("Factura de Compra")

COMPRAS_IMPORT_LANDED_COST_ENDPOINT = "compras.compras_import_landed_cost"

COMPRAS_PROVEEDOR_ENDPOINT = "compras.compras_proveedor"

COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT = "compras.compras_comparativo_ofertas"

DOCUMENT_REQUIRES_LINE_MSG = _l("El documento requiere al menos una línea.")

SOLICITUD_CANCELACION_PENDIENTE_MSG = _l("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación).")

FACTURA_DE_COMPRA = FACTURA_COMPRA_LABEL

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

ROUTE_COMPRAS_PROVEEDOR = COMPRAS_PROVEEDOR_ENDPOINT

LABEL_SOLICITUD_COMPRA = _l("Solicitud de Compra")

LABEL_SOLICITUD_COTIZACION = _l("Solicitud de Cotización")

LABEL_ORDEN_COMPRA = _l("Orden de Compra")


def _titulo_comparativo() -> str:
    """Titulo localizado del comparativo de ofertas."""
    return _("Comparativo de Ofertas")


LABEL_FACTURA_COMPRA_LONG = FACTURA_COMPRA_LABEL

IMPORT_LANDED_COST = "import_landed_cost"

IMPORT_LANDED_COST_LABEL = _l("Costo de Importación")

COMPRAS_COMPARATIVO_ORDENES = "compras.compras_comparativo_ordenes"

CANCELLATION_REASON_REQUIRED_MSG = _l("Debe indicar el motivo de la anulación.")

DOCUMENT_TYPE_LABELS: dict[str, LazyText] = {
    PURCHASE_INVOICE: FACTURA_DE_COMPRA,
    PURCHASE_DEBIT_NOTE: "Nota de Débito de Compra",
    PURCHASE_CREDIT_NOTE: "Nota de Crédito de Compra",
    IMPORT_LANDED_COST: IMPORT_LANDED_COST_LABEL,
}


@compras.route("/")
@compras.route("/compras")
@compras.route("/buying")
@modulo_activo("purchases")
@login_required
def compras_():
    """Pantalla principal del modulo de compras."""
    from cacao_accounting.admin.services import is_system_admin_user
    from cacao_accounting.company_context import get_active_company
    from cacao_accounting.pricing_access import is_purchasing_price_editor

    return render_template(
        "compras.html",
        company=get_active_company(),
        can_manage_supplier_groups=is_system_admin_user(),
        can_manage_purchase_prices=is_purchasing_price_editor(str(current_user.id)),
    )


@compras.route("/purchase-order/list")
@modulo_activo(("purchases", "inventory"))
@login_required
def compras_orden_compra_lista():
    """Listado de ordenes de compra."""
    consulta = _paginate_list(
        PurchaseOrder,
        (PurchaseOrder.document_no, PurchaseOrder.supplier_name, PurchaseOrder.supplier_invoice_no, PurchaseOrder.remarks),
        access_modules=("purchases", "inventory"),
    )
    titulo = _("Listado de Ordenes de Compra") + " - " + APPNAME
    return render_template("compras/orden_compra_lista.html", consulta=consulta, titulo=titulo)


@compras.route("/purchase-request/list")
@modulo_activo("purchases")
@login_required
def compras_solicitud_compra_lista():
    """Listado de solicitudes de compra internas."""
    consulta = _paginate_list(
        PurchaseRequest,
        (PurchaseRequest.document_no, PurchaseRequest.requested_by, PurchaseRequest.remarks),
    )
    titulo = _("Listado de Solicitudes de Compra") + " - " + APPNAME
    return render_template("compras/solicitud_compra_lista.html", consulta=consulta, titulo=titulo)


@compras.route("/purchase-request/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_compra_nueva():
    """Formulario para crear una solicitud de compra interna."""
    from cacao_accounting.compras.forms import FormularioSolicitudCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioSolicitudCompra()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()

    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("purchase_request", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    titulo = _("Nueva Solicitud de Compra") + " - " + APPNAME
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_REQUEST,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "showPricing": False,
        "availableSourceTypes": [],
    }
    if request.method == "POST":
        try:
            posting_date = _parse_date(request.form.get("posting_date"))
            company = request.form.get("company") or None
            exige_acceso_compania("purchases", company, "crear")
            solicitud = PurchaseRequest(
                requested_by=getattr(current_user, "user", None) or str(current_user.id),
                company=company,
                transaction_currency=request.form.get("transaction_currency") or request.form.get("currency") or None,
                base_currency=company_currency(company),
                posting_date=posting_date,
                remarks=request.form.get("remarks"),
                docstatus=0,
                created_by=str(current_user.id),
            )
            database.session.add(solicitud)
            database.session.flush()
            assign_document_identifier(
                document=solicitud,
                entity_type="purchase_request",
                posting_date_raw=posting_date,
                naming_series_id=request.form.get("naming_series") or None,
            )
            _qty, total = _save_purchase_request_items(solicitud.id)
            _set_purchase_document_totals(solicitud, total)
            log_create(solicitud)
            database.session.commit()
            flash(_("Solicitud de compra creada correctamente."), "success")
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=solicitud.id))
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
    return render_template(
        "compras/solicitud_compra_nueva.html",
        form=formulario,
        titulo=titulo,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/purchase-request/<request_id>")
@modulo_activo("purchases")
@login_required
def compras_solicitud_compra(request_id: str):
    """Detalle de solicitud de compra."""
    registro = database.session.get(PurchaseRequest, request_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(database.select(PurchaseRequestItem).filter_by(purchase_request_id=request_id)).all()
    create_actions = get_create_actions("purchase_request", request_id)
    create_actions_json = json.dumps(create_actions, ensure_ascii=False)
    titulo = (registro.document_no or request_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("purchase_request", registro.id)
    can_close = registro.docstatus == 1 and registro.status != "closed" and purchase_request_is_ready_to_close(registro)
    return render_template(
        "compras/solicitud_compra.html",
        registro=registro,
        items=items,
        titulo=titulo,
        create_actions_json=create_actions_json,
        audit_timeline=audit_timeline,
        can_close=can_close,
    )


@compras.route("/purchase-request/<request_id>/close", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_solicitud_compra_close(request_id: str):
    """Close a purchase request only when every line has zero pending quantity."""
    registro = database.session.get(PurchaseRequest, request_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    lock_document_flow_document("purchase_request", registro.id)
    registro = database.session.execute(
        database.select(PurchaseRequest)
        .where(PurchaseRequest.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    if not purchase_request_is_ready_to_close(registro):
        flash(
            _("La Solicitud de Compra requiere cantidad pendiente cero en todas sus líneas."),
            "danger",
        )
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))
    before = {"status": registro.status}
    registro.status = "closed"
    log_update(registro, before=before, after={"status": registro.status})
    request_items = {
        item.id: item
        for item in database.session.execute(database.select(PurchaseRequestItem).filter_by(purchase_request_id=registro.id))
        .scalars()
        .all()
    }
    for item_id, reason in sorted(purchase_request_line_closure_reasons(registro).items()):
        item = request_items.get(item_id)
        label = (item.item_code or item.id) if item else item_id
        log_line_closure(registro, f"Cierre de línea {label}: {reason}")
    database.session.commit()
    flash(_("Solicitud de Compra cerrada correctamente."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))


@compras.route("/purchase-request/<request_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_compra_editar(request_id: str):
    """Edita una solicitud de compra en borrador."""
    from cacao_accounting.compras.forms import FormularioSolicitudCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(PurchaseRequest, request_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioSolicitudCompra(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("purchase_request", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]

    if request.method == "POST":
        if not check_document_version(registro, request.form.get("version")):
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=registro.id))
        _require_requested_purchase_company_access(registro)
        try:
            before_state = _capture_purchase_state(registro)
            registro.requested_by = request.form.get("requested_by")
            registro.company = request.form.get("company") or None
            registro.posting_date = _parse_date(request.form.get("posting_date"))
            registro.remarks = request.form.get("remarks")
            for item in database.session.execute(
                database.select(PurchaseRequestItem).filter_by(purchase_request_id=registro.id)
            ).scalars():
                database.session.delete(item)
            _qty, total = _save_purchase_request_items(registro.id)
            _set_purchase_document_totals(registro, total)
            after_state = _capture_purchase_state(registro)
            log_update(registro, before=before_state, after=after_state)
            if not commit_document_edit():
                return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=registro.id))
            flash(_("Solicitud de compra actualizada correctamente."), "success")
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=registro.id))
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)

    lineas = database.session.execute(
        database.select(PurchaseRequestItem).filter_by(purchase_request_id=registro.id)
    ).scalars()
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_REQUEST,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "availableSourceTypes": [],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
            }
            for item in lineas
        ],
    }
    return render_template(
        "compras/solicitud_compra_nueva.html",
        form=formulario,
        titulo=_("Editar Solicitud de Compra") + " - " + APPNAME,
        edit=True,
        registro=registro,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/purchase-request/<request_id>/duplicate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_compra_duplicar(request_id: str):
    """Duplica una solicitud de compra como borrador nuevo."""
    origen = database.session.get(PurchaseRequest, request_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    duplicada = PurchaseRequest(
        requested_by=getattr(current_user, "user", None) or str(current_user.id),
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        docstatus=0,
        created_by=str(current_user.id),
    )
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="purchase_request",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(
        database.select(PurchaseRequestItem).filter_by(purchase_request_id=origen.id)
    ).scalars():
        linea = PurchaseRequestItem(
            purchase_request_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            warehouse=item.warehouse,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_purchase_document_totals(duplicada, total)
    log_create(duplicada)
    database.session.commit()
    flash(_("Solicitud de compra duplicada como nuevo borrador."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=duplicada.id))


@compras.route("/purchase-request/<request_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_solicitud_compra_submit(request_id: str):
    """Aprueba una solicitud de compra.

    ``require_party=False`` es intencional: una solicitud de compra interna
    puede aprobarse sin proveedor asignado. El proveedor se asigna al
    convertir en cotización u orden de compra.
    """
    registro = database.session.get(PurchaseRequest, request_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(PurchaseRequestItem).filter_by(purchase_request_id=registro.id))
            .scalars()
            .all()
        )
        validate_submit_prerequisites(registro, items=items, require_party=False, require_rate_positive=False)
        check_budget_control(
            company=registro.company,
            posting_date=registro.posting_date,
            supplier_id=None,
            document_id=registro.id,
            document_type="purchase_request",
            items=items,
        )
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Solicitud de compra"):
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except (ValueError, BudgetError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))
    flash(_("Solicitud de compra aprobada."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))


@compras.route("/purchase-request/<request_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_solicitud_compra_cancel(request_id: str):
    """Cancela una solicitud de compra."""
    registro = database.session.get(PurchaseRequest, request_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    if has_active_source_relations("purchase_request", request_id):
        flash(
            _("No se puede cancelar la solicitud de compra porque tiene órdenes de compra o cotizaciones activas."), "danger"
        )
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))
    registro.docstatus = 2
    log_cancel(registro)
    revert_relations_for_target("purchase_request", request_id)
    refresh_source_caches_for_target("purchase_request", request_id)
    database.session.commit()
    flash(_("Solicitud de compra cancelada."), "warning")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COMPRA, request_id=request_id))


@compras.route("/supplier-quotation/list")
@modulo_activo("purchases")
@login_required
def compras_cotizacion_proveedor_lista():
    """Listado de cotizaciones de proveedor."""
    consulta = _paginate_list(
        SupplierQuotation,
        (SupplierQuotation.document_no, SupplierQuotation.supplier_name, SupplierQuotation.remarks),
    )
    titulo = _("Listado de Cotizaciones de Proveedor") + " - " + APPNAME
    return render_template("compras/cotizacion_proveedor_lista.html", consulta=consulta, titulo=titulo)


@compras.route("/supplier-quotation/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_cotizacion_proveedor_nueva():
    """Formulario para crear una cotización de proveedor."""
    from cacao_accounting.compras.forms import FormularioCotizacionProveedor
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioCotizacionProveedor()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = _supplier_quotation_selected_company(formulario.company.choices)
    formulario.naming_series.choices = _series_choices("supplier_quotation", selected_company)
    if request.method == "POST":
        response = _create_supplier_quotation_from_request()
        if response is not None:
            return response
    from_request_id, from_rfq_id = _supplier_quotation_origin_ids()
    if from_request_id and from_rfq_id:
        abort(400, _("No se pueden combinar dos documentos origen."))
    negotiation_round = current_negotiation_round(from_rfq_id) if from_rfq_id else None
    if negotiation_round and negotiation_round.status != "open":
        negotiation_round = None
    solicitud_origen, rfq_origen = _supplier_quotation_sources(from_request_id, from_rfq_id)
    _validate_supplier_quotation_origin(solicitud_origen or rfq_origen)
    items_disponibles, uoms_disponibles = _supplier_quotation_catalogs()
    titulo = _("Nueva Cotización de Proveedor") + " - " + APPNAME
    transaction_config = _supplier_quotation_transaction_config(
        form_key=FORMKEY_SUPPLIER_QUOTATION,
        items=items_disponibles,
        uoms=uoms_disponibles,
        initial_source_type=_supplier_quotation_initial_source_type(from_request_id, from_rfq_id),
    )
    source = solicitud_origen or rfq_origen
    if source:
        transaction_config["initialHeader"] = {
            "company": source.company or "",
            "currency": effective_currency(source) or "",
            "posting_date": str(date.today()),
        }
        transaction_config["initialHeader"].update(_logistics_values(source))
        if rfq_origen:
            transaction_config["initialHeader"].update(
                {
                    "party": rfq_origen.supplier_id or "",
                    "party_label": rfq_origen.supplier_name or "",
                }
            )
    return render_template(
        "compras/cotizacion_proveedor_nueva.html",
        form=formulario,
        titulo=titulo,
        solicitud_origen=solicitud_origen,
        from_request_id=from_request_id,
        rfq_origen=rfq_origen,
        from_rfq_id=from_rfq_id,
        negotiation_round_id=negotiation_round.id if negotiation_round else None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/supplier-quotation/<quotation_id>")
@modulo_activo("purchases")
@login_required
def compras_cotizacion_proveedor(quotation_id: str):
    """Detalle de una cotización de proveedor."""
    registro = database.session.get(SupplierQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(
        database.select(SupplierQuotationItem).filter_by(supplier_quotation_id=quotation_id)
    ).all()
    titulo = (registro.document_no or quotation_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("supplier_quotation", registro.id)
    return render_template(
        "compras/cotizacion_proveedor.html", registro=registro, items=items, titulo=titulo, audit_timeline=audit_timeline
    )


@compras.route("/supplier-quotation/<quotation_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_cotizacion_proveedor_editar(quotation_id: str):
    """Edita una cotizacion de proveedor en borrador."""
    from cacao_accounting.compras.forms import FormularioCotizacionProveedor
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(SupplierQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioCotizacionProveedor(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("supplier_quotation", selected_company)
    items_disponibles, uoms_disponibles = _supplier_quotation_catalogs()

    if request.method == "POST":
        _require_requested_purchase_company_access(registro)
        try:
            return _handle_supplier_quotation_update(registro, request.form, quotation_id)
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)

    lineas = database.session.execute(
        database.select(SupplierQuotationItem).filter_by(supplier_quotation_id=registro.id)
    ).scalars()
    transaction_config = _supplier_quotation_transaction_config(
        form_key=FORMKEY_SUPPLIER_QUOTATION,
        items=items_disponibles,
        uoms=uoms_disponibles,
        initial_source_type="purchase_quotation",
        initial_header={
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.supplier_id or "",
            "party_label": registro.supplier_name or "",
            **_logistics_values(registro),
        },
        initial_lines=[
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                **get_target_line_source("supplier_quotation", item.id),
            }
            for item in lineas
        ],
        available_source_types=[{"value": "purchase_quotation", "label": _(LABEL_SOLICITUD_COTIZACION)}],
    )
    return render_template(
        "compras/cotizacion_proveedor_nueva.html",
        form=formulario,
        titulo=_("Editar Cotizacion de Proveedor") + " - " + APPNAME,
        edit=True,
        registro=registro,
        rfq_origen=None,
        from_rfq_id=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/supplier-quotation/<quotation_id>/duplicate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_cotizacion_proveedor_duplicar(quotation_id: str):
    """Duplica una cotizacion de proveedor como borrador nuevo."""
    origen = database.session.get(SupplierQuotation, quotation_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    duplicada = SupplierQuotation(
        supplier_id=origen.supplier_id,
        supplier_name=origen.supplier_name,
        purchase_quotation_id=None,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        docstatus=0,
    )
    _copy_logistics(duplicada, origen)
    duplicada.landed_cost_estimates_json = _landed_cost_snapshot(source=origen)
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="supplier_quotation",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(
        database.select(SupplierQuotationItem).filter_by(supplier_quotation_id=origen.id)
    ).scalars():
        linea = SupplierQuotationItem(
            supplier_quotation_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            warehouse=item.warehouse,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_purchase_document_totals(duplicada, total)
    log_create(duplicada)
    database.session.commit()
    flash(_("Cotizacion de proveedor duplicada como nuevo borrador."), "success")
    return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=duplicada.id))


@compras.route("/supplier-quotation/<quotation_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_cotizacion_proveedor_submit(quotation_id: str):
    """Aprueba una cotizacion de proveedor."""
    registro = database.session.get(SupplierQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(SupplierQuotationItem).filter_by(supplier_quotation_id=registro.id))
            .scalars()
            .all()
        )
        validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Cotización de proveedor"):
            return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    flash(_("Cotizacion de proveedor aprobada."), "success")
    return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))


@compras.route("/supplier-quotation/<quotation_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_cotizacion_proveedor_cancel(quotation_id: str):
    """Cancela una cotizacion de proveedor."""
    registro = database.session.get(SupplierQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    if has_active_source_relations("supplier_quotation", quotation_id):
        flash(_("No se puede cancelar la cotización de proveedor porque tiene solicitudes de cotización activas."), "danger")
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))
    registro.docstatus = 2
    log_cancel(registro)
    revert_relations_for_target("supplier_quotation", quotation_id)
    refresh_source_caches_for_target("supplier_quotation", quotation_id)
    database.session.commit()
    flash(_("Cotizacion de proveedor cancelada."), "warning")
    return redirect(url_for(ROUTE_COMPRAS_COTIZACION_PROVEEDOR, quotation_id=quotation_id))


@compras.route("/request-for-quotation/comparison")
@modulo_activo("purchases")
@login_required
def compras_comparativo_ofertas_lista():
    """List approved purchase requests and their current comparison status."""
    consulta = _paginate_list(
        PurchaseRequest,
        (PurchaseRequest.document_no, PurchaseRequest.requested_by, PurchaseRequest.remarks),
        query=database.select(PurchaseRequest).where(PurchaseRequest.docstatus == 1),
    )
    comparisons_by_request: dict[str, list[PurchaseRequestComparison]] = {}
    request_ids = [item.id for item in consulta.items]
    if request_ids:
        comparisons = database.session.execute(
            database.select(PurchaseRequestComparison)
            .where(PurchaseRequestComparison.purchase_request_id.in_(request_ids))
            .order_by(PurchaseRequestComparison.created.desc(), PurchaseRequestComparison.id.desc())
        ).scalars()
        for comparison in comparisons:
            comparisons_by_request.setdefault(comparison.purchase_request_id, []).append(comparison)
    titulo = _titulo_comparativo() + " - " + APPNAME
    return render_template(
        "compras/comparativo_ofertas_lista.html",
        consulta=consulta,
        comparisons_by_request=comparisons_by_request,
        titulo=titulo,
    )


@compras.route("/request-for-quotation/comparison/new")
@modulo_activo("purchases")
@login_required
def compras_comparativo_ofertas_nueva():
    """Display eligible purchase requests to start a new comparison."""
    return compras_comparativo_ofertas_lista()


@compras.route("/request-for-quotation/comparison/purchase-request/<purchase_request_id>", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_comparativo_ordenes_seleccionar(purchase_request_id: str):
    """Select supplier quotations associated with a purchase request."""
    purchase_request = database.session.get(PurchaseRequest, purchase_request_id)
    if not purchase_request or purchase_request.docstatus != 1:
        abort(404)
    _require_purchase_document_access(purchase_request)
    candidates = supplier_quotations_for_request(purchase_request)
    candidate_ids = {quotation.id for quotation in candidates}
    if request.method == "POST":
        exige_acceso_compania("purchases", purchase_request.company, "crear")
        participant_ids = request.form.getlist("supplier_quotation_ids")
        if not participant_ids or not set(participant_ids).issubset(candidate_ids):
            flash_error(_("Seleccione únicamente cotizaciones de proveedor de la misma Solicitud de Compra."))
            return redirect(
                url_for(
                    "compras.compras_comparativo_ordenes_seleccionar",
                    purchase_request_id=purchase_request_id,
                )
            )
        try:
            comparison = create_purchase_request_comparison(purchase_request, participant_ids, current_user.id)
            database.session.commit()
            return redirect(url_for(COMPRAS_COMPARATIVO_ORDENES, comparison_id=comparison.id))
        except (IdentifierConfigurationError, SQLAlchemyError, ValueError) as exc:
            database.session.rollback()
            flash_error(exc)
    return render_template(
        "compras/comparativo_ordenes_seleccionar.html",
        purchase_request=purchase_request,
        candidates=candidates,
        titulo=_("Crear comparativo de ofertas") + " - " + APPNAME,
    )


@compras.route("/request-for-quotation/comparison/<comparison_id>/draft", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_comparativo_guardar_borrador(comparison_id: str):
    """Save per-line selections without finalizing the comparison."""
    comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if not comparison:
        abort(404)
    exige_acceso_compania("purchases", comparison.company, "crear")
    selections = {
        key.removeprefix("selection_"): value or None for key, value in request.form.items() if key.startswith("selection_")
    }
    reasons = {
        key.removeprefix("override_reason_"): value or None
        for key, value in request.form.items()
        if key.startswith("override_reason_")
    }
    try:
        save_purchase_request_comparison_draft(comparison, selections, reasons, current_user.id)
        database.session.commit()
        flash(_("Borrador del comparativo guardado correctamente."), "success")
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_ORDENES, comparison_id=comparison_id))


@compras.route("/request-for-quotation/comparison/<comparison_id>/negotiation-round", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_comparativo_solicitud_abrir_ronda(comparison_id: str):
    """Open a negotiation round for one RFQ participating in a request comparison."""
    request_comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if not request_comparison:
        abort(404)
    exige_acceso_compania("purchases", request_comparison.company, "autorizar")
    rfq_id = request.form.get("rfq_id") or ""
    rfq = database.session.get(PurchaseQuotation, rfq_id)
    participant = database.session.execute(
        database.select(PurchaseRequestComparisonOffer)
        .join(SupplierQuotation, SupplierQuotation.id == PurchaseRequestComparisonOffer.supplier_quotation_id)
        .where(
            PurchaseRequestComparisonOffer.comparison_id == request_comparison.id,
            SupplierQuotation.purchase_quotation_id == rfq_id,
        )
        .limit(1)
    ).scalar_one_or_none()
    if not rfq or not participant or rfq.company != request_comparison.company or rfq.docstatus != 1:
        abort(404)
    _require_purchase_document_access(rfq, "crear")
    try:
        open_negotiation_round(rfq.id, current_user.id)
        database.session.commit()
        flash(_("Nueva ronda de negociación abierta para la Solicitud de Cotización."), "success")
    except (PurchaseSourcingError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_ORDENES, comparison_id=comparison_id))


@compras.route("/request-for-quotation/comparison/<comparison_id>/finalize", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_comparativo_finalizar(comparison_id: str):
    """Authorize and finalize a purchase-request comparison."""
    comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if not comparison:
        abort(404)
    exige_acceso_compania("purchases", comparison.company, "autorizar")
    selections = {
        key.removeprefix("selection_"): value or None for key, value in request.form.items() if key.startswith("selection_")
    }
    reasons = {
        key.removeprefix("override_reason_"): value or None
        for key, value in request.form.items()
        if key.startswith("override_reason_")
    }
    try:
        save_purchase_request_comparison_draft(comparison, selections, reasons, current_user.id)
        finalize_purchase_request_comparison(
            comparison,
            current_user.id,
            is_purchase_sourcing_authorizer(current_user.id),
        )
        database.session.commit()
        flash(_("Comparativo autorizado y finalizado correctamente."), "success")
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_ORDENES, comparison_id=comparison_id))


@compras.route("/request-for-quotation/comparison/<comparison_id>/place-purchase-orders", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_comparativo_colocar_ordenes_solicitud(comparison_id: str):
    """Create purchase orders grouped by supplier from a finalized comparison."""
    comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if not comparison:
        abort(404)
    exige_acceso_compania("purchases", comparison.company, "crear")
    try:
        orders = create_purchase_orders_from_comparison(comparison, current_user.id)
        database.session.commit()
        flash(_("Se crearon {} Órdenes de Compra correctamente.").format(len(orders)), "success")
    except (DocumentFlowError, IdentifierConfigurationError, SQLAlchemyError, ValueError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_ORDENES, comparison_id=comparison_id))


def _purchase_action_permissions() -> dict[str, bool]:
    """Devuelve las acciones de compras disponibles para el usuario actual."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("purchases"), usuario=current_user.id)
    return {
        "can_create": bool(permissions.crear),
        "can_authorize": bool(permissions.autorizar),
    }


def _can_view_purchase_prices(company: str | None) -> bool:
    """Return whether the current user may view purchase prices for a company."""
    if not company:
        return False
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("purchases"), usuario=current_user.id)
    return bool(permissions.consultar and permissions.tiene_acceso_compania(company))


def _render_request_comparison_view(request_comparison: PurchaseRequestComparison):
    """Render view for request comparison fallback."""
    exige_acceso_compania("purchases", request_comparison.company, "consultar")
    purchase_request = database.session.get(PurchaseRequest, request_comparison.purchase_request_id)
    offers = supplier_quotations_for_comparison(request_comparison.id)
    if not purchase_request or not offers:
        abort(404)
    for offer in offers:
        _require_purchase_document_access(offer)
    negotiation_rfqs = []
    rfq_ids = {offer.purchase_quotation_id for offer in offers if offer.purchase_quotation_id}
    for rfq_id in sorted(rfq_ids):
        rfq = database.session.get(PurchaseQuotation, rfq_id)
        if rfq:
            negotiation_rfqs.append({"rfq": rfq, "round": current_negotiation_round(rfq.id)})
    comparison_lines = list(
        database.session.execute(
            database.select(PurchaseRequestComparisonLine)
            .where(PurchaseRequestComparisonLine.comparison_id == request_comparison.id)
            .order_by(PurchaseRequestComparisonLine.purchase_request_item_id, PurchaseRequestComparisonLine.id)
        )
        .scalars()
        .all()
    )
    request_has_lines = (
        database.session.execute(
            database.select(PurchaseRequestItem.id)
            .where(PurchaseRequestItem.purchase_request_id == purchase_request.id)
            .limit(1)
        ).first()
        is not None
    )
    recommendations_error = None
    try:
        recommendations = comparison_recommendations(request_comparison)
    except ValueError as exc:
        recommendations = []
        recommendations_error = str(exc)
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    functional_currency = company_functional_currency(purchase_request.company) if purchase_request else None
    return render_template(
        "compras/comparativo_solicitud.html",
        comparison=request_comparison,
        purchase_request=purchase_request,
        offers=offers,
        recommendations=recommendations,
        comparison_lines=comparison_lines,
        negotiation_rfqs=negotiation_rfqs,
        request_has_lines=request_has_lines,
        recommendations_error=recommendations_error,
        functional_currency=functional_currency,
        **_purchase_action_permissions(),
        is_purchase_sourcing_authorizer=is_purchase_sourcing_authorizer(current_user.id),
        titulo=_titulo_comparativo() + " - " + (request_comparison.document_no or request_comparison.id or ""),
    )


@compras.route("/request-for-quotation/comparison/<comparison_id>")
@modulo_activo("purchases")
@login_required
def compras_comparativo_ordenes(comparison_id: str):
    """Display a persisted purchase-request comparison."""
    comparison = database.session.get(PurchaseRequestComparison, comparison_id)
    if comparison is None:
        abort(404)
    return _render_request_comparison_view(comparison)


@compras.route("/request-for-quotation/<rfq_id>/offers")
@modulo_activo("purchases")
@login_required
def compras_comparativo_ofertas(rfq_id: str):
    """Comparativo de ofertas para una solicitud de cotización específica."""
    registro = database.session.get(PurchaseQuotation, rfq_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    offers = submitted_supplier_quotations(rfq_id)
    rfq_items = (
        database.session.execute(database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=rfq_id))
        .scalars()
        .all()
    )
    offer_lines = {
        offer.id: {item.id: offer_line_for_item(offer.id, item, rfq_items) for item in rfq_items} for offer in offers
    }
    base_rates = _rfq_offer_base_rates(registro, offers, rfq_items, offer_lines)
    coverage = _rfq_offer_coverage(rfq_items, offer_lines)
    award = (
        database.session.execute(
            database.select(PurchaseQuotationAward)
            .filter_by(purchase_quotation_id=rfq_id)
            .order_by(PurchaseQuotationAward.created.desc())
        )
        .scalars()
        .first()
    )
    award_lines = _purchase_award_lines(award, registro)
    titulo = _titulo_comparativo() + " - " + (registro.document_no or rfq_id)
    return render_template(
        "compras/comparativo_ofertas.html",
        registro=registro,
        offers=offers,
        rfq_items=rfq_items,
        offer_lines=offer_lines,
        base_rates=base_rates,
        coverage=coverage,
        sourcing_config=get_purchase_sourcing_config(),
        is_purchase_manager=is_purchase_manager(current_user.id),
        is_purchase_sourcing_authorizer=is_purchase_sourcing_authorizer(current_user.id),
        award=award,
        award_lines=award_lines,
        negotiation_round=current_negotiation_round(rfq_id),
        **_purchase_action_permissions(),
        titulo=titulo,
    )


def _rfq_offer_base_rates(
    registro: PurchaseQuotation,
    offers: list[SupplierQuotation],
    rfq_items: list[PurchaseQuotationItem],
    offer_lines: dict[str, dict[str, SupplierQuotationItem | None]],
) -> dict[str, dict[str, Decimal | None]]:
    """Calcula la tarifa comparable en moneda base para el comparativo."""
    base_rates: dict[str, dict[str, Decimal | None]] = {}
    for offer in offers:
        base_rates[offer.id] = {}
        for item in rfq_items:
            line = offer_lines[offer.id][item.id]
            if line is None:
                base_rates[offer.id][item.id] = None
                continue
            try:
                base_rates[offer.id][item.id] = comparison_line_base_unit_rate(
                    offer, line, registro.company or "", registro.posting_date
                )
            except ValueError:
                base_rates[offer.id][item.id] = line.rate or Decimal("0")
    return base_rates


def _rfq_offer_coverage(
    rfq_items: list[PurchaseQuotationItem],
    offer_lines: dict[str, dict[str, SupplierQuotationItem | None]],
) -> dict[str, dict[str, bool]]:
    """Indica si cada oferta cubre la cantidad solicitada en UOM base."""
    coverage: dict[str, dict[str, bool]] = {}
    for offer_id, lines_by_item in offer_lines.items():
        coverage[offer_id] = {}
        for item in rfq_items:
            line = lines_by_item.get(item.id)
            required = item.qty_in_base_uom if item.qty_in_base_uom is not None else item.qty
            offered = line.qty_in_base_uom if line is not None and line.qty_in_base_uom is not None else None
            if line is not None and offered is None:
                offered = line.qty
            coverage[offer_id][item.id] = line is not None and Decimal(str(offered or 0)) >= Decimal(str(required or 0))
    return coverage


def _purchase_award_lines(
    award: PurchaseQuotationAward | None, registro: PurchaseQuotation
) -> list[tuple[PurchaseQuotationAwardItem, SupplierQuotation | None, str | None]]:
    """Load awarded lines with supplier names only from this RFQ and company."""
    if award is None:
        return []

    statement = (
        database.select(PurchaseQuotationAwardItem, SupplierQuotation, Party.name)
        .outerjoin(
            SupplierQuotation,
            and_(
                SupplierQuotation.id == PurchaseQuotationAwardItem.supplier_quotation_id,
                SupplierQuotation.company == registro.company,
                SupplierQuotation.purchase_quotation_id == registro.id,
            ),
        )
        .outerjoin(Party, Party.id == SupplierQuotation.supplier_id)
        .where(PurchaseQuotationAwardItem.award_id == award.id)
    )
    return [tuple(row) for row in database.session.execute(statement).all()]


@compras.route("/request-for-quotation/<rfq_id>/negotiation-round", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_comparativo_abrir_ronda(rfq_id: str):
    """Open the next supplier negotiation round for an RFQ."""
    registro = database.session.get(PurchaseQuotation, rfq_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "crear")
    try:
        open_negotiation_round(rfq_id, current_user.id)
        database.session.commit()
        flash(_("Nueva ronda de negociación abierta."), "success")
    except (PurchaseSourcingError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))


@compras.route("/request-for-quotation/<rfq_id>/award", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_comparativo_ofertas_adjudicar(rfq_id: str):
    """Adjudica líneas del comparativo y registra excepciones autorizadas."""
    registro = database.session.get(PurchaseQuotation, rfq_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "autorizar")
    selections = {
        key.removeprefix("award_item_"): value
        for key, value in request.form.items()
        if key.startswith("award_item_") and value
    }
    reason = request.form.get("authorization_reason") or None
    try:
        create_purchase_quotation_award(registro, selections, current_user.id, reason)
        database.session.commit()
        flash(_("Comparativo confirmado y finalizado correctamente."), "success")
        return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))
    except (PurchaseSourcingError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))


@compras.route("/request-for-quotation/<rfq_id>/close", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_comparativo_ofertas_cerrar(rfq_id: str):
    """Close an RFQ comparison manually with an authorization reason."""
    registro = database.session.get(PurchaseQuotation, rfq_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "autorizar")
    reason = request.form.get("authorization_reason") or None
    try:
        close_purchase_quotation_comparison(registro, current_user.id, reason)
        database.session.commit()
        flash(_("Comparativo cerrado manualmente con justificación."), "success")
    except (PurchaseSourcingError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))


@compras.route("/request-for-quotation/<rfq_id>/place-purchase-orders", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_comparativo_colocar_ordenes(rfq_id: str):
    """Place all purchase orders from a finalized quotation award."""
    registro = database.session.get(PurchaseQuotation, rfq_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "crear")
    award = (
        database.session.execute(
            database.select(PurchaseQuotationAward)
            .filter_by(purchase_quotation_id=rfq_id)
            .order_by(PurchaseQuotationAward.created.desc())
        )
        .scalars()
        .first()
    )
    if not award or award.status != "finalized":
        flash_error(PurchaseSourcingError(_("El comparativo debe estar finalizado antes de colocar las órdenes.")))
        return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))
    try:
        orders = _create_purchase_orders_from_award(award)
        database.session.commit()
        flash(_("Se colocaron {} Órdenes de Compra correctamente.").format(len(orders)), "success")
    except (PurchaseSourcingError, SQLAlchemyError, DocumentFlowError, IdentifierConfigurationError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPARATIVO_OFERTAS_ENDPOINT, rfq_id=rfq_id))


@compras.route("/purchase-receipt/list")
@modulo_activo(("purchases", "inventory"))
@login_required
def compras_recepcion_lista():
    """Listado de recepciones de compra."""
    consulta = _paginate_list(
        PurchaseReceipt,
        (PurchaseReceipt.document_no, PurchaseReceipt.supplier_name, PurchaseReceipt.remarks),
        access_modules=("purchases", "inventory"),
    )
    titulo = _("Listado de Recepciones de Compra") + " - " + APPNAME
    return render_template(
        "compras/recepcion_lista.html",
        consulta=consulta,
        titulo=titulo,
        can_manage_receipts=_can_manage_purchase_receipts(),
    )


@compras.route("/purchase-invoice/return/list")
@modulo_activo(("purchases", "inventory"))
@login_required
def compras_factura_compra_devolucion_lista():
    """Lista las devoluciones físicas sin tratarlas como facturas AP."""
    consulta = _paginate_list(
        PurchaseReceipt,
        (PurchaseReceipt.document_no, PurchaseReceipt.supplier_name, PurchaseReceipt.remarks),
        database.select(PurchaseReceipt).filter(PurchaseReceipt.is_return.is_(True)),
        access_modules=("purchases", "inventory"),
    )
    titulo = _("Listado de Devoluciones de Compra") + " - " + APPNAME
    return render_template(
        "compras/recepcion_lista.html",
        consulta=consulta,
        titulo=titulo,
        can_manage_receipts=_can_manage_purchase_receipts(),
    )


@compras.route("/purchase-invoice/list")
@modulo_activo("purchases")
@login_required
def compras_factura_compra_lista():
    """Listado de facturas de compra."""
    consulta = _paginate_list(
        PurchaseInvoice,
        (
            PurchaseInvoice.document_no,
            PurchaseInvoice.supplier_name,
            PurchaseInvoice.supplier_invoice_no,
            PurchaseInvoice.remarks,
        ),
        database.select(PurchaseInvoice).filter_by(document_type=PURCHASE_INVOICE),
    )
    titulo = _("Listado de Facturas de Compra") + " - " + APPNAME
    return render_template("compras/factura_compra_lista.html", consulta=consulta, titulo=titulo)


@compras.route("/purchase-invoice/debit-note/list")
@modulo_activo("purchases")
@login_required
def compras_factura_compra_nota_debito_lista():
    """Listado de notas de débito de compra."""
    consulta = _paginate_list(
        PurchaseInvoice,
        (
            PurchaseInvoice.document_no,
            PurchaseInvoice.supplier_name,
            PurchaseInvoice.supplier_invoice_no,
            PurchaseInvoice.remarks,
        ),
        database.select(PurchaseInvoice).filter_by(document_type=PURCHASE_DEBIT_NOTE),
    )
    titulo = _("Listado de Notas de Débito de Compra") + " - " + APPNAME
    return render_template(
        COMPRAS_FACTURA_COMPRA_DEVOLUCION_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Débito de Compra"),
        new_button_label=_("Nueva Nota de Débito"),
        page_caption=_("Listado de notas de débito de compra."),
        new_document_type=PURCHASE_DEBIT_NOTE,
        document_type=PURCHASE_DEBIT_NOTE,
        new_button_url=url_for("compras.compras_factura_compra_nota_debito_monetaria_nueva"),
    )


@compras.route("/purchase-invoice/credit-note/list")
@modulo_activo("purchases")
@login_required
def compras_factura_compra_nota_credito_lista():
    """Listado de notas de crédito de compra."""
    consulta = _paginate_list(
        PurchaseInvoice,
        (
            PurchaseInvoice.document_no,
            PurchaseInvoice.supplier_name,
            PurchaseInvoice.supplier_invoice_no,
            PurchaseInvoice.remarks,
        ),
        database.select(PurchaseInvoice).filter_by(document_type=PURCHASE_CREDIT_NOTE),
    )
    titulo = _("Listado de Notas de Crédito de Compra") + " - " + APPNAME
    return render_template(
        COMPRAS_FACTURA_COMPRA_DEVOLUCION_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Crédito de Compra"),
        new_button_label=_("Nueva Nota de Crédito"),
        page_caption=_("Listado de notas de crédito de compra."),
        new_document_type=PURCHASE_CREDIT_NOTE,
        document_type=PURCHASE_CREDIT_NOTE,
        new_button_url=url_for("compras.compras_factura_compra_nota_credito_monetaria_nueva"),
    )


@compras.route("/purchase-invoice/debit-note/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_factura_compra_nota_debito_nueva():
    """Alias explicito para crear nota de débito de compra."""
    params = request.args.to_dict()
    params["document_type"] = PURCHASE_DEBIT_NOTE
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA_NUEVO, **params))


@compras.route("/purchase-invoice/credit-note/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_factura_compra_nota_credito_nueva():
    """Alias explicito para crear nota de crédito de compra."""
    params = request.args.to_dict()
    params["document_type"] = PURCHASE_CREDIT_NOTE
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA_NUEVO, **params))


def _compras_nota_monetaria_form(document_type: str):
    """Renderiza o procesa el formulario de una nota monetaria de compra."""
    from cacao_accounting.company_context import get_active_company
    from cacao_accounting.document_flow.service import DocumentFlowError
    from cacao_accounting.monetary_notes import (
        DOCUMENT_TYPE_LABELS,
        create_monetary_note,
        prepare_form_context,
    )
    from cacao_accounting.compras.services import _require_purchase_document_access

    company_codes = _authorized_companies(("purchases",))
    if not company_codes:
        preferred = get_active_company(request.values.get("company"))
        if preferred:
            company_codes = {preferred}
    from_invoice_id = request.values.get("from_invoice") or None
    if from_invoice_id:
        source_invoice = database.session.get(PurchaseInvoice, str(from_invoice_id))
        if source_invoice is not None:
            _require_purchase_document_access(source_invoice, "consultar")
            company_codes = company_codes or {str(source_invoice.company)}

    values: Any
    if request.method == "POST" and str(request.form.get("action") or "") == "load":
        # Recarga de facturas: re-render con los valores enviados sin crear la nota.
        values = request.form
    elif request.method == "POST":
        company = str(request.form.get("company") or "").strip()
        try:
            exige_acceso_compania("purchases", company, "crear")
            note = create_monetary_note(document_type, request.form, str(current_user.id))
            database.session.commit()
            flash(_("Nota monetaria creada correctamente."), "success")
            return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=note.id))
        except (ValueError, DocumentFlowError) as exc:
            database.session.rollback()
            flash_error(exc)
        values = request.form
    else:
        values = request.values

    context = prepare_form_context(
        document_type=document_type,
        company_codes=company_codes,
        party_type="supplier",
        values=values,
        from_invoice_id=from_invoice_id,
        user_id=str(current_user.id),
    )
    return render_template(
        "monetary_note_form.html",
        titulo=_(DOCUMENT_TYPE_LABELS.get(document_type, document_type)) + " - " + APPNAME,
        cancel_url=url_for("compras.compras_factura_compra_lista"),
        **context,
    )


@compras.route("/purchase-invoice/monetary-credit-note/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_factura_compra_nota_credito_monetaria_nueva():
    """Crea una nota de crédito monetaria de compra."""
    return _compras_nota_monetaria_form(PURCHASE_CREDIT_NOTE)


@compras.route("/purchase-invoice/monetary-debit-note/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_factura_compra_nota_debito_monetaria_nueva():
    """Crea una nota de débito monetaria de compra."""
    return _compras_nota_monetaria_form(PURCHASE_DEBIT_NOTE)


@compras.route("/supplier/list")
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "consultar")
def compras_proveedor_lista():
    """Listado de proveedores."""
    from cacao_accounting.party_management import filtrar_parties_por_companias

    authorized = _authorized_companies(("purchases",))
    requested_company = request.args.get("company")
    if requested_company:
        # #1828: mismo contrato que las listas documentales: el parámetro debe
        # estar autorizado y acota el resultado, en vez de ignorarse.
        exige_acceso_compania("purchases", requested_company, "consultar")
        authorized = {requested_company}
    consulta = _paginate_list(
        Party,
        (Party.code, Party.name, Party.comercial_name, Party.tax_id),
        filtrar_parties_por_companias(
            database.select(Party).filter(Party.is_supplier.is_(True)),
            authorized,
            include_inactive=True,
        ),
        include_status=False,
    )
    membership_rows = database.session.execute(
        database.select(CompanyParty.party_id, CompanyParty.is_active).where(CompanyParty.company.in_(authorized))
    ).all()
    active_party_ids = {party_id for party_id, active in membership_rows if active}
    inactive_party_ids = {party_id for party_id, _active in membership_rows} - active_party_ids
    titulo = _("Listado de Proveedores") + " - " + APPNAME
    return render_template(
        "compras/proveedor_lista.html", consulta=consulta, titulo=titulo, inactive_party_ids=inactive_party_ids
    )


@compras.route("/purchase-reconciliation")
@modulo_activo("purchases")
@login_required
def compras_purchase_reconciliation():
    """Report pending purchase reconciliation lines."""
    company = resolve_required_company(request.args.get("company"), "purchases")
    exige_acceso_compania("purchases", company, "consultar")
    rows = get_purchase_reconciliation_pending(company=company)
    order_status_report = get_purchase_order_status_report(company=company)
    unlinked_invoices = get_unlinked_purchase_invoices(company=company)
    unlinked_receipts = get_unlinked_purchase_receipts_summary(company=company)
    titulo = _("Conciliación de Compras") + " - " + APPNAME
    return render_template(
        "compras/purchase_reconciliation.html",
        rows=rows,
        order_status_report=order_status_report,
        unlinked_invoices=unlinked_invoices,
        unlinked_receipts=unlinked_receipts,
        company=company,
        titulo=titulo,
    )


@compras.route("/purchase-reconciliation/panel")
@modulo_activo("purchases")
@login_required
def compras_reconciliation_panel():
    """Panel de conciliacion de compras agrupado por orden de compra."""
    company = resolve_required_company(request.args.get("company"), "purchases")
    exige_acceso_compania("purchases", company, "consultar")
    groups = get_purchase_reconciliation_panel_groups(company=company)
    titulo = _("Panel de Conciliación de Compras") + " - " + APPNAME
    return render_template(
        "compras/purchase_reconciliation_panel.html",
        groups=groups,
        company=company,
        titulo=titulo,
    )


@compras.route("/supplier/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_proveedor_nuevo():
    """Formulario para crear un nuevo proveedor."""
    from cacao_accounting.compras.forms import FormularioProveedor
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioProveedor()
    titulo = _("Nuevo Proveedor") + " - " + APPNAME
    allowed_companies = set(companias_autorizadas_por_accion("purchases", "crear"))
    company_choices = [
        choice for choice in obtener_lista_entidades_por_id_razonsocial() if str(choice[0]) in allowed_companies
    ]
    requested_company = request.values.get("company")
    if requested_company and requested_company not in allowed_companies:
        abort(403)
    selected_company = requested_company or (company_choices[0][0] if company_choices else None)
    if selected_company is None:
        abort(403)
    company_settings_rows = party_company_settings_rows(None, selected_company, role="supplier")
    if request.method == "POST":
        if any(company not in allowed_companies for company in request.form.getlist("company") if company):
            abort(403)
        try:
            create_supplier(request.form, selected_company=selected_company)
            database.session.commit()
            invalidate_cache("smart-select-master-data")
            return redirect("/buying/supplier/list")
        except PermissionError:
            database.session.rollback()
            abort(403)
        except ValueError as exc:
            database.session.rollback()
            company_settings_rows = draft_party_company_settings_rows("supplier", request.form)
            flash_error(exc)
            return render_template(
                COMPRAS_PROVEEDOR_NUEVO_TEMPLATE,
                form=formulario,
                titulo=titulo,
                company_choices=company_choices,
                selected_company=selected_company,
                company_settings_rows=company_settings_rows,
                company_scope_module="purchases",
                company_scope_action="crear",
                group_label=party_group_label(request.form.get("party_group_id") or None),
            )
    return render_template(
        COMPRAS_PROVEEDOR_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        company_scope_module="purchases",
        company_scope_action="crear",
        group_label=party_group_label(request.form.get("party_group_id") or None),
    )


@compras.route("/supplier/<supplier_id>")
@modulo_activo("purchases")
@login_required
def compras_proveedor(supplier_id):
    """Detalle de proveedor."""
    from cacao_accounting.party_management import tercero_tiene_vinculo_autorizado

    registro = database.session.execute(database.select(Party).filter_by(id=supplier_id, is_supplier=True)).first()
    if not registro:
        abort(404)
    # #1525: el detalle solo se muestra si el usuario consulta compras en una
    # de las compañías vinculadas al tercero.
    authorized_companies = _authorized_companies(("purchases",))
    if not tercero_tiene_vinculo_autorizado(registro[0].id, authorized_companies, include_inactive=True):
        abort(403)
    titulo = registro[0].name + " - " + APPNAME
    detail = build_party_detail_context(registro[0], authorized_companies)
    return render_template(
        "compras/proveedor.html",
        registro=registro[0],
        detail=detail,
        company_settings_rows=party_company_settings_rows(
            registro[0].id, None, role="supplier", authorized_companies=authorized_companies
        ),
        company_settings_form_action=url_for("compras.compras_proveedor_configuracion_compania", supplier_id=registro[0].id),
        company_scope_module="purchases",
        company_scope_action="editar",
        titulo=titulo,
    )


@compras.route("/supplier/<supplier_id>/company-settings", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_configuracion_compania(supplier_id: str):
    """Crea o actualiza la configuracion por compania de un proveedor."""
    _party_or_404(supplier_id)
    # #1280: presentes y omitidas exigen edición por compañía antes de mutar.
    from cacao_accounting.party_management import exigir_companias_tercero

    exigir_companias_tercero(supplier_id, "purchases", request.form.getlist("company"))
    from cacao_accounting.party_master_service import save_party_company_settings

    try:
        save_party_company_settings(supplier_id, "supplier", request.form)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Configuración por compañía del proveedor guardada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id) + "#party-company-settings")


@compras.route("/supplier/<supplier_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "editar")
def compras_proveedor_editar(supplier_id: str):
    """Formulario para editar un proveedor."""
    from cacao_accounting.compras.forms import FormularioProveedor
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    proveedor = database.session.execute(
        database.select(Party).filter_by(id=supplier_id, is_supplier=True)
    ).scalar_one_or_none()
    if not proveedor:
        abort(404)
    requiere_edicion_tercero(proveedor.id, "purchases")
    formulario = FormularioProveedor(obj=proveedor)
    titulo = _("Editar Proveedor") + " - " + APPNAME
    allowed_companies = set(companias_autorizadas_por_accion("purchases", "editar"))
    company_choices = [
        choice for choice in obtener_lista_entidades_por_id_razonsocial() if str(choice[0]) in allowed_companies
    ]
    requested_company = request.values.get("company")
    if requested_company and requested_company not in allowed_companies:
        abort(403)
    selected_company = requested_company or (company_choices[0][0] if company_choices else None)
    if selected_company is None:
        abort(403)
    company_settings_rows = party_company_settings_rows(
        proveedor.id, selected_company, role="supplier", authorized_companies=allowed_companies
    )
    if request.method == "POST":
        exigir_companias_tercero(proveedor.id, "purchases", request.form.getlist("company"))
        try:
            update_supplier(proveedor, request.form)
            database.session.commit()
            invalidate_cache("smart-select-master-data")
            flash(_("Proveedor actualizado correctamente."), "success")
            return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=proveedor.id))
        except PermissionError:
            database.session.rollback()
            abort(403)
        except ValueError as exc:
            database.session.rollback()
            company_settings_rows = draft_party_company_settings_rows("supplier", request.form)
            flash_error(exc)
            return render_template(
                COMPRAS_PROVEEDOR_NUEVO_TEMPLATE,
                form=formulario,
                titulo=titulo,
                edit=True,
                registro=proveedor,
                company_choices=company_choices,
                selected_company=selected_company,
                company_settings_rows=company_settings_rows,
                company_scope_module="purchases",
                company_scope_action="editar",
                group_label=party_group_label(proveedor.party_group_id),
            )
    from cacao_accounting.database import PaymentTerms

    payment_terms = (
        database.session.execute(
            database.select(PaymentTerms).where(PaymentTerms.is_active.is_(True)).order_by(PaymentTerms.name)
        )
        .scalars()
        .all()
    )
    return render_template(
        COMPRAS_PROVEEDOR_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        edit=True,
        registro=proveedor,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        payment_terms=payment_terms,
        company_scope_module="purchases",
        company_scope_action="editar",
        group_label=party_group_label(proveedor.party_group_id),
    )


@compras.route("/supplier/<supplier_id>/contacts", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_contacto_crear(supplier_id: str):
    """Crea un contacto para un proveedor."""
    _party_or_404(supplier_id)
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import save_party_contact

    try:
        save_party_contact(supplier_id, "purchases", request.form)
        database.session.commit()
        flash(_("Contacto agregado correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/contacts/<link_id>/edit", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_contacto_editar(supplier_id: str, link_id: str):
    """Edita un contacto de proveedor."""
    _party_or_404(supplier_id)
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import save_party_contact

    try:
        save_party_contact(supplier_id, "purchases", request.form, link_id=link_id)
        database.session.commit()
        flash(_("Contacto actualizado correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/contacts/<link_id>/deactivate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_contacto_desactivar(supplier_id: str, link_id: str):
    """Desactiva un contacto de proveedor."""
    _party_or_404(supplier_id)
    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import deactivate_party_contact_authorized

    try:
        deactivate_party_contact_authorized(supplier_id, link_id, "purchases")
        database.session.commit()
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError:
        database.session.rollback()
        abort(404)
    flash(_("Contacto desactivado correctamente."), "success")
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/addresses", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_direccion_crear(supplier_id: str):
    """Crea una direccion para un proveedor."""
    _party_or_404(supplier_id)
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import save_party_address

    try:
        save_party_address(supplier_id, "purchases", request.form)
        database.session.commit()
        flash(_("Dirección agregada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/addresses/<link_id>/edit", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_direccion_editar(supplier_id: str, link_id: str):
    """Edita una direccion de proveedor."""
    _party_or_404(supplier_id)
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import save_party_address

    try:
        save_party_address(supplier_id, "purchases", request.form, link_id=link_id)
        database.session.commit()
        flash(_("Dirección actualizada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/addresses/<link_id>/deactivate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_proveedor_direccion_desactivar(supplier_id: str, link_id: str):
    """Desactiva una direccion de proveedor."""
    _party_or_404(supplier_id)
    requiere_edicion_tercero(supplier_id, "purchases")
    from cacao_accounting.party_master_service import deactivate_party_address_authorized

    try:
        deactivate_party_address_authorized(supplier_id, link_id, "purchases")
        database.session.commit()
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError:
        database.session.rollback()
        abort(404)
    flash(_("Dirección desactivada correctamente."), "success")
    return redirect(url_for(ROUTE_COMPRAS_PROVEEDOR, supplier_id=supplier_id))


@compras.route("/purchase-order/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_orden_compra_nuevo():
    """Formulario para crear una orden de compra."""
    from cacao_accounting.compras.forms import FormularioOrdenCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioOrdenCompra()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()

    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("purchase_order", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    from_request_id = request.args.get("from_request") or request.form.get("from_request")
    from_rfq_id = request.args.get("from_rfq") or request.form.get("from_rfq")
    from_supplier_quotation_id = request.args.get("from_supplier_quotation") or request.form.get("from_supplier_quotation")
    solicitud_origen = database.session.get(PurchaseRequest, from_request_id) if from_request_id else None
    rfq_origen = database.session.get(PurchaseQuotation, from_rfq_id) if from_rfq_id else None
    supplier_quotation_origen = (
        database.session.get(SupplierQuotation, from_supplier_quotation_id) if from_supplier_quotation_id else None
    )
    for origen in (solicitud_origen, rfq_origen, supplier_quotation_origen):
        if origen is not None:
            _require_purchase_document_access(origen, "consultar")
    titulo = _("Nueva Orden de Compra") + " - " + APPNAME
    if request.method == "POST":
        response = _create_purchase_order_from_request(request.form)
        if response is not None:
            return response
    initial_source_type = _purchase_order_source_type(from_request_id, from_rfq_id, from_supplier_quotation_id)

    source_origen = solicitud_origen or rfq_origen or supplier_quotation_origen
    transaction_config = _build_purchase_order_transaction_config(
        items_disponibles, uoms_disponibles, source_origen, initial_source_type
    )
    return render_template(
        "compras/orden_compra_nuevo.html",
        form=formulario,
        titulo=titulo,
        from_request_id=from_request_id,
        from_rfq_id=from_rfq_id,
        from_supplier_quotation_id=from_supplier_quotation_id,
        solicitud_origen=solicitud_origen,
        rfq_origen=rfq_origen,
        supplier_quotation_origen=supplier_quotation_origen,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        sourcing_config=get_purchase_sourcing_config(),
        is_purchase_manager=is_purchase_manager(current_user.id),
    )


@compras.route("/purchase-order/<order_id>/landed-cost-estimate/<int:index>/discard", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "editar")
def compras_orden_compra_discard_estimate(order_id: str, index: int):
    """Descarta un estimado informativo conservando su importe original."""
    from cacao_accounting.compras.services import discard_landed_cost_estimate

    registro = database.session.get(PurchaseOrder, order_id)
    if registro is None:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    try:
        discard_landed_cost_estimate(registro, index, request.form.get("reason") or "")
        database.session.commit()
        flash(_("Estimado descartado correctamente."), "success")
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for("compras.compras_orden_compra", order_id=registro.id))


@compras.route("/purchase-order/<order_id>")
@modulo_activo(("purchases", "inventory"))
@login_required
def compras_orden_compra(order_id):
    """Detalle de orden de compra."""
    from cacao_accounting.compras.services import parse_landed_cost_estimates

    registro = database.session.get(PurchaseOrder, order_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=order_id)).all()
    titulo = (registro.document_no or order_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("purchase_order", registro.id)
    return render_template(
        "compras/orden_compra.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=audit_timeline,
        landed_cost_estimates=parse_landed_cost_estimates(registro.landed_cost_estimates_json),
    )


@compras.route("/purchase-order/<order_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_orden_compra_editar(order_id: str):
    """Edita una orden de compra en borrador."""
    from cacao_accounting.compras.forms import FormularioOrdenCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(PurchaseOrder, order_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioOrdenCompra(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = _purchase_order_selected_company(registro.company)
    formulario.naming_series.choices = _series_choices("purchase_order", selected_company)
    items_disponibles, uoms_disponibles = _purchase_order_catalogs()

    if request.method == "POST":
        _require_requested_purchase_company_access(registro)
        response = _update_purchase_order_from_request(registro)
        if response is not None:
            return response

    transaction_config = _purchase_order_transaction_config(
        registro=registro,
        items=items_disponibles,
        uoms=uoms_disponibles,
    )
    return render_template(
        "compras/orden_compra_nuevo.html",
        form=formulario,
        titulo=_("Editar Orden de Compra") + " - " + APPNAME,
        edit=True,
        registro=registro,
        from_request_id=None,
        solicitud_origen=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        sourcing_config=get_purchase_sourcing_config(),
        is_purchase_manager=is_purchase_manager(current_user.id),
    )


def _copy_active_document_relations(
    source_id: str,
    target_id: str,
    target_type: str,
    target_company: str | None,
    item_ids: dict[str, str],
) -> None:
    """Copy active source relations to a duplicated purchase document draft."""
    relations = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(target_type=target_type, target_id=source_id, status="active")
            .order_by(DocumentRelation.created.asc(), DocumentRelation.id.asc())
        )
        .scalars()
        .all()
    )
    for relation in relations:
        target_item_id = item_ids.get(relation.target_item_id) if relation.target_item_id else None
        if relation.target_item_id and target_item_id is None:
            continue
        assert_relation_same_party(relation.source_type, relation.source_id, relation.target_type, target_id)
        database.session.add(
            DocumentRelation(
                source_type=relation.source_type,
                source_id=relation.source_id,
                source_item_id=relation.source_item_id,
                target_type=relation.target_type,
                target_id=target_id,
                target_item_id=target_item_id,
                company=relation.company or target_company,
                qty=relation.qty,
                qty_in_base_uom=relation.qty_in_base_uom,
                uom=relation.uom,
                rate=relation.rate,
                amount=relation.amount,
                relation_type=relation.relation_type,
                status="active",
                metadata_json=relation.metadata_json,
            )
        )


@compras.route("/purchase-order/<order_id>/duplicate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_orden_compra_duplicar(order_id: str):
    """Duplica una orden de compra como borrador nuevo."""
    origen = database.session.get(PurchaseOrder, order_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    duplicada = PurchaseOrder(
        supplier_id=origen.supplier_id,
        supplier_name=origen.supplier_name,
        company=origen.company,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        docstatus=0,
    )
    _copy_logistics(duplicada, origen)
    duplicada.landed_cost_estimates_json = _landed_cost_snapshot(source=origen)
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="purchase_order",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    total_qty = Decimal("0")
    item_ids: dict[str, str] = {}
    for item in database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=origen.id)).scalars():
        linea = PurchaseOrderItem(
            purchase_order_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            qty=item.qty,
            uom=item.uom,
            qty_in_base_uom=item.qty_in_base_uom,
            rate=item.rate,
            amount=item.amount,
            base_rate=item.base_rate,
            base_amount=item.base_amount,
            warehouse=item.warehouse,
        )
        database.session.add(linea)
        database.session.flush()
        item_ids[item.id] = linea.id
        total_qty += item.qty or Decimal("0")
        total += item.amount or Decimal("0")
    duplicada.total_qty = total_qty
    duplicada.total = total
    duplicada.net_total = total
    duplicada.grand_total = total
    duplicada.base_total = quantize_currency_amount(
        total * Decimal(str(duplicada.exchange_rate or 1)), duplicada.base_currency
    )
    _copy_active_document_relations(origen.id, duplicada.id, "purchase_order", duplicada.company, item_ids)
    log_create(duplicada)
    database.session.commit()
    flash(_("Orden de compra duplicada como nuevo borrador."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=duplicada.id))


@compras.route("/request-for-quotation/list")
@modulo_activo("purchases")
@login_required
def compras_solicitud_cotizacion_lista():
    """Listado de solicitudes de cotización."""
    consulta = _paginate_list(
        PurchaseQuotation,
        (PurchaseQuotation.document_no, PurchaseQuotation.supplier_name, PurchaseQuotation.remarks),
    )
    titulo = _("Listado de Solicitudes de Cotización") + " - " + APPNAME
    return render_template("compras/solicitud_cotizacion_lista.html", consulta=consulta, titulo=titulo)


@compras.route("/request-for-quotation/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_cotizacion_nueva():
    """Formulario para crear una solicitud de cotización."""
    from cacao_accounting.compras.forms import FormularioSolicitudCotizacion
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioSolicitudCotizacion()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = _purchase_quotation_selected_company(formulario.company.choices)
    formulario.naming_series.choices = _series_choices("purchase_quotation", selected_company)
    from_request_id = _purchase_quotation_origin_id()
    solicitud_origen = database.session.get(PurchaseRequest, from_request_id) if from_request_id else None
    if solicitud_origen is not None:
        _require_purchase_document_access(solicitud_origen, "consultar")
    source_currency = effective_currency(solicitud_origen) if solicitud_origen else None
    items_disponibles, uoms_disponibles = _purchase_quotation_catalogs()
    titulo = _("Nueva Solicitud de Cotización") + " - " + APPNAME
    transaction_config = _purchase_quotation_transaction_config(
        items=items_disponibles,
        uoms=uoms_disponibles,
        initial_source_type="purchase_request" if from_request_id else "",
        initial_header=(
            {
                "company": solicitud_origen.company or "",
                "currency": source_currency or "",
                "posting_date": str(date.today()),
            }
            if solicitud_origen
            else None
        ),
    )
    if request.method == "POST":
        response = _create_purchase_quotation_from_request()
        if response is not None:
            return response
    return render_template(
        "compras/solicitud_cotizacion_nuevo.html",
        form=formulario,
        titulo=titulo,
        from_request_id=from_request_id,
        solicitud_origen=solicitud_origen,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/request-for-quotation/<quotation_id>")
@modulo_activo("purchases")
@login_required
def compras_solicitud_cotizacion(quotation_id: str):
    """Detalle de solicitud de cotización."""
    registro = database.session.get(PurchaseQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(
        database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=quotation_id)
    ).all()
    offers = database.session.execute(database.select(SupplierQuotation).filter_by(purchase_quotation_id=quotation_id)).all()
    titulo = (registro.document_no or quotation_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("purchase_quotation", registro.id)
    return render_template(
        "compras/solicitud_cotizacion.html",
        registro=registro,
        items=items,
        offers=offers,
        titulo=titulo,
        audit_timeline=audit_timeline,
    )


@compras.route("/request-for-quotation/<quotation_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_cotizacion_editar(quotation_id: str):
    """Edita una solicitud de cotizacion en borrador."""
    from cacao_accounting.compras.forms import FormularioSolicitudCotizacion
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(PurchaseQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioSolicitudCotizacion(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("purchase_quotation", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]

    if request.method == "POST":
        _require_requested_purchase_company_access(registro)
        return _handle_purchase_quotation_edit_post(registro)

    lineas = database.session.execute(
        database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=registro.id)
    ).scalars()
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_QUOTATION,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "showPricing": False,
        "availableSourceTypes": [{"value": "purchase_request", "label": _(LABEL_SOLICITUD_COMPRA)}],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.supplier_id or "",
            "party_label": registro.supplier_name or "",
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                **get_target_line_source("purchase_quotation", item.id),
            }
            for item in lineas
        ],
    }
    return render_template(
        "compras/solicitud_cotizacion_nuevo.html",
        form=formulario,
        titulo=_("Editar Solicitud de Cotizacion") + " - " + APPNAME,
        edit=True,
        registro=registro,
        from_request_id=None,
        solicitud_origen=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/request-for-quotation/<quotation_id>/duplicate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_solicitud_cotizacion_duplicar(quotation_id: str):
    """Duplica una solicitud de cotizacion como borrador nuevo."""
    origen = database.session.get(PurchaseQuotation, quotation_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    duplicada = PurchaseQuotation(
        supplier_id=origen.supplier_id,
        supplier_name=origen.supplier_name,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        docstatus=0,
    )
    _copy_logistics(duplicada, origen)
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="purchase_quotation",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(
        database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=origen.id)
    ).scalars():
        linea = PurchaseQuotationItem(
            purchase_quotation_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            warehouse=item.warehouse,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_purchase_document_totals(duplicada, total)
    log_create(duplicada)
    database.session.commit()
    flash(_("Solicitud de cotizacion duplicada como nuevo borrador."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=duplicada.id))


@compras.route("/request-for-quotation/<quotation_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_solicitud_cotizacion_submit(quotation_id: str):
    """Aprueba una solicitud de cotizacion.

    ``require_party=False`` es intencional: una solicitud de cotización interna
    puede aprobarse sin proveedor asignado. El proveedor se asigna al
    convertir en orden de compra.
    """
    registro = database.session.get(PurchaseQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(PurchaseQuotationItem).filter_by(purchase_quotation_id=registro.id))
            .scalars()
            .all()
        )
        validate_submit_prerequisites(registro, items=items, require_party=False, require_rate_positive=False)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Solicitud de cotización"):
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))
    flash(_("Solicitud de cotizacion aprobada."), "success")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))


@compras.route("/request-for-quotation/<quotation_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_solicitud_cotizacion_cancel(quotation_id: str):
    """Cancela una solicitud de cotizacion."""
    registro = database.session.get(PurchaseQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    if has_active_source_relations("purchase_quotation", quotation_id):
        flash(_("No se puede cancelar la solicitud de cotización porque tiene órdenes de compra activas."), "danger")
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))
    registro.docstatus = 2
    log_cancel(registro)
    revert_relations_for_target("purchase_quotation", quotation_id)
    refresh_source_caches_for_target("purchase_quotation", quotation_id)
    database.session.commit()
    flash(_("Solicitud de cotizacion cancelada."), "warning")
    return redirect(url_for(ROUTE_COMPRAS_SOLICITUD_COTIZACION, quotation_id=quotation_id))


@compras.route("/purchase-order/<order_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_orden_compra_submit(order_id: str):
    """Aprueba una orden de compra."""
    registro = database.session.get(PurchaseOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    lock_document_flow_document("purchase_order", order_id)
    source_request_ids = purchase_order_source_request_ids(order_id)
    for source_request_id in source_request_ids:
        lock_document_flow_document("purchase_request", source_request_id)
    registro = database.session.execute(
        database.select(PurchaseOrder)
        .where(PurchaseOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if registro.docstatus != 0:
        abort(400)
    if source_request_ids and purchase_order_has_closed_source_request(order_id):
        flash(_("No se puede aprobar la orden de compra porque su Solicitud de Compra ya está cerrada."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    try:
        items = (
            database.session.execute(database.select(PurchaseOrderItem).filter_by(purchase_order_id=registro.id))
            .scalars()
            .all()
        )
        for item in items:
            item_obj = database.session.execute(database.select(Item).filter_by(code=item.item_code)).scalar_one_or_none()
            if not item_obj or not item_obj.is_active or not item_obj.is_purchase_item:
                raise ValueError(_("El item %(item)s no está habilitado para compra.") % {"item": item.item_code})
        _validated_purchase_supplier(registro.supplier_id, registro.company)
        validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
        _validate_purchase_order_source_capacity(registro.id)
        check_budget_control(
            company=registro.company,
            posting_date=registro.posting_date,
            supplier_id=registro.supplier_id,
            document_id=registro.id,
            document_type="purchase_order",
            items=items,
        )
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Orden de compra"):
            return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except (ValueError, BudgetError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    flash(_("Orden de compra aprobada."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))


@compras.route("/purchase-order/<order_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_orden_compra_cancel(order_id: str):
    """Cancela una orden de compra."""
    registro = database.session.get(PurchaseOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    lock_document_flow_document("purchase_order", order_id)
    source_request_ids = purchase_order_source_request_ids(order_id)
    for source_request_id in source_request_ids:
        lock_document_flow_document("purchase_request", source_request_id)
    registro = database.session.execute(
        database.select(PurchaseOrder)
        .where(PurchaseOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if registro.docstatus != 1:
        abort(400)
    if source_request_ids and purchase_order_has_closed_source_request(order_id):
        flash(_("No se puede cancelar la orden de compra porque su Solicitud de Compra ya está cerrada."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    if has_active_source_relations("purchase_order", order_id):
        flash(_("No se puede cancelar la orden de compra porque tiene recepciones o facturas activas."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    registro.docstatus = 2
    log_cancel(registro)
    revert_relations_for_target("purchase_order", order_id)
    refresh_source_caches_for_target("purchase_order", order_id)
    database.session.commit()
    flash(_("Orden de compra cancelada."), "warning")
    return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))


@compras.route("/purchase-order/<order_id>/close", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_orden_compra_close(order_id: str):
    """Cierra el remanente pendiente de una orden con recepciones o facturas."""
    registro = database.session.get(PurchaseOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    lock_document_flow_document("purchase_order", order_id)
    registro = database.session.execute(
        database.select(PurchaseOrder)
        .where(PurchaseOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    if not has_active_source_relations("purchase_order", order_id):
        flash(
            _("La Orden de Compra no tiene recepciones o facturas aprobadas para cerrar su remanente."),
            "danger",
        )
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    reason = _("Cierre del remanente de la Orden de Compra.")
    try:
        for target_type in ("purchase_receipt", "purchase_invoice"):
            close_document_balances(
                source_type="purchase_order",
                source_id=registro.id,
                target_type=target_type,
                reason=reason,
            )
        before = {"status": registro.status}
        registro.status = "closed"
        log_update(registro, before=before, after={"status": registro.status})
        database.session.commit()
    except (ValueError, DocumentFlowError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))
    flash(_("Remanente de la Orden de Compra cerrado correctamente."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_ORDEN_COMPRA, order_id=order_id))


def _resolve_receipt_selected_company(recepcion_origen, orden_origen, formulario) -> str | None:
    """Resolve the company selected for a new receipt form."""
    return (
        (recepcion_origen.company if recepcion_origen else None)
        or (orden_origen.company if orden_origen else None)
        or request.values.get("company")
        or (formulario.company.choices[0][0] if formulario.company.choices else None)
    )


def _initial_receipt_source_type(is_return: bool, purchase_order_id: str | None) -> str:
    """Return the default source document type for the receipt form."""
    if is_return:
        return "purchase_receipt"
    if purchase_order_id:
        return "purchase_order"
    return ""


def _receipt_available_source_types(is_return: bool) -> list[dict[str, str]]:
    """Return the source document types offered by the receipt form."""
    if is_return:
        return [{"value": "purchase_receipt", "label": _("Recepción original")}]
    return [{"value": "purchase_order", "label": _(LABEL_ORDEN_COMPRA)}]


def _receipt_return_line_source(receipt: PurchaseReceipt, item: PurchaseReceiptItem) -> dict[str, str]:
    """Rebuild the validated source-line metadata omitted from return relations."""
    if not receipt.reversal_of:
        return {}
    source = database.session.get(PurchaseReceipt, receipt.reversal_of)
    if not source or source.docstatus != 1 or source.is_return or source.company != receipt.company:
        return {}
    source_items = (
        database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(
                purchase_receipt_id=source.id,
                item_code=item.item_code,
                is_superseded=False,
            )
        )
        .scalars()
        .all()
    )
    matching_items = [line for line in source_items if line.rate == item.rate]
    source_item = (matching_items or source_items or [None])[0]
    if source_item is None:
        return {}
    return {
        "source_type": "purchase_receipt",
        "source_id": source.id,
        "source_item_id": source_item.id,
    }


def _receipt_edit_line_source(receipt: PurchaseReceipt, item: PurchaseReceiptItem) -> dict[str, str]:
    """Return source metadata for an editable receipt line."""
    if receipt.is_return:
        return _receipt_return_line_source(receipt, item)
    return get_target_line_source("purchase_receipt", item.id)


def _receipt_edit_initial_line(
    item: PurchaseReceiptItem,
    source: dict[str, str],
    hide_source_prices: bool,
) -> dict[str, str]:
    """Build an edit line while omitting confidential source amounts when needed."""
    line = {
        "receipt_item_id": item.id,
        "item_code": item.item_code,
        "item_name": item.item_name,
        "qty": str(item.qty),
        "uom": item.uom or "",
        "discount_percentage": str(item.discount_percentage or 0),
        "discount_amount": str(item.discount_amount or 0),
        "warehouse": item.warehouse or "",
        "batch_id": item.batch_id or "",
        "serial_no": item.serial_no or "",
        **source,
    }
    if not hide_source_prices:
        line["rate"] = str(item.rate or 0)
        line["amount"] = str(item.amount or 0)
    return line


def _receipt_catalogs(
    selected_company: str | None,
) -> tuple[list[dict[str, object]], list[dict[str, str]], list[dict[str, str]]]:
    """Load the item, UOM and warehouse catalogs for the receipt form."""
    from cacao_accounting.database import Warehouse
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    # INV-03: Filtrar almacenes por compañía usando WarehouseCompanyAccount
    bodegas_disponibles = [
        {"code": w[0].code, "name": w[0].name}
        for w in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]
    return items_disponibles, uoms_disponibles, bodegas_disponibles


def _receipt_initial_header(recepcion_origen, orden_origen, company_id: str | None) -> dict[str, str]:
    """Build the initial header from the authoritative hydration service."""
    from cacao_accounting.document_flow.hydration import prepare_derived_document

    source = recepcion_origen or orden_origen
    if source is None:
        return {"company": company_id or "", "posting_date": str(date.today())}
    source_type = "purchase_receipt" if recepcion_origen is not None else "purchase_order"
    purpose = "reuse" if recepcion_origen is not None else "receipt"
    proposal = prepare_derived_document(
        source_type,
        str(source.id),
        "purchase_receipt",
        purpose=purpose,
        company=company_id or getattr(source, "company", None),
        include_lines=False,
        allow_draft=True,
    )
    header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
    header["posting_date"] = str(date.today())
    from cacao_accounting.document_flow.repository import get_document_items

    warehouse = next(
        (
            getattr(item, "warehouse", None)
            for item in get_document_items(source_type, str(source.id))
            if getattr(item, "warehouse", None)
        ),
        None,
    )
    if warehouse:
        header["to_warehouse"] = warehouse
    return header


def _receipt_transaction_config(
    *,
    company_id: str | None,
    is_return: bool,
    from_order_id: str | None,
    show_pricing: bool,
    hide_pricing_for_source_types: list[str],
    items: list[dict[str, object]],
    uoms: list[dict[str, str]],
    bodegas: list[dict[str, str]],
    initial_header: dict[str, str],
) -> dict[str, object]:
    """Build the Alpine transaction config for the receipt form."""
    del company_id
    if is_return:
        initial_source_type = "purchase_receipt"
    elif from_order_id:
        initial_source_type = "purchase_order"
    else:
        initial_source_type = ""
    return {
        "formKey": FORMKEY_PURCHASE_RECEIPT,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items,
        "uoms": uoms,
        "warehouses": bodegas,
        "showPricing": show_pricing,
        "showPricingForManual": True,
        "hidePricingForSourceTypes": hide_pricing_for_source_types,
        "sourcePricingFromApi": True,
        "columns": [{"field": "discount_percentage", "label": _("Descuento %"), "visible": True}],
        "initialSourceType": initial_source_type,
        "availableSourceTypes": _receipt_available_source_types(is_return),
        "initialHeader": initial_header,
        "allowZeroQty": is_return or bool(from_order_id),
    }


def _resolve_receipt_origins(
    from_order_id: str | None,
    from_receipt_id: str | None,
) -> tuple[PurchaseOrder | None, PurchaseReceipt | None, str | None]:
    """Carga y valida las fuentes de una recepción o devolución."""
    orden_origen = database.session.get(PurchaseOrder, from_order_id) if from_order_id else None
    recepcion_origen = database.session.get(PurchaseReceipt, from_receipt_id) if from_receipt_id else None
    if (from_order_id and orden_origen is None) or (from_receipt_id and recepcion_origen is None):
        abort(404)
    for origen in (orden_origen, recepcion_origen):
        if origen is not None:
            _require_purchase_document_access(origen, "consultar")

    if from_order_id and from_receipt_id:
        if orden_origen is None or recepcion_origen is None:
            abort(404)
        if recepcion_origen.purchase_order_id != orden_origen.id:
            abort(400, description=_("La recepción de origen no pertenece a la orden indicada."))
        # La devolución usa una sola fuente: la recepción original. La orden
        # solo se valida como vínculo, no para precargar líneas (#2148).
        from_order_id = None
    return orden_origen, recepcion_origen, from_order_id


def _receipt_landed_cost_source(
    landed_cost_id: str | None,
    from_order_id: str | None,
) -> tuple[ImportLandedCost | None, str | None]:
    """Load an approved order-based landed-cost expediente for receipt entry."""
    if not landed_cost_id:
        return None, from_order_id
    landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
    if landed_cost is None:
        abort(404)
    _require_purchase_document_access(landed_cost, "consultar")
    if landed_cost.docstatus != 1 or not landed_cost.purchase_order_id:
        abort(409, description=_("Solo un expediente de una orden aprobada puede generar una recepción."))
    if from_order_id and from_order_id != landed_cost.purchase_order_id:
        abort(400, description=_("El expediente no pertenece a la orden de compra indicada."))
    return landed_cost, landed_cost.purchase_order_id


@compras.route("/purchase-receipt/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def compras_recepcion_nuevo():
    """Formulario para crear una recepción de compra."""
    from cacao_accounting.compras.forms import FormularioRecepcionCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioRecepcionCompra()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()

    from_order_id = request.args.get("from_order") or request.form.get("from_order")
    from_receipt_id = request.args.get("from_receipt") or request.form.get("from_receipt")
    from_landed_cost_id = request.args.get("from_landed_cost") or request.form.get("from_landed_cost")
    landed_cost_origen, from_order_id = _receipt_landed_cost_source(from_landed_cost_id, from_order_id)
    orden_origen, recepcion_origen, from_order_id = _resolve_receipt_origins(from_order_id, from_receipt_id)

    selected_company = _resolve_receipt_selected_company(recepcion_origen, orden_origen, formulario)
    if selected_company:
        exige_acceso_compania("inventory", selected_company, "crear")
    can_view_purchase_prices = _can_view_purchase_prices(selected_company)
    formulario.naming_series.choices = _series_choices("purchase_receipt", selected_company)
    items_disponibles, uoms_disponibles, bodegas_disponibles = _receipt_catalogs(selected_company)
    is_return = bool(recepcion_origen) or request.args.get("is_return") in {"1", "true", "True"}
    titulo = (_("Nueva Devolución de Recepción") if is_return else _("Nueva Recepción de Compra")) + " - " + APPNAME
    company_id = (
        (recepcion_origen.company if recepcion_origen else None)
        or (landed_cost_origen.company if landed_cost_origen else None)
        or (orden_origen.company if orden_origen else None)
        or request.args.get("company")
        or selected_company
    )
    transaction_config = _receipt_transaction_config(
        company_id=company_id,
        is_return=is_return,
        from_order_id=from_order_id,
        show_pricing=(not from_order_id and not is_return) or can_view_purchase_prices,
        hide_pricing_for_source_types=[] if can_view_purchase_prices else ["purchase_order", "purchase_receipt"],
        items=items_disponibles,
        uoms=uoms_disponibles,
        bodegas=bodegas_disponibles,
        initial_header=_receipt_initial_header(recepcion_origen, orden_origen, company_id),
    )
    if request.method == "POST":
        response = _create_purchase_receipt_from_form()
        if response is not None:
            return response
    return render_template(
        "compras/recepcion_nuevo.html",
        form=formulario,
        titulo=titulo,
        orden_origen=orden_origen,
        recepcion_origen=recepcion_origen,
        from_order_id=from_order_id,
        from_receipt_id=from_receipt_id,
        from_landed_cost_id=from_landed_cost_id,
        landed_cost_origen=landed_cost_origen,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        bodegas_disponibles=bodegas_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/purchase-receipt/<receipt_id>")
@modulo_activo(("purchases", "inventory"))
@login_required
def compras_recepcion(receipt_id):
    """Detalle de recepción de compra."""
    registro = database.session.get(PurchaseReceipt, receipt_id)
    if not registro:
        # El número documental no es único entre compañías; resolver dentro
        # del alcance autorizado evita 500 y fugas entre compañías.
        authorized = _authorized_companies(("purchases", "inventory"))
        query = database.select(PurchaseReceipt).filter_by(document_no=receipt_id)
        query = query.where(PurchaseReceipt.company.in_(authorized)) if authorized else query.where(database.false())
        candidatos = database.session.execute(query).scalars().all()
        if len(candidatos) > 1:
            abort(409)
        registro = candidatos[0] if candidatos else None
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(
        database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=registro.id, is_superseded=False)
    ).all()
    create_actions = get_create_actions("purchase_receipt", registro.id)
    create_actions_json = json.dumps(create_actions, ensure_ascii=False)
    titulo = (registro.document_no or registro.id) + " - " + APPNAME
    return render_template(
        "compras/recepcion.html",
        registro=registro,
        items=items,
        titulo=titulo,
        create_actions_json=create_actions_json,
        audit_timeline=format_document_timeline("purchase_receipt", registro.id),
    )


@compras.route("/purchase-receipt/<receipt_id>/edit", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
def compras_recepcion_editar(receipt_id: str):
    """Edita una recepcion de compra en borrador."""
    from cacao_accounting.compras.forms import FormularioRecepcionCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.database import Warehouse

    registro = database.session.get(PurchaseReceipt, receipt_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioRecepcionCompra(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    formulario.naming_series.choices = _series_choices("purchase_receipt", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    # INV-03: Filtrar almacenes por compañía usando WarehouseCompanyAccount
    bodegas_disponibles = [
        {"code": w[0].code, "name": w[0].name}
        for w in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]

    if request.method == "POST":
        _require_requested_purchase_company_access(registro)
        return _handle_purchase_receipt_edit_post(registro)

    lineas = list(
        database.session.execute(
            database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=registro.id, is_superseded=False)
        ).scalars()
    )
    can_view_purchase_prices = _can_view_purchase_prices(registro.company)
    line_sources = {item.id: _receipt_edit_line_source(registro, item) for item in lineas}
    has_purchase_order_source = bool(registro.purchase_order_id) or any(
        source.get("source_type") == "purchase_order" for source in line_sources.values()
    )
    hide_source_prices = not can_view_purchase_prices and bool(registro.is_return or has_purchase_order_source)
    is_return = bool(registro.is_return)
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_RECEIPT,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "showPricing": not hide_source_prices,
        "showPricingForManual": not hide_source_prices,
        "hidePricingForSourceTypes": [] if can_view_purchase_prices else ["purchase_order", "purchase_receipt"],
        "sourcePricingFromApi": True,
        "columns": [{"field": "discount_percentage", "label": _("Descuento %"), "visible": True}],
        "initialSourceType": _initial_receipt_source_type(is_return, registro.purchase_order_id),
        "availableSourceTypes": _receipt_available_source_types(is_return),
        "allowZeroQty": is_return,
        "initialHeader": {
            "company": registro.company or "",
            "posting_date": str(registro.posting_date or ""),
            "currency": registro.transaction_currency or company_functional_currency(selected_company) or "",
            "remarks": registro.remarks or "",
            "party": registro.supplier_id or "",
            "party_label": registro.supplier_name or "",
            "to_warehouse": next((item.warehouse for item in lineas if item.warehouse), ""),
        },
        "initialLines": [_receipt_edit_initial_line(item, line_sources[item.id], hide_source_prices) for item in lineas],
    }
    return render_template(
        "compras/recepcion_nuevo.html",
        form=formulario,
        titulo=_("Editar Recepción de Compra") + " - " + APPNAME,
        edit=True,
        registro=registro,
        orden_origen=None,
        from_order_id=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        bodegas_disponibles=bodegas_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/purchase-receipt/<receipt_id>/duplicate", methods=["POST"])
@modulo_activo("inventory")
@login_required
def compras_recepcion_duplicar(receipt_id: str):
    """Duplica una recepcion de compra como borrador nuevo."""
    origen = database.session.get(PurchaseReceipt, receipt_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    duplicada = PurchaseReceipt(
        supplier_id=origen.supplier_id,
        supplier_name=origen.supplier_name,
        company=origen.company,
        purchase_order_id=origen.purchase_order_id,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        is_return=origen.is_return,
        docstatus=0,
    )
    _copy_logistics(duplicada, origen)
    duplicada.landed_cost_estimates_json = _landed_cost_snapshot(source=origen)
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="purchase_receipt",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    item_ids: dict[str, str] = {}
    for item in database.session.execute(
        database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=origen.id, is_superseded=False)
    ).scalars():
        linea = PurchaseReceiptItem(
            purchase_receipt_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            qty=item.qty,
            uom=item.uom,
            qty_in_base_uom=item.qty_in_base_uom,
            rate=item.rate,
            amount=item.amount,
            discount_percentage=item.discount_percentage,
            discount_amount=item.discount_amount,
            base_amount=item.base_amount,
            warehouse=item.warehouse,
            batch_id=item.batch_id,
            serial_no=item.serial_no,
            valuation_rate=item.valuation_rate,
        )
        database.session.add(linea)
        database.session.flush()
        item_ids[item.id] = linea.id
        total += item.amount or Decimal("0")
    _set_purchase_receipt_totals(duplicada, total)
    _copy_active_document_relations(origen.id, duplicada.id, "purchase_receipt", duplicada.company, item_ids)
    log_create(duplicada)
    database.session.commit()
    flash(_("Recepción de compra duplicada como nuevo borrador."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=duplicada.id))


@compras.route("/purchase-receipt/<receipt_id>/submit", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "autorizar")
def compras_recepcion_submit(receipt_id: str):
    """Aprueba una recepción de compra."""
    registro = database.session.get(PurchaseReceipt, receipt_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(
                database.select(PurchaseReceiptItem).filter_by(purchase_receipt_id=registro.id, is_superseded=False)
            )
            .scalars()
            .all()
        )
        _lock_receipt_purchase_orders(receipt_id, registro.purchase_order_id, registro.is_return)
        validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
        from cacao_accounting.inventario.service import validate_batch_serial_draft

        validate_batch_serial_draft(items)
        if not registro.is_return:
            _validate_receipt_quantities_against_po(receipt_id)
        check_budget_control(
            company=registro.company,
            posting_date=registro.posting_date,
            supplier_id=registro.supplier_id,
            document_id=registro.id,
            document_type="purchase_receipt",
            items=items,
        )
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Recepción de compra"):
            return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))

        submit_document(registro)  # type: ignore[misc]
        log_submit(registro)
        database.session.commit()
        flash(_("Recepción de compra aprobada."), "success")
    except (ValueError, BudgetError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))


@compras.route("/purchase-receipt/<receipt_id>/cancel", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "anular")
def compras_recepcion_cancel(receipt_id: str):
    """Cancela una recepción de compra."""
    registro = database.session.get(PurchaseReceipt, receipt_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(str(CANCELLATION_REASON_REQUIRED_MSG), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))
    try:
        assert_purchase_receipt_cancellation_allowed(registro)
    except PostingError as exc:
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))
    if has_active_source_relations("purchase_receipt", receipt_id):
        flash(_("No se puede cancelar la recepción de compra porque tiene facturas de compra activas."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(
                registro,
                reason=reason,
                cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
            )
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))
    try:
        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )  # type: ignore[misc]
        revert_relations_for_target("purchase_receipt", receipt_id)
        refresh_source_caches_for_target("purchase_receipt", receipt_id)
        log_cancel(registro)
        database.session.commit()
        flash(_("Recepción de compra cancelada."), "warning")
    except PostingError as exc:  # type: ignore[misc]
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_COMPRAS_RECEPCION, receipt_id=receipt_id))


def _note_source_invoices(company: str | None, companies: list[str] | None = None) -> list[dict[str, str]]:
    """Facturas aprobadas que pueden originar una nota de crédito o débito (#1795)."""
    consulta = database.select(PurchaseInvoice).where(
        PurchaseInvoice.docstatus == 1,
        PurchaseInvoice.document_type == PURCHASE_INVOICE,
        PurchaseInvoice.is_return.is_(False),
    )
    if company:
        consulta = consulta.where(PurchaseInvoice.company == company)
    elif companies:
        consulta = consulta.where(PurchaseInvoice.company.in_(companies))
    else:
        return []
    facturas = (
        database.session.execute(consulta.order_by(PurchaseInvoice.posting_date.desc(), PurchaseInvoice.document_no).limit(50))
        .scalars()
        .all()
    )
    return [
        {
            "id": factura.id,
            "label": " — ".join(
                filter(
                    None,
                    [
                        factura.document_no or factura.id,
                        factura.supplier_name or "",
                        str(factura.posting_date or ""),
                    ],
                )
            ),
        }
        for factura in facturas
    ]


def _note_source_invoices_for_form(
    document_type: str,
    from_invoice_id: str | None,
    company_id: str | None,
    company_choices: list[tuple[str, str]],
) -> list[dict[str, str]]:
    """Candidatas para el selector de factura origen de una nota (#1795)."""
    if document_type not in {PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE} or from_invoice_id:
        return []
    authorized_companies = [code for code, _label in company_choices if code]
    if company_id and company_id not in authorized_companies:
        return []
    return _note_source_invoices(company_id or None, authorized_companies)


def _purchase_invoice_source_context(
    source,
    document_type: str,
    *,
    from_order_id: str | None,
    from_receipt_id: str | None,
    company_id: str | None,
) -> tuple[str, dict[str, object]]:
    """Hidrata la cabecera de factura o nota desde su documento fuente."""
    from cacao_accounting.document_flow.hydration import prepare_derived_document

    initial_source_type = "purchase_invoice"
    source_type = "purchase_invoice"
    purpose = "return" if document_type != "purchase_invoice" else "billing"
    if from_order_id:
        initial_source_type = "purchase_order"
        source_type = "purchase_order"
        purpose = "credit_note" if document_type != "purchase_invoice" else "billing"
    elif from_receipt_id:
        initial_source_type = "purchase_receipt"
        source_type = "purchase_receipt"
        purpose = "credit_note" if document_type != "purchase_invoice" else "billing"
    proposal = prepare_derived_document(
        source_type,
        str(source.id),
        document_type,
        purpose=purpose,
        company=company_id or getattr(source, "company", None),
        include_lines=False,
        allow_draft=True,
    )
    header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
    header["posting_date"] = str(date.today())
    return initial_source_type, header


@compras.route("/purchase-invoice/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_factura_compra_nuevo():
    """Formulario para crear una factura de compra."""
    from cacao_accounting.compras.forms import FormularioFacturaCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioFacturaCompra()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()

    source_ids = _purchase_invoice_source_ids()
    from_order_id = source_ids["from_order_id"]
    from_receipt_id = source_ids["from_receipt_id"]
    from_invoice_id = source_ids["from_invoice_id"]
    document_type = _purchase_invoice_document_type(
        source_ids, request.args.get("document_type") or request.form.get("document_type")
    )
    formulario.is_return.data = False
    orden_origen, recepcion_origen, factura_origen = _purchase_invoice_sources(source_ids)
    source = orden_origen or recepcion_origen or factura_origen
    selected_company = ensure_company(
        source,
        _purchase_invoice_selected_company(formulario.company.choices),
    )
    formulario.naming_series.choices = _series_choices("purchase_invoice", selected_company)
    document_title = DOCUMENT_TYPE_LABELS.get(document_type, FACTURA_DE_COMPRA)
    items_disponibles, uoms_disponibles = _purchase_invoice_catalogs()
    titulo = _("Nueva") + " " + _(document_title) + " - " + APPNAME
    company_id = selected_company
    transaction_config = _purchase_invoice_transaction_config(
        items=items_disponibles,
        uoms=uoms_disponibles,
        company_id=company_id,
        document_type=document_type,
    )
    note_source_invoices = _note_source_invoices_for_form(
        document_type, from_invoice_id, company_id, formulario.company.choices
    )
    if from_order_id or from_receipt_id or from_invoice_id:
        initial_source_type, header = _purchase_invoice_source_context(
            source,
            document_type,
            from_order_id=from_order_id,
            from_receipt_id=from_receipt_id,
            company_id=company_id,
        )
        transaction_config["initialSourceType"] = initial_source_type
        transaction_config["initialHeader"] = header
    if request.method == "POST":
        response = _create_purchase_invoice_from_request()
        if response is not None:
            return response
    return render_template(
        "compras/factura_compra_nuevo.html",
        form=formulario,
        titulo=titulo,
        orden_origen=orden_origen,
        recepcion_origen=recepcion_origen,
        factura_origen=factura_origen,
        from_order_id=from_order_id,
        from_receipt_id=from_receipt_id,
        from_invoice_id=from_invoice_id,
        document_type=document_type,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        note_source_invoices=note_source_invoices,
    )


@compras.route("/purchase-invoice/<invoice_id>")
@modulo_activo("purchases")
@login_required
def compras_factura_compra(invoice_id):
    """Detalle de factura de compra."""
    registro = database.session.get(PurchaseInvoice, invoice_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = database.session.execute(
        database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=invoice_id, is_superseded=False)
    ).all()
    order_source = database.session.get(PurchaseOrder, registro.purchase_order_id) if registro.purchase_order_id else None
    receipt_source = (
        database.session.get(PurchaseReceipt, registro.purchase_receipt_id) if registro.purchase_receipt_id else None
    )
    if order_source and order_source.company != registro.company:
        order_source = None
    if receipt_source and receipt_source.company != registro.company:
        receipt_source = None
    titulo = (registro.document_no or invoice_id) + " - " + APPNAME
    document_type_label = DOCUMENT_TYPE_LABELS.get(registro.document_type, FACTURA_DE_COMPRA)
    audit_timeline = format_document_timeline(registro.document_type or "purchase_invoice", registro.id)
    return render_template(
        "compras/factura_compra.html",
        registro=registro,
        items=items,
        titulo=titulo,
        document_type_label=document_type_label,
        audit_timeline=audit_timeline,
        order_source=order_source,
        receipt_source=receipt_source,
    )


def _purchase_invoice_edit_sources(registro: PurchaseInvoice) -> dict[str, Any]:
    """Resuelve la factura y los enlaces inmutables de una nota en edición."""
    document_type = registro.document_type or PURCHASE_INVOICE
    sources = {
        "document_type": document_type,
        "factura_origen": None,
        "orden_origen": None,
        "recepcion_origen": None,
        "from_order_id": None,
        "from_receipt_id": None,
        "from_invoice_id": None,
    }
    if document_type not in ("purchase_credit_note", "purchase_debit_note") or not registro.reversal_of:
        return sources
    factura_origen = database.session.get(PurchaseInvoice, registro.reversal_of)
    if factura_origen is None:
        return sources
    _require_purchase_document_access(factura_origen, "consultar")
    from_order_id = registro.purchase_order_id or factura_origen.purchase_order_id
    from_receipt_id = registro.purchase_receipt_id or factura_origen.purchase_receipt_id
    sources.update(
        factura_origen=factura_origen,
        orden_origen=database.session.get(PurchaseOrder, from_order_id) if from_order_id else None,
        recepcion_origen=database.session.get(PurchaseReceipt, from_receipt_id) if from_receipt_id else None,
        from_order_id=from_order_id,
        from_receipt_id=from_receipt_id,
        from_invoice_id=factura_origen.id,
    )
    return sources


def _configure_purchase_note_edit_header(
    transaction_config: dict[str, Any],
    registro: PurchaseInvoice,
    factura_origen: PurchaseInvoice | None,
) -> None:
    """Fija compañía y moneda de la nota según su factura origen."""
    if factura_origen is None:
        return
    source_currency = effective_currency(factura_origen) or registro.transaction_currency or ""
    transaction_config["initialSourceType"] = "purchase_invoice"
    transaction_config["flowLockedFields"] = ["company", "currency"]
    transaction_config["initialHeader"] = {
        "company": factura_origen.company or "",
        "posting_date": str(registro.posting_date or ""),
        "currency": source_currency,
        "transaction_currency": source_currency,
        "remarks": registro.remarks or "",
        "party": factura_origen.supplier_id or "",
        "party_label": factura_origen.supplier_name or "",
    }


@compras.route("/purchase-invoice/<invoice_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_factura_compra_editar(invoice_id: str):
    """Edita una factura de compra en borrador."""
    from cacao_accounting.compras.forms import FormularioFacturaCompra
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(PurchaseInvoice, invoice_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    if getattr(registro, "is_monetary_adjustment", False):
        abort(400, description=_("Las notas monetarias no se editan ni duplican con el formulario estándar."))
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioFacturaCompra(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    formulario.naming_series.choices = _series_choices("purchase_invoice", selected_company)
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items_disponibles = transaction_form_item_catalog()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]

    if request.method == "POST":
        _require_requested_purchase_company_access(registro)
        return _handle_purchase_invoice_edit_post(registro)

    lineas = database.session.execute(
        database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=registro.id, is_superseded=False)
    ).scalars()
    edit_sources = _purchase_invoice_edit_sources(registro)
    document_type = edit_sources["document_type"]
    factura_origen = edit_sources["factura_origen"]
    orden_origen = edit_sources["orden_origen"]
    recepcion_origen = edit_sources["recepcion_origen"]
    from_order_id = edit_sources["from_order_id"]
    from_receipt_id = edit_sources["from_receipt_id"]
    from_invoice_id = edit_sources["from_invoice_id"]
    transaction_config = {
        "formKey": FORMKEY_PURCHASE_INVOICE,
        "documentType": document_type,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "availableSourceTypes": [
            {"value": "purchase_order", "label": _(LABEL_ORDEN_COMPRA)},
            {"value": "purchase_receipt", "label": _("Recepción de Compra")},
            {"value": "purchase_invoice", "label": _(LABEL_FACTURA_COMPRA_LONG)},
        ],
        "singleSourceDocumentTypes": [],
        "columns": [{"field": "discount_percentage", "label": _("Descuento %"), "visible": True}],
        "initialHeader": {
            "company": registro.company or "",
            "posting_date": str(registro.posting_date or ""),
            "currency": registro.transaction_currency or company_functional_currency(selected_company) or "",
            "remarks": registro.remarks or "",
            "party": registro.supplier_id or "",
            "party_label": registro.supplier_name or "",
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                "discount_percentage": str(item.discount_percentage or 0),
                "discount_amount": str(item.discount_amount or 0),
                "batch_id": item.batch_id or "",
                "serial_no": item.serial_no or "",
                **get_target_line_source("purchase_invoice", item.id),
            }
            for item in lineas
        ],
    }
    _configure_purchase_note_edit_header(transaction_config, registro, factura_origen)
    formulario.is_return.data = False
    return render_template(
        "compras/factura_compra_nuevo.html",
        form=formulario,
        titulo=_("Editar Factura de Compra") + " - " + APPNAME,
        edit=True,
        registro=registro,
        orden_origen=orden_origen,
        recepcion_origen=recepcion_origen,
        factura_origen=factura_origen,
        from_order_id=from_order_id,
        from_receipt_id=from_receipt_id,
        from_invoice_id=from_invoice_id,
        document_type=document_type,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@compras.route("/purchase-invoice/<invoice_id>/duplicate", methods=["POST"])
@modulo_activo("purchases")
@login_required
def compras_factura_compra_duplicar(invoice_id: str):
    """Duplica una factura de compra como borrador nuevo."""
    origen = database.session.get(PurchaseInvoice, invoice_id)
    if not origen:
        abort(404)
    _require_purchase_document_access(origen, "crear")
    if getattr(origen, "is_monetary_adjustment", False):
        abort(400, description=_("Las notas monetarias no se editan ni duplican con el formulario estándar."))
    if origen.docstatus == 2:
        abort(400)

    duplicada = PurchaseInvoice(
        supplier_id=origen.supplier_id,
        supplier_name=origen.supplier_name,
        company=origen.company,
        posting_date=origen.posting_date,
        supplier_invoice_no=None,
        document_type=origen.document_type,
        purchase_order_id=origen.purchase_order_id,
        purchase_receipt_id=origen.purchase_receipt_id,
        tax_template_id=origen.tax_template_id,
        is_return=origen.is_return,
        reversal_of=origen.reversal_of,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        remarks=origen.remarks,
        docstatus=0,
    )
    _copy_logistics(duplicada, origen)
    duplicada.landed_cost_estimates_json = _landed_cost_snapshot(source=origen)
    database.session.add(duplicada)
    database.session.flush()
    assign_document_identifier(
        document=duplicada,
        entity_type="purchase_invoice",
        posting_date_raw=duplicada.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    item_ids: dict[str, str] = {}
    items_duplicados: list[PurchaseInvoiceItem] = []
    for item in database.session.execute(
        database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=origen.id, is_superseded=False)
    ).scalars():
        linea = PurchaseInvoiceItem(
            purchase_invoice_id=duplicada.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
            discount_percentage=item.discount_percentage,
            discount_amount=item.discount_amount,
            base_rate=item.base_rate,
            base_amount=item.base_amount,
            expense_account_id=item.expense_account_id,
            warehouse=item.warehouse,
            batch_id=item.batch_id,
            serial_no=item.serial_no,
        )
        database.session.add(linea)
        database.session.flush()
        item_ids[item.id] = linea.id
        items_duplicados.append(linea)
        total += item.amount or Decimal("0")
    duplicada.total = total
    exchange_rate = Decimal(str(duplicada.exchange_rate or 1))
    total = quantize_currency_amount(total, duplicada.transaction_currency)
    base_total = quantize_currency_amount(total * exchange_rate, duplicada.base_currency)
    duplicada.base_total = base_total
    grand_total = calculate_document_total_with_taxes(duplicada, total, items_duplicados)
    grand_total = quantize_currency_amount(grand_total, duplicada.transaction_currency)
    base_grand_total = quantize_currency_amount(grand_total * exchange_rate, duplicada.base_currency)
    duplicada.grand_total = grand_total
    duplicada.base_grand_total = base_grand_total
    duplicada.outstanding_amount = grand_total
    duplicada.base_outstanding_amount = base_grand_total
    relation_target_type = (
        duplicada.document_type if duplicada.document_type in {PURCHASE_CREDIT_NOTE, PURCHASE_DEBIT_NOTE} else PURCHASE_INVOICE
    )
    _copy_active_document_relations(
        origen.id,
        duplicada.id,
        relation_target_type,
        duplicada.company,
        item_ids,
    )
    log_create(duplicada)
    database.session.commit()
    flash(_("Factura de compra duplicada como nuevo borrador."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=duplicada.id))


@compras.route("/purchase-invoice/<invoice_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_factura_compra_submit(invoice_id: str):
    """Aprueba una factura de compra."""
    registro = database.session.get(PurchaseInvoice, invoice_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    if getattr(registro, "is_monetary_adjustment", False):
        try:
            from cacao_accounting.monetary_notes import validate_monetary_note_for_submission
            from cacao_accounting.approval_engine import ApprovalEngine

            validate_monetary_note_for_submission(registro)
            if ApprovalEngine.handle_submission(registro, current_user, "Nota monetaria"):
                return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
            submit_document(registro)  # type: ignore[misc]
            refresh_source_caches_for_target(registro.document_type or "purchase_invoice", registro.id)
            log_submit(registro)
            database.session.commit()
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
        flash(_("Nota monetaria aprobada y contabilizada."), "success")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    try:
        _validated_purchase_supplier(registro.supplier_id, registro.company)
        # #2421: el guard de la devolución física debe tomar su lock antes de
        # las validaciones genéricas del enlace documental; así una
        # cancelación concurrente se observa con el rechazo canónico.
        ensure_physical_return_is_approved(registro)
        items = (
            database.session.execute(
                database.select(PurchaseInvoiceItem).filter_by(purchase_invoice_id=registro.id, is_superseded=False)
            )
            .scalars()
            .all()
        )
        validate_submit_prerequisites(registro, items=items, require_party=True, require_rate_positive=True)
        _validate_invoice_quantities_against_receipt(invoice_id)
        _validate_invoice_requires_supplier_link(invoice_id)
        _validate_supplier_invoice_flags(
            getattr(registro, "supplier_id", None),
            getattr(registro, "company", None),
            getattr(registro, "purchase_order_id", None),
            getattr(registro, "purchase_receipt_id", None),
            getattr(registro, "document_type", None),
            import_landed_cost_id=getattr(registro, "import_landed_cost_id", None),
        )
        _validate_duplicate_supplier_invoice(
            getattr(registro, "supplier_id", None),
            getattr(registro, "supplier_invoice_no", None),
            exclude_id=registro.id,
        )
        if registro.document_type in {"purchase_credit_note", "purchase_debit_note"}:
            _validate_purchase_reversal_of(
                registro.reversal_of or "",
                registro.supplier_id,
                registro.company,
                note_amount=Decimal(str(registro.grand_total or "0")),
                document_type=registro.document_type,
                posting_date=registro.posting_date,
                lock_source=True,
                transaction_currency=registro.transaction_currency,
                order_id=registro.purchase_order_id,
                receipt_id=registro.purchase_receipt_id,
            )
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Factura de compra"):
            return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))

        submit_document(registro)  # type: ignore[misc]
        _persist_purchase_reversal_relation(registro)
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    flash(_("Factura de compra aprobada y contabilizada."), "success")
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))


@compras.route("/purchase-invoice/<invoice_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_factura_compra_cancel(invoice_id: str):
    """Cancela una factura de compra."""
    registro = database.session.get(PurchaseInvoice, invoice_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(str(CANCELLATION_REASON_REQUIRED_MSG), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    active_payment = (
        database.select(PaymentReference.id)
        .join(
            DocumentRelation,
            (DocumentRelation.target_item_id == PaymentReference.id)
            & (DocumentRelation.target_type == "payment_entry")
            & (DocumentRelation.status == "active"),
        )
        .join(PaymentEntry, PaymentEntry.id == PaymentReference.payment_id)
        .where(
            PaymentReference.reference_type == "purchase_invoice",
            PaymentReference.reference_id == invoice_id,
            PaymentEntry.docstatus == 1,
        )
    )
    if database.session.execute(active_payment).scalars().first() is not None:
        flash(_("No se puede cancelar la factura de compra porque tiene pagos activos."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    if _has_active_purchase_reversal_notes(invoice_id):
        flash(_("No se puede cancelar la factura de compra porque tiene notas de crédito o débito activas."), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(
                registro,
                reason=reason,
                cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
            )
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    try:
        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )  # type: ignore[misc]
        log_cancel(registro)
        target_type = registro.document_type or "purchase_invoice"
        revert_relations_for_target(target_type, invoice_id)
        refresh_source_caches_for_target(target_type, invoice_id)
        from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

        refresh_outstanding_amount_cache(registro)
        if registro.reversal_of:
            source = database.session.get(PurchaseInvoice, registro.reversal_of)
            if source:
                refresh_outstanding_amount_cache(source)
        if getattr(registro, "is_monetary_adjustment", False):
            from cacao_accounting.monetary_notes import refresh_monetary_note_invoices

            refresh_monetary_note_invoices(registro)
        database.session.commit()
    except PostingError as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))
    flash(_("Factura de compra cancelada con reverso contable."), "warning")
    return redirect(url_for(COMPRAS_COMPRAS_FACTURA_COMPRA, invoice_id=invoice_id))


@compras.route("/import-landed-cost/list")
@modulo_activo("purchases")
@login_required
def compras_import_landed_cost_lista():
    """Listado de costos de importacion."""
    consulta = _paginate_list(
        ImportLandedCost,
        (ImportLandedCost.document_no, ImportLandedCost.supplier_name, ImportLandedCost.remarks),
    )
    titulo = _("Listado de Costos de Importacion") + " - " + APPNAME
    return render_template("compras/import_landed_cost_lista.html", consulta=consulta, titulo=titulo)


def _load_landed_cost_order(from_order_id: str | None) -> PurchaseOrder | None:
    """Carga y autoriza la orden origen del expediente de importación."""
    if not from_order_id:
        return None
    order = database.session.get(PurchaseOrder, from_order_id)
    if order is None:
        abort(404)
    _require_purchase_document_access(order, "consultar")
    if order.docstatus != 1:
        abort(400, description=_("La orden de compra debe estar aprobada para asociar costos de importación."))
    return order


def _load_landed_cost_invoice(from_invoice_id: str | None) -> PurchaseInvoice | None:
    """Carga y autoriza la factura origen del expediente de importación."""
    if not from_invoice_id:
        return None
    invoice = database.session.get(PurchaseInvoice, from_invoice_id)
    if invoice is None:
        abort(404)
    _require_purchase_document_access(invoice, "consultar")
    if invoice.docstatus != 1 or invoice.document_type != "purchase_invoice":
        abort(400, description=_("La factura de compra debe estar aprobada para asociar costos de importación."))
    return invoice


def _landed_cost_charge_targets(source_type: str | None, source_id: str | None) -> list[dict[str, str]]:
    """Lista las líneas del origen a las que se puede dirigir un cargo."""
    if not source_type or not source_id:
        return []
    if source_type == "purchase_order":
        model, foreign_key = PurchaseOrderItem, "purchase_order_id"
    else:
        model, foreign_key = PurchaseInvoiceItem, "purchase_invoice_id"
    items = database.session.execute(database.select(model).filter_by(**{foreign_key: source_id})).scalars().all()
    return [{"value": str(item.id), "label": f"{item.item_code} - {item.item_name or ''}".strip(" -")} for item in items]


def _load_landed_cost_new_source(submitted_values):
    """Resolve exactly one approved invoice or purchase order source."""
    from_invoice_id = (submitted_values.get("from_invoice") or "").strip() or None
    from_order_id = (submitted_values.get("from_order") or "").strip() or None
    if from_invoice_id and from_order_id:
        abort(400, description=_("Seleccione una sola factura u orden de compra como origen."))
    invoice = _load_landed_cost_invoice(from_invoice_id)
    order = _load_landed_cost_order(from_order_id)
    source_type = None
    if invoice is not None:
        source_type = "purchase_invoice"
    elif order is not None:
        source_type = "purchase_order"
    return LandedCostSource(
        invoice_id=from_invoice_id,
        order_id=from_order_id,
        invoice=invoice,
        order=order,
        source_type=source_type,
        document=invoice or order,
    )


class LandedCostSource(NamedTuple):
    """Resolve a single invoice or order source for a landed-cost draft."""

    invoice_id: str | None
    order_id: str | None
    invoice: PurchaseInvoice | None
    order: PurchaseOrder | None
    source_type: str | None
    document: PurchaseInvoice | PurchaseOrder | None


def _landed_cost_edit_lines(items):
    """Serialize the lines of a landed-cost draft for the transaction form."""
    return [
        {
            "item_code": item.item_code,
            "item_name": item.item_name,
            "qty": str(item.qty or ""),
            "uom": item.uom or "",
            "rate": str(item.rate or ""),
            "amount": str(item.amount or ""),
            "warehouse": item.warehouse or "",
            **get_target_line_source("import_landed_cost", item.id),
        }
        for item in items
    ]


def _landed_cost_edit_columns():
    """Describe the grid columns shown when editing a landed-cost draft."""
    return [
        {"key": "item_code", "label": _("Artículo"), "type": "select", "required": True},
        {"key": "item_name", "label": _("Nombre"), "type": "text", "readonly": True},
        {"key": "qty", "label": _("Cantidad"), "type": "number", "required": True},
        {"key": "uom", "label": _("UOM"), "type": "select"},
        {"key": "rate", "label": _("Tasa"), "type": "number"},
        {"key": "amount", "label": _("Monto"), "type": "number"},
    ]


def _landed_cost_charge_target_source(registro: ImportLandedCost, charge):
    """Resolve the purchase-order line a directed charge was originally assigned to."""
    target = database.session.execute(
        database.select(ImportLandedCostChargeTarget).filter_by(charge_id=charge.id)
    ).scalar_one_or_none()
    target_landed_item_id = str(target.import_landed_cost_item_id) if target else None
    source_type = "purchase_invoice" if registro.purchase_invoice_id else "purchase_order"
    source_id = registro.purchase_invoice_id or registro.purchase_order_id
    if not (target_landed_item_id and source_id):
        return ""
    return (
        database.session.execute(
            database.select(DocumentRelation.source_item_id).where(
                DocumentRelation.source_type == source_type,
                DocumentRelation.source_id == source_id,
                DocumentRelation.target_type == "import_landed_cost",
                DocumentRelation.target_id == registro.id,
                DocumentRelation.target_item_id == target_landed_item_id,
                DocumentRelation.status == "active",
            )
        )
        .scalars()
        .first()
        or ""
    )


def _landed_cost_edit_charges(charges, registro: ImportLandedCost):
    """Serialize the charges of a landed-cost draft, including their directed target."""
    charge_payload = []
    for charge in charges:
        supplier = database.session.get(Party, charge.supplier_id) if charge.supplier_id else None
        charge_payload.append(
            {
                "concept": charge.concept,
                "amount": str(charge.amount or ""),
                "currency": charge.currency or "",
                "charge_type": charge.charge_type or "",
                "accounting_treatment": charge.accounting_treatment or "",
                "account_id": charge.account_id or "",
                "supplier_id": charge.supplier_id or "",
                "supplier_name": supplier.name if supplier else "",
                "support_reference": charge.support_reference or "",
                "exchange_rate": str(charge.exchange_rate or ""),
                "exchange_rate_source": charge.exchange_rate_source or "",
                "allocation_method": charge.allocation_method or "",
                "target_item_id": _landed_cost_charge_target_source(registro, charge),
            }
        )
    return charge_payload


def _landed_cost_edit_payload(registro: ImportLandedCost, items, charges):
    """Build the transaction-form payload for an existing landed-cost draft."""
    transaction_config = {
        "formKey": "purchases.import_landed_cost",
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
        },
        "initialLines": _landed_cost_edit_lines(items),
        "columns": _landed_cost_edit_columns(),
        "enableDimensions": True,
    }
    return transaction_config, _landed_cost_edit_charges(charges, registro)


def _closure_audit_snapshot(closure) -> dict[str, object]:
    """Serialize a closure with a stable document type for audit entries."""
    payload = {column.name: getattr(closure, column.name) for column in closure.__table__.columns}
    payload["document_type"] = "import_landed_cost_charge_closure"
    return payload


def _administrative_closure_audit_snapshot(closure) -> dict[str, object]:
    """Serialize an administrative closure with its own audit document type."""
    payload = {column.name: getattr(closure, column.name) for column in closure.__table__.columns}
    payload["document_type"] = "import_landed_cost_administrative_closure"
    return payload


def _closed_invoice_ids(closures) -> set[str]:
    """Collect the invoices already included in a posted charge closure."""
    closed: set[str] = set()
    for closure in closures:
        if closure.docstatus != 1:
            continue
        try:
            snapshot = json.loads(closure.invoice_lines_snapshot or "[]")
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(snapshot, list):
            continue
        closed.update(str(row.get("invoice_id")) for row in snapshot if isinstance(row, dict) and row.get("invoice_id"))
    return closed


def _landed_cost_initial_header(source, source_type: str | None, submitted_values, selected_company) -> dict[str, object]:
    """Construye el encabezado inicial desde el documento origen o el formulario."""
    from cacao_accounting.document_flow.hydration import prepare_derived_document

    header: dict[str, object] = {
        "company": selected_company or "",
        "posting_date": submitted_values.get("posting_date", str(date.today())) or "",
    }
    if source is None or source_type is None:
        currency = company_currency(selected_company) if selected_company else None
        if not currency:
            currency = database.session.execute(database.select(Currency.code).filter_by(default=True)).scalars().first()
        if currency:
            header["currency"] = currency
        return header
    proposal = prepare_derived_document(
        source_type,
        str(source.id),
        "import_landed_cost",
        purpose="landed_cost",
        company=source.company,
        include_lines=False,
    )
    header.update({key: value for key, value in proposal["header"].items() if value not in (None, "")})
    header["posting_date"] = submitted_values.get("posting_date", str(date.today())) or ""
    if not header.get("currency"):
        header["currency"] = effective_currency(source) or company_currency(str(source.company)) or ""
    return header


def _landed_cost_source_api_url(source_type: str | None, source_id: str | None, source) -> str:
    """Devuelve la URL de líneas pendientes con compañía autorizada."""
    url = "/api/document-flow/pending-lines?source_type=" + (source_type or "")
    url += "&target_type=import_landed_cost&source_id=" + (source_id or "")
    if source is not None:
        url += "&company=" + str(source.company)
    return url


def _active_currencies_for_charges():
    """Devuelve las monedas activas disponibles para los cargos del embarque."""
    return list(
        database.session.execute(database.select(Currency).where(Currency.active.is_(True)).order_by(Currency.code))
        .scalars()
        .all()
    )


_CHARGE_DRAFT_INPUTS = {
    "concept": "charge_concept_{index}",
    "currency": "charge_currency_{index}",
    "charge_type": "charge_type_{index}",
    "amount": "charge_amount_{index}",
    "exchange_rate": "charge_exchange_rate_{index}",
    "supplier_id": "charge_supplier_id_{index}",
    "support_reference": "charge_support_reference_{index}",
    "accounting_treatment": "charge_accounting_treatment_{index}",
    "account_id": "charge_account_id_{index}",
    "target_item_id": "charge_target_item_id_{index}",
    "allocation_method": "charge_allocation_method_{index}",
}


def _landed_cost_charge_draft_rows(form_data: Any) -> list[dict[str, Any]]:
    """Reconstruye las líneas de cargo enviadas para re-renderizar el formulario."""
    indexes: set[int] = set()
    for key in form_data.keys():
        _, _, suffix = str(key).rpartition("_")
        if suffix.isdigit():
            indexes.add(int(suffix))
    rows: list[dict[str, Any]] = []
    for index in sorted(indexes):
        row = {field: form_data.get(pattern.format(index=index)) or "" for field, pattern in _CHARGE_DRAFT_INPUTS.items()}
        if not any(row.values()):
            continue
        account = database.session.get(Accounts, row["account_id"]) if row["account_id"] else None
        supplier = database.session.get(Party, row["supplier_id"]) if row["supplier_id"] else None
        row.update(
            index=index,
            account_label=f"{account.code} - {account.name}" if account else row["account_id"],
            supplier_label=(supplier.name if supplier else row["supplier_id"]),
        )
        rows.append(row)
    return rows or [{"index": 0, **{field: "" for field in _CHARGE_DRAFT_INPUTS}, "account_label": "", "supplier_label": ""}]


@compras.route("/import-landed-cost/new", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_import_landed_cost_nuevo():
    """Formulario para crear un costo de importacion."""
    from cacao_accounting.compras.forms import FormularioImportLandedCost
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioImportLandedCost(formdata=request.form if request.method == "POST" else None)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()

    submitted_values = request.form if request.method == "POST" else request.args
    source_context = _load_landed_cost_new_source(submitted_values)
    selected_company = (
        (source_context.document.company if source_context.document is not None else None)
        or submitted_values.get("company")
        or (formulario.company.choices[0][0] if formulario.company.choices else None)
    )
    formulario.naming_series.choices = _series_choices("import_landed_cost", selected_company)
    landed_cost_accounts = (
        database.session.execute(database.select(Accounts).where(Accounts.entity == selected_company).order_by(Accounts.code))
        .scalars()
        .all()
    )
    landed_cost_account_labels = {str(account.id): f"{account.code} - {account.name}" for account in landed_cost_accounts}

    titulo = _("Nuevo Costo de Importacion") + " - " + APPNAME
    items_disponibles, uoms_disponibles = _purchase_invoice_catalogs()
    transaction_config = {
        "formKey": "purchases.import_landed_cost",
        "initialHeader": _landed_cost_initial_header(
            source_context.document, source_context.source_type, submitted_values, selected_company
        ),
        "columns": [
            {"key": "item_code", "label": _("Artículo"), "type": "select", "required": True},
            {"key": "item_name", "label": _("Nombre"), "type": "text", "readonly": True},
            {"key": "qty", "label": _("Cantidad"), "type": "number", "required": True},
            {"key": "uom", "label": _("UOM"), "type": "select"},
            {"key": "rate", "label": _("Tasa"), "type": "number"},
            {"key": "amount", "label": _("Monto"), "type": "number"},
        ],
        "source_api_url": _landed_cost_source_api_url(
            source_context.source_type, source_context.invoice_id or source_context.order_id, source_context.document
        ),
        "source_label": str(FACTURA_COMPRA_LABEL if source_context.invoice else LABEL_ORDEN_COMPRA),
        "enableDimensions": True,
    }

    if request.method == "POST":
        try:
            response = _create_import_landed_cost_from_request()
        except ValueError as exc:
            database.session.rollback()
            flash(_("No se pudo crear el costo de importación: %(error)s") % {"error": exc}, "danger")
            response = None
        if response is not None:
            return response

    return render_template(
        "compras/import_landed_cost_nuevo.html",
        form=formulario,
        titulo=titulo,
        from_invoice_id=source_context.invoice_id,
        from_order_id=source_context.order_id,
        invoice_origen=source_context.invoice,
        order_origen=source_context.order,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        landed_cost_accounts=landed_cost_accounts,
        landed_cost_account_labels=landed_cost_account_labels,
        charge_targets=_landed_cost_charge_targets(
            source_context.source_type, source_context.invoice_id or source_context.order_id
        ),
        charge_draft_rows=_landed_cost_charge_draft_rows(request.form),
        active_currencies=_active_currencies_for_charges(),
        default_charge_currency=str(transaction_config["initialHeader"].get("currency") or ""),
    )


@compras.route("/import-landed-cost/<landed_cost_id>/edit", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
def compras_import_landed_cost_editar(landed_cost_id: str):
    """Edita un costo de importación en borrador (#1752)."""
    from cacao_accounting.compras.forms import FormularioImportLandedCost

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    exige_acceso_compania("purchases", registro.company, "editar")
    if registro.docstatus != 0:
        flash(_("Solo se puede editar un costo de importación en borrador."), "danger")
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))

    formulario = FormularioImportLandedCost(obj=registro)
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    formulario.naming_series.choices = _series_choices("import_landed_cost", registro.company)
    landed_cost_accounts = (
        database.session.execute(database.select(Accounts).where(Accounts.entity == registro.company).order_by(Accounts.code))
        .scalars()
        .all()
    )
    landed_cost_account_labels = {str(account.id): f"{account.code} - {account.name}" for account in landed_cost_accounts}
    titulo = _("Editar Costo de Importación") + " - " + APPNAME
    items_disponibles, uoms_disponibles = _purchase_invoice_catalogs()

    if request.method == "POST":
        response = _update_import_landed_cost_from_request(registro)
        if response is not None:
            return response

    items = _get_import_landed_cost_items(landed_cost_id)
    cargos = _get_import_landed_cost_charges(landed_cost_id)
    transaction_config, cargos_payload = _landed_cost_edit_payload(registro, items, cargos)
    return render_template(
        "compras/import_landed_cost_editar.html",
        form=formulario,
        titulo=titulo,
        registro=registro,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        charges=cargos_payload,
        landed_cost_accounts=landed_cost_accounts,
        landed_cost_account_labels=landed_cost_account_labels,
        charge_targets=_landed_cost_charge_targets(
            "purchase_invoice" if registro.purchase_invoice_id else "purchase_order",
            registro.purchase_invoice_id or registro.purchase_order_id,
        ),
        active_currencies=_active_currencies_for_charges(),
        default_charge_currency=str(registro.transaction_currency or ""),
    )


def _charge_traceability_and_totals(registro, cargos, items) -> tuple[dict[str, dict[str, object]], Decimal, Decimal]:
    """Build per-charge conversion traceability and common-currency totals."""
    from cacao_accounting.compras.services import effective_charge_currency

    traceability: dict[str, dict[str, object]] = {}
    for cargo in cargos:
        traceability[str(cargo.id)] = {
            "currency": effective_charge_currency(cargo, registro),
            "pair": cargo.exchange_rate_pair or "",
            "rate_date": cargo.exchange_rate_date or registro.posting_date,
            "source": cargo.exchange_rate_source or "",
            "base_amount": cargo.base_amount,
        }
    charges_total = sum((Decimal(str(cargo.base_amount or "0")) for cargo in cargos), Decimal("0"))
    items_total = sum((Decimal(str(item.base_amount or "0")) for item in items), Decimal("0"))
    if not items or any(getattr(item, "base_amount", None) is None for item in items):
        items_total = registro.total_base_amount
    return traceability, charges_total, items_total


@compras.route("/import-landed-cost/<landed_cost_id>")
@modulo_activo("purchases")
@login_required
def compras_import_landed_cost(landed_cost_id: str):
    """Detalle de un costo de importacion."""
    from cacao_accounting.compras.services import (
        compare_landed_cost_amounts,
        landed_cost_applied_summary,
        parse_landed_cost_estimates,
    )

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    if not registro:
        abort(404)
    _require_purchase_document_access(registro)
    items = _get_import_landed_cost_items(landed_cost_id)
    cargos = _get_import_landed_cost_charges(landed_cost_id)
    source = database.session.get(PurchaseOrder, registro.purchase_order_id) if registro.purchase_order_id else None
    invoice_rows = database.session.execute(
        database.select(PurchaseInvoiceItem, PurchaseInvoice, ImportLandedCostCharge)
        .join(PurchaseInvoice, PurchaseInvoice.id == PurchaseInvoiceItem.purchase_invoice_id)
        .join(ImportLandedCostCharge, ImportLandedCostCharge.id == PurchaseInvoiceItem.import_landed_cost_charge_id)
        .where(
            PurchaseInvoice.import_landed_cost_id == registro.id,
            PurchaseInvoice.company == registro.company,
            ImportLandedCostCharge.import_landed_cost_id == registro.id,
            PurchaseInvoice.docstatus == 1,
            PurchaseInvoice.is_return.is_(False),
            PurchaseInvoiceItem.is_superseded.is_(False),
        )
    ).all()
    comparison = compare_landed_cost_amounts(
        parse_landed_cost_estimates(getattr(source, "landed_cost_estimates_json", None)),
        list(cargos),
        invoice_rows,
        registro.transaction_currency or "",
        confirmed=registro.docstatus == 1,
    )
    closures = (
        database.session.execute(
            database.select(ImportLandedCostChargeClosure)
            .join(ImportLandedCostCharge, ImportLandedCostCharge.id == ImportLandedCostChargeClosure.charge_id)
            .where(ImportLandedCostCharge.import_landed_cost_id == registro.id)
            .order_by(ImportLandedCostChargeClosure.posting_date, ImportLandedCostChargeClosure.id)
        )
        .scalars()
        .all()
    )
    closed_invoice_ids = _closed_invoice_ids(closures)
    invoice_view = [
        {
            "invoice_id": str(invoice.id),
            "invoice_no": invoice.document_no or invoice.id,
            "supplier": invoice.supplier_name or invoice.supplier_id,
            "supplier_id": str(invoice.supplier_id or ""),
            "posting_date": invoice.posting_date,
            "charge_id": str(charge.id),
            "charge": charge.concept,
            "item": item.item_name or item.item_code,
            "item_id": str(item.id),
            "amount": item.amount,
            "currency": invoice.transaction_currency or "",
            "exchange_rate": invoice.exchange_rate,
            "closed": str(invoice.id) in closed_invoice_ids,
        }
        for item, invoice, charge in invoice_rows
    ]
    applied_rows, applied_summary = landed_cost_applied_summary(registro.id, str(registro.company), list(cargos))
    charge_traceability, total_charges_base_amount, total_base_amount = _charge_traceability_and_totals(
        registro, cargos, items
    )
    from cacao_accounting.database import AuditTrail

    approval_event = database.session.execute(
        database.select(AuditTrail)
        .where(
            AuditTrail.document_type == "import_landed_cost",
            AuditTrail.document_id == registro.id,
            AuditTrail.action == "submitted",
        )
        .order_by(AuditTrail.timestamp.desc())
        .limit(1)
    ).scalar_one_or_none()
    confirmed_by = (approval_event.actor_name or approval_event.actor_user_id) if approval_event else None
    closures_by_charge: dict[str, list] = {}
    for closure in closures:
        closures_by_charge.setdefault(str(closure.charge_id), []).append(closure)
    from cacao_accounting.compras.landed_cost_closure import inspect_administrative_closure
    from cacao_accounting.database import User

    administrative_inspection = inspect_administrative_closure(registro, date.today())
    administrative_closure = administrative_inspection["administrative_closure"]
    administrative_actor_ids = {
        str(actor_id)
        for actor_id in (
            getattr(administrative_closure, "created_by", None),
            getattr(administrative_closure, "approved_by", None),
        )
        if actor_id
    }
    administrative_actors = (
        {
            str(user.id): (user.name or user.user or str(user.id))
            for user in database.session.execute(database.select(User).where(User.id.in_(administrative_actor_ids))).scalars()
        }
        if administrative_actor_ids
        else {}
    )
    titulo = _("Costo de Importacion") + f" {registro.document_no or registro.id} - " + APPNAME
    audit_timeline = format_document_timeline("import_landed_cost", registro.id)
    return render_template(
        "compras/import_landed_cost.html",
        registro=registro,
        items=items,
        total_base_amount=total_base_amount,
        total_charges_base_amount=total_charges_base_amount,
        charge_traceability=charge_traceability,
        cargos=cargos,
        comparison=comparison,
        invoice_view=invoice_view,
        applied_rows=applied_rows,
        applied_summary=applied_summary,
        confirmed_by=confirmed_by,
        closures_by_charge=closures_by_charge,
        administrative_closure=administrative_closure,
        administrative_inspection=administrative_inspection,
        administrative_actors=administrative_actors,
        today=date.today(),
        titulo=titulo,
        document_type_label=IMPORT_LANDED_COST_LABEL,
        audit_timeline=audit_timeline,
    )


@compras.route("/import-landed-cost/<landed_cost_id>/charge/<charge_id>/closure", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "editar")
def compras_import_landed_cost_closure_prepare(landed_cost_id: str, charge_id: str):
    """Prepara el borrador del cierre de facturación de un cargo."""
    from cacao_accounting.compras.landed_cost_closure import prepare_charge_closure
    from cacao_accounting.internal_control_service import audit_actor

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    charge = database.session.get(ImportLandedCostCharge, charge_id)
    if registro is None or charge is None or charge.import_landed_cost_id != registro.id:
        abort(404)
    _require_purchase_document_access(registro, "editar")
    posting_date = _parse_date(request.form.get("posting_date")) or date.today()
    try:
        closure = prepare_charge_closure(charge_id, posting_date)
        if closure.docstatus == 0:
            closure.created_by = getattr(current_user, "id", None)
            with audit_actor(getattr(current_user, "id", None), current_user.name or current_user.user):
                log_create(_closure_audit_snapshot(closure))
            flash(_("Cierre preparado; requiere aprobación."), "success")
        else:
            flash(_("El cargo no tiene nuevas facturas pendientes de cierre."), "info")
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


@compras.route("/import-landed-cost/<landed_cost_id>/closure/<closure_id>/approve", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_import_landed_cost_closure_approve(landed_cost_id: str, closure_id: str):
    """Aprueba y contabiliza un cierre preparado por otro usuario si aplica."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.compras.landed_cost_closure import post_charge_closure

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    closure = database.session.get(ImportLandedCostChargeClosure, closure_id)
    charge = database.session.get(ImportLandedCostCharge, closure.charge_id) if closure else None
    if registro is None or closure is None or charge is None or charge.import_landed_cost_id != registro.id:
        abort(404)
    _require_purchase_document_access(registro, "autorizar")
    try:
        if closure.docstatus != 0:
            raise ValueError(_("Solo se puede aprobar un cierre en borrador."))
        if ApprovalEngine.requires_different_approver(registro.company) and str(closure.created_by) == str(
            getattr(current_user, "id", None)
        ):
            raise ValueError(_("El cierre debe ser aprobado por un usuario distinto de quien lo preparó."))
        from cacao_accounting.internal_control_service import audit_actor

        with audit_actor(getattr(current_user, "id", None), current_user.name or current_user.user):
            post_charge_closure(closure)
            log_approve(_closure_audit_snapshot(closure))
        database.session.commit()
        flash(_("Cierre de facturación contabilizado correctamente."), "success")
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


@compras.route(
    "/import-landed-cost/<landed_cost_id>/closure/<closure_id>/cancel",
    methods=["POST"],
)
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_import_landed_cost_closure_cancel(landed_cost_id: str, closure_id: str):
    """Anula un cierre de facturación contabilizado y revierte su evidencia."""
    from cacao_accounting.compras.landed_cost_closure import cancel_charge_closure

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    closure = database.session.get(ImportLandedCostChargeClosure, closure_id)
    charge = database.session.get(ImportLandedCostCharge, closure.charge_id) if closure else None
    if registro is None or closure is None or charge is None or charge.import_landed_cost_id != registro.id:
        abort(404)
    _require_purchase_document_access(registro, "anular")
    reason = (request.form.get("reason") or "").strip()
    cancellation_date = _parse_date(request.form.get("posting_date")) or closure.posting_date or date.today()
    try:
        cancel_charge_closure(
            closure,
            reason=reason,
            cancellation_date=cancellation_date,
            actor_user_id=getattr(current_user, "id", None),
        )
        database.session.commit()
        flash(_("Cierre de facturación anulado correctamente."), "success")
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


@compras.route(
    "/import-landed-cost/<landed_cost_id>/administrative-closure",
    methods=["POST"],
)
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_import_landed_cost_administrative_closure(landed_cost_id: str):
    """Prepara y, si no exige cuatro ojos, contabiliza el cierre administrativo."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.compras.landed_cost_closure import (
        post_administrative_closure,
        prepare_administrative_closure,
    )
    from cacao_accounting.internal_control_service import audit_actor

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    if registro is None:
        abort(404)
    _require_purchase_document_access(registro, "autorizar")
    posting_date = _parse_date(request.form.get("posting_date")) or date.today()
    reason = (request.form.get("reason") or "").strip()
    confirmed = (request.form.get("confirm_no_obligation") or "").strip().lower() in {"1", "true", "yes", "on"}
    actor_id = getattr(current_user, "id", None)
    actor_name = getattr(current_user, "name", None) or getattr(current_user, "user", None)
    try:
        closure, created = prepare_administrative_closure(
            landed_cost_id,
            posting_date=posting_date,
            reason=reason,
            confirmed_no_obligation=confirmed,
            actor_user_id=actor_id,
        )
        with audit_actor(actor_id, actor_name):
            if created:
                log_create(_administrative_closure_audit_snapshot(closure), comment=reason)
            if not ApprovalEngine.requires_different_approver(registro.company):
                post_administrative_closure(closure, actor_user_id=actor_id)
                log_approve(_administrative_closure_audit_snapshot(closure))
        database.session.commit()
        if closure.docstatus == 1:
            flash(_("Cierre administrativo contabilizado correctamente."), "success")
        else:
            flash(_("Cierre administrativo preparado; requiere aprobación de un usuario distinto."), "info")
    except (ValueError, PostingError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


@compras.route(
    "/import-landed-cost/<landed_cost_id>/administrative-closure/<closure_id>/approve",
    methods=["POST"],
)
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_import_landed_cost_administrative_closure_approve(landed_cost_id: str, closure_id: str):
    """Aprueba y contabiliza un cierre administrativo preparado."""
    from cacao_accounting.approval_engine import ApprovalEngine
    from cacao_accounting.compras.landed_cost_closure import post_administrative_closure
    from cacao_accounting.internal_control_service import audit_actor

    registro = database.session.get(ImportLandedCost, landed_cost_id)
    closure = database.session.get(ImportLandedCostAdministrativeClosure, closure_id)
    if registro is None or closure is None or closure.import_landed_cost_id != registro.id:
        abort(404)
    _require_purchase_document_access(registro, "autorizar")
    actor_id = getattr(current_user, "id", None)
    actor_name = getattr(current_user, "name", None) or getattr(current_user, "user", None)
    try:
        if closure.docstatus != 0:
            raise ValueError(_("Solo se puede aprobar un cierre administrativo en borrador."))
        if ApprovalEngine.requires_different_approver(registro.company) and str(closure.created_by) == str(actor_id):
            raise ValueError(_("El cierre administrativo debe ser aprobado por un usuario distinto de quien lo preparó."))
        with audit_actor(actor_id, actor_name):
            post_administrative_closure(closure, actor_user_id=actor_id)
            log_approve(_administrative_closure_audit_snapshot(closure))
        database.session.commit()
        flash(_("Cierre administrativo contabilizado correctamente."), "success")
    except (ValueError, PostingError) as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=registro.id))


@compras.route("/import-landed-cost/<landed_cost_id>/invoice", methods=["GET", "POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "crear")
def compras_import_landed_cost_factura_nueva(landed_cost_id: str):
    """Create a normal supplier invoice for selected costs from an import shipment."""
    from cacao_accounting.compras.forms import FormularioFacturaCompra

    landed_cost = database.session.get(ImportLandedCost, landed_cost_id)
    if landed_cost is None:
        abort(404)
    _require_purchase_document_access(landed_cost)
    if landed_cost.docstatus != 1 or not landed_cost.purchase_order_id:
        abort(409, description=_("Se requiere un expediente aprobado y vinculado a una orden para facturar sus cargos."))
    all_charges = _get_import_landed_cost_charges(landed_cost.id)
    # Una factura tardía sigue siendo vinculable después de un cierre: el
    # siguiente cierre contabiliza únicamente la diferencia adicional.
    pending_charges = [charge for charge in all_charges if charge.supplier_id]
    suppliers: dict[str, str] = {}
    for charge in pending_charges:
        supplier = database.session.get(Party, charge.supplier_id)
        if supplier:
            suppliers[str(supplier.id)] = supplier.name
    supplier_choices = sorted(suppliers.items(), key=lambda choice: choice[1].casefold())
    selected_supplier_id = request.values.get("supplier_id") or (supplier_choices[0][0] if supplier_choices else "")
    selected_supplier_id = selected_supplier_id if selected_supplier_id in suppliers else ""
    supplier_charges = [charge for charge in pending_charges if str(charge.supplier_id) == selected_supplier_id]
    from cacao_accounting.compras.services import effective_charge_currency

    charge_currencies = {str(charge.id): effective_charge_currency(charge, landed_cost) for charge in supplier_charges}
    supplier_currency_set = set(charge_currencies.values())
    charge_currency = supplier_currency_set.pop() if len(supplier_currency_set) == 1 else ""
    service_items = (
        database.session.execute(
            database.select(Item)
            .where(Item.is_active.is_(True), Item.is_purchase_item.is_(True), Item.item_type == "service")
            .order_by(Item.code)
        )
        .scalars()
        .all()
    )
    currencies = (
        database.session.execute(database.select(Currency).where(Currency.active.is_(True)).order_by(Currency.code))
        .scalars()
        .all()
    )
    form = FormularioFacturaCompra()
    form.supplier_id.choices = supplier_choices
    form.company.choices = [(landed_cost.company, landed_cost.company)]
    form.naming_series.choices = _series_choices("purchase_invoice", landed_cost.company)
    if request.method == "POST":
        try:
            return _create_import_landed_cost_invoice_from_request(landed_cost)
        except (ValueError, DocumentFlowError) as exc:
            database.session.rollback()
            flash_error(exc)
    from cacao_accounting.database import TaxTemplate

    tax_templates = (
        database.session.execute(
            database.select(TaxTemplate)
            .where(
                TaxTemplate.company == landed_cost.company,
                TaxTemplate.template_type == "buying",
                TaxTemplate.is_active.is_(True),
            )
            .order_by(TaxTemplate.name)
        )
        .scalars()
        .all()
    )
    return render_template(
        "compras/import_landed_cost_factura_nueva.html",
        form=form,
        landed_cost=landed_cost,
        tax_templates=tax_templates,
        supplier_choices=supplier_choices,
        selected_supplier_id=selected_supplier_id,
        charges=supplier_charges,
        charge_currencies=charge_currencies,
        charge_currency=charge_currency,
        service_items=service_items,
        currencies=currencies,
        today=date.today(),
        titulo=_("Nueva factura de costos de importación") + " - " + APPNAME,
    )


@compras.route("/import-landed-cost/<landed_cost_id>/submit", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "autorizar")
def compras_import_landed_cost_submit(landed_cost_id: str):
    """Aprueba un costo de importacion."""
    registro = database.session.get(ImportLandedCost, landed_cost_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    from cacao_accounting.database import ImportLandedCostItem

    has_items = database.session.execute(
        database.select(ImportLandedCostItem.id).filter_by(import_landed_cost_id=registro.id).limit(1)
    ).scalar_one_or_none()
    if has_items is None:
        flash(_("El costo de importación requiere al menos una línea de mercancía."), "danger")
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Costo de importacion"):
            return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
        from cacao_accounting.internal_control_service import audit_actor

        with audit_actor(getattr(current_user, "id", None), current_user.name or current_user.user):
            submit_document(registro)  # type: ignore[misc]
            log_submit(registro)
        database.session.commit()
    except PostingError as exc:  # type: ignore[misc]
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    flash(_("Costo de importacion aprobado."), "success")
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))


@compras.route("/import-landed-cost/<landed_cost_id>/cancel", methods=["POST"])
@modulo_activo("purchases")
@login_required
@verifica_permiso("purchases", "anular")
def compras_import_landed_cost_cancel(landed_cost_id: str):
    """Cancela un costo de importacion."""
    registro = database.session.get(ImportLandedCost, landed_cost_id)
    if not registro:
        abort(404)
    exige_acceso_compania("purchases", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(str(CANCELLATION_REASON_REQUIRED_MSG), "danger")
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(
                registro,
                reason=reason,
                cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
            )
            database.session.commit()
            flash(_("Solicitud de cancelacion enviada para aprobación."), "info")
            return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    try:
        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )  # type: ignore[misc]
        log_cancel(registro)
        revert_relations_for_target("import_landed_cost", landed_cost_id)
        refresh_source_caches_for_target("import_landed_cost", landed_cost_id)
        database.session.commit()
    except PostingError as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))
    flash(_("Costo de importacion cancelado."), "warning")
    return redirect(url_for(COMPRAS_IMPORT_LANDED_COST_ENDPOINT, landed_cost_id=landed_cost_id))


@compras.route("/supplier/<supplier_id>/habilitar-cliente", methods=["POST"])
@modulo_activo("sales")
@login_required
def compras_proveedor_habilitar_cliente(supplier_id: str):
    """Habilita un proveedor como cliente."""
    # #1282: el rol concedido pertenece a Ventas; la transición exige
    # edición del módulo destino, no solo del módulo de origen.
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "sales")
    from cacao_accounting.party_master_service import toggle_party_role

    try:
        toggle_party_role(supplier_id, "customer", True, "sales")
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Proveedor habilitado como cliente exitosamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except PartyRoleToggleError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    return redirect(url_for(COMPRAS_PROVEEDOR_ENDPOINT, supplier_id=supplier_id))


@compras.route("/supplier/<supplier_id>/deshabilitar-cliente", methods=["POST"])
@modulo_activo("sales")
@login_required
def compras_proveedor_deshabilitar_cliente(supplier_id: str):
    """Deshabilita el rol de cliente de un proveedor."""
    # #1282: el rol concedido pertenece a Ventas; la transición exige
    # edición del módulo destino, no solo del módulo de origen.
    from cacao_accounting.party_management import requiere_edicion_tercero

    requiere_edicion_tercero(supplier_id, "sales")
    from cacao_accounting.party_master_service import toggle_party_role

    try:
        toggle_party_role(supplier_id, "customer", False, "sales")
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Rol de cliente deshabilitado exitosamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except PartyRoleToggleError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    return redirect(url_for(COMPRAS_PROVEEDOR_ENDPOINT, supplier_id=supplier_id))
