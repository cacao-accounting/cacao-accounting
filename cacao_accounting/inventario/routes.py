# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Inventarios."""

import logging

from decimal import Decimal
from typing import Any


from cacao_accounting.exceptions import flash_error
from cacao_accounting.cache import invalidate_cache

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from cacao_accounting.database import (
    Accounts,
    Batch,
    DocumentRelation,
    Item,
    ItemCategory,
    ItemUOMConversion,
    StockEntry,
    StockEntryItem,
    StockLedgerEntry,
    UOM,
    Warehouse,
    WarehouseCompanyAccount,
    database,
)


from cacao_accounting.contabilidad.posting import PostingError, cancel_document, submit_document

from cacao_accounting.document_flow import (
    revert_relations_for_target,
    validate_submit_prerequisites,
)


from cacao_accounting.document_identifiers import assign_document_identifier

from cacao_accounting.decorators import exige_acceso_compania, modulo_activo, verifica_acceso, verifica_permiso
from cacao_accounting.runtime_mode import is_cloud_mode, is_desktop_mode

from cacao_accounting.list_filters import apply_list_filters

from cacao_accounting.version import APPNAME
from cacao_accounting.document_versioning import check_document_version, reject_stale_document_edit

from cacao_accounting.audit_trail_service import format_document_timeline, log_cancel, log_create, log_submit
from cacao_accounting.internal_control_service import suppress_created_event

from cacao_accounting.inventario.service import (
    InventoryServiceError,
    BatchParams,
    batch_balance_rows,
    create_batch,
    create_item_with_uoms,
    list_item_account_rows_editable,
    list_item_account_rows_visible,
    list_item_uom_conversions,
)

from cacao_accounting.inventario.services import (
    _inventory_company_scoped_select,
    _inventory_authorized_companies,
    _inventory_company_choices,
    _paginate_list,
    _series_choices,
    _item_params_from_form,
    _lote_item_choices,
    _process_item_edit,
    _uom_choices,
    _item_uom_rows_for_template,
    _company_choices,
    _account_choices,
    _cost_center_choices,
    _item_account_rows_for_template,
    _item_category_choices,
    _currency_choices,
    _warehouse_company_rows_for_template,
    _is_duplicate_master_code_violation,
    _validate_warehouse_company_rows,
    _save_warehouse_company_rows,
    _infer_stock_entry_purpose,
    _stock_entry_title,
    stock_entry_purpose_label,
    _handle_stock_entry_new_post,
    _source_context,
    stock_entry_source_header,
    _handle_stock_entry_edit_post,
    _render_stock_entry_edit_form,
    _render_stock_reconciliation_edit_form,
    attach_stock_entry_item_names,
    STOCK_ENTRY_PURPOSES,
)

from cacao_accounting.i18n import _

INVENTARIO_BODEGA_NUEVO_HTML = "inventario/bodega_nuevo.html"

logger = logging.getLogger(__name__)

inventario = Blueprint("inventario", __name__, template_folder="templates")


@inventario.app_context_processor
def _inventario_template_helpers():
    """Helpers de plantilla para inventario (#1875)."""
    return {"stock_entry_purpose_label": stock_entry_purpose_label}


def _stock_entry_item_choices() -> list[dict[str, Any]]:
    """Build the item catalog with its configured UOMs and base factors."""
    items = database.session.execute(database.select(Item)).scalars().all()
    item_codes = [item.code for item in items]
    conversions = (
        database.session.execute(database.select(ItemUOMConversion).where(ItemUOMConversion.item_code.in_(item_codes)))
        .scalars()
        .all()
        if item_codes
        else []
    )
    conversions_by_item: dict[str, list[ItemUOMConversion]] = {}
    for conversion in conversions:
        conversions_by_item.setdefault(conversion.item_code, []).append(conversion)

    choices = []
    for item in items:
        item_conversions = conversions_by_item.get(item.code, [])
        factors = {item.default_uom: "1"} if item.default_uom else {}
        for conversion in item_conversions:
            factors[conversion.from_uom] = str(conversion.conversion_factor)
        choices.append(
            {
                "code": item.code,
                "name": item.name,
                "uom": item.default_uom,
                "allowed_uoms": list(factors),
                "uom_factors": factors,
                "has_batch": item.has_batch,
                "has_serial_no": item.has_serial_no,
                "has_expiry_date": item.has_expiry_date,
            }
        )
    return choices


def _submit_stock_entry_edit(registro: StockEntry, formulario: Any):
    """Submit a stock entry edit or flash validation errors for in-place correction."""
    if not check_document_version(registro, request.form.get("version")):
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=registro.id))
    if formulario.validate():
        try:
            return _handle_stock_entry_edit_post(registro)
        except StaleDataError:
            reject_stale_document_edit()
            return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=registro.id))
    for field_name, errors in formulario.errors.items():
        label = getattr(formulario, field_name).label.text
        for error in errors:
            flash(f"{label}: {error}", "danger")
    if not formulario.errors:
        flash(_("Revise los datos de la entrada de almacén."), "danger")
    return None


INVENTARIO_INVENTARIO_ENTRADA_NUEVO = "inventario.inventario_entrada_nuevo"

INVENTARIO_ENTRADA_LISTA_HTML = "inventario/entrada_lista.html"

INVENTARIO_INVENTARIO_ENTRADA = "inventario.inventario_entrada"

_INVENTORY_STOCK_ENTRY = "inventory.stock_entry"

_LABEL_DOCUMENTO_ORIGEN = "documento origen"


@inventario.route("/")
@inventario.route("/inventario")
@inventario.route("/inventory")
@modulo_activo("inventory")
@login_required
def inventario_():
    """Definición de vista principal de inventarios."""
    from cacao_accounting.company_context import get_active_company

    return render_template("inventario.html", company=get_active_company())


@inventario.route("/item/list")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_articulo_lista():
    """Listado de articulos con busqueda."""
    consulta = database.paginate(
        apply_list_filters(
            database.select(Item),
            Item,
            (Item.code, Item.name),
            include_status=False,
        ),
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    categorias = {
        categoria.id: categoria.name for categoria in database.session.execute(database.select(ItemCategory)).scalars().all()
    }
    titulo = _("Listado de Artículos") + " - " + APPNAME
    return render_template(
        "inventario/articulo_lista.html",
        consulta=consulta,
        categorias=categorias,
        titulo=titulo,
    )


@inventario.route("/uom/list")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_uom_lista():
    """Listado de unidades de medida."""
    consulta = database.paginate(
        database.select(UOM),
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    titulo = _("Listado de Unidades de Medida") + " - " + APPNAME
    return render_template("inventario/uom_lista.html", consulta=consulta, titulo=titulo)


@inventario.route("/warehouse/list")
@modulo_activo("inventory")
@login_required
def inventario_bodega_lista():
    """Listado de bodegas."""
    consulta = _paginate_list(
        Warehouse,
        (Warehouse.code, Warehouse.name),
        include_status=False,
    )
    titulo = _("Listado de Bodegas") + " - " + APPNAME
    return render_template("inventario/bodega_lista.html", consulta=consulta, titulo=titulo)


@inventario.route("/pending-deliveries")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_entregas_pendientes():
    """Listado logistico de entregas pendientes desde ordenes de venta."""
    from cacao_accounting.company_context import get_active_company
    from cacao_accounting.document_flow.service import get_pending_delivery_logistics

    company = request.args.get("company") or get_active_company()
    exige_acceso_compania("inventory", company, "consultar")
    lines = get_pending_delivery_logistics(company)
    orders: dict[str, dict[str, Any]] = {}
    for line in lines:
        key = str(line.get("source_id") or "")
        order = orders.setdefault(
            key,
            {"source_id": key, "document_no": line.get("source_document_no") or key, "lines": []},
        )
        order["lines"].append(line)
    titulo = _("Entregas pendientes") + " - " + APPNAME
    return render_template(
        "inventario/entregas_pendientes.html",
        ordenes=list(orders.values()),
        titulo=titulo,
        company=company,
    )


@inventario.route("/stock-entry/list")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_entrada_lista():
    """Listado de entradas de almacen."""
    consulta = _paginate_list(StockEntry, (StockEntry.document_no,))
    titulo = _("Listado de Movimientos de Inventario") + " - " + APPNAME
    new_url = url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO)
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_entrada_lista",
        new_url=new_url,
    )


@inventario.route("/stock-entry/material-receipt/list")
@modulo_activo("inventory")
@login_required
def inventario_material_receipt_lista():
    """Listado de recepciones de material."""
    consulta = _paginate_list(
        StockEntry,
        (StockEntry.document_no,),
        _inventory_company_scoped_select(StockEntry).filter_by(purpose="material_receipt"),
    )
    titulo = _("Listado de Recepciones de Material") + " - " + APPNAME
    new_url = url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="material_receipt")
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_material_receipt_lista",
        new_url=new_url,
    )


@inventario.route("/stock-entry/material-issue/list")
@modulo_activo("inventory")
@login_required
def inventario_material_issue_lista():
    """Listado de salidas de material."""
    consulta = _paginate_list(
        StockEntry, (StockEntry.document_no,), _inventory_company_scoped_select(StockEntry).filter_by(purpose="material_issue")
    )
    titulo = _("Listado de Salidas de Material") + " - " + APPNAME
    new_url = url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="material_issue")
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_material_issue_lista",
        new_url=new_url,
    )


@inventario.route("/stock-entry/material-transfer/list")
@modulo_activo("inventory")
@login_required
def inventario_material_transfer_lista():
    """Listado de transferencias de material."""
    consulta = _paginate_list(
        StockEntry,
        (StockEntry.document_no,),
        _inventory_company_scoped_select(StockEntry).filter_by(purpose="material_transfer"),
    )
    titulo = _("Listado de Transferencias de Material") + " - " + APPNAME
    new_url = url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="material_transfer")
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_material_transfer_lista",
        new_url=new_url,
    )


@inventario.route("/stock-entry/reconciliation/list")
@modulo_activo("inventory")
@login_required
def inventario_reconciliacion_lista():
    """Listado de conciliaciones físicas de inventario."""
    consulta = _paginate_list(
        StockEntry,
        (StockEntry.document_no,),
        _inventory_company_scoped_select(StockEntry).filter_by(purpose="stock_reconciliation"),
    )
    titulo = _("Listado de Conciliaciones de Inventario") + " - " + APPNAME
    new_url = url_for("inventario.inventario_reconciliacion_nueva")
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_reconciliacion_lista",
        new_url=new_url,
    )


@inventario.route("/stock-entry/adjustment-positive/list")
@modulo_activo("inventory")
@login_required
def inventario_ajuste_positivo_lista():
    """Listado de ajustes positivos de inventario."""
    consulta = _paginate_list(
        StockEntry,
        (StockEntry.document_no,),
        _inventory_company_scoped_select(StockEntry).filter_by(purpose="adjustment_positive"),
    )
    titulo = _("Listado de Ajustes Positivos") + " - " + APPNAME
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_ajuste_positivo_lista",
        new_url=url_for("inventario.inventario_ajuste_positivo_nuevo"),
    )


@inventario.route("/stock-entry/inventory-issue/list")
@modulo_activo("inventory")
@login_required
def inventario_salida_inventario_lista():
    """Listado de salidas de inventario (incluyendo ajustes negativos)."""
    consulta = _paginate_list(
        StockEntry,
        (StockEntry.document_no,),
        _inventory_company_scoped_select(StockEntry).filter_by(purpose="adjustment_negative"),
    )
    titulo = _("Listado de Salidas de Inventario") + " - " + APPNAME
    return render_template(
        INVENTARIO_ENTRADA_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        vista="inventario.inventario_salida_inventario_lista",
        new_url=url_for("inventario.inventario_salida_inventario_nuevo"),
    )


def _upload_item_image_if_available(item: Item) -> None:
    """Intenta guardar la imagen del artículo cuando el modo cloud lo permite."""
    image_file = request.files.get("image") or request.files.get("product_image") or request.files.get("file")
    if not (image_file and image_file.filename and is_cloud_mode()):
        return
    try:
        from cacao_accounting.attachment_service import upload_item_image

        upload_item_image(item.code, image_file, user_id=str(current_user.id))
    except Exception as exc:
        flash(_("Imagen no subida: %(error)s") % {"error": exc}, "warning")


def _uom_smart_select_labels(uom_choices: list[tuple[str, str]]) -> dict[str, str]:
    """Etiquetas de UOM con el mismo formato que devuelve el selector inteligente.

    El campo visible del smart select se hidrata desde ``initialLabel``; sin él
    un artículo editado mostraba la UOM vacía aunque el valor oculto existiera
    (#2636).
    """
    return {code: f"{code} - {name}" for code, name in uom_choices}


@inventario.route("/item/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def inventario_articulo_nuevo():
    """Formulario para crear un nuevo artículo (codigo auto-generado)."""
    from cacao_accounting.inventario.forms import FormularioArticulo

    formulario = FormularioArticulo()
    formulario.default_uom.choices = _uom_choices()
    formulario.purchase_uom.choices = _uom_choices()
    formulario.sale_uom.choices = _uom_choices()
    formulario.weight_uom.choices = _uom_choices()
    formulario.volume_uom.choices = _uom_choices()
    formulario.item_category_id.choices = _item_category_choices()
    formulario.currency.choices = _currency_choices()
    titulo = _("Nuevo Artículo") + " - " + APPNAME
    uom_rows = [{"uom_code": "", "conversion_factor": ""}]
    account_rows = [{"company": "", "expense_account_id": "", "cost_center_code": ""}]

    if request.method == "POST":
        uom_rows = _item_uom_rows_for_template(request.form)
        account_rows = _item_account_rows_for_template(request.form)
        if formulario.validate():
            try:
                params = _item_params_from_form(request.form)
                item = create_item_with_uoms(params)
                _upload_item_image_if_available(item)
                database.session.commit()
                invalidate_cache("smart-select-master-data")
                return redirect("/inventory/item/list")
            except InventoryServiceError as exc:
                database.session.rollback()
                flash_error(exc)
            except ValueError as exc:
                database.session.rollback()
                flash_error(exc)
        else:
            flash(_("Revise los datos del formulario de artículo."), "danger")

    return render_template(
        "inventario/articulo_nuevo.html",
        form=formulario,
        titulo=titulo,
        uom_rows=uom_rows,
        account_rows=account_rows,
        uom_choices=_uom_choices(),
        uom_labels=_uom_smart_select_labels(_uom_choices()),
        company_choices=_company_choices(),
        account_choices=_account_choices(),
        cost_center_choices=_cost_center_choices(),
        category_choices=_item_category_choices(),
        currency_choices=_currency_choices(),
    )


@inventario.route("/item/<item_id>/edit", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "editar")
def inventario_articulo_editar(item_id):
    """Formulario para editar un artículo existente."""
    from cacao_accounting.inventario.forms import FormularioArticulo

    registro = database.session.execute(database.select(Item).filter_by(code=item_id)).first()
    if not registro:
        abort(404)
    item = registro[0]

    formulario = FormularioArticulo(obj=item)
    historicas = {
        code for code in (item.default_uom, item.purchase_uom, item.sale_uom, item.weight_uom, item.volume_uom) if code
    }
    historicas.update(conv.from_uom for conv in list_item_uom_conversions(item.code))
    uom_choices = _uom_choices(historicas)
    formulario.default_uom.choices = uom_choices
    formulario.purchase_uom.choices = uom_choices
    formulario.sale_uom.choices = uom_choices
    formulario.weight_uom.choices = uom_choices
    formulario.volume_uom.choices = uom_choices
    formulario.item_category_id.choices = _item_category_choices()
    formulario.currency.choices = _currency_choices()
    titulo = _("Editar") + f" {item.name} - " + APPNAME

    existing_uom_rows = [
        {"uom_code": c.from_uom, "conversion_factor": str(c.conversion_factor)} for c in list_item_uom_conversions(item.code)
    ] or [{"uom_code": "", "conversion_factor": ""}]
    existing_account_rows = [
        {
            "company": a.company,
            "expense_account_id": a.expense_account_id or "",
            "income_account_id": a.income_account_id or "",
            "cogs_account_id": a.cogs_account_id or "",
            "stock_adjustment_account_id": a.stock_adjustment_account_id or "",
            "cost_center_code": a.cost_center_code or "",
        }
        for a in list_item_account_rows_editable(item.code)
    ] or [
        {
            "company": "",
            "expense_account_id": "",
            "income_account_id": "",
            "cogs_account_id": "",
            "stock_adjustment_account_id": "",
            "cost_center_code": "",
        }
    ]

    uom_rows = existing_uom_rows
    account_rows = existing_account_rows

    if request.method == "POST":
        uom_rows = _item_uom_rows_for_template(request.form)
        account_rows = _item_account_rows_for_template(request.form)
        response = _process_item_edit(item, formulario)
        if response is not None:
            return response

    return render_template(
        "inventario/articulo_nuevo.html",
        form=formulario,
        titulo=titulo,
        edit=True,
        registro=item,
        uom_rows=uom_rows,
        account_rows=account_rows,
        uom_choices=uom_choices,
        uom_labels=_uom_smart_select_labels(uom_choices),
        company_choices=_company_choices(),
        account_choices=_account_choices(),
        cost_center_choices=_cost_center_choices(),
        category_choices=_item_category_choices(),
        currency_choices=_currency_choices(),
    )


def _bodega_predeterminada_visible(default_warehouse) -> Any:
    """Oculta la bodega predeterminada del detalle si su compañía no es consultable."""
    if default_warehouse is None:
        return None
    authorized = _inventory_authorized_companies()
    if getattr(default_warehouse, "company", None) in authorized:
        return default_warehouse
    logger.info("Detalle de artículo oculta bodega de compañía no autorizada: %s", default_warehouse.code)
    return None


def _proveedor_predeterminado_visible(default_supplier) -> Any:
    """Oculta el proveedor predeterminado si no está activo en una compañía consultable.

    El tercero es global y su vínculo con la compañía vive en ``CompanyParty``,
    así que se exige una activación en el alcance de Inventario del usuario
    antes de mostrarlo en el detalle (#1181).
    """
    if default_supplier is None:
        return None
    from cacao_accounting.database import CompanyParty

    authorized = _inventory_authorized_companies()
    if authorized:
        vinculo = database.session.execute(
            database.select(CompanyParty.id)
            .where(
                CompanyParty.party_id == default_supplier.id,
                CompanyParty.company.in_(authorized),
                CompanyParty.is_active.is_(True),
            )
            .limit(1)
        ).scalar_one_or_none()
        if vinculo is not None:
            return default_supplier
    logger.info("Detalle de artículo oculta proveedor de compañía no autorizada: %s", default_supplier.code)
    return None


@inventario.route("/item/<item_id>")
@modulo_activo("inventory")
@login_required
@verifica_acceso("inventory")
def inventario_articulo(item_id):
    """Detalle de artículo."""
    registro = database.session.execute(database.select(Item).filter_by(code=item_id)).first()
    if not registro:
        abort(404)
    titulo = registro[0].name + " - " + APPNAME
    item_category = None
    if registro[0].item_category_id:
        item_category = database.session.get(ItemCategory, registro[0].item_category_id)
    from cacao_accounting.database import Warehouse as WarehouseModel

    item = registro[0]
    default_warehouse = None
    default_supplier = None
    if item.default_warehouse_id:
        default_warehouse = database.session.get(WarehouseModel, item.default_warehouse_id)
    if item.default_supplier_id:
        from cacao_accounting.database import Party

        default_supplier = database.session.get(Party, item.default_supplier_id)
    return render_template(
        "inventario/articulo.html",
        registro=item,
        titulo=titulo,
        item_category=item_category,
        default_warehouse=_bodega_predeterminada_visible(default_warehouse),
        default_supplier=_proveedor_predeterminado_visible(default_supplier),
        uom_conversions=list_item_uom_conversions(item.code),
        item_accounts=list_item_account_rows_visible(item.code),
    )


@inventario.route("/uom/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def inventario_uom_nuevo():
    """Formulario para crear una nueva unidad de medida."""
    from cacao_accounting.inventario.forms import FormularioUOM

    formulario = FormularioUOM()
    titulo = _("Nueva Unidad de Medida") + " - " + APPNAME
    if formulario.validate_on_submit():
        try:
            uom = UOM(
                code=formulario.code.data,
                name=formulario.name.data,
            )
            database.session.add(uom)
            database.session.commit()
            return redirect("/inventory/uom/list")
        except IntegrityError as exc:
            database.session.rollback()
            if not _is_duplicate_master_code_violation(exc, "uom"):
                raise
            flash(_("El código ya está en uso."), "danger")
    return render_template("inventario/uom_nuevo.html", form=formulario, titulo=titulo)


@inventario.route("/uom/<uom_id>")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_uom(uom_id):
    """Detalle de unidad de medida."""
    from flask import abort

    registro = database.session.execute(database.select(UOM).filter_by(code=uom_id)).first()
    if not registro:
        abort(404)
    titulo = registro[0].name + " - " + APPNAME
    return render_template("inventario/uom.html", registro=registro[0], titulo=titulo)


@inventario.route("/warehouse/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def inventario_bodega_nuevo():
    """Formulario para crear una nueva bodega."""
    from cacao_accounting.inventario.forms import FormularioBodega

    formulario = FormularioBodega()
    titulo = _("Nueva Bodega") + " - " + APPNAME
    warehouse_company_rows = [{"company": "", "company_label": "", "inventory_account_id": "", "inventory_account_label": ""}]
    if formulario.validate_on_submit():
        warehouse_company_rows = _warehouse_company_rows_for_template(request.form)
        company_rows = [row for row in warehouse_company_rows if row["company"]]
        try:
            _validate_warehouse_company_rows(company_rows)
            for row in company_rows:
                exige_acceso_compania("inventory", row["company"], "crear")
        except ValueError as exc:
            flash_error(exc)
            return render_template(
                INVENTARIO_BODEGA_NUEVO_HTML,
                form=formulario,
                titulo=titulo,
                warehouse_company_rows=warehouse_company_rows,
            )
        try:
            bodega = Warehouse(
                code=request.form.get("code"),
                name=request.form.get("name"),
                company=company_rows[0]["company"],
            )
            database.session.add(bodega)
            database.session.flush()
            _save_warehouse_company_rows(bodega.code, company_rows)
            database.session.commit()
            return redirect("/inventory/warehouse/list")
        except IntegrityError as exc:
            database.session.rollback()
            if not _is_duplicate_master_code_violation(exc, "warehouse"):
                raise
            flash(_("El código ya está en uso."), "danger")
            return render_template(
                INVENTARIO_BODEGA_NUEVO_HTML,
                form=formulario,
                titulo=titulo,
                warehouse_company_rows=warehouse_company_rows,
            )
    return render_template(
        INVENTARIO_BODEGA_NUEVO_HTML,
        form=formulario,
        titulo=titulo,
        warehouse_company_rows=warehouse_company_rows,
    )


@inventario.route("/warehouse/<warehouse_id>")
@modulo_activo("inventory")
@login_required
def inventario_bodega(warehouse_id):
    """Detalle de bodega."""
    from flask import abort

    registro = database.session.execute(database.select(Warehouse).filter_by(code=warehouse_id)).first()
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro[0].company, "consultar")
    titulo = registro[0].name + " - " + APPNAME
    company_accounts = (
        database.session.execute(
            _inventory_company_scoped_select(WarehouseCompanyAccount)
            .filter_by(warehouse_code=registro[0].code)
            .order_by(WarehouseCompanyAccount.company)
        )
        .scalars()
        .all()
    )
    account_ids = [row.inventory_account_id for row in company_accounts if row.inventory_account_id]
    account_map: dict[str, Accounts] = {}
    if account_ids:
        account_map = {
            account.id: account
            for account in database.session.execute(database.select(Accounts).filter(Accounts.id.in_(account_ids))).scalars()
        }
    return render_template(
        "inventario/bodega.html",
        registro=registro[0],
        company_accounts=company_accounts,
        account_map=account_map,
        titulo=titulo,
    )


@inventario.route("/batch/list")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_lote_lista():
    """Listado de lotes de inventario."""
    companies = _inventory_authorized_companies()
    batch_ids = database.select(StockLedgerEntry.batch_id).where(
        StockLedgerEntry.company.in_(companies), StockLedgerEntry.batch_id.is_not(None)
    )
    consulta = database.paginate(
        apply_list_filters(
            database.select(Batch).where(Batch.id.in_(batch_ids)),
            Batch,
            (Batch.batch_no, Batch.item_code),
            include_status=False,
        ),
        page=request.args.get("page", default=1, type=int),
        max_per_page=10,
        count=True,
    )
    titulo = _("Listado de Lotes") + " - " + APPNAME
    return render_template("inventario/lote_lista.html", consulta=consulta, titulo=titulo)


@inventario.route("/batch/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def inventario_lote_nuevo():
    """Formulario para crear un lote de inventario."""
    from cacao_accounting.inventario.forms import FormularioLote

    formulario = FormularioLote()
    formulario.item_code.choices = _lote_item_choices()
    titulo = _("Nuevo Lote") + " - " + APPNAME
    if request.method == "POST":
        if formulario.validate():
            try:
                lote = create_batch(
                    BatchParams(
                        item_code=formulario.item_code.data,
                        batch_no=formulario.batch_no.data or "",
                        expiry_date=formulario.expiry_date.data,
                        manufacturing_date=formulario.manufacturing_date.data,
                        description=formulario.description.data or None,
                        is_active=formulario.is_active.data,
                    )
                )
                log_create(lote)
                database.session.commit()
                flash(_("Lote creado correctamente."), "success")
                return redirect(url_for("inventario.inventario_lote", batch_id=lote.id))
            except InventoryServiceError as exc:
                database.session.rollback()
                flash_error(exc)
        else:
            flash(_("Revise los datos del formulario de lote."), "danger")
    return render_template("inventario/lote_nuevo.html", form=formulario, titulo=titulo)


@inventario.route("/batch/<batch_id>")
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "consultar")
def inventario_lote(batch_id):
    """Detalle de lote con saldo por bodega y movimientos."""
    companies = _inventory_authorized_companies()
    if not companies:
        abort(404)
    registro = database.session.get(Batch, batch_id)
    if not registro:
        abort(404)
    has_authorized_activity = database.session.execute(
        database.select(StockLedgerEntry.id)
        .where(
            StockLedgerEntry.batch_id == registro.id,
            StockLedgerEntry.company.in_(companies),
        )
        .limit(1)
    ).scalar_one_or_none()
    if has_authorized_activity is None and not is_desktop_mode():
        abort(404)
    item = database.session.execute(database.select(Item).filter_by(code=registro.item_code)).scalars().first()
    balances = batch_balance_rows(registro.id, companies=companies)
    movimientos = (
        database.session.execute(
            database.select(StockLedgerEntry)
            .where(
                StockLedgerEntry.batch_id == registro.id,
                StockLedgerEntry.company.in_(companies),
            )
            .order_by(StockLedgerEntry.posting_date.desc(), StockLedgerEntry.created.desc(), StockLedgerEntry.id.desc())
            .limit(50)
        )
        .scalars()
        .all()
    )
    titulo = (registro.batch_no or "") + " - " + APPNAME
    return render_template(
        "inventario/lote.html",
        registro=registro,
        item=item,
        balances=balances,
        movimientos=movimientos,
        titulo=titulo,
    )


@inventario.route("/stock-entry/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/material-receipt/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/material-issue/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/material-transfer/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/reconciliation/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/adjustment-positive/new", methods=["GET", "POST"])
@inventario.route("/stock-entry/inventory-issue/new", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "crear")
def inventario_entrada_nuevo():
    """Formulario para crear una entrada de almacén."""
    from cacao_accounting.inventario.forms import FormularioEntradaAlmacen
    from cacao_accounting.inventario.services import _validate_stock_entry_company

    formulario = FormularioEntradaAlmacen()
    formulario.company.choices = _inventory_company_choices()
    source_header = stock_entry_source_header(request.args.get("source_type"), request.args.get("source_id"))
    selected_company = (
        (source_header or {}).get("company")
        or request.values.get("company")
        or (formulario.company.choices[0][0] if formulario.company.choices else None)
    )
    # #1173: el GET consulta y renderiza bodegas antes del POST; una
    # compañía pedida explícitamente exige permiso de consulta en
    # inventario (la selección por defecto se valida en el POST).
    if request.values.get("company"):
        _validate_stock_entry_company(selected_company, "consultar")
    formulario.naming_series.choices = _series_choices("stock_entry", selected_company)
    # INV-03: Filtrar bodegas por compañía
    warehouse_choices = [("", "")] + [
        (w[0].code, w[0].name)
        for w in database.session.execute(database.select(Warehouse).filter_by(is_active=True, company=selected_company)).all()
    ]
    formulario.from_warehouse.choices = warehouse_choices
    formulario.to_warehouse.choices = warehouse_choices
    bodegas_disponibles = [{"code": code, "name": name} for code, name in warehouse_choices if code]
    items_disponibles = _stock_entry_item_choices()
    uoms_disponibles = [{"code": code, "name": name} for code, name in _uom_choices()]
    purpose = request.args.get("purpose") or _infer_stock_entry_purpose(request.path)
    if purpose and purpose not in STOCK_ENTRY_PURPOSES:
        abort(404)
    formulario.purpose.data = purpose or formulario.purpose.data
    source_api_url, source_label = _source_context(request.args.get("source_type"), request.args.get("source_id"))
    titulo = _stock_entry_title(purpose)
    transaction_config = {
        "formKey": _INVENTORY_STOCK_ENTRY,
        "viewKey": "draft",
        "enableBatchSerial": True,
        "items": items_disponibles,
        "uoms": uoms_disponibles,
        "warehouses": bodegas_disponibles,
        "showLineWarehouses": True,
        "columns": [
            {"field": "source_warehouse", "label": _("Bodega origen"), "visible": True, "width": 2},
            {"field": "target_warehouse", "label": _("Bodega destino"), "visible": True, "width": 2},
            {"field": "batch_id", "label": _("Lote"), "visible": True, "width": 2},
            {"field": "serial_no", "label": _("Serial"), "visible": True, "width": 2},
        ],
        "initialSourceType": request.args.get("source_type") if source_header else "",
        "availableSourceTypes": [
            {"value": "purchase_receipt", "label": _("Recepción de Compra")},
            {"value": "delivery_note", "label": _("Remisión de Mercadería Vendida")},
        ],
        "allowManualAmount": purpose in {"adjustment_positive", "adjustment_negative"},
    }
    if source_header is not None:
        transaction_config["initialHeader"] = source_header
    if request.method == "POST":
        if formulario.validate():
            response = _handle_stock_entry_new_post(request.form)
            if response is not None:
                return response
        else:
            flash(_("Revise los datos de la entrada de almacén."), "danger")

    if purpose == "stock_reconciliation":
        return render_template(
            "inventario/stock_reconciliation_nuevo.html",
            form=formulario,
            titulo=titulo,
            items_disponibles=items_disponibles,
            uoms_disponibles=uoms_disponibles,
            transaction_config=transaction_config,
        )
    return render_template(
        "inventario/entrada_nuevo.html",
        form=formulario,
        titulo=titulo,
        items_disponibles=items_disponibles,
        uoms_disponibles=uoms_disponibles,
        source_api_url=source_api_url,
        source_label=source_label,
        transaction_config=transaction_config,
    )


@inventario.route("/stock-entry/reconciliation/new-shortcut")
@modulo_activo("inventory")
@login_required
def inventario_reconciliacion_nueva():
    """Alias para crear conciliación física de inventario."""
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="stock_reconciliation"))


@inventario.route("/stock-entry/adjustment-positive/new-shortcut")
@modulo_activo("inventory")
@login_required
def inventario_ajuste_positivo_nuevo():
    """Alias para crear ajuste positivo."""
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="adjustment_positive"))


@inventario.route("/stock-entry/inventory-issue/new-shortcut")
@modulo_activo("inventory")
@login_required
def inventario_salida_inventario_nuevo():
    """Alias para crear salida de inventario."""
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA_NUEVO, purpose="adjustment_negative"))


def _attach_stock_entry_line_sources(items: list[StockEntryItem], entry_id: str) -> list[StockEntryItem]:
    """Adjunta la relación de origen activa a cada línea del movimiento."""
    relaciones = (
        database.session.execute(
            database.select(DocumentRelation).filter_by(
                target_type="stock_entry",
                target_id=entry_id,
                status="active",
            )
        )
        .scalars()
        .all()
    )
    por_linea = {rel.target_item_id: rel for rel in relaciones if rel.target_item_id}
    for item in items:
        relacion = por_linea.get(item.id)
        if relacion is not None:
            setattr(item, "source_type", relacion.source_type)
            setattr(item, "source_id", relacion.source_id)
            setattr(item, "source_item_id", relacion.source_item_id)
    return items


@inventario.route("/stock-entry/<entry_id>")
@modulo_activo("inventory")
@login_required
def inventario_entrada(entry_id):
    """Detalle de entrada de almacén."""
    from flask import abort

    registro = database.session.get(StockEntry, entry_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "consultar")
    filas = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entry_id)).all()
    lineas = attach_stock_entry_item_names(_attach_stock_entry_line_sources([fila[0] for fila in filas], entry_id))
    items = [(linea,) for linea in lineas]
    titulo = (registro.document_no or entry_id) + " - " + APPNAME
    return render_template(
        "inventario/entrada.html",
        registro=registro,
        items=items,
        titulo=titulo,
        audit_timeline=format_document_timeline("stock_entry", registro.id),
    )


@inventario.route("/stock-entry/<entry_id>/edit", methods=["GET", "POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "editar")
def inventario_entrada_editar(entry_id: str):
    """Edita un movimiento de inventario en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial
    from cacao_accounting.inventario.forms import FormularioEntradaAlmacen

    registro = database.session.get(StockEntry, entry_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "editar")
    from cacao_accounting.approval_engine import ApprovalEngine

    try:
        ApprovalEngine.ensure_document_editable(registro)
    except ValueError:
        abort(409)
    if registro.docstatus != 0:
        abort(400)

    formulario = FormularioEntradaAlmacen(obj=registro)
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    selected_company = request.values.get("company") or registro.company
    formulario.naming_series.choices = _series_choices("stock_entry", selected_company)
    # INV-03: Filtrar bodegas por compañía
    warehouse_choices = [("", "")] + [
        (w[0].code, w[0].name)
        for w in database.session.execute(database.select(Warehouse).filter_by(is_active=True, company=selected_company)).all()
    ]
    formulario.from_warehouse.choices = warehouse_choices
    formulario.to_warehouse.choices = warehouse_choices
    items_disponibles = _stock_entry_item_choices()
    historical_uoms = {
        line_uom
        for line_uom in database.session.execute(database.select(StockEntryItem.uom).filter_by(stock_entry_id=entry_id))
        .scalars()
        .all()
        if line_uom
    }
    uoms_disponibles = [{"code": code, "name": name} for code, name in _uom_choices(historical_uoms)]

    if request.method == "POST":
        response = _submit_stock_entry_edit(registro, formulario)
        if response is not None:
            return response

    if registro.purpose == "stock_reconciliation":
        return _render_stock_reconciliation_edit_form(registro, items_disponibles, uoms_disponibles, formulario)
    return _render_stock_entry_edit_form(registro, items_disponibles, uoms_disponibles, formulario)


def _stock_entry_has_pending_cancellation(entry_id: str) -> bool:
    from cacao_accounting.database import ApprovalRequest

    return (
        database.session.execute(
            database.select(ApprovalRequest.id)
            .where(
                ApprovalRequest.document_type == "cancel_stock_entry",
                ApprovalRequest.document_id == entry_id,
                ApprovalRequest.status.startswith("Pending"),
            )
            # La lectura bloqueante refresca el estado terminal confirmado por la
            # transacción rival en lugar de una instantánea anterior (#1897/#2429).
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        is not None
    )


@inventario.route("/stock-entry/<entry_id>/duplicate", methods=["POST"])
@modulo_activo("inventory")
@login_required
def inventario_entrada_duplicar(entry_id: str):
    """Duplica un movimiento de inventario como borrador nuevo.

    #1893: el duplicado es un documento independiente. Copia solo datos
    reutilizables de cabecera y líneas; no hereda relaciones documentales,
    aprobación, posting, conciliación ni cierre, y no genera SLE/GL. La
    referencia al origen queda como comentario informativo en el AuditTrail.
    """
    origen = database.session.get(StockEntry, entry_id)
    if not origen:
        abort(404)
    exige_acceso_compania("inventory", origen.company, "crear")
    if origen.docstatus == 2:
        abort(400)
    if origen.purpose not in STOCK_ENTRY_PURPOSES:
        abort(404)
    # #1897: no duplicar mientras la anulaci?n est? pendiente; validar en POST por carrera.
    from cacao_accounting.default_scope import lock_default_scope

    # #1897: serializa duplicación y solicitud de anulación sobre el mismo
    # documento; en SQLite usa BEGIN IMMEDIATE y en PostgreSQL la fila.
    lock_default_scope("stock_entry_duplicate", origen.id)
    origen = database.session.execute(
        database.select(StockEntry)
        .where(StockEntry.id == entry_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if origen is None or origen.docstatus == 2:
        abort(400)
    if _stock_entry_has_pending_cancellation(origen.id):
        abort(409)

    duplicado = StockEntry(
        purpose=origen.purpose,
        company=origen.company,
        posting_date=origen.posting_date,
        from_warehouse=origen.from_warehouse,
        to_warehouse=origen.to_warehouse,
        adjustment_account_id=origen.adjustment_account_id,
        cost_center_code=origen.cost_center_code,
        unit_code=origen.unit_code,
        project_code=origen.project_code,
        remarks=origen.remarks,
        transaction_currency=origen.transaction_currency,
        base_currency=origen.base_currency,
        exchange_rate=origen.exchange_rate,
        docstatus=0,
    )
    database.session.add(duplicado)
    with suppress_created_event(duplicado):
        database.session.flush()
    assign_document_identifier(
        document=duplicado,
        entity_type="stock_entry",
        posting_date_raw=duplicado.posting_date,
        naming_series_id=None,
    )
    total = Decimal("0")
    for item in database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=origen.id)).scalars():
        linea = StockEntryItem(
            stock_entry_id=duplicado.id,
            item_code=item.item_code,
            source_warehouse=item.source_warehouse,
            target_warehouse=item.target_warehouse,
            qty=item.qty,
            uom=item.uom,
            basic_rate=item.basic_rate,
            amount=item.amount,
            qty_in_base_uom=item.qty_in_base_uom,
            valuation_rate=item.valuation_rate,
            current_qty=item.current_qty,
            counted_qty=item.counted_qty,
            qty_difference=item.qty_difference,
            current_valuation_rate=item.current_valuation_rate,
            target_valuation_rate=item.target_valuation_rate,
            current_stock_value=item.current_stock_value,
            target_stock_value=item.target_stock_value,
            stock_value_difference=item.stock_value_difference,
            batch_id=item.batch_id,
            serial_no=item.serial_no,
        )
        database.session.add(linea)
        total += item.amount or Decimal("0")
    duplicado.total_amount = total
    origen_referencia = origen.document_no or origen.id
    log_create(duplicado, comment=_("Duplicado de %(origen)s") % {"origen": origen_referencia})
    database.session.commit()
    flash(
        _(
            "Movimiento de inventario duplicado como borrador independiente; "
            "no conserva vínculos ni asignaciones del documento origen."
        ),
        "success",
    )
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=duplicado.id))


@inventario.route("/stock-entry/<entry_id>/submit", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "autorizar")
def inventario_entrada_submit(entry_id: str):
    """Aprueba una entrada de almacen y genera Stock Ledger/GL.

    ``require_party=False`` es intencional: una entrada de stock interna
    puede aprobarse sin proveedor/cliente asignado. El proveedor se asigna
    al recibir desde compra, y el cliente al entregar por venta.
    """
    registro = database.session.get(StockEntry, entry_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        items = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=registro.id)).scalars().all()
        validate_submit_prerequisites(
            registro,
            items=items,
            require_party=False,
            require_warehouse=True,
            require_qty_positive=registro.purpose
            not in {"stock_reconciliation", "adjustment_positive", "adjustment_negative"},
            require_rate_positive=registro.purpose not in {"adjustment_positive", "adjustment_negative"},
        )
        if registro.purpose in {"adjustment_positive", "adjustment_negative"}:
            if any(Decimal(str(item.qty or 0)) == 0 and Decimal(str(item.amount or 0)) <= 0 for item in items):
                raise ValueError(_("Un ajuste de solo valor requiere un monto mayor a cero."))
        from cacao_accounting.inventario.service import validate_batch_serial_draft

        validate_batch_serial_draft(items)
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Movimiento de inventario"):
            return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))

        submit_document(registro)
        log_submit(registro)
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))
    flash(_("Entrada de almacen aprobada y contabilizada."), "success")
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))


@inventario.route("/stock-entry/<entry_id>/cancel", methods=["POST"])
@modulo_activo("inventory")
@login_required
@verifica_permiso("inventory", "anular")
def inventario_entrada_cancel(entry_id: str):
    """Cancela una entrada de almacen."""
    registro = database.session.get(StockEntry, entry_id)
    if not registro:
        abort(404)
    exige_acceso_compania("inventory", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(_("Debe indicar el motivo de la anulación."), "danger")
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.is_enabled(registro.company):
            ApprovalEngine.request_cancellation_or_fail(
                registro,
                reason=reason,
                cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
            )
            database.session.commit()
            flash(_("Solicitud de cancelación enviada para aprobación (Pendiente de Cancelación)."), "info")
            return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))

        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )
        revert_relations_for_target("stock_entry", entry_id)
        log_cancel(registro)
        database.session.commit()
    except (PostingError, ValueError, SQLAlchemyError) as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))
    flash(_("Entrada de almacen cancelada con reverso contable."), "warning")
    return redirect(url_for(INVENTARIO_INVENTARIO_ENTRADA, entry_id=entry_id))
