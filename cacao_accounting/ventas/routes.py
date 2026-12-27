# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Ventas."""

from dataclasses import dataclass
from datetime import date
from typing import Any, Sequence

from decimal import Decimal


from cacao_accounting.exceptions import flash_error
from cacao_accounting.cache import invalidate_cache

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from flask_login import current_user, login_required

from cacao_accounting.database import (
    CompanyParty,
    DeliveryNote,
    DeliveryNoteItem,
    DocumentRelation,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    SalesMatchingConfig,
    SalesOrder,
    SalesOrderItem,
    SalesQuotation,
    SalesQuotationItem,
    SalesRequest,
    SalesRequestItem,
    UOM,
    Warehouse,
    database,
)


from sqlalchemy.exc import SQLAlchemyError


from cacao_accounting.contabilidad.posting import PostingError, cancel_document, submit_document

from cacao_accounting.document_identifiers import assign_document_identifier

from cacao_accounting.document_flow import (
    assert_relation_same_party,
    close_document_balances,
    get_target_line_source,
    lock_document_flow_document,
    refresh_source_caches_for_target,
    revert_relations_for_target,
    validate_submit_prerequisites,
)

from cacao_accounting.document_flow.context import (
    company_currency,
    effective_currency,
    ensure_company,
    validate_immutable_header,
)

from cacao_accounting.document_flow.repository import has_active_source_relations


from cacao_accounting.decorators import (  # noqa: F401
    exige_acceso_compania,
    modulo_activo,
    verifica_acceso as verifica_acceso,
    verifica_permiso,
)


from cacao_accounting.party_settings import (
    draft_party_company_settings_rows,
    party_company_settings_rows,
    upsert_party_company_settings_rows,
)

from cacao_accounting.party_management import (  # noqa: F401
    apply_party_group,
    companias_autorizadas_por_accion,
    exigir_companias_tercero,
    requiere_edicion_tercero,
    apply_party_profile,
    build_party_detail_context,
    create_party_address,
    create_party_contact,
    deactivate_party_address,
    deactivate_party_contact,
    generate_party_code,
    party_group_label,
    toggle_party_customer_role as toggle_party_customer_role,  # noqa: F401
    toggle_party_supplier_role,
    PartyRoleToggleError,
    update_party_address,
    update_party_contact,
)

from cacao_accounting.version import APPNAME

from cacao_accounting.audit_trail_service import format_document_timeline, log_cancel, log_create, log_submit, log_update

from cacao_accounting.ventas.services import (
    _authorized_companies,
    _sales_logistics_values,
    _copy_sales_logistics,
    _parse_date,
    _series_choices,
    _party_or_404,
    _item_by_code,
    _validate_and_reserve_stock_for_sales_order,
    _lock_sales_order_for_reservation,
    _release_reservation_for_sales_order,
    _release_reservation_for_closed_sales_order,
    _release_reservation_for_delivery_note,
    _paginate_list,
    _require_delivery_note_access,
    _can_manage_delivery_notes,
    _require_sales_document_access,
    create_customer,
    update_customer,
    _handle_sales_request_update,
    _handle_sales_order_update,
    _save_sales_request_items,
    _save_sales_quotation_items,
    _save_delivery_note_items,
    _create_delivery_note_from_invoice,
    _validate_invoice_prices_against_source,
    _validate_delivery_quantities_against_so,
    _validate_sales_invoice_quantities,
    _validate_sales_invoice_line_amounts,
    _validate_sales_items_eligible,
    company_allows_invoice_without_stock,
    sales_invoice_pending_delivery_lines,
    sales_invoice_stock_shortages,
    sales_invoice_stock_warning_messages,
    validate_sales_invoice_stock_policy,
    _validated_delivery_customer,
    _validate_delivery_customer_source,
    _validate_delivery_note_submit_source,
    _validate_sales_order_source_capacities,
    _validate_sales_source_link,
    _validate_sales_order_requirement,
    _validated_customer,
    _sales_order_initial_source_type,
    _build_sales_order_transaction_config,
    _handle_sales_order_new_post,
    _handle_sales_quotation_edit_post,
    _handle_delivery_note_edit_post,
    _set_sales_document_totals,
    _execute_delivery_note_cancellation,
    _sales_invoice_sources_and_type,
    _sales_invoice_catalogs,
    _create_sales_invoice_from_form,
    _persist_sales_reversal_relation,
    _handle_sales_invoice_edit_post,
    _cancel_linked_delivery_note,
    _validate_credit_limit_and_overdue,
    _validate_sales_reversal_submission,
    is_sales_price_editor,
    sales_order_is_ready_to_close,
    sales_order_line_closure_reasons,
)

from cacao_accounting.i18n import _, _l
from cacao_accounting.document_flow.validation import validate_sales_invoice_document_type

FACTURA_DE_VENTA = "Factura de Venta"


ventas = Blueprint("ventas", __name__, template_folder="templates")


def _item_catalog_for_transaction_form() -> list[dict[str, Any]]:
    """Catalogo de items con UOM permitidas, factores y trazabilidad.

    #1624/#2721: el formulario necesita las UOM comerciales del articulo para
    no reemplazar una unidad valida por la base conservando la cantidad. La
    fuente unica vive en ``transaction_form_item_catalog``.
    """
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    return transaction_form_item_catalog()


VENTAS_CLIENTE_NUEVO_TEMPLATE = "ventas/cliente_nuevo.html"

_ENDPOINT_CLIENTE = "ventas.ventas_cliente"

_ENDPOINT_PEDIDO_VENTA = "ventas.ventas_pedido_venta"

_ENDPOINT_COTIZACION = "ventas.ventas_cotizacion"

_ENDPOINT_ORDEN_VENTA = "ventas.ventas_orden_venta"

_ENDPOINT_ENTREGA = "ventas.ventas_entrega"

_ENDPOINT_FACTURA_VENTA = "ventas.ventas_factura_venta"

_FORMKEY_SALES_REQUEST = "sales.sales_request"

_FORMKEY_SALES_ORDER = "sales.sales_order"

_FORMKEY_SALES_QUOTATION = "sales.sales_quotation"

_FORMKEY_SALES_INVOICE = "sales.sales_invoice"

_FORMKEY_DELIVERY_NOTE = "sales.delivery_note"

_LABEL_PEDIDO_VENTA = _l("Pedido de Venta")

_LABEL_ORDEN_VENTA = _l("Orden de Venta")

_LABEL_NOTA_ENTREGA = _l("Nota de Entrega")

DOCUMENT_REQUIRES_LINE_MSG = _l("El documento requiere al menos una línea.")

SOLICITUD_CANCELACION_PENDIENTE_MSG = _l("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación).")


@dataclass(frozen=True)
class _DeliveryNoteNewContext:
    """Datos preparados para renderizar el formulario de una nota de entrega nueva."""

    form: Any
    title: str
    order_source: Any
    delivery_source: Any
    from_order_id: str | None
    from_note_id: str | None
    items: list[dict[str, Any]]
    uoms: list[dict[str, Any]]
    warehouses: list[dict[str, Any]]
    transaction_config: dict[str, Any]


def _load_delivery_note_sources(from_order_id: str | None, from_note_id: str | None) -> tuple[Any, Any]:
    """Load optional sales-order and delivery-note sources for the new form.

    El origen aporta compañía, cliente y logística al formulario; se autoriza
    antes de exponer esos metadatos, no solo al confirmar el POST.
    """
    order_source = database.session.get(SalesOrder, from_order_id) if from_order_id else None
    delivery_source = database.session.get(DeliveryNote, from_note_id) if from_note_id else None
    for source in (order_source, delivery_source):
        if source is None:
            continue
        source_company = getattr(source, "company", None)
        if not source_company:
            abort(404)
        # #1332/#2052: la entrega la ejecuta Inventario; el origen solo exige
        # el permiso de creación de Inventario sobre su compañía.
        exige_acceso_compania("inventory", str(source_company), "crear")
    return order_source, delivery_source


def _delivery_note_catalogs(
    selected_company: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Load item, unit, and warehouse selectors for a delivery note."""
    from cacao_accounting.database import Warehouse
    from cacao_accounting.inventario.service import transaction_form_item_catalog

    items = transaction_form_item_catalog()
    uoms = [{"code": uom.code, "name": uom.name} for (uom,) in database.session.execute(database.select(UOM)).all()]
    warehouses = [
        {"code": warehouse.code, "name": warehouse.name}
        for (warehouse,) in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]
    return items, uoms, warehouses


def _build_delivery_note_transaction_config(
    items: list[dict[str, Any]],
    uoms: list[dict[str, Any]],
    warehouses: list[dict[str, Any]],
    initial_source_type: str,
) -> dict[str, Any]:
    """Build the Alpine configuration used by the delivery-note form."""
    return {
        "formKey": _FORMKEY_DELIVERY_NOTE,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items,
        "uoms": uoms,
        "warehouses": warehouses,
        "initialSourceType": initial_source_type,
        "availableSourceTypes": [
            {"value": "sales_order", "label": str(_LABEL_ORDEN_VENTA)},
            {"value": "delivery_note", "label": str(_LABEL_NOTA_ENTREGA)},
        ],
    }


def _delivery_note_transaction_config_with_pricing(
    items: list[dict[str, Any]],
    uoms: list[dict[str, Any]],
    warehouses: list[dict[str, Any]],
    initial_source_type: str,
    *,
    show_pricing: bool,
) -> dict[str, Any]:
    """Build the delivery-note config hiding pricing for non-sales readers."""
    config = _build_delivery_note_transaction_config(items, uoms, warehouses, initial_source_type)
    config["showPricing"] = show_pricing
    return config


def _can_read_sales_company(company: str | None) -> bool:
    """Return whether the current user may read commercial sales data."""
    if not company:
        return False
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("sales"), usuario=current_user.id)
    if getattr(permisos, "administrador", False):
        return True
    return bool(getattr(permisos, "consultar", False) and permisos.tiene_acceso_compania(company))


def _build_delivery_note_new_context() -> _DeliveryNoteNewContext:
    """Prepare form data, catalogs, and source defaults for a new delivery note."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioEntregaVenta

    formulario = FormularioEntregaVenta()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("delivery_note", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(party.id), party.name)
        for (party,) in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    from_order_id = request.args.get("from_order") or request.form.get("from_order")
    from_note_id = request.args.get("from_note") or request.form.get("from_note")
    order_source, delivery_source = _load_delivery_note_sources(from_order_id, from_note_id)
    source_document = order_source or delivery_source
    if source_document:
        selected_company = source_document.company
        formulario.naming_series.choices = _series_choices("delivery_note", selected_company)
    if from_note_id:
        formulario.is_return.data = True
    items, uoms, warehouses = _delivery_note_catalogs(selected_company)
    if from_order_id:
        initial_source_type = "sales_order"
    elif from_note_id:
        initial_source_type = "delivery_note"
    else:
        initial_source_type = ""
    # #1332/#1515: el perfil de Inventario completa la entrega sin recibir
    # precios ni datos comerciales del origen; el backend los resuelve.
    can_read_sales = _can_read_sales_company(getattr(source_document, "company", selected_company))
    transaction_config = _delivery_note_transaction_config_with_pricing(
        items, uoms, warehouses, initial_source_type, show_pricing=can_read_sales
    )
    if source_document:
        from cacao_accounting.document_flow.hydration import prepare_derived_document

        source_type = "delivery_note" if from_note_id else "sales_order"
        proposal = prepare_derived_document(
            source_type,
            str(source_document.id),
            "delivery_note",
            purpose="reuse" if from_note_id else "delivery",
            company=getattr(source_document, "company", selected_company),
            include_lines=False,
            allow_draft=True,
        )
        initial_header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
        initial_header["posting_date"] = str(date.today())
        if can_read_sales:
            initial_header.update(
                {"party": source_document.customer_id or "", "party_label": source_document.customer_name or ""}
            )
        else:
            safe_fields = {
                "company",
                "currency",
                "transaction_currency",
                "posting_date",
                "base_currency",
                "exchange_rate",
                "delivery_date",
                "delivery_place",
            }
            initial_header = {key: value for key, value in initial_header.items() if key in safe_fields}
        transaction_config["initialHeader"] = initial_header
    return _DeliveryNoteNewContext(
        form=formulario,
        title="Nueva Nota de Entrega - " + APPNAME,
        order_source=order_source,
        delivery_source=delivery_source,
        from_order_id=from_order_id,
        from_note_id=from_note_id,
        items=items,
        uoms=uoms,
        warehouses=warehouses,
        transaction_config=transaction_config,
    )


def _load_delivery_note_post_source(from_order: str | None, from_note: str | None) -> Any:
    """Load the source selected when a new delivery note is submitted."""
    source = database.session.get(SalesOrder, from_order) if from_order else None
    return database.session.get(DeliveryNote, from_note) if from_note else source


def _validate_new_delivery_note_source(entrega: DeliveryNote, from_note: str | None) -> None:
    """Validate source-line quantities for a newly created delivery note."""
    if not (from_note or entrega.sales_order_id):
        return
    delivery_items = (
        database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=entrega.id)).scalars().all()
    )
    if from_note:
        _validate_sales_source_link(entrega, "delivery_note", from_note, delivery_items)
    elif entrega.sales_order_id:
        _validate_sales_source_link(entrega, "sales_order", entrega.sales_order_id, delivery_items)


def _handle_delivery_note_new_post() -> ResponseReturnValue:
    """Create a delivery note from submitted form data."""
    posting_date = _parse_date(request.form.get("posting_date"))
    customer_id = request.form.get("customer_id") or None
    from_order = request.form.get("from_order") or None
    from_note = request.form.get("from_note") or None
    source = _load_delivery_note_post_source(from_order, from_note)
    is_return = bool(request.form.get("is_return")) or bool(from_note)
    if from_note and (not source or source.docstatus != 1 or source.is_return or not is_return):
        raise ValueError(_("La devolución debe referenciar una nota de entrega aprobada que no sea devolución."))
    from_order = from_order or getattr(source, "sales_order_id", None)
    company, source_currency = validate_immutable_header(
        source,
        request.form.get("company") or None,
        request.form.get("currency") or request.form.get("transaction_currency") or None,
    )
    # #1332/#2052: el alta de entrega la ejecuta Inventario; el backend
    # resuelve cliente y precio desde el origen sin exigir permisos de Ventas.
    exige_acceso_compania("inventory", company, "crear")
    source_customer_id = getattr(source, "customer_id", None)
    if source_customer_id and customer_id and customer_id != source_customer_id:
        raise ValueError(_("El cliente debe coincidir con el documento origen."))
    customer_id = customer_id or source_customer_id
    customer = _validated_delivery_customer(customer_id, company)
    entrega = DeliveryNote(
        customer_id=customer_id,
        customer_name=customer.name if customer else None,
        company=company,
        transaction_currency=source_currency,
        base_currency=company_currency(company),
        posting_date=posting_date,
        sales_order_id=from_order,
        is_return=is_return,
        reversal_of=from_note,
        remarks=request.form.get("remarks"),
        docstatus=0,
    )
    _copy_sales_logistics(entrega, source, request.form)
    database.session.add(entrega)
    database.session.flush()
    assign_document_identifier(
        document=entrega,
        entity_type="delivery_note",
        posting_date_raw=posting_date,
        naming_series_id=request.form.get("naming_series") or None,
    )
    _total_qty, total = _save_delivery_note_items(entrega.id)
    _validate_new_delivery_note_source(entrega, from_note)
    _set_sales_document_totals(entrega, total)
    log_create(entrega)
    database.session.commit()
    flash(_("Nota de entrega creada correctamente."), "success")
    return redirect(url_for(_ENDPOINT_ENTREGA, note_id=entrega.id))


@ventas.route("/")
@ventas.route("/ventas")
@ventas.route("/sales")
@modulo_activo("sales")
@login_required
def ventas_():
    """Modulo de ventas."""
    from cacao_accounting.company_context import get_active_company

    return render_template(
        "ventas.html",
        company=get_active_company(),
        can_manage_sale_prices=is_sales_price_editor(str(current_user.id)),
    )


@ventas.route("/sales-order/list")
@modulo_activo("sales")
@login_required
def ventas_orden_venta_lista():
    """Listado de ordenes de venta."""
    consulta = _paginate_list(
        SalesOrder,
        (SalesOrder.document_no, SalesOrder.customer_name, SalesOrder.remarks),
    )
    titulo = _("Listado de Ordenes de Venta") + " - " + APPNAME
    return render_template("ventas/orden_venta_lista.html", consulta=consulta, titulo=titulo)


@ventas.route("/sales-request/list")
@modulo_activo("sales")
@login_required
def ventas_pedido_venta_lista():
    """Listado de pedidos de venta."""
    consulta = _paginate_list(
        SalesRequest,
        (SalesRequest.document_no, SalesRequest.customer_name, SalesRequest.remarks),
    )
    titulo = _("Listado de Pedidos de Venta") + " - " + APPNAME
    return render_template("ventas/solicitud_venta_lista.html", consulta=consulta, titulo=titulo)


@ventas.route("/sales-request/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_pedido_venta_nuevo():
    """Formulario para crear un pedido de venta."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioPedidoVenta

    formulario = FormularioPedidoVenta()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("sales_request", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    titulo = _("Nuevo Pedido de Venta") + " - " + APPNAME
    transaction_config = {
        "formKey": _FORMKEY_SALES_REQUEST,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "availableSourceTypes": [],
    }
    if request.method == "POST":
        try:
            customer_id = request.form.get("customer_id") or None
            posting_date = _parse_date(request.form.get("posting_date"))
            company, transaction_currency = validate_immutable_header(
                None,
                request.form.get("company") or None,
                request.form.get("currency") or request.form.get("transaction_currency") or None,
            )
            exige_acceso_compania("sales", company, "crear")
            customer = _validated_customer(customer_id, company)
            pedido = SalesRequest(
                customer_id=customer_id,
                customer_name=customer.name if customer else None,
                company=company,
                transaction_currency=transaction_currency,
                base_currency=company_currency(company),
                posting_date=posting_date,
                remarks=request.form.get("remarks"),
                docstatus=0,
            )
            database.session.add(pedido)
            database.session.flush()
            assign_document_identifier(
                document=pedido,
                entity_type="sales_request",
                posting_date_raw=posting_date,
                naming_series_id=request.form.get("naming_series") or None,
            )
            _total_qty, total = _save_sales_request_items(pedido.id)
            _set_sales_document_totals(pedido, total)
            database.session.commit()
            flash(_("Pedido de venta creado correctamente."), "success")
            return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=pedido.id))
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
    return render_template(
        "ventas/solicitud_venta_nuevo.html",
        form=formulario,
        titulo=titulo,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@ventas.route("/sales-request/<request_id>")
@modulo_activo("sales")
@login_required
def ventas_pedido_venta(request_id: str):
    """Detalle de un pedido de venta."""
    registro = database.session.get(SalesRequest, request_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "consultar")
    items = database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=request_id)).all()
    titulo = (registro.document_no or request_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("sales_request", registro.id)
    return render_template(
        "ventas/solicitud_venta.html", registro=registro, items=items, titulo=titulo, audit_timeline=audit_timeline
    )


@ventas.route("/sales-request/<request_id>/edit", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_pedido_venta_editar(request_id: str):
    """Edita un pedido de venta en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioPedidoVenta

    registro = database.session.get(SalesRequest, request_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)
    formulario = FormularioPedidoVenta(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("sales_request", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]

    if request.method == "POST":
        return _handle_sales_request_update(registro, request.form, _ENDPOINT_PEDIDO_VENTA, request_id)

    lineas = database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=registro.id)).scalars()
    transaction_config = {
        "formKey": _FORMKEY_SALES_REQUEST,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "availableSourceTypes": [],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.customer_id or "",
            "party_label": registro.customer_name or "",
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                **get_target_line_source("sales_request", item.id),
            }
            for item in lineas
        ],
    }
    return render_template(
        "ventas/solicitud_venta_nuevo.html",
        form=formulario,
        titulo=_("Editar Pedido de Venta") + " - " + APPNAME,
        edit=True,
        registro=registro,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@ventas.route("/sales-request/<request_id>/duplicate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_pedido_venta_duplicar(request_id: str):
    """Duplica un pedido de venta como borrador nuevo."""
    origen = database.session.get(SalesRequest, request_id)
    if not origen:
        abort(404)
    _require_sales_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    try:
        customer = _validated_customer(origen.customer_id, origen.company)
    except ValueError as exc:
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))

    duplicado = SalesRequest(
        customer_id=origen.customer_id,
        customer_name=customer.name if customer else None,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        docstatus=0,
    )
    database.session.add(duplicado)
    database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="sales_request",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=origen.id)).scalars():
        linea = SalesRequestItem(
            sales_request_id=duplicado.id,
            item_code=item.item_code,
            item_name=item.item_name,
            description=item.description,
            warehouse=item.warehouse,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
            discount_percentage=item.discount_percentage,
            discount_amount=item.discount_amount,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_sales_document_totals(duplicado, total)
    log_create(duplicado)
    database.session.commit()
    flash(_("Pedido de venta duplicado como nuevo borrador."), "success")
    return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=duplicado.id))


@ventas.route("/sales-request/<request_id>/submit", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_pedido_venta_submit(request_id: str):
    """Aprueba un pedido de venta.

    ``require_party=False`` es intencional: un pedido de venta interno
    puede aprobarse sin cliente asignado. El cliente se asigna al
    convertir en cotizacion u orden de venta.
    """
    registro = database.session.get(SalesRequest, request_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(SalesRequestItem).filter_by(sales_request_id=registro.id)).scalars().all()
        )
        validate_submit_prerequisites(registro, items=items, require_party=False, require_rate_positive=True)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Pedido de venta"):
            return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))
    flash(_("Pedido de venta aprobado."), "success")
    return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))


@ventas.route("/sales-request/<request_id>/cancel", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "anular")
def ventas_pedido_venta_cancel(request_id: str):
    """Cancela un pedido de venta."""
    registro = database.session.get(SalesRequest, request_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    lock_document_flow_document("sales_request", request_id)
    if has_active_source_relations("sales_request", request_id):
        flash(_("No se puede cancelar el pedido de venta porque tiene cotizaciones u órdenes de venta activas."), "danger")
        return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))

        registro.docstatus = 2
        log_cancel(registro)
        revert_relations_for_target("sales_request", request_id)
        refresh_source_caches_for_target("sales_request", request_id)
        database.session.commit()
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))
    flash(_("Pedido de venta cancelado."), "warning")
    return redirect(url_for(_ENDPOINT_PEDIDO_VENTA, request_id=request_id))


@ventas.route("/delivery-note/list")
@modulo_activo(("sales", "inventory"))
@login_required
def ventas_entrega_lista():
    """Listado de notas de entrega."""
    consulta = _paginate_list(
        DeliveryNote,
        (DeliveryNote.document_no, DeliveryNote.customer_name, DeliveryNote.remarks),
        access_modules=("sales", "inventory"),
    )
    titulo = _("Listado de Remisiones de Mercadería Vendida") + " - " + APPNAME
    return render_template(
        "ventas/entrega_lista.html",
        consulta=consulta,
        titulo=titulo,
        can_manage_delivery_notes=_can_manage_delivery_notes(),
    )


@ventas.route("/sales-invoice/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_lista():
    """Listado de facturas de venta."""
    consulta = _paginate_list(
        SalesInvoice,
        (SalesInvoice.document_no, SalesInvoice.customer_name, SalesInvoice.remarks),
        database.select(SalesInvoice).filter_by(document_type="sales_invoice"),
    )
    titulo = _("Listado de Facturas de Venta") + " - " + APPNAME
    return render_template("ventas/factura_venta_lista.html", consulta=consulta, titulo=titulo)


@ventas.route("/sales-invoice/debit-note/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_nota_debito_lista():
    """Listado de notas de débito de venta."""
    consulta = _paginate_list(
        SalesInvoice,
        (SalesInvoice.document_no, SalesInvoice.customer_name, SalesInvoice.remarks),
        database.select(SalesInvoice).filter(
            SalesInvoice.document_type == "sales_debit_note",
            SalesInvoice.is_monetary_adjustment.is_(False),
        ),
    )
    titulo = _("Listado de Notas de Débito de Venta") + " - " + APPNAME
    return render_template(
        "ventas/factura_venta_devolucion_lista.html",
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Débito de Venta"),
        new_button_label=_("Nueva Nota de Débito"),
        page_caption=_("Listado de notas de débito de venta."),
        new_document_type="sales_debit_note",
        document_type="sales_debit_note",
        list_endpoint="ventas.ventas_factura_venta_nota_debito_lista",
    )


@ventas.route("/sales-invoice/return/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_devolucion_lista():
    """Listado de devoluciones y notas de crédito de venta."""
    consulta = _paginate_list(
        SalesInvoice,
        (SalesInvoice.document_no, SalesInvoice.customer_name, SalesInvoice.remarks),
        database.select(SalesInvoice).filter(
            SalesInvoice.document_type.in_(["sales_credit_note", "sales_return"]),
            SalesInvoice.is_monetary_adjustment.is_(False),
        ),
    )
    titulo = _("Listado de Devoluciones de Venta") + " - " + APPNAME
    return render_template(
        "ventas/factura_venta_devolucion_lista.html",
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Devoluciones de Venta"),
        new_button_label=_("Nueva Devolución"),
        page_caption=_("Listado de devoluciones y notas de crédito de venta."),
        new_document_type="sales_return",
        document_type="sales_credit_note",
        list_endpoint="ventas.ventas_factura_venta_devolucion_lista",
    )


@ventas.route("/sales-invoice/credit-note/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_nota_credito_lista():
    """Alias explicito para listado de notas de crédito de venta."""
    return ventas_factura_venta_devolucion_lista()


@ventas.route("/sales-invoice/return/new")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_devolucion_nueva():
    """Redirige al formulario de factura de venta como devolucion (sales_return)."""
    return redirect(url_for("ventas.ventas_factura_venta_nuevo", document_type="sales_return"))


@ventas.route("/sales-invoice/monetary-credit-note/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_nota_credito_monetaria_lista():
    """Listado de notas de crédito monetarias de venta."""
    consulta = _paginate_list(
        SalesInvoice,
        (SalesInvoice.document_no, SalesInvoice.customer_name, SalesInvoice.remarks),
        database.select(SalesInvoice).filter(
            SalesInvoice.document_type == "sales_credit_note",
            SalesInvoice.is_monetary_adjustment.is_(True),
        ),
    )
    titulo = _("Listado de Notas de Crédito de Venta") + " - " + APPNAME
    return render_template(
        "ventas/factura_venta_devolucion_lista.html",
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Crédito de Venta"),
        new_button_label=_("Nueva Nota de Crédito"),
        page_caption=_("Listado de notas de crédito monetarias de venta."),
        new_document_type="sales_credit_note",
        document_type="sales_credit_note",
        new_button_url=url_for("ventas.ventas_factura_venta_nota_credito_monetaria_nueva"),
        list_endpoint="ventas.ventas_factura_venta_nota_credito_monetaria_lista",
    )


@ventas.route("/sales-invoice/monetary-debit-note/list")
@modulo_activo("sales")
@login_required
def ventas_factura_venta_nota_debito_monetaria_lista():
    """Listado de notas de débito monetarias de venta."""
    consulta = _paginate_list(
        SalesInvoice,
        (SalesInvoice.document_no, SalesInvoice.customer_name, SalesInvoice.remarks),
        database.select(SalesInvoice).filter(
            SalesInvoice.document_type == "sales_debit_note",
            SalesInvoice.is_monetary_adjustment.is_(True),
        ),
    )
    titulo = _("Listado de Notas de Débito de Venta") + " - " + APPNAME
    return render_template(
        "ventas/factura_venta_devolucion_lista.html",
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Débito de Venta"),
        new_button_label=_("Nueva Nota de Débito"),
        page_caption=_("Listado de notas de débito monetarias de venta."),
        new_document_type="sales_debit_note",
        document_type="sales_debit_note",
        new_button_url=url_for("ventas.ventas_factura_venta_nota_debito_monetaria_nueva"),
        list_endpoint="ventas.ventas_factura_venta_nota_debito_monetaria_lista",
    )


def _ventas_nota_monetaria_form(document_type: str):
    """Renderiza o procesa el formulario de una nota monetaria de venta."""
    from cacao_accounting.document_flow.service import DocumentFlowError
    from cacao_accounting.monetary_notes import (
        DOCUMENT_TYPE_LABELS,
        create_monetary_note,
        prepare_form_context,
    )
    from cacao_accounting.company_context import get_active_company

    company_codes = _authorized_companies(("sales",))
    if not company_codes:
        preferred = get_active_company(request.values.get("company"))
        if preferred:
            company_codes = {preferred}
    from_invoice_id = request.values.get("from_invoice") or None
    if from_invoice_id:
        source_invoice = database.session.get(SalesInvoice, str(from_invoice_id))
        if source_invoice is not None:
            _require_sales_document_access(source_invoice, "consultar")
            company_codes = company_codes or {str(source_invoice.company)}

    values: Any
    if request.method == "POST" and str(request.form.get("action") or "") == "load":
        # Recarga de facturas: re-render con los valores enviados sin crear la nota.
        values = request.form
    elif request.method == "POST":
        company = str(request.form.get("company") or "").strip()
        try:
            exige_acceso_compania("sales", company, "crear")
            note = create_monetary_note(document_type, request.form, str(current_user.id))
            database.session.commit()
            flash(_("Nota monetaria creada correctamente."), "success")
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=note.id))
        except (ValueError, DocumentFlowError) as exc:
            database.session.rollback()
            flash_error(exc)
        values = request.form
    else:
        values = request.values

    context = prepare_form_context(
        document_type=document_type,
        company_codes=company_codes,
        party_type="customer",
        values=values,
        from_invoice_id=from_invoice_id,
        user_id=str(current_user.id),
    )
    return render_template(
        "monetary_note_form.html",
        titulo=_(DOCUMENT_TYPE_LABELS.get(document_type, document_type)) + " - " + APPNAME,
        cancel_url=url_for("ventas.ventas_factura_venta_lista"),
        **context,
    )


@ventas.route("/sales-invoice/monetary-credit-note/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "crear")
def ventas_factura_venta_nota_credito_monetaria_nueva():
    """Crea una nota de crédito monetaria de venta."""
    return _ventas_nota_monetaria_form("sales_credit_note")


@ventas.route("/sales-invoice/monetary-debit-note/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "crear")
def ventas_factura_venta_nota_debito_monetaria_nueva():
    """Crea una nota de débito monetaria de venta."""
    return _ventas_nota_monetaria_form("sales_debit_note")


@ventas.route("/customer/list")
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "consultar")
def ventas_cliente_lista():
    """Listado de clientes."""
    from cacao_accounting.party_management import filtrar_parties_por_companias

    consulta = _paginate_list(
        Party,
        (Party.code, Party.name, Party.comercial_name, Party.tax_id),
        filtrar_parties_por_companias(
            database.select(Party).filter(Party.is_customer.is_(True)),
            _authorized_companies(("sales",)),
            include_inactive=True,
        ),
        include_status=False,
    )
    authorized = _authorized_companies(("sales",))
    membership_rows = database.session.execute(
        database.select(CompanyParty.party_id, CompanyParty.is_active).where(CompanyParty.company.in_(authorized))
    ).all()
    active_party_ids = {party_id for party_id, active in membership_rows if active}
    inactive_party_ids = {party_id for party_id, _active in membership_rows} - active_party_ids
    titulo = _("Listado de Clientes") + " - " + APPNAME
    return render_template(
        "ventas/cliente_lista.html", consulta=consulta, titulo=titulo, inactive_party_ids=inactive_party_ids
    )


@ventas.route("/customer/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "crear")
def ventas_cliente_nuevo():
    """Formulario para crear un nuevo cliente."""
    from cacao_accounting.ventas.forms import FormularioCliente
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    formulario = FormularioCliente()
    titulo = _("Nuevo Cliente") + " - " + APPNAME
    allowed_companies = set(companias_autorizadas_por_accion("sales", "crear"))
    company_choices = [
        choice for choice in obtener_lista_entidades_por_id_razonsocial() if str(choice[0]) in allowed_companies
    ]
    requested_company = request.values.get("company")
    if requested_company and requested_company not in allowed_companies:
        abort(403)
    selected_company = requested_company or (company_choices[0][0] if company_choices else None)
    if selected_company is None:
        abort(403)
    company_settings_rows = party_company_settings_rows(None, selected_company, role="customer")
    if request.method == "POST":
        if any(company not in allowed_companies for company in request.form.getlist("company") if company):
            abort(403)
        try:
            create_customer(request.form, selected_company=selected_company)
            database.session.commit()
            invalidate_cache("smart-select-master-data")
            return redirect("/sales/customer/list")
        except PermissionError:
            database.session.rollback()
            abort(403)
        except ValueError as exc:
            database.session.rollback()
            company_settings_rows = draft_party_company_settings_rows("customer", request.form)
            flash_error(exc)
            return render_template(
                VENTAS_CLIENTE_NUEVO_TEMPLATE,
                form=formulario,
                titulo=titulo,
                company_choices=company_choices,
                selected_company=selected_company,
                company_settings_rows=company_settings_rows,
                company_scope_module="sales",
                company_scope_action="crear",
                group_label=party_group_label(request.form.get("party_group_id") or None),
            )
    return render_template(
        VENTAS_CLIENTE_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        company_scope_module="sales",
        company_scope_action="crear",
        group_label=party_group_label(request.form.get("party_group_id") or None),
    )


@ventas.route("/customer/<customer_id>")
@modulo_activo("sales")
@login_required
def ventas_cliente(customer_id):
    """Detalle de cliente."""
    from cacao_accounting.party_management import tercero_tiene_vinculo_autorizado

    registro = database.session.execute(
        database.select(Party).filter_by(id=customer_id).filter(Party.is_customer.is_(True))
    ).first()
    if not registro:
        abort(404)
    # #1525: el detalle solo se muestra si el usuario consulta ventas en una
    # de las compañías vinculadas al tercero.
    authorized_companies = _authorized_companies(("sales",))
    if not tercero_tiene_vinculo_autorizado(registro[0].id, authorized_companies, include_inactive=True):
        abort(403)
    titulo = registro[0].name + " - " + APPNAME
    detail = build_party_detail_context(registro[0], authorized_companies)
    return render_template(
        "ventas/cliente.html",
        registro=registro[0],
        detail=detail,
        company_settings_rows=party_company_settings_rows(
            registro[0].id, None, role="customer", authorized_companies=authorized_companies
        ),
        company_settings_form_action=url_for("ventas.ventas_cliente_configuracion_compania", customer_id=registro[0].id),
        company_scope_module="sales",
        company_scope_action="editar",
        titulo=titulo,
    )


@ventas.route("/customer/<customer_id>/company-settings", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_configuracion_compania(customer_id: str):
    """Crea o actualiza la configuracion por compania de un cliente."""
    registro = database.session.execute(
        database.select(Party).filter_by(id=customer_id).filter(Party.is_customer.is_(True))
    ).scalar_one_or_none()
    if not registro:
        abort(404)
    # #1280: el POST procesa compañías presentes y elimina las omitidas;
    # ambas listas exigen permiso de edición por compañía antes de mutar.
    exigir_companias_tercero(registro.id, "sales", request.form.getlist("company"))
    from cacao_accounting.party_master_service import save_party_company_settings

    try:
        save_party_company_settings(customer_id, "customer", request.form)
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Configuración por compañía del cliente guardada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for("ventas.ventas_cliente", customer_id=customer_id) + "#party-company-settings")


@ventas.route("/customer/<customer_id>/edit", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "editar")
def ventas_cliente_editar(customer_id: str):
    """Formulario para editar un cliente."""
    from cacao_accounting.ventas.forms import FormularioCliente
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    cliente = database.session.execute(
        database.select(Party).filter_by(id=customer_id).filter(Party.is_customer.is_(True))
    ).scalar_one_or_none()
    if not cliente:
        abort(404)
    requiere_edicion_tercero(cliente.id, "sales")
    formulario = FormularioCliente(obj=cliente)
    titulo = _("Editar Cliente") + " - " + APPNAME
    allowed_companies = set(companias_autorizadas_por_accion("sales", "editar"))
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
        cliente.id, selected_company, role="customer", authorized_companies=allowed_companies
    )
    if request.method == "POST":
        exigir_companias_tercero(cliente.id, "sales", request.form.getlist("company"))
        try:
            update_customer(cliente, request.form)
            database.session.commit()
            invalidate_cache("smart-select-master-data")
            flash(_("Cliente actualizado correctamente."), "success")
            return redirect(url_for("ventas.ventas_cliente", customer_id=cliente.id))
        except PermissionError:
            database.session.rollback()
            abort(403)
        except ValueError as exc:
            database.session.rollback()
            company_settings_rows = draft_party_company_settings_rows("customer", request.form)
            flash_error(exc)
            return render_template(
                VENTAS_CLIENTE_NUEVO_TEMPLATE,
                form=formulario,
                titulo=titulo,
                edit=True,
                registro=cliente,
                company_choices=company_choices,
                selected_company=selected_company,
                company_settings_rows=company_settings_rows,
                company_scope_module="sales",
                company_scope_action="editar",
                group_label=party_group_label(cliente.party_group_id),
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
        VENTAS_CLIENTE_NUEVO_TEMPLATE,
        form=formulario,
        titulo=titulo,
        edit=True,
        registro=cliente,
        company_choices=company_choices,
        selected_company=selected_company,
        company_settings_rows=company_settings_rows,
        payment_terms=payment_terms,
        company_scope_module="sales",
        company_scope_action="editar",
        group_label=party_group_label(cliente.party_group_id),
    )


@ventas.route("/customer/<customer_id>/contacts", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_contacto_crear(customer_id: str):
    """Crea un contacto para un cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import save_party_contact

    try:
        save_party_contact(customer_id, "sales", request.form)
        database.session.commit()
        flash(_("Contacto agregado correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/customer/<customer_id>/contacts/<link_id>/edit", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_contacto_editar(customer_id: str, link_id: str):
    """Edita un contacto de cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import save_party_contact

    try:
        save_party_contact(customer_id, "sales", request.form, link_id=link_id)
        database.session.commit()
        flash(_("Contacto actualizado correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/customer/<customer_id>/contacts/<link_id>/deactivate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_contacto_desactivar(customer_id: str, link_id: str):
    """Desactiva un contacto de cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import deactivate_party_contact_authorized

    try:
        deactivate_party_contact_authorized(customer_id, link_id, "sales")
        database.session.commit()
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError:
        database.session.rollback()
        abort(404)
    flash(_("Contacto desactivado correctamente."), "success")
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/customer/<customer_id>/addresses", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_direccion_crear(customer_id: str):
    """Crea una direccion para un cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import save_party_address

    try:
        save_party_address(customer_id, "sales", request.form)
        database.session.commit()
        flash(_("Dirección agregada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/customer/<customer_id>/addresses/<link_id>/edit", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_direccion_editar(customer_id: str, link_id: str):
    """Edita una direccion de cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import save_party_address

    try:
        save_party_address(customer_id, "sales", request.form, link_id=link_id)
        database.session.commit()
        flash(_("Dirección actualizada correctamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/customer/<customer_id>/addresses/<link_id>/deactivate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cliente_direccion_desactivar(customer_id: str, link_id: str):
    """Desactiva una direccion de cliente."""
    _party_or_404(customer_id, "customer")
    requiere_edicion_tercero(customer_id, "sales")
    from cacao_accounting.party_master_service import deactivate_party_address_authorized

    try:
        deactivate_party_address_authorized(customer_id, link_id, "sales")
        database.session.commit()
    except PermissionError:
        database.session.rollback()
        abort(403)
    except ValueError:
        database.session.rollback()
        abort(404)
    flash(_("Dirección desactivada correctamente."), "success")
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/sales-order/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "crear")
def ventas_orden_venta_nuevo():
    """Formulario para crear una orden de venta."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioOrdenVenta

    formulario = FormularioOrdenVenta()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("sales_order", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    from_request_id = request.args.get("from_request") or request.form.get("from_request")
    from_quotation_id = request.args.get("from_quotation") or request.form.get("from_quotation")
    solicitud_origen = database.session.get(SalesRequest, from_request_id) if from_request_id else None
    cotizacion_origen = database.session.get(SalesQuotation, from_quotation_id) if from_quotation_id else None
    # #2045: el parámetro "from_order" no tiene consumidor en la ruta de alta;
    # se retira su lectura y el contexto asociado.
    for origen in (solicitud_origen, cotizacion_origen):
        if origen is not None:
            _require_sales_document_access(origen, "consultar")
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    from cacao_accounting.database import Warehouse

    bodegas_disponibles = [
        {"code": w[0].code, "name": w[0].name}
        for w in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]
    titulo = _("Nueva Orden de Venta") + " - " + APPNAME
    initial_source_type = _sales_order_initial_source_type(from_request_id, from_quotation_id)
    source_origen = solicitud_origen or cotizacion_origen
    transaction_config = _build_sales_order_transaction_config(
        items_disponibles, uoms_disponibles, bodegas_disponibles, source_origen, initial_source_type
    )
    if request.method == "POST":
        result = _handle_sales_order_new_post(from_quotation_id, from_request_id)
        if result is not None:
            return result
    return render_template(
        "ventas/orden_venta_nuevo.html",
        form=formulario,
        titulo=titulo,
        solicitud_origen=solicitud_origen,
        cotizacion_origen=cotizacion_origen,
        from_request_id=from_request_id,
        from_quotation_id=from_quotation_id,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        bodegas_disponibles=bodegas_disponibles,
        transaction_config=transaction_config,
    )


def _sales_detail_permissions() -> dict[str, bool]:
    """Devuelve las acciones de venta que el usuario puede ejecutar."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    permisos = Permisos(modulo=obtener_id_modulo_por_nombre("sales"), usuario=current_user.id)
    return {
        "editar": bool(permisos.editar),
        "crear": bool(permisos.crear),
        "autorizar": bool(permisos.autorizar),
        "anular": bool(permisos.anular),
        "cerrar": bool(permisos.cerrar),
    }


@ventas.route("/sales-order/<order_id>")
@modulo_activo("sales")
@login_required
def ventas_orden_venta(order_id):
    """Detalle de orden de venta."""
    registro = database.session.get(SalesOrder, order_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "consultar")
    items = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=order_id)).all()
    titulo = (registro.document_no or order_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("sales_order", registro.id)
    puede_cerrar = registro.docstatus == 1 and registro.status != "closed" and sales_order_is_ready_to_close(registro)
    permisos = _sales_detail_permissions()
    return render_template(
        "ventas/orden_venta.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=audit_timeline,
        can_close=puede_cerrar and permisos["cerrar"],
        can_edit=permisos["editar"],
        can_create=permisos["crear"],
        can_approve=permisos["autorizar"],
        can_cancel=permisos["anular"],
    )


def _sales_header_warehouse(lineas: Sequence[Any]) -> str:
    """Devuelve la primera bodega documentada en las líneas para precargar el header."""
    for item in lineas:
        if item.warehouse:
            return item.warehouse
    return ""


@ventas.route("/sales-order/<order_id>/edit", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_orden_venta_editar(order_id: str):
    """Edita una orden de venta en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioOrdenVenta

    registro = database.session.get(SalesOrder, order_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)
    if registro.stock_reservation_status == "reserved":
        abort(409, description=_("No se puede editar una orden de venta que mantiene una reserva de inventario."))

    formulario = FormularioOrdenVenta(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("sales_order", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    from cacao_accounting.database import Warehouse

    bodegas_disponibles = [
        {"code": w[0].code, "name": w[0].name}
        for w in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]

    if request.method == "POST":
        return _handle_sales_order_update(registro, request.form, _ENDPOINT_ORDEN_VENTA, order_id)

    lineas = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=registro.id)).scalars().all()
    header_warehouse = _sales_header_warehouse(lineas)
    transaction_config = {
        "formKey": _FORMKEY_SALES_ORDER,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "enableLineDiscounts": True,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "showLineWarehouse": True,
        "columns": [{"field": "warehouse", "label": _("Almacén"), "visible": True, "width": 2}],
        "availableSourceTypes": [
            {"value": "sales_request", "label": str(_LABEL_PEDIDO_VENTA)},
            {"value": "sales_quotation", "label": _("Cotización de Venta")},
        ],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.customer_id or "",
            "party_label": registro.customer_name or "",
            "warehouse": header_warehouse,
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "discount_percentage": str(item.discount_percentage or 0),
                "amount": str(item.amount or 0),
                "warehouse": item.warehouse or "",
                **get_target_line_source("sales_order", item.id),
            }
            for item in lineas
        ],
    }
    return render_template(
        "ventas/orden_venta_nuevo.html",
        form=formulario,
        titulo=_("Editar Orden de Venta") + " - " + APPNAME,
        edit=True,
        registro=registro,
        orden_origen=None,
        cotizacion_origen=None,
        from_order_id=None,
        from_quotation_id=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        bodegas_disponibles=bodegas_disponibles,
        transaction_config=transaction_config,
    )


@ventas.route("/sales-order/<order_id>/duplicate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_orden_venta_duplicar(order_id: str):
    """Duplica una orden de venta como borrador nuevo."""
    origen = database.session.get(SalesOrder, order_id)
    if not origen:
        abort(404)
    _require_sales_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    try:
        _validated_customer(origen.customer_id, origen.company)
    except ValueError as exc:
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))

    duplicado = SalesOrder(
        customer_id=origen.customer_id,
        customer_name=origen.customer_name,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        remarks=origen.remarks,
        docstatus=0,
    )
    database.session.add(duplicado)
    database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="sales_order",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=origen.id)).scalars():
        linea = SalesOrderItem(
            sales_order_id=duplicado.id,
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
            warehouse=item.warehouse,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_sales_document_totals(duplicado, total)
    log_create(duplicado)
    database.session.commit()
    flash(_("Orden de venta duplicada como nuevo borrador."), "success")
    return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=duplicado.id))


@ventas.route("/quotation/list")
@ventas.route("/request-for-quotation/list")
@modulo_activo("sales")
@login_required
def ventas_cotizacion_lista():
    """Listado de cotizaciones de venta."""
    consulta = _paginate_list(
        SalesQuotation,
        (SalesQuotation.document_no, SalesQuotation.customer_name, SalesQuotation.remarks),
    )
    titulo = _("Listado de Cotizaciones de Venta") + " - " + APPNAME
    return render_template("ventas/cotizacion_lista.html", consulta=consulta, titulo=titulo)


def _create_sales_quotation_from_request(from_request_id: str | None, source: Any) -> Any | None:
    """Create a quotation from the submitted form and return its redirect."""
    try:
        customer_id = request.form.get("customer_id") or None
        posting_date = _parse_date(request.form.get("posting_date"))
        company, transaction_currency = validate_immutable_header(
            source,
            request.form.get("company") or None,
            request.form.get("currency") or request.form.get("transaction_currency") or None,
        )
        exige_acceso_compania("sales", company, "crear")
        customer = _validated_customer(customer_id, company)
        quotation = SalesQuotation(
            customer_id=customer_id,
            customer_name=customer.name if customer else None,
            sales_request_id=from_request_id or None,
            company=company,
            transaction_currency=transaction_currency,
            base_currency=company_currency(company),
            posting_date=posting_date,
            valid_until=_parse_date(request.form.get("valid_until")) if request.form.get("valid_until") else None,
            remarks=request.form.get("remarks"),
            docstatus=0,
        )
        _copy_sales_logistics(quotation, source, request.form)
        database.session.add(quotation)
        database.session.flush()
        assign_document_identifier(
            document=quotation,
            entity_type="sales_quotation",
            posting_date_raw=posting_date,
            naming_series_id=request.form.get("naming_series") or None,
        )
        _total_qty, total = _save_sales_quotation_items(quotation.id)
        quotation_items = (
            database.session.execute(database.select(SalesQuotationItem).filter_by(sales_quotation_id=quotation.id))
            .scalars()
            .all()
        )
        if from_request_id:
            _validate_sales_source_link(quotation, "sales_request", from_request_id, quotation_items)
        _set_sales_document_totals(quotation, total)
        database.session.commit()
        flash(_("Cotización creada correctamente."), "success")
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation.id))
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return None


@ventas.route("/quotation/new", methods=["GET", "POST"])
@ventas.route("/request-for-quotation/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_cotizacion_nueva():
    """Formulario para crear una cotización de venta."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioCotizacionVenta

    formulario = FormularioCotizacionVenta()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    formulario.naming_series.choices = _series_choices("sales_quotation", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    from_request_id = request.args.get("from_request") or request.form.get("from_request")
    solicitud_origen = database.session.get(SalesRequest, from_request_id) if from_request_id else None
    if solicitud_origen:
        _require_sales_document_access(solicitud_origen, "consultar")
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    titulo = _("Nueva Cotización") + " - " + APPNAME
    transaction_config = {
        "formKey": _FORMKEY_SALES_QUOTATION,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "enableLineDiscounts": True,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "initialSourceType": "sales_request" if from_request_id else "",
        "availableSourceTypes": [{"value": "sales_request", "label": str(_LABEL_PEDIDO_VENTA)}],
    }
    if solicitud_origen:
        transaction_config["initialHeader"] = {
            "company": solicitud_origen.company or "",
            "currency": effective_currency(solicitud_origen) or "",
            "party": getattr(solicitud_origen, "customer_id", None) or "",
            "party_label": getattr(solicitud_origen, "customer_name", None) or "",
            "posting_date": str(date.today()),
            **_sales_logistics_values(solicitud_origen),
        }
    if request.method == "POST":
        response = _create_sales_quotation_from_request(from_request_id, solicitud_origen)
        if response is not None:
            return response
    return render_template(
        "ventas/cotizacion_nuevo.html",
        form=formulario,
        titulo=titulo,
        solicitud_origen=solicitud_origen,
        from_request_id=from_request_id,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@ventas.route("/quotation/<quotation_id>")
@modulo_activo("sales")
@login_required
def ventas_cotizacion(quotation_id: str):
    """Detalle de cotización de venta."""
    from cacao_accounting.document_flow.status import calculate_document_status

    registro = database.session.get(SalesQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "consultar")
    items = database.session.execute(database.select(SalesQuotationItem).filter_by(sales_quotation_id=quotation_id)).all()
    titulo = (registro.document_no or quotation_id) + " - " + APPNAME
    audit_timeline = format_document_timeline("sales_quotation", registro.id)
    return render_template(
        "ventas/cotizacion.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=audit_timeline,
        document_status=calculate_document_status("sales_quotation", registro),
    )


@ventas.route("/sales-quotation/<quotation_id>/edit", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_cotizacion_editar(quotation_id: str):
    """Edita una cotizacion de venta en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioCotizacionVenta

    registro = database.session.get(SalesQuotation, quotation_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioCotizacionVenta(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("sales_quotation", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]

    if request.method == "POST":
        return _handle_sales_quotation_edit_post(registro)

    lineas = database.session.execute(database.select(SalesQuotationItem).filter_by(sales_quotation_id=registro.id)).scalars()
    transaction_config = {
        "formKey": _FORMKEY_SALES_QUOTATION,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "enableLineDiscounts": True,
        "viewKey": "draft",
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "availableSourceTypes": [{"value": "sales_request", "label": str(_LABEL_PEDIDO_VENTA)}],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.customer_id or "",
            "party_label": registro.customer_name or "",
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "discount_percentage": str(item.discount_percentage or 0),
                "discount_amount": str(item.discount_amount or 0),
                "amount": str(item.amount or 0),
                **get_target_line_source("sales_quotation", item.id),
            }
            for item in lineas
        ],
    }
    return render_template(
        "ventas/cotizacion_nuevo.html",
        form=formulario,
        titulo=_("Editar Cotización de Venta") + " - " + APPNAME,
        edit=True,
        registro=registro,
        solicitud_origen=None,
        from_request_id=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
    )


@ventas.route("/sales-quotation/<quotation_id>/duplicate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_cotizacion_duplicar(quotation_id: str):
    """Duplica una cotizacion de venta como borrador nuevo."""
    origen = database.session.get(SalesQuotation, quotation_id)
    if not origen:
        abort(404)
    _require_sales_document_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    try:
        _validated_customer(origen.customer_id, origen.company)
    except ValueError as exc:
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))

    duplicado = SalesQuotation(
        customer_id=origen.customer_id,
        customer_name=origen.customer_name,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        valid_until=origen.valid_until,
        remarks=origen.remarks,
        docstatus=0,
    )
    database.session.add(duplicado)
    database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="sales_quotation",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(
        database.select(SalesQuotationItem).filter_by(sales_quotation_id=origen.id)
    ).scalars():
        linea = SalesQuotationItem(
            sales_quotation_id=duplicado.id,
            item_code=item.item_code,
            item_name=item.item_name,
            qty=item.qty,
            qty_in_base_uom=item.qty_in_base_uom,
            uom=item.uom,
            rate=item.rate,
            amount=item.amount,
            discount_percentage=item.discount_percentage,
            discount_amount=item.discount_amount,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    _set_sales_document_totals(duplicado, total)
    log_create(duplicado)
    database.session.commit()
    flash(_("Cotización de venta duplicada como nuevo borrador."), "success")
    return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=duplicado.id))


@ventas.route("/sales-quotation/<quotation_id>/submit", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_cotizacion_submit(quotation_id: str):
    """Aprueba una cotizacion de venta."""
    registro = database.session.get(SalesQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(SalesQuotationItem).filter_by(sales_quotation_id=registro.id))
            .scalars()
            .all()
        )
        _validate_sales_items_eligible(registro, items)
        validate_submit_prerequisites(
            registro, items=items, require_party=True, require_rate_positive=True, require_amount_nonzero=True
        )
        if registro.sales_request_id:
            _validate_sales_source_link(registro, "sales_request", registro.sales_request_id, items)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Cotización de venta"):
            return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))

        registro.docstatus = 1
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))
    flash(_("Cotizacion de venta aprobada."), "success")
    return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))


@ventas.route("/sales-quotation/<quotation_id>/cancel", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "anular")
def ventas_cotizacion_cancel(quotation_id: str):
    """Cancela una cotización de venta."""
    registro = database.session.get(SalesQuotation, quotation_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    lock_document_flow_document("sales_quotation", quotation_id)
    if has_active_source_relations("sales_quotation", quotation_id):
        flash(_("No se puede cancelar la cotización de venta porque tiene órdenes de venta activas."), "danger")
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))

        registro.docstatus = 2
        log_cancel(registro)
        revert_relations_for_target("sales_quotation", quotation_id)
        refresh_source_caches_for_target("sales_quotation", quotation_id)
        database.session.commit()
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))
    flash(_("Cotización de venta cancelada."), "warning")
    return redirect(url_for(_ENDPOINT_COTIZACION, quotation_id=quotation_id))


@ventas.route("/sales-order/<order_id>/submit", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_orden_venta_submit(order_id: str):
    """Aprueba una orden de venta y reserva inventario de forma atómica."""
    registro = database.session.get(SalesOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=registro.id)).scalars().all()
        for item in items:
            item_obj = _item_by_code(item.item_code)
            if not item_obj or not item_obj.is_active or not item_obj.is_sale_item:
                raise ValueError(_("El item %(item)s no está habilitado para venta.") % {"item": item.item_code})
        validate_submit_prerequisites(
            registro, items=items, require_party=True, require_rate_positive=True, require_amount_nonzero=True
        )
        if registro.sales_quotation_id:
            _validate_sales_source_link(registro, "sales_quotation", registro.sales_quotation_id, items)
        _validate_sales_order_source_capacities(registro, items)
        if not getattr(registro, "is_return", False):
            _validate_credit_limit_and_overdue(
                registro.company, registro.customer_id, registro.grand_total or Decimal("0"), current_document=registro
            )
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Orden de venta"):
            return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))

        # Atomic transaction: stock reservation must succeed or entire submission rolls back
        with database.session.begin_nested():
            registro = _validate_and_reserve_stock_for_sales_order(registro)
            registro.docstatus = 1
            log_submit(registro)
        database.session.commit()
        flash(_("Orden de venta aprobada con reserva de inventario."), "success")
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))


@ventas.route("/sales-order/<order_id>/cancel", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "anular")
def ventas_orden_venta_cancel(order_id: str):
    """Cancela una orden de venta y libera la reserva de inventario."""
    registro = database.session.get(SalesOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "anular")
    registro = _lock_sales_order_for_reservation(order_id)
    if registro is None:
        abort(404)
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    if has_active_source_relations("sales_order", order_id):
        flash(_("No se puede cancelar la orden de venta porque tiene notas de entrega o facturas activas."), "danger")
        return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(registro)
            database.session.commit()
            flash(str(SOLICITUD_CANCELACION_PENDIENTE_MSG), "info")
            return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))

        _release_reservation_for_sales_order(registro)
        registro.docstatus = 2
        log_cancel(registro)
        revert_relations_for_target("sales_order", order_id)
        refresh_source_caches_for_target("sales_order", order_id)
        database.session.commit()
    except (ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))
    flash(_("Orden de venta cancelada y reserva liberada."), "warning")
    return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))


@ventas.route("/sales-order/<order_id>/close", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_orden_venta_close(order_id: str):
    """Cierra manualmente una orden de venta cuyas lineas fueron entregadas o facturadas."""
    registro = database.session.get(SalesOrder, order_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    registro = _lock_sales_order_for_reservation(order_id)
    if registro is None:
        abort(404)
    if registro.docstatus != 1 or registro.status == "closed":
        abort(400)
    if not sales_order_is_ready_to_close(registro):
        flash(
            _("La Orden de Venta requiere Notas de Entrega o Facturas aprobadas para todas sus lineas."),
            "danger",
        )
        return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))
    close_reason = "Orden de Venta cerrada manualmente."
    close_document_balances(
        source_type="sales_order",
        source_id=registro.id,
        target_type="delivery_note",
        reason=close_reason,
    )
    close_document_balances(
        source_type="sales_order",
        source_id=registro.id,
        target_type="sales_invoice",
        reason=close_reason,
    )
    _release_reservation_for_closed_sales_order(registro)
    before = {"status": registro.status}
    registro.status = "closed"
    log_update(registro, before=before, after={"status": registro.status})
    order_items = {
        item.id: item
        for item in database.session.execute(database.select(SalesOrderItem).filter_by(sales_order_id=registro.id))
        .scalars()
        .all()
    }
    for item_id, reason in sorted(sales_order_line_closure_reasons(registro).items()):
        item = order_items.get(item_id)
        label = (item.item_code or item.id) if item else item_id
        log_update(registro, before={"line": label}, after={"closure_reason": reason})
    database.session.commit()
    flash(_("Orden de Venta cerrada correctamente."), "success")
    return redirect(url_for(_ENDPOINT_ORDEN_VENTA, order_id=order_id))


@ventas.route("/delivery-note/new", methods=["GET", "POST"])
@modulo_activo(("sales", "inventory"))
@login_required
@verifica_permiso("inventory", "crear")
def ventas_entrega_nuevo():
    """Formulario para crear una nota de entrega."""
    context = _build_delivery_note_new_context()
    if request.method == "POST":
        try:
            return _handle_delivery_note_new_post()
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
    return render_template(
        "ventas/entrega_nuevo.html",
        form=context.form,
        titulo=context.title,
        orden_origen=context.order_source,
        entrega_origen=context.delivery_source,
        from_order_id=context.from_order_id,
        from_note_id=context.from_note_id,
        items_disponibles=context.items,
        uoms_disponibles=context.uoms,
        bodegas_disponibles=context.warehouses,
        transaction_config=context.transaction_config,
    )


@ventas.route("/delivery-note/<note_id>")
@modulo_activo(("sales", "inventory"))
@login_required
def ventas_entrega(note_id):
    """Detalle de nota de entrega."""
    registro = database.session.get(DeliveryNote, note_id)
    if not registro:
        abort(404)
    _require_delivery_note_access(registro)
    items = database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=note_id)).all()
    titulo = (registro.document_no or note_id) + " - " + APPNAME
    return render_template(
        "ventas/entrega.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=format_document_timeline("delivery_note", registro.id),
    )


@ventas.route("/delivery-note/<note_id>/edit", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
def ventas_entrega_editar(note_id: str):
    """Edita una nota de entrega en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.database import NamingSeries, Warehouse
    from cacao_accounting.ventas.forms import FormularioEntregaVenta

    registro = database.session.get(DeliveryNote, note_id)
    if not registro:
        abort(404)
    _require_delivery_note_access(registro, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioEntregaVenta(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("delivery_note", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles = _item_catalog_for_transaction_form()
    uoms_disponibles = [{"code": u[0].code, "name": u[0].name} for u in database.session.execute(database.select(UOM)).all()]
    # INV-03: Filtrar almacenes por compañía usando WarehouseCompanyAccount
    bodegas_disponibles = [
        {"code": w[0].code, "name": w[0].name}
        for w in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]

    if request.method == "POST":
        return _handle_delivery_note_edit_post(registro)

    lineas = list(
        database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=registro.id)).scalars()
    )
    naming_series = database.session.get(NamingSeries, registro.naming_series_id) if registro.naming_series_id else None
    from cacao_accounting.document_flow.currency_resolver import company_functional_currency

    transaction_config = {
        "formKey": _FORMKEY_DELIVERY_NOTE,
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "availableSourceTypes": [{"value": "sales_order", "label": str(_LABEL_ORDEN_VENTA)}],
        "initialHeader": {
            "company": registro.company or "",
            "naming_series": registro.naming_series_id or "",
            "naming_series_label": naming_series.name if naming_series else "",
            "currency": registro.transaction_currency or company_functional_currency(selected_company) or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.customer_id or "",
            "party_label": registro.customer_name or "",
            "from_warehouse": next((item.warehouse for item in lineas if item.warehouse), ""),
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "amount": str(item.amount or 0),
                "warehouse": item.warehouse or "",
                "batch_id": item.batch_id or "",
                "serial_no": item.serial_no or "",
                **get_target_line_source("delivery_note", item.id),
            }
            for item in lineas
        ],
    }
    return render_template(
        "ventas/entrega_nuevo.html",
        form=formulario,
        titulo=_("Editar Nota de Entrega") + " - " + APPNAME,
        edit=True,
        registro=registro,
        orden_origen=None,
        from_order_id=None,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        bodegas_disponibles=bodegas_disponibles,
        transaction_config=transaction_config,
    )


def _copy_active_sales_document_relations(
    source_id: str,
    target_id: str,
    target_company: str | None,
    item_ids: dict[str, str],
    *,
    exclude_source_types: set[str] | None = None,
) -> None:
    """Copia relaciones activas de línea al borrador duplicado de ventas."""
    excluded = exclude_source_types or set()
    relations = (
        database.session.execute(
            database.select(DocumentRelation)
            .filter_by(target_id=source_id, status="active")
            .order_by(DocumentRelation.created.asc(), DocumentRelation.id.asc())
        )
        .scalars()
        .all()
    )
    for relation in relations:
        if relation.source_type in excluded:
            continue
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


@ventas.route("/delivery-note/<note_id>/duplicate", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def ventas_entrega_duplicar(note_id: str):
    """Duplica una nota de entrega como borrador nuevo."""
    origen = database.session.get(DeliveryNote, note_id)
    if not origen:
        abort(404)
    _require_delivery_note_access(origen, "crear")
    if origen.docstatus == 2:
        abort(400)

    try:
        _validated_delivery_customer(origen.customer_id, origen.company)
    except ValueError as exc:
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))

    duplicado = DeliveryNote(
        customer_id=origen.customer_id,
        customer_name=origen.customer_name,
        company=origen.company,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        posting_date=origen.posting_date,
        sales_order_id=origen.sales_order_id,
        is_return=origen.is_return,
        reversal_of=origen.reversal_of,
        remarks=origen.remarks,
        docstatus=0,
    )
    database.session.add(duplicado)
    database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="delivery_note",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    item_ids: dict[str, str] = {}
    for item in database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=origen.id)).scalars():
        linea = DeliveryNoteItem(
            delivery_note_id=duplicado.id,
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
            warehouse=item.warehouse,
            batch_id=item.batch_id,
            serial_no=item.serial_no,
        )
        database.session.add(linea)
        database.session.flush()
        item_ids[item.id] = linea.id
        total += item.amount or Decimal("0")
    _copy_active_sales_document_relations(origen.id, duplicado.id, duplicado.company, item_ids)
    _set_sales_document_totals(duplicado, total)
    log_create(duplicado)
    database.session.commit()
    flash(_("Nota de entrega duplicada como nuevo borrador."), "success")
    return redirect(url_for(_ENDPOINT_ENTREGA, note_id=duplicado.id))


@ventas.route("/delivery-note/<note_id>/submit", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "autorizar")
def ventas_entrega_submit(note_id: str):
    """Aprueba una nota de entrega y libera la reserva de inventario.

    ``submit_document(registro)`` ejecuta la cadena de posting que
    decrementa ``actual_qty`` en StockBin via ``_upsert_stock_bin``
    en posting.py. La reduccion de ``actual_qty`` no ocurre aqui
    directamente, sino dentro del motor de posting.
    """
    registro = database.session.get(DeliveryNote, note_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = (
            database.session.execute(database.select(DeliveryNoteItem).filter_by(delivery_note_id=registro.id)).scalars().all()
        )
        _validate_sales_items_eligible(registro, items)
        _validate_delivery_customer_source(registro, registro.customer_id)
        validate_submit_prerequisites(
            registro,
            items=items,
            require_party=True,
            require_warehouse=True,
            require_rate_positive=True,
            require_amount_nonzero=True,
        )
        _validate_delivery_note_submit_source(registro, items)
        _validate_sales_invoice_line_amounts(registro, items)
        _validate_delivery_quantities_against_so(note_id)
        from cacao_accounting.inventario.service import validate_batch_serial_draft

        validate_batch_serial_draft(items)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Nota de entrega"):
            return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))

        submit_document(registro)  # type: ignore[misc]
        refresh_source_caches_for_target("delivery_note", registro.id)
        _release_reservation_for_delivery_note(registro)
        log_submit(registro)
        database.session.commit()
        flash(_("Nota de entrega aprobada."), "success")
    except ValueError as exc:
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))


@ventas.route("/delivery-note/<note_id>/cancel", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "anular")
def ventas_entrega_cancel(note_id: str):
    """Cancela una nota de entrega y restaura la reserva de inventario."""
    registro = database.session.get(DeliveryNote, note_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(_("Debe indicar el motivo de la anulación."), "danger")
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))
    lock_document_flow_document("delivery_note", note_id)
    if has_active_source_relations("delivery_note", note_id):
        flash(_("No se puede cancelar la nota de entrega porque tiene facturas de venta activas."), "danger")
        return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))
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
            return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))

        _execute_delivery_note_cancellation(
            registro,
            note_id,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )
        flash(_("Nota de entrega cancelada."), "warning")
    except (PostingError, ValueError, SQLAlchemyError) as exc:  # type: ignore[misc]
        database.session.rollback()
        flash_error(exc)
    return redirect(url_for(_ENDPOINT_ENTREGA, note_id=note_id))


_SALES_INVOICE_FORM_HEADER_FIELDS: dict[str, tuple[str, ...]] = {
    "company": ("company",),
    "naming_series": ("naming_series",),
    "posting_date": ("posting_date",),
    "party": ("customer_id",),
    "warehouse": ("warehouse",),
    "remarks": ("remarks",),
}

_SALES_INVOICE_FORM_LINE_FIELDS = (
    "item_code",
    "item_name",
    "description",
    "uom",
    "qty",
    "rate",
    "discount_percentage",
    "amount",
    "batch_id",
    "serial_no",
    "warehouse",
    "cost_center",
    "unit",
    "project",
    "remarks",
    "source_type",
    "source_id",
    "source_item_id",
)


def _sales_invoice_rejected_header(formulario) -> dict[str, str]:
    """Restaura el encabezado enviado con las claves que consume transactionForm.

    El formulario publica ``currency`` y ``customer_id``, pero ``transaction-form.js``
    mantiene el estado en ``header.currency`` y ``header.party``. Sin esta traducción
    un rechazo de validación vacía ambos campos aunque el usuario los haya capturado.
    """
    header: dict[str, str] = {}
    for target, names in _SALES_INVOICE_FORM_HEADER_FIELDS.items():
        value = next((request.form[name] for name in names if name in request.form), "")
        if value:
            header[target] = value
    currency = request.form.get("transaction_currency") or request.form.get("currency") or ""
    if currency:
        header["currency"] = currency
    customer_id = header.get("party")
    if customer_id:
        customer = database.session.get(Party, customer_id)
        header["party_type"] = "customer"
        header["party_label"] = customer.name if customer else ""
    series = header.get("naming_series")
    if series:
        header["naming_series_label"] = dict(formulario.naming_series.choices).get(series, "")
    return header


def _sales_invoice_rejected_lines() -> list[dict[str, str]]:
    """Reconstruye las líneas enviadas para volver a mostrarlas tras un rechazo."""
    indexes = sorted(
        {
            key.rsplit("_", 1)[1]
            for key in request.form
            if "_" in key and key.rsplit("_", 1)[1].isdigit() and key.rsplit("_", 1)[0] in _SALES_INVOICE_FORM_LINE_FIELDS
        },
        key=int,
    )
    return [
        {field: request.form.get(f"{field}_{index}", "") for field in _SALES_INVOICE_FORM_LINE_FIELDS} for index in indexes
    ]


@ventas.route("/sales-invoice/new", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "crear")
def ventas_factura_venta_nuevo():
    """Formulario para crear una factura de venta."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioFacturaVenta

    formulario = FormularioFacturaVenta()
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    requested_company = request.values.get("company") or (
        formulario.company.choices[0][0] if formulario.company.choices else None
    )
    src = _sales_invoice_sources_and_type(formulario)
    source_origen = src["orden_origen"] or src["entrega_origen"] or src["factura_origen"]
    company_id = ensure_company(source_origen, requested_company)
    formulario.naming_series.choices = _series_choices("sales_invoice", company_id)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]

    items_disponibles, uoms_disponibles = _sales_invoice_catalogs()
    titulo = _("Nueva Factura de Venta") + " - " + APPNAME
    initial_source_type = ""
    if src["from_order_id"]:
        initial_source_type = "sales_order"
    elif src["from_note_id"]:
        initial_source_type = "delivery_note"
    elif src["from_invoice_id"]:
        initial_source_type = "sales_invoice"

    bodegas_disponibles = [
        {"code": warehouse.code, "name": warehouse.name}
        for (warehouse,) in database.session.execute(database.select(Warehouse).filter_by(company=company_id)).all()
    ]

    transaction_config = {
        "formKey": _FORMKEY_SALES_INVOICE,
        "documentType": src["document_type"],
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "enableLineDiscounts": True,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "initialSourceType": initial_source_type,
        "availableSourceTypes": [
            {"value": "sales_order", "label": str(_LABEL_ORDEN_VENTA)},
            {"value": "delivery_note", "label": str(_LABEL_NOTA_ENTREGA)},
            {"value": "sales_invoice", "label": _(FACTURA_DE_VENTA)},
        ],
        "initialHeader": {"company": company_id or "", "posting_date": str(date.today()), "warehouse": ""},
    }
    if source_origen:
        from cacao_accounting.document_flow.hydration import prepare_derived_document

        source_type = "sales_invoice"
        purpose = "return"
        if src["from_order_id"]:
            source_type = "sales_order"
            purpose = "billing"
        elif src["from_note_id"]:
            source_type = "delivery_note"
            purpose = "billing"
        proposal = prepare_derived_document(
            source_type,
            str(source_origen.id),
            src["document_type"],
            purpose=purpose,
            company=company_id or getattr(source_origen, "company", None),
            include_lines=False,
            allow_draft=True,
        )
        header = {key: value for key, value in proposal["header"].items() if value not in (None, "")}
        header["posting_date"] = str(date.today())
        transaction_config["initialHeader"] = header
    if request.method == "POST":
        response = _create_sales_invoice_from_form()
        if response is not None:
            return response
        transaction_config["initialHeader"] = {
            **transaction_config.get("initialHeader", {}),
            **_sales_invoice_rejected_header(formulario),
        }
        rejected_lines = _sales_invoice_rejected_lines()
        if rejected_lines:
            transaction_config["initialLines"] = rejected_lines
    return render_template(
        "ventas/factura_venta_nuevo.html",
        form=formulario,
        titulo=titulo,
        orden_origen=src["orden_origen"],
        entrega_origen=src["entrega_origen"],
        factura_origen=src["factura_origen"],
        from_order_id=src["from_order_id"],
        from_note_id=src["from_note_id"],
        from_invoice_id=src["from_invoice_id"],
        from_return_id=src["from_return_id"],
        document_type=src["document_type"],
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        bodegas_disponibles=bodegas_disponibles,
        update_inventory_checked=formulario.update_inventory.data,
        allow_invoice_without_stock=company_allows_invoice_without_stock(company_id),
        defer_delivery_checked=False,
    )


SALES_DOCUMENT_TYPE_LABELS = {
    "sales_invoice": _l(FACTURA_DE_VENTA),
    "sales_credit_note": _l("Nota de Crédito de Venta"),
    "sales_debit_note": _l("Nota de Débito de Venta"),
    "sales_return": _l("Devolución de Venta"),
}


def _sales_document_type_label(registro: SalesInvoice) -> str:
    """Devuelve la etiqueta localizada del tipo documental real."""
    return str(SALES_DOCUMENT_TYPE_LABELS.get(registro.document_type or "sales_invoice", _l("Documento de Venta")))


@ventas.route("/sales-invoice/<invoice_id>")
@modulo_activo("sales")
@login_required
def ventas_factura_venta(invoice_id):
    """Detalle de factura de venta."""
    registro = database.session.get(SalesInvoice, invoice_id)
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "consultar")
    items = database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=invoice_id)).all()
    titulo = (registro.document_no or invoice_id) + " - " + APPNAME
    audit_timeline = format_document_timeline(registro.document_type or "sales_invoice", registro.id)
    permisos = _sales_detail_permissions()
    pending_delivery = (
        sales_invoice_pending_delivery_lines(registro) if registro.docstatus == 1 and registro.update_inventory else []
    )
    return render_template(
        "ventas/factura_venta.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=audit_timeline,
        document_type_label=_sales_document_type_label(registro),
        can_edit=permisos["editar"],
        can_create=permisos["crear"],
        can_approve=permisos["autorizar"],
        can_cancel=permisos["anular"],
        pending_delivery=pending_delivery,
        delivery_pending=bool(pending_delivery),
    )


def _validate_sales_invoice_editable(registro: SalesInvoice | None) -> SalesInvoice:
    if not registro:
        abort(404)
    _require_sales_document_access(registro, "editar")
    if getattr(registro, "is_monetary_adjustment", False):
        abort(400, description=_("Las notas monetarias no se editan ni duplican con el formulario estándar."))
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)
    return registro


def _build_sales_invoice_edit_config(
    registro: SalesInvoice,
    items_disponibles: list[dict[str, Any]],
    uoms_disponibles: list[dict[str, Any]],
    bodegas_disponibles: list[dict[str, Any]],
) -> dict[str, Any]:
    lineas = (
        database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=registro.id)).scalars().all()
    )
    header_warehouse = _sales_header_warehouse(lineas)
    return {
        "formKey": _FORMKEY_SALES_INVOICE,
        "documentType": registro.document_type or "sales_invoice",
        "canEditPrices": is_sales_price_editor(str(current_user.id)),
        "enableLineDiscounts": True,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "availableSourceTypes": [
            {"value": "sales_order", "label": str(_LABEL_ORDEN_VENTA)},
            {"value": "delivery_note", "label": str(_LABEL_NOTA_ENTREGA)},
            {"value": "sales_invoice", "label": _(FACTURA_DE_VENTA)},
        ],
        "initialHeader": {
            "company": registro.company or "",
            "currency": registro.transaction_currency or "",
            "posting_date": str(registro.posting_date or ""),
            "remarks": registro.remarks or "",
            "party": registro.customer_id or "",
            "party_label": registro.customer_name or "",
            "warehouse": header_warehouse,
        },
        "initialLines": [
            {
                "item_code": item.item_code,
                "item_name": item.item_name,
                "qty": str(item.qty),
                "uom": item.uom or "",
                "rate": str(item.rate or 0),
                "discount_percentage": str(item.discount_percentage or 0),
                "discount_amount": str(item.discount_amount or 0),
                "amount": str(item.amount or 0),
                "warehouse": item.warehouse or "",
                "batch_id": item.batch_id or "",
                "serial_no": item.serial_no or "",
                **get_target_line_source("sales_invoice", item.id),
            }
            for item in lineas
        ],
    }


@ventas.route("/sales-invoice/<invoice_id>/edit", methods=["GET", "POST"])
@modulo_activo("sales")
@login_required
def ventas_factura_venta_editar(invoice_id: str):
    """Edita una factura de venta en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.ventas.forms import FormularioFacturaVenta

    raw_registro = database.session.get(SalesInvoice, invoice_id)
    registro = _validate_sales_invoice_editable(raw_registro)

    formulario = FormularioFacturaVenta(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("sales_invoice", selected_company)
    formulario.customer_id.choices = [("", "")] + [
        (str(p[0].id), p[0].name)
        for p in database.session.execute(database.select(Party).filter(Party.is_customer.is_(True))).all()
    ]
    items_disponibles, uoms_disponibles = _sales_invoice_catalogs()
    bodegas_disponibles = [
        {"code": warehouse.code, "name": warehouse.name}
        for (warehouse,) in database.session.execute(database.select(Warehouse).filter_by(company=selected_company)).all()
    ]

    if request.method == "POST":
        return _handle_sales_invoice_edit_post(registro)

    transaction_config = _build_sales_invoice_edit_config(registro, items_disponibles, uoms_disponibles, bodegas_disponibles)
    document_type = registro.document_type or "sales_invoice"
    formulario.is_return.data = document_type == "sales_credit_note"
    return render_template(
        "ventas/factura_venta_nuevo.html",
        form=formulario,
        titulo=_("Editar Factura de Venta") + " - " + APPNAME,
        edit=True,
        registro=registro,
        orden_origen=None,
        entrega_origen=None,
        factura_origen=None,
        from_order_id=None,
        from_note_id=None,
        from_invoice_id=None,
        from_return_id=None,
        document_type=document_type,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        transaction_config=transaction_config,
        bodegas_disponibles=bodegas_disponibles,
        update_inventory_checked=registro.update_inventory,
        allow_invoice_without_stock=company_allows_invoice_without_stock(selected_company),
        defer_delivery_checked=registro.defer_delivery,
    )


@ventas.route("/sales-invoice/<invoice_id>/duplicate", methods=["POST"])
@modulo_activo("sales")
@login_required
def ventas_factura_venta_duplicar(invoice_id: str):
    """Duplica una factura de venta como borrador nuevo."""
    origen = database.session.get(SalesInvoice, invoice_id)
    if not origen:
        abort(404)
    _require_sales_document_access(origen, "crear")
    if getattr(origen, "is_monetary_adjustment", False):
        abort(400, description=_("Las notas monetarias no se editan ni duplican con el formulario estándar."))
    if origen.docstatus == 2:
        abort(400)

    try:
        _validated_customer(origen.customer_id, origen.company)
    except ValueError as exc:
        flash_error(exc)
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))

    config = database.session.execute(
        database.select(SalesMatchingConfig).filter_by(company=origen.company)
    ).scalar_one_or_none()
    non_positive = origen.document_type in {"sales_credit_note", "sales_debit_note", "sales_return"} or origen.is_return
    if config and not non_positive:
        if config.matching_type == "3-way":
            flash_error(_("La modalidad 3-way no permite duplicar facturas positivas."))
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
        if config.require_sales_order:
            invoice_lines = set(
                database.session.execute(database.select(SalesInvoiceItem.id).filter_by(sales_invoice_id=origen.id)).scalars()
            )
            linked_lines = set(
                database.session.execute(
                    database.select(DocumentRelation.target_item_id).where(
                        DocumentRelation.source_type == "sales_order",
                        DocumentRelation.source_id == origen.sales_order_id,
                        DocumentRelation.target_type == "sales_invoice",
                        DocumentRelation.target_id == origen.id,
                        DocumentRelation.target_item_id.is_not(None),
                        DocumentRelation.status == "active",
                    )
                ).scalars()
            )
            if not origen.sales_order_id or not invoice_lines or not invoice_lines.issubset(linked_lines):
                flash_error(_("La factura no tiene una Orden de Venta vinculada y no puede duplicarse en esta modalidad."))
                return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))

    duplicado = SalesInvoice(
        customer_id=origen.customer_id,
        customer_name=origen.customer_name,
        company=origen.company,
        posting_date=origen.posting_date,
        document_type=origen.document_type,
        is_return=origen.is_return,
        remarks=origen.remarks,
        docstatus=0,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        tax_template_id=origen.tax_template_id,
        update_inventory=origen.update_inventory,
        sales_order_id=None,
        delivery_note_id=None,
        reversal_of=origen.reversal_of,
    )
    database.session.add(duplicado)
    database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="sales_invoice",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    item_ids: dict[str, str] = {}
    for item in database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=origen.id)).scalars():
        linea = SalesInvoiceItem(
            sales_invoice_id=duplicado.id,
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
            warehouse=getattr(item, "warehouse", None),
            batch_id=item.batch_id,
            serial_no=item.serial_no,
            income_account_id=getattr(item, "income_account_id", None),
        )
        database.session.add(linea)
        database.session.flush()
        item_ids[item.id] = linea.id
        total += item.amount or Decimal("0")
    # #1618: el duplicado es un borrador independiente; no conserva vínculos
    # de origen para evitar re-consumo de cantidades al enviar.

    from cacao_accounting.fiscal_persistence_service import copy_document_fiscal_snapshot

    copy_document_fiscal_snapshot(
        source_document_type=origen.document_type or "sales_invoice",
        source_document_id=origen.id,
        target_document_type=duplicado.document_type or "sales_invoice",
        target_document_id=duplicado.id,
    )
    duplicado.total = total
    duplicado.base_total = origen.base_total
    duplicado.grand_total = origen.grand_total
    duplicado.base_grand_total = origen.base_grand_total
    duplicado.outstanding_amount = origen.grand_total
    duplicado.base_outstanding_amount = origen.base_grand_total
    log_create(duplicado)
    database.session.commit()
    flash(_("Factura de venta duplicada como nuevo borrador."), "success")
    return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=duplicado.id))


def _invoice_defer_delivery_choice(registro: SalesInvoice) -> bool:
    """Normaliza la elección explícita de facturar ahora y entregar después.

    El detalle de la factura envía el documento sin este campo: en ese caso se
    conserva la elección ya persistida en el borrador.
    """
    if "defer_delivery" not in request.form:
        return bool(registro.defer_delivery)
    return (
        request.form.get("defer_delivery") == "1"
        and bool(registro.update_inventory)
        and not registro.is_return
        and registro.document_type not in ("sales_credit_note", "sales_debit_note", "sales_return")
    )


def _complete_invoice_delivery(registro: SalesInvoice) -> None:
    """Completa la entrega automática o deja constancia de la pendiente."""
    if not registro.update_inventory or registro.is_return or registro.document_type == "sales_debit_note":
        return
    if not sales_invoice_pending_delivery_lines(registro):
        return
    if registro.defer_delivery:
        flash(
            _("Pendiente de entrega: la factura se contabilizó y puede generar la Nota de Entrega desde el detalle."),
            "warning",
        )
        return
    dn = _create_delivery_note_from_invoice(registro)
    if dn is not None:
        flash(
            _("Se ha creado y aprobado la Nota de Entrega %(document)s asociada a esta factura.")
            % {"document": dn.document_no or dn.id},
            "info",
        )


@ventas.route("/sales-invoice/<invoice_id>/submit", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_factura_venta_submit(invoice_id: str):
    """Aprueba una factura de venta."""
    registro = database.session.get(SalesInvoice, invoice_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    if getattr(registro, "is_monetary_adjustment", False):
        try:
            from cacao_accounting.monetary_notes import validate_monetary_note_for_submission
            from cacao_accounting.approval_engine import ApprovalEngine

            validate_monetary_note_for_submission(registro)
            if ApprovalEngine.handle_submission(registro, current_user, "Nota monetaria"):
                return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
            submit_document(registro)  # type: ignore[misc]
            refresh_source_caches_for_target(registro.document_type or "sales_invoice", registro.id)
            log_submit(registro)
            database.session.commit()
        except ValueError as exc:
            database.session.rollback()
            flash(_(str(exc)), "danger")
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
        flash(_("Nota monetaria aprobada y contabilizada."), "success")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
    warnings: list[str] = []
    stock_warnings: list[str] = []
    try:
        validate_sales_invoice_document_type(registro.document_type)
        items = (
            database.session.execute(database.select(SalesInvoiceItem).filter_by(sales_invoice_id=registro.id)).scalars().all()
        )
        _validate_sales_items_eligible(registro, items)
        registro.defer_delivery = _invoice_defer_delivery_choice(registro)
        validate_submit_prerequisites(
            registro,
            items=items,
            require_party=True,
            require_warehouse=bool(registro.update_inventory) and registro.document_type != "sales_debit_note",
            require_rate_positive=True,
            require_amount_nonzero=True,
        )
        if not getattr(registro, "is_return", False):
            _validate_credit_limit_and_overdue(
                registro.company, registro.customer_id, registro.grand_total or Decimal("0"), current_document=registro
            )
        _validate_sales_order_requirement(registro, items)
        _validate_sales_invoice_quantities(invoice_id)
        _validate_sales_invoice_line_amounts(registro, items)
        warnings = _validate_invoice_prices_against_source(registro)
        if registro.document_type in ("sales_credit_note", "sales_return", "sales_debit_note") and registro.reversal_of:
            _validate_sales_reversal_submission(registro, lock_source=True)
        from cacao_accounting.inventario.service import validate_batch_serial_draft

        validate_batch_serial_draft(items)
        stock_warnings = sales_invoice_stock_warning_messages(registro, items)
        validate_sales_invoice_stock_policy(registro, items)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Factura de venta"):
            for warning in stock_warnings:
                flash(_(warning), "warning")
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))

        submit_document(registro)  # type: ignore[misc]
        _persist_sales_reversal_relation(registro)
        refresh_source_caches_for_target(registro.document_type or "sales_invoice", registro.id)
        _complete_invoice_delivery(registro)
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
    for w in warnings:
        flash(_(w), "warning")
    for warning in stock_warnings:
        flash(_(warning), "warning")
    flash(_("Factura de venta aprobada y contabilizada."), "success")
    return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))


@ventas.route("/sales-invoice/<invoice_id>/delivery-note", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "autorizar")
def ventas_factura_venta_generar_entrega(invoice_id: str):
    """Genera o reintenta la Nota de Entrega del saldo pendiente de la factura."""
    registro = database.session.get(SalesInvoice, invoice_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "autorizar")
    if registro.docstatus != 1 or not registro.update_inventory or registro.is_return:
        abort(400)
    try:
        locked = database.session.execute(
            database.select(SalesInvoice)
            .where(SalesInvoice.id == invoice_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        if not sales_invoice_pending_delivery_lines(locked):
            database.session.rollback()
            flash(_("No hay saldo pendiente de entrega."), "info")
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
        if sales_invoice_stock_shortages(locked):
            raise PostingError(_("No se generó la Nota de Entrega por falta de existencias."))
        dn = _create_delivery_note_from_invoice(locked)
        database.session.commit()
    except (PostingError, ValueError, SQLAlchemyError) as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
    if dn is None:
        flash(_("No hay saldo pendiente de entrega."), "info")
    else:
        flash(
            _("Se ha creado y aprobado la Nota de Entrega %(document)s.") % {"document": dn.document_no or dn.id},
            "success",
        )
    return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))


@ventas.route("/sales-invoice/<invoice_id>/cancel", methods=["POST"])
@modulo_activo("sales")
@login_required
@verifica_permiso("sales", "anular")
def ventas_factura_venta_cancel(invoice_id: str):
    """Cancela una factura de venta."""
    registro = database.session.get(SalesInvoice, invoice_id)
    if not registro:
        abort(404)
    exige_acceso_compania("sales", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(_("Debe indicar el motivo de la anulación."), "danger")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
    lock_document_flow_document("sales_invoice", invoice_id)
    if has_active_source_relations("sales_invoice", invoice_id):
        flash(_("No se puede cancelar la factura de venta porque tiene documentos financieros activos."), "danger")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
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
            return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))

        _cancel_linked_delivery_note(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
        )
        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )  # type: ignore[misc]
        log_cancel(registro)
        target_type = registro.document_type or "sales_invoice"
        revert_relations_for_target(target_type, invoice_id)
        refresh_source_caches_for_target(target_type, invoice_id)
        from cacao_accounting.document_flow.payment import refresh_outstanding_amount_cache

        refresh_outstanding_amount_cache(registro)
        if registro.reversal_of:
            source = database.session.get(SalesInvoice, registro.reversal_of)
            if source:
                refresh_outstanding_amount_cache(source)
        if getattr(registro, "is_monetary_adjustment", False):
            from cacao_accounting.monetary_notes import refresh_monetary_note_invoices

            refresh_monetary_note_invoices(registro)
        database.session.commit()
    except (PostingError, ValueError, SQLAlchemyError) as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))
    flash(_("Factura de venta cancelada con reverso contable."), "warning")
    return redirect(url_for(_ENDPOINT_FACTURA_VENTA, invoice_id=invoice_id))


@ventas.route("/cliente/<customer_id>/habilitar-proveedor", methods=["POST"])
@modulo_activo("purchases")
@login_required
def ventas_cliente_habilitar_proveedor(customer_id: str):
    """Habilita un cliente como proveedor."""
    # #1282: el rol concedido pertenece a Compras; la transición exige
    # edición del módulo destino, no solo del módulo de origen.
    requiere_edicion_tercero(customer_id, "purchases")
    from cacao_accounting.party_master_service import toggle_party_role

    try:
        toggle_party_role(customer_id, "supplier", True, "purchases")
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Cliente habilitado como proveedor exitosamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except PartyRoleToggleError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))


@ventas.route("/cliente/<customer_id>/deshabilitar-proveedor", methods=["POST"])
@modulo_activo("purchases")
@login_required
def ventas_cliente_deshabilitar_proveedor(customer_id: str):
    """Deshabilita el rol de proveedor de un cliente."""
    # #1282: el rol concedido pertenece a Compras; la transición exige
    # edición del módulo destino, no solo del módulo de origen.
    requiere_edicion_tercero(customer_id, "purchases")
    from cacao_accounting.party_master_service import toggle_party_role

    try:
        toggle_party_role(customer_id, "supplier", False, "purchases")
        database.session.commit()
        invalidate_cache("smart-select-master-data")
        flash(_("Rol de proveedor deshabilitado exitosamente."), "success")
    except PermissionError:
        database.session.rollback()
        abort(403)
    except PartyRoleToggleError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    return redirect(url_for(_ENDPOINT_CLIENTE, customer_id=customer_id))
