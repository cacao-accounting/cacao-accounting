# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo de Caja y Bancos."""

from datetime import date

from decimal import Decimal, InvalidOperation

from types import SimpleNamespace
from typing import Any

import json


from cacao_accounting.exceptions import flash_error

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from flask.typing import ResponseReturnValue

from flask_login import current_user, login_required

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    BankReconciliationMatch,
    BankReconciliationRequest,
    bank_transaction_pending_amount,
    pending_bank_book_items,
    reconcile_bank_items,
)

from cacao_accounting.bancos.statement_service import (
    BankStatementError,
    apply_bank_matching_rule,
)

from cacao_accounting.database import (
    Accounts,
    AccountingPeriod,
    Bank,
    BankAccount,
    BankAccountNumberingConfig,
    BankMatchingRule,
    BankTransaction,
    Book,
    ExternalCounter,
    Entity,
    GLEntry,
    PaymentEntry,
    PaymentReference,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReconciliation,
    PettyCashReplenishment,
    PettyCashVoucher,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.numbers import coerce_decimal

from cacao_accounting.auth.permisos import Permisos

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from cacao_accounting.database.helpers import get_active_naming_series

from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from cacao_accounting.contabilidad.posting import PostingError, cancel_document, submit_document


from cacao_accounting.document_flow.service import DocumentFlowError, apply_payment_reconciliation


from cacao_accounting.document_flow.context import effective_currency


from cacao_accounting.i18n import _
from cacao_accounting.document_identifiers import (
    IdentifierConfigurationError,
)

from cacao_accounting.decorators import (
    exige_acceso_compania,
    modulo_activo,
    resolve_required_company,
    verifica_acceso,
    verifica_permiso,
)


from cacao_accounting.version import APPNAME
from cacao_accounting.document_versioning import check_document_version, reject_stale_document_edit

from cacao_accounting.audit_trail_service import format_document_timeline, log_cancel, log_submit

from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    PettyCashExpenseLine,
    PettyCashExpenseTaxLineInput,
    _optional_text,
    _safe_bank_reconciliation_candidates,
    _validate_bank_account_numbering_defaults,
    _validate_bank_account_references,
    _validate_payment_gl_accounts,
    _ensure_bank_account_counter_mapping,
    _lookup_series_name,
    _lookup_counter_name,
    _ensure_bank_account_numbering_config,
    _paginate_list,
    _bank_reconciliation_allocated_amount,
    _post_bank_difference_adjustment,
    currency_decimals,
    _save_numbering_configs,
    _build_numbering_config_response,
    _form_decimal,
    _create_payment_from_request,
    _edit_payment_from_request,
    payment_edit_initial,
    add_approved_payment_external_reference,
    latest_payment_external_reference,
    list_payment_external_reference_versions,
    _payment_source_rows_from_request,
    create_petty_cash_account,
    create_petty_cash_expense,
    save_petty_cash_expense_draft,
    post_petty_cash_expense_draft,
    get_petty_cash_rendition_draft,
    save_petty_cash_rendition_draft,
    post_petty_cash_rendition_draft,
    create_petty_cash_reconciliation,
    create_petty_cash_replenishment,
    petty_cash_expenses_available_for_replenishment,
    petty_cash_open_vouchers_total,
    petty_cash_pending_replenishment_total,
    petty_cash_fund_currency,
    create_petty_cash_voucher,
    update_petty_cash_voucher,
    petty_cash_accounts,
    petty_cash_ledger_balance_in_fund_currency,
    petty_cash_vouchers,
    reconcile_petty_cash,
    replenish_petty_cash,
    set_petty_cash_replenishment_status,
    post_petty_cash_reconciliation_adjustment,
    set_petty_cash_default,
    set_petty_cash_voucher_status,
    toggle_petty_cash_active,
    update_petty_cash_account,
    update_petty_cash_reconciliation,
)

bancos = Blueprint("bancos", __name__, template_folder="templates")

BANCOS_TRANSACCION_LISTA_HTML = "bancos/transaccion_lista.html"

BANCOS_BANCO_CUENTA_NUEVO_HTML = "bancos/banco_cuenta_nuevo.html"

BANCOS_PAGO_LISTA_HTML = "bancos/pago_lista.html"

BANCOS_CAJA_CHICA_NUEVO_HTML = "bancos/caja_chica_nuevo.html"

BANCOS_CAJA_CHICA_VALE_NUEVO_HTML = "bancos/caja_chica_vale_nuevo.html"

BANCOS_CAJA_CHICA_GASTO_NUEVO_HTML = "bancos/caja_chica_gasto_nuevo.html"

BANCOS_BANCOS_PAGO = "bancos.bancos_pago"

BANCOS_CAJA_CHICA_ENDPOINT = "bancos.caja_chica"

BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT = "bancos.caja_chica_conciliacion_lista"

BANCOS_CAJA_CHICA_REPOSICION_LISTA_ENDPOINT = "bancos.caja_chica_reposicion_lista"

BANCOS_CONCILIACION_ENDPOINT = "bancos.bancos_conciliacion_bancaria"

BANCOS_REGLAS_MATCHING_ENDPOINT = "bancos.bancos_reglas_matching"

COMPRAS_FACTURA_COMPRA_ROUTE = "compras.compras_factura_compra"

VENTAS_FACTURA_VENTA_ROUTE = "ventas.ventas_factura_venta"

LABEL_FACTURA_COMPRA = "Factura de Compra"

LABEL_FACTURA_VENTA = "Factura de Venta"

PAYMENT_TYPES = ("pay", "receive", "internal_transfer", "debit_note", "credit_note")


def _bank_reconciliation_date(company: str) -> date:
    """Resuelve y valida la fecha de cierre de una conciliación bancaria.

    Lee ``reconciliation_date`` del formulario (o de la query string) y la
    valida contra la fuente de verdad contable: debe caer dentro de un período
    contable habilitado y no cerrado de la compañía. Si el operador no la
    envía, se usa ``date.today()``. Un período cerrado (o inexistente) se
    rechaza con HTTP 400 para impedir cierres retroactivos sobre períodos ya
    bloqueados.
    """
    raw = (request.form.get("reconciliation_date") or request.args.get("reconciliation_date") or "").strip()
    try:
        reconciliation_date = date.fromisoformat(raw) if raw else date.today()
    except ValueError:
        abort(400, description=_("La fecha de conciliación no es una fecha válida (ISO 8601)."))

    period = database.session.execute(
        database.select(AccountingPeriod).where(
            AccountingPeriod.entity == company,
            AccountingPeriod.enabled.is_(True),
            AccountingPeriod.start <= reconciliation_date,
            AccountingPeriod.end >= reconciliation_date,
        )
    ).scalar_one_or_none()
    if period is None:
        abort(400, description=_("La fecha de conciliación no pertenece a un período contable habilitado."))
    if period.is_closed:
        abort(400, description=_("La fecha de conciliación pertenece a un período contable ya cerrado."))
    return reconciliation_date


def _cash_accessible_companies():
    """Return the companies readable by the current cash-management user."""
    from cacao_accounting.bancos.services import _cash_company_scope

    # #2303: en Desktop el administrador conserva el alcance global de una
    # sola compañía; en Cloud su lectura operativa también se limita a su UCA.
    sin_filtro, companies = _cash_company_scope()
    if sin_filtro:
        return None
    if not companies:
        return database.select(Book.entity).where(database.false())
    return database.select(Book.entity).where(Book.entity.in_(companies))


def _cash_can_edit(company: str | None) -> bool:
    """Return whether the current user can mutate cash records for a company."""
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("cash"),
        usuario=current_user.id,
    )
    return bool(permissions.editar and permissions.tiene_acceso_compania(company))


def _cash_creatable_companies() -> list[str]:
    """Devuelve las compañías donde el usuario puede crear registros de caja."""
    permissions = Permisos(
        modulo=obtener_id_modulo_por_nombre("cash"),
        usuario=current_user.id,
    )
    if not permissions.crear:
        return []
    return permissions.obtener_companias_autorizadas()


from cacao_accounting.bancos import cash_forecast as _cf  # noqa: F401, E402

BANCOS_CAJA_CHICA_VALE_LISTA = "bancos.caja_chica_vale_lista"


@bancos.route("/")
@modulo_activo("cash")
@login_required
def bancos_():
    """Pantalla principal del modulo de bancos."""
    from cacao_accounting.company_context import get_active_company

    return render_template("bancos.html", company=get_active_company())


@bancos.route("/bank/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_banco_lista():
    """Listado de bancos."""
    consulta = _paginate_list(
        Bank,
        (Bank.name, Bank.swift_code),
        include_status=False,
    )
    titulo = _("Listado de Bancos") + " - " + APPNAME
    return render_template("bancos/banco_lista.html", consulta=consulta, titulo=titulo)


@bancos.route("/bank-account/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_cuenta_bancaria_lista():
    """Listado de cuentas bancarias."""
    consulta = _paginate_list(
        BankAccount,
        (BankAccount.account_name, BankAccount.account_no, BankAccount.iban, BankAccount.company, BankAccount.currency),
        include_status=False,
    )
    titulo = _("Listado de Cuentas Bancarias") + " - " + APPNAME
    return render_template(
        "bancos/banco_cuenta_lista.html",
        consulta=consulta,
        creatable_companies=_cash_creatable_companies(),
        titulo=titulo,
    )


@bancos.route("/payment/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_pago_lista():
    """Listado de entradas de pago."""
    consulta = _paginate_list(
        PaymentEntry,
        (PaymentEntry.document_no, PaymentEntry.party_name, PaymentEntry.reference_no, PaymentEntry.remarks),
        database.select(PaymentEntry).filter(PaymentEntry.payment_type.in_(("receive", "pay"))),
    )
    titulo = _("Listado de Pagos") + " - " + APPNAME
    return render_template(BANCOS_PAGO_LISTA_HTML, consulta=consulta, titulo=titulo)


@bancos.route("/payment-reconciliation", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_conciliacion_facturas_pagos():
    """Interfaz dedicada para aplicar pagos existentes contra facturas."""
    from cacao_accounting.company_context import get_active_company

    http_status = 200
    if request.method == "POST":
        try:
            payload = json.loads(request.form.get("payment_reconciliation_payload") or "{}")
            company = str(payload.get("company") or "")
            exige_acceso_compania("cash", company, "editar")
            allocation_date = date.fromisoformat(payload.get("allocation_date") or date.today().isoformat())
            reconciliation = apply_payment_reconciliation(
                company=company,
                party_type=str(payload.get("party_type") or ""),
                party_id=str(payload.get("party_id") or ""),
                allocation_date=allocation_date,
                lines=list(payload.get("lines") or []),
            )
            database.session.commit()
            flash(_("Conciliación de facturas y pagos aplicada correctamente."), "success")
            return redirect(url_for("bancos.bancos_conciliacion_facturas_pagos", reconciliation_id=reconciliation.id))
        except DocumentFlowError as exc:
            database.session.rollback()
            flash_error(exc)
            if exc.status_code == 409:
                http_status = 409
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
        except Exception:  # noqa: BLE001
            database.session.rollback()
            raise

    companies = _reconciliation_companies()
    company_labels = dict(companies)
    preferred_company = get_active_company(request.args.get("company"))
    initial_company = preferred_company if preferred_company in company_labels else ""
    if not initial_company and companies:
        initial_company = companies[0][0]

    return (
        render_template(
            "bancos/conciliacion_facturas_pagos.html",
            titulo=_("Conciliación Facturas/Pagos") + " - " + APPNAME,
            companies=companies,
            initial_company=initial_company,
            initial_company_label=company_labels.get(initial_company, ""),
        ),
        http_status,
    )


@bancos.route("/transfer/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_transferencia_lista():
    """Listado de transferencias internas."""
    consulta = _paginate_list(
        PaymentEntry,
        (PaymentEntry.document_no, PaymentEntry.party_name, PaymentEntry.reference_no, PaymentEntry.remarks),
        database.select(PaymentEntry).filter_by(payment_type="internal_transfer"),
    )
    target_bank_ids = {item.target_bank_account_id for item in consulta.items if item.target_bank_account_id}
    target_currencies = (
        dict(
            database.session.execute(
                database.select(BankAccount.id, BankAccount.currency).where(BankAccount.id.in_(target_bank_ids))
            ).all()
        )
        if target_bank_ids
        else {}
    )
    titulo = _("Listado de Transferencias Internas") + " - " + APPNAME
    return render_template(
        BANCOS_PAGO_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        is_transfer_list=True,
        target_currencies=target_currencies,
        list_endpoint="bancos.bancos_transferencia_lista",
    )


@bancos.route("/payment/debit-note/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_nota_debito_lista():
    """Listado de notas de débito bancario (retiros)."""
    consulta = _paginate_list(
        PaymentEntry,
        (PaymentEntry.document_no, PaymentEntry.party_name, PaymentEntry.reference_no, PaymentEntry.remarks),
        database.select(PaymentEntry).filter_by(payment_type="debit_note"),
    )
    titulo = _("Listado de Notas de Débito Bancario") + " - " + APPNAME
    return render_template(
        BANCOS_PAGO_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Débito Bancario"),
        new_url=url_for("bancos.bancos_nota_debito_nueva"),
        list_endpoint="bancos.bancos_nota_debito_lista",
    )


@bancos.route("/payment/credit-note/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_nota_credito_lista():
    """Listado de notas de crédito bancario (depósitos)."""
    consulta = _paginate_list(
        PaymentEntry,
        (PaymentEntry.document_no, PaymentEntry.party_name, PaymentEntry.reference_no, PaymentEntry.remarks),
        database.select(PaymentEntry).filter_by(payment_type="credit_note"),
    )
    titulo = _("Listado de Notas de Crédito Bancario") + " - " + APPNAME
    return render_template(
        BANCOS_PAGO_LISTA_HTML,
        consulta=consulta,
        titulo=titulo,
        page_heading=_("Listado de Notas de Crédito Bancario"),
        new_url=url_for("bancos.bancos_nota_credito_nueva"),
        list_endpoint="bancos.bancos_nota_credito_lista",
    )


@bancos.route("/bank-transaction/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def bancos_transaccion_lista():
    """Listado de transacciones bancarias."""
    consulta = _paginate_list(
        BankTransaction,
        (BankTransaction.description, BankTransaction.reference_number),
        include_status=False,
    )
    titulo = _("Listado de Transacciones Bancarias") + " - " + APPNAME
    return render_template(BANCOS_TRANSACCION_LISTA_HTML, consulta=consulta, titulo=titulo)


@bancos.route("/bank-transaction/reconcile", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def bancos_transaccion_reconciliar():
    """Marca transacciones bancarias seleccionadas como conciliadas."""
    transaction_ids = request.form.getlist("transaction_id")
    if not transaction_ids:
        abort(400)

    transactions = (
        database.session.execute(database.select(BankTransaction).filter(BankTransaction.id.in_(transaction_ids)))
        .scalars()
        .all()
    )
    if not transactions:
        abort(404)

    company = None
    for transaction in transactions:
        bank_account = database.session.get(BankAccount, transaction.bank_account_id)
        if not bank_account:
            abort(404)
        # #1320/#feedback: cada transacción se autoriza antes de seguir
        # leyendo estado de conciliación o duplicados.
        exige_acceso_compania("cash", bank_account.company or "", "editar")
        if transaction.is_reconciled:
            abort(409)
        if company is None:
            company = bank_account.company
        elif bank_account.company != company:
            abort(409)
        duplicated_item = database.session.execute(
            database.select(ReconciliationItem.id)
            .filter_by(reference_type="bank_transaction", reference_id=transaction.id)
            .limit(1)
        ).scalar_one_or_none()
        if duplicated_item:
            abort(409)

    if company is None:
        abort(404)
    exige_acceso_compania("cash", company, "editar")

    reconciliation_date = _bank_reconciliation_date(str(company))
    try:
        reconciliation = reconcile_bank_items(
            BankReconciliationRequest(
                company=str(company),
                reconciliation_date=reconciliation_date,
                matches=[
                    BankReconciliationMatch(
                        bank_transaction_id=transaction.id,
                        target_type="gl_entry",
                        target_id=str(request.form.get(f"target_id_{transaction.id}") or ""),
                        allocated_amount=_bank_reconciliation_allocated_amount(transaction),
                    )
                    for transaction in transactions
                    if request.form.get(f"target_id_{transaction.id}")
                ],
            )
        )
    except BankReconciliationError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(BANCOS_CONCILIACION_ENDPOINT))

    database.session.commit()
    from cacao_accounting.database import ApprovalRequest

    if isinstance(reconciliation, ApprovalRequest):
        flash(_("Operación pendiente de revisión independiente."), "info")
    else:
        flash(_("Transacciones bancarias conciliadas correctamente."), "success")
    return redirect(url_for("bancos.bancos_transaccion_lista"))


@bancos.route("/bank-reconciliation")
@modulo_activo("cash")
@login_required
def bancos_conciliacion_bancaria():
    """Panel de conciliacion bancaria limitado a una compañía explícita."""
    companies = _reconciliation_companies()
    company = request.args.get("company") or None
    if company:
        exige_acceso_compania("cash", company, "consultar")
    elif len(companies) == 1:
        company = companies[0][0]

    transactions = []
    if company:
        query = (
            database.select(BankTransaction)
            .filter_by(is_reconciled=False)
            .join(BankAccount, BankAccount.id == BankTransaction.bank_account_id)
            .filter(BankAccount.company == company)
        )
        transactions = database.session.execute(query.order_by(BankTransaction.posting_date)).scalars().all()
    suggestions = {transaction.id: _safe_bank_reconciliation_candidates(transaction) for transaction in transactions}
    transaction_currencies = _bank_transaction_currency_map(transactions)
    pending_book = pending_bank_book_items(company) if company else []
    return render_template(
        "bancos/conciliacion_bancaria.html",
        titulo=_("Conciliación Bancaria") + " - " + APPNAME,
        transactions=transactions,
        transaction_currencies=transaction_currencies,
        suggestions=suggestions,
        pending_book_items=pending_book,
        company=company,
        companies=companies,
        reconciliation_date=date.today().isoformat(),
    )


def _reconciliation_companies() -> list[tuple[str, str]]:
    """Devuelve las compañías habilitadas visibles para conciliación."""
    scope = _cash_accessible_companies()
    query = database.select(Entity.code, Entity.name).where(Entity.enabled.is_(True)).order_by(Entity.code)
    if scope is not None:
        query = query.where(Entity.code.in_(scope))
    return [(fila[0], fila[1] or fila[0]) for fila in database.session.execute(query).all()]


def _bank_transaction_currency_map(transactions: list[BankTransaction]) -> dict[str, str | None]:
    """Return the configured currency for each transaction's bank account."""
    account_ids = {transaction.bank_account_id for transaction in transactions if transaction.bank_account_id}
    if not account_ids:
        return {}
    rows = database.session.execute(
        database.select(BankAccount.id, BankAccount.currency).where(BankAccount.id.in_(account_ids))
    ).all()
    return dict(rows)


@bancos.route("/bank-reconciliation/<bank_account_id>")
@modulo_activo("cash")
@login_required
def bancos_conciliacion_bancaria_cuenta(bank_account_id: str):
    """Panel de conciliacion bancaria filtrado por cuenta."""
    bank_account = database.session.get(BankAccount, bank_account_id)
    if not bank_account:
        abort(404)
    exige_acceso_compania("cash", bank_account.company, "consultar")
    transactions = (
        database.session.execute(
            database.select(BankTransaction)
            .filter_by(bank_account_id=bank_account_id, is_reconciled=False)
            .order_by(BankTransaction.posting_date)
        )
        .scalars()
        .all()
    )
    suggestions = {transaction.id: _safe_bank_reconciliation_candidates(transaction) for transaction in transactions}
    transaction_currencies = _bank_transaction_currency_map(transactions)
    return render_template(
        "bancos/conciliacion_bancaria.html",
        titulo=_("Conciliación Bancaria") + " - " + APPNAME,
        transactions=transactions,
        transaction_currencies=transaction_currencies,
        suggestions=suggestions,
        pending_book_items=pending_bank_book_items(bank_account.company, bank_account_id=bank_account_id),
        company=bank_account.company,
        companies=_reconciliation_companies(),
        reconciliation_date=date.today().isoformat(),
    )


def _validate_bank_reconciliation_transactions_access(transaction_ids: list[str], company: str) -> bool:
    """Valida el acceso a las transacciones de conciliacion bancaria."""
    if not transaction_ids:
        return True
    transactions = (
        database.session.execute(database.select(BankTransaction).filter(BankTransaction.id.in_(transaction_ids)))
        .scalars()
        .all()
    )
    companies: set[str] = set()
    for transaction in transactions:
        bank_account = database.session.get(BankAccount, transaction.bank_account_id)
        if bank_account:
            companies.add(str(bank_account.company))
    if len(companies) != 1 or company not in companies:
        abort(403)
    exige_acceso_compania("cash", company, "editar")
    if any(txn.is_reconciled for txn in transactions):
        flash(_("Una o mas transacciones ya estan reconciliadas."), "danger")
        return False
    return True


def _parse_reconciliation_item_from_form(
    transaction_id: str,
) -> tuple[BankReconciliationMatch | None, tuple[str, Decimal] | None, str | None]:
    """Parsea una fila de conciliacion bancaria desde el formulario."""
    target = request.form.get(f"target_{transaction_id}") or ""
    try:
        amount = _form_decimal(f"amount_{transaction_id}")
        difference = _form_decimal(f"difference_{transaction_id}")
    except ValueError as exc:
        return None, None, str(exc)
    if not target or amount <= 0:
        if difference > 0:
            return None, None, _("Una diferencia bancaria requiere un candidato y un monto conciliado.")
        return None, None, None
    if difference < 0:
        return None, None, _("La diferencia bancaria debe ser mayor o igual a cero.")
    diff_req = None
    if difference > 0:
        transaction = database.session.get(BankTransaction, transaction_id)
        bank_amount = bank_transaction_pending_amount(transaction) if transaction else None
        if bank_amount is None or amount + difference != bank_amount:
            return None, None, _("El monto conciliado más la diferencia debe coincidir con el monto bancario.")
        diff_req = (transaction_id, difference)
    target_type, target_id = target.split(":", 1)
    match = BankReconciliationMatch(
        bank_transaction_id=transaction_id,
        target_type=target_type,
        target_id=target_id,
        allocated_amount=amount,
    )
    return match, diff_req, None


@bancos.route("/bank-reconciliation/apply", methods=["POST"])
@modulo_activo("cash")
@login_required
def bancos_conciliacion_bancaria_aplicar() -> ResponseReturnValue:
    """Aplica conciliaciones bancarias seleccionadas."""
    company = resolve_required_company(request.form.get("company"), "cash")
    transaction_ids = request.form.getlist("bank_transaction_id")
    if not _validate_bank_reconciliation_transactions_access(transaction_ids, company):
        return redirect(url_for(BANCOS_CONCILIACION_ENDPOINT, company=company))

    matches: list[BankReconciliationMatch] = []
    difference_requests: list[tuple[str, Decimal]] = []
    for transaction_id in transaction_ids:
        match, diff_req, err_msg = _parse_reconciliation_item_from_form(transaction_id)
        if err_msg:
            flash(err_msg, "danger")
            return redirect(url_for(BANCOS_CONCILIACION_ENDPOINT, company=company))
        if match:
            matches.append(match)
        if diff_req:
            difference_requests.append(diff_req)

    reconciliation_date = _bank_reconciliation_date(company)
    try:
        reconciliation = reconcile_bank_items(
            BankReconciliationRequest(company=company, reconciliation_date=reconciliation_date, matches=matches),
            actor_id=str(current_user.id),
            differences=difference_requests,
        )
        from cacao_accounting.database import ApprovalRequest

        if isinstance(reconciliation, ApprovalRequest):
            database.session.commit()
            flash(_("Operación pendiente de revisión independiente."), "info")
            return redirect(url_for(BANCOS_CONCILIACION_ENDPOINT, company=company))
        for transaction_id, difference in difference_requests:
            transaction = database.session.get(BankTransaction, transaction_id, with_for_update=True)
            if transaction is None:
                raise BankReconciliationError(_("La transacción bancaria no existe."))
            _post_bank_difference_adjustment(
                reconciliation.id,
                transaction,
                difference,
                user_id=str(current_user.id),
            )
        database.session.commit()
        flash(_("Conciliación bancaria y diferencia aplicadas correctamente."), "success")
    except BankReconciliationError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
    return redirect(url_for(BANCOS_CONCILIACION_ENDPOINT, company=company))


@bancos.route("/bank-matching-rules", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_reglas_matching():
    """Administra reglas de matching bancario."""
    company_scope = _cash_accessible_companies()
    accounts_query = database.select(BankAccount).filter_by(is_active=True, account_kind="bank")
    rules_query = database.select(BankMatchingRule)
    if company_scope is not None:
        accounts_query = accounts_query.where(BankAccount.company.in_(company_scope))
        rules_query = rules_query.where(BankMatchingRule.company.in_(company_scope))
    accounts = database.session.execute(accounts_query.order_by(BankAccount.account_name)).scalars().all()
    if request.method == "POST":
        company = request.form.get("company") or ""
        exige_acceso_compania("cash", company, "editar")
        bank_account_id = request.form.get("bank_account_id") or None
        if bank_account_id:
            bank_account = database.session.get(BankAccount, bank_account_id)
            if not bank_account:
                flash(_("La cuenta bancaria seleccionada no existe."), "danger")
                return redirect(url_for(BANCOS_REGLAS_MATCHING_ENDPOINT))
            if bank_account.company != company:
                flash(_("La cuenta bancaria no pertenece a la compañía de la regla."), "danger")
                return redirect(url_for(BANCOS_REGLAS_MATCHING_ENDPOINT))
        try:
            days_tolerance, amount_tolerance = _matching_tolerances_from_form(request.form)
            priority = int(request.form.get("priority") or 100)
        except (TypeError, ValueError):
            flash(_("Todos los campos obligatorios deben tener valores válidos."), "danger")
            return redirect(url_for(BANCOS_REGLAS_MATCHING_ENDPOINT))
        from cacao_accounting.default_scope import lock_default_scopes

        lock_default_scopes(
            "bank_auto_reconcile",
            [(company, None), (company, bank_account_id)] if bank_account_id else [(company, None)],
        )
        rule = BankMatchingRule(
            company=company,
            bank_account_id=bank_account_id,
            name=request.form.get("name") or "",
            days_tolerance=days_tolerance,
            amount_tolerance=amount_tolerance,
            reference_contains=request.form.get("reference_contains") or None,
            priority=priority,
            is_active=request.form.get("is_active") is not None,
            auto_reconcile=bool(request.form.get("auto_reconcile")),
        )
        database.session.add(rule)
        database.session.commit()
        flash(_("Regla de matching creada correctamente."), "success")
        return redirect(url_for(BANCOS_REGLAS_MATCHING_ENDPOINT))
    rules = database.session.execute(rules_query.order_by(BankMatchingRule.priority)).scalars().all()
    return render_template(
        "bancos/reglas_matching.html", accounts=accounts, rules=rules, titulo=_("Reglas de Matching Bancario")
    )


# Límites de representación (#1688): la columna de días es Integer y la
# tolerancia de monto es Numeric(20, 4). Se acotan para que un valor aceptado
# nunca desborde el almacenamiento ni `timedelta`/`date` al calcular la ventana.
MAX_DAYS_TOLERANCE = 3660
MAX_AMOUNT_TOLERANCE = Decimal("9999999999999999.9999")


def _matching_tolerances_from_form(form) -> tuple[int, Decimal]:
    """Parse finite, non-negative, representable matching tolerances at the boundary."""
    days = int(form.get("days_tolerance") or 7)
    if days < 0:
        raise ValueError("negative days tolerance")
    if days > MAX_DAYS_TOLERANCE:
        raise ValueError("days tolerance out of range")
    amount = coerce_decimal(
        form.get("amount_tolerance") or "0",
        "tolerancia de monto",
        non_negative=True,
        max_fractional_digits=4,
    )
    if amount > MAX_AMOUNT_TOLERANCE:
        raise ValueError("amount tolerance out of range")
    return days, amount


@bancos.route("/bank-matching-rules/<rule_id>/run", methods=["POST"])
@modulo_activo("cash")
@login_required
def bancos_regla_matching_ejecutar(rule_id: str):
    """Ejecuta una regla de matching para una cuenta y rango."""
    try:
        rule = database.session.get(BankMatchingRule, rule_id)
        if not rule:
            raise BankStatementError(_("La regla de matching no existe."))
        exige_acceso_compania("cash", rule.company, "editar")
        bank_account_id = request.form.get("bank_account_id") or ""
        if bank_account_id:
            bank_account = database.session.get(BankAccount, bank_account_id)
            if not bank_account:
                raise BankStatementError(_("La cuenta bancaria indicada no existe."))
            if bank_account.company != rule.company:
                raise BankStatementError(_("La cuenta bancaria no pertenece a la compañía de la regla."))
            if rule.bank_account_id and str(rule.bank_account_id) != str(bank_account.id):
                raise BankStatementError(_("La regla de matching está configurada para otra cuenta bancaria."))
        date_from = date.fromisoformat(request.form.get("date_from") or date.today().isoformat())
        date_to = date.fromisoformat(request.form.get("date_to") or date.today().isoformat())
        result = apply_bank_matching_rule(rule_id, bank_account_id, (date_from, date_to))
        flash(
            _("Regla ejecutada: {count} transacciones evaluadas.").format(count=len(result.candidates_by_transaction)),
            "success",
        )
    except BankStatementError as exc:
        flash(_(str(exc)), "danger")
    except BankReconciliationError as exc:
        flash(_(str(exc)), "danger")
    except (TypeError, ValueError):
        database.session.rollback()
        flash(_("Todos los campos obligatorios deben tener valores válidos."), "danger")
    return redirect(url_for(BANCOS_REGLAS_MATCHING_ENDPOINT))


@bancos.route("/payment/debit-note/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_nota_debito_nueva():
    """Formulario de nota de débito bancaria (utiliza PaymentEntry)."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    if request.method == "POST":
        response = _create_payment_from_request()
        if response is not None:
            return response
        return render_template(
            "bancos/nota_nueva.html",
            titulo=_("Nueva Nota de Débito Bancario") + " - " + APPNAME,
            payment_type="debit_note",
            companies=obtener_lista_entidades_por_id_razonsocial(),
            draft_payload=_transfer_draft_payload(),
        )

    return render_template(
        "bancos/nota_nueva.html",
        titulo=_("Nueva Nota de Débito Bancario") + " - " + APPNAME,
        payment_type="debit_note",
        companies=obtener_lista_entidades_por_id_razonsocial(),
    )


@bancos.route("/payment/credit-note/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_nota_credito_nueva():
    """Formulario de nota de crédito bancaria (utiliza PaymentEntry)."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    if request.method == "POST":
        response = _create_payment_from_request()
        if response is not None:
            return response
        return render_template(
            "bancos/nota_nueva.html",
            titulo=_("Nueva Nota de Crédito Bancario") + " - " + APPNAME,
            payment_type="credit_note",
            companies=obtener_lista_entidades_por_id_razonsocial(),
            draft_payload=_transfer_draft_payload(),
        )

    return render_template(
        "bancos/nota_nueva.html",
        titulo=_("Nueva Nota de Crédito Bancario") + " - " + APPNAME,
        payment_type="credit_note",
        companies=obtener_lista_entidades_por_id_razonsocial(),
    )


def _transfer_draft_payload() -> dict[str, Any]:
    """Devuelve el payload enviado para repoblar el formulario tras un rechazo."""
    from cacao_accounting.bancos.services import _payment_payload_from_request

    try:
        payload = dict(_payment_payload_from_request())
    except Exception:
        return {}
    limpio = {key: value for key, value in payload.items() if value not in (None, "")}
    _add_transfer_draft_labels(limpio)
    return limpio


def _add_transfer_draft_labels(payload: dict[str, Any]) -> None:
    """Agrega los rótulos visibles para los smart-select del borrador."""
    _add_company_draft_label(payload)
    _add_naming_series_draft_label(payload)
    _add_bank_account_draft_labels(payload)
    _add_external_counter_draft_label(payload)
    _add_party_draft_label(payload)
    _add_dimension_draft_labels(payload)


def _add_dimension_draft_labels(payload: dict[str, Any]) -> None:
    """Agrega los rótulos de dimensiones y cuentas contables del borrador."""
    from cacao_accounting.database import Accounts, CostCenter, Project, Unit

    for field, model in (
        ("cost_center_code", CostCenter),
        ("unit_code", Unit),
        ("project_code", Project),
        ("paid_from_account_id", Accounts),
        ("paid_to_account_id", Accounts),
    ):
        value = str(payload.get(field) or "")
        if not value:
            continue
        registro = database.session.get(model, value)
        payload[f"{field}_label"] = str(getattr(registro, "name", None) or value) if registro else value


def _add_company_draft_label(payload: dict[str, Any]) -> None:
    """Agrega la etiqueta de compañía cuando el borrador contiene su código."""
    from cacao_accounting.database import Entity

    company = str(payload.get("company") or "")
    if not company:
        return
    entity = database.session.execute(database.select(Entity).filter_by(code=company)).scalar_one_or_none()
    payload["company_label"] = str((entity.name if entity is not None else "") or company)


def _add_naming_series_draft_label(payload: dict[str, Any]) -> None:
    """Agrega la etiqueta de secuencia cuando el borrador tiene un identificador."""
    from cacao_accounting.database import NamingSeries

    series_id = str(payload.get("naming_series_id") or "")
    if not series_id:
        return
    series = database.session.get(NamingSeries, series_id)
    payload["naming_series_label"] = str((series.name if series is not None else "") or series_id)


def _add_bank_account_draft_labels(payload: dict[str, Any]) -> None:
    """Agrega las etiquetas de cuentas de origen y destino del borrador."""
    from cacao_accounting.database import BankAccount

    for clave, etiqueta in (
        ("bank_account_id", "bank_account_label"),
        ("target_bank_account_id", "target_bank_account_label"),
    ):
        cuenta_id = str(payload.get(clave) or "")
        if cuenta_id:
            cuenta = database.session.get(BankAccount, cuenta_id)
            payload[etiqueta] = str((cuenta.account_name if cuenta is not None else "") or cuenta_id)


def _add_external_counter_draft_label(payload: dict[str, Any]) -> None:
    """Agrega la etiqueta del contador externo del borrador."""
    from cacao_accounting.database import ExternalCounter

    counter_id = str(payload.get("external_counter_id") or "")
    if not counter_id:
        return
    counter = database.session.get(ExternalCounter, counter_id)
    payload["external_counter_label"] = str((counter.name if counter is not None else "") or counter_id)


def _add_party_draft_label(payload: dict[str, Any]) -> None:
    """Agrega un nombre de tercero solo si el payload no lo proporcionó."""
    from cacao_accounting.database import Party

    party_id = str(payload.get("party_id") or "")
    if not party_id or payload.get("party_name"):
        return
    party = database.session.get(Party, party_id)
    payload["party_name"] = str((party.name if party is not None else "") or party_id)


@bancos.route("/payment/transfer/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_transferencia_nueva():
    """Formulario de transferencia entre cuentas bancarias."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    if request.method == "POST":
        response = _create_payment_from_request()
        if response is not None:
            return response
        return render_template(
            "bancos/transferencia_nueva.html",
            titulo=_("Nueva Transferencia Bancaria") + " - " + APPNAME,
            payment_type="internal_transfer",
            companies=obtener_lista_entidades_por_id_razonsocial(),
            draft_payload=_transfer_draft_payload(),
        )

    return render_template(
        "bancos/transferencia_nueva.html",
        titulo=_("Nueva Transferencia Bancaria") + " - " + APPNAME,
        payment_type="internal_transfer",
        companies=obtener_lista_entidades_por_id_razonsocial(),
    )


@bancos.route("/bank/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def bancos_banco_nuevo():
    """Formulario para crear un nuevo banco."""
    from cacao_accounting.bancos.forms import FormularioBanco

    formulario = FormularioBanco()
    titulo = _("Nuevo Banco") + " - " + APPNAME
    if formulario.validate_on_submit():
        banco = Bank(
            name=request.form.get("name"),
            swift_code=request.form.get("swift_code"),
        )
        database.session.add(banco)
        database.session.commit()
        return redirect("/cash_management/bank/list")
    return render_template("bancos/banco_nuevo.html", form=formulario, titulo=titulo)


@bancos.route("/bank/<bank_id>")
@modulo_activo("cash")
@login_required
def bancos_banco(bank_id):
    """Detalle de banco."""
    from flask import abort

    registro = database.session.get(Bank, bank_id)
    if not registro:
        abort(404)
    titulo = registro.name + " - " + APPNAME
    return render_template("bancos/banco.html", registro=registro, titulo=titulo)


@bancos.route("/bank/<bank_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def bancos_banco_editar(bank_id):
    """Edita un banco existente."""
    from cacao_accounting.bancos.forms import FormularioBanco

    registro = database.session.get(Bank, bank_id)
    if not registro:
        abort(404)

    formulario = FormularioBanco(obj=registro)
    titulo = _("Editar banco") + " - " + APPNAME
    if formulario.validate_on_submit():
        registro.name = formulario.name.data
        registro.swift_code = formulario.swift_code.data or None
        database.session.commit()
        flash(_("Banco actualizado."), "success")
        return redirect(url_for("bancos.bancos_banco", bank_id=registro.id))
    return render_template("bancos/banco_nuevo.html", form=formulario, registro=registro, edit=True, titulo=titulo)


@bancos.route("/bank/<bank_id>/toggle-active", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def bancos_banco_toggle_active(bank_id):
    """Habilita o deshabilita un banco."""
    registro = database.session.get(Bank, bank_id)
    if not registro:
        abort(404)
    registro.is_active = not registro.is_active
    database.session.commit()
    flash(_("Estado del banco actualizado."), "success")
    return redirect(url_for("bancos.bancos_banco", bank_id=registro.id))


@bancos.route("/bank-account/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def bancos_cuenta_bancaria_nuevo():
    """Formulario para crear una nueva cuenta bancaria."""
    from cacao_accounting.bancos.forms import FormularioCuentaBancaria
    from cacao_accounting.contabilidad.auxiliares import (
        obtener_lista_entidades_por_id_razonsocial,
        obtener_lista_monedas_activas,
    )

    formulario = FormularioCuentaBancaria()
    formulario.bank_id.choices = [("", "")] + [
        (b[0].id, b[0].name) for b in database.session.execute(database.select(Bank).filter_by(is_active=True)).all()
    ]
    formulario.company.choices = obtener_lista_entidades_por_id_razonsocial()
    submitted_company = request.values.get("company")
    if submitted_company and not any(value == submitted_company for value, _label in formulario.company.choices):
        company_record = database.session.execute(
            database.select(Entity).filter_by(code=submitted_company)
        ).scalar_one_or_none()
        if company_record and company_record.enabled:
            # The smart-select route enforces authorization separately; keep
            # valid direct submissions visible to WTForms as well.
            formulario.company.choices.append((submitted_company, company_record.name or submitted_company))
    formulario.currency.choices = [("", "")] + obtener_lista_monedas_activas()
    selected_company = request.values.get("company") or None
    if selected_company:
        exige_acceso_compania("cash", selected_company, "crear")
    formulario.gl_account_id.choices = [("", "")] + [
        (str(account.id), f"{account.code} - {account.name}")
        for account in database.session.execute(
            database.select(Accounts).filter(
                Accounts.account_type.in_(("bank", "cash")),
                Accounts.active.is_(True),
                Accounts.enabled.is_(True),
                Accounts.group.is_(False),
            )
        ).scalars()
    ]
    formulario.default_naming_series_id.choices = [("", "")] + [
        (str(series.id), series.name) for series in get_active_naming_series("payment_entry", selected_company)
    ]
    formulario.default_external_counter_id.choices = [("", "")] + [
        (str(counter.id), counter.name)
        for counter in database.session.execute(
            database.select(ExternalCounter).filter_by(company=selected_company, counter_type="checkbook", is_active=True)
        )
        .scalars()
        .all()
    ]
    titulo = _("Nueva Cuenta Bancaria") + " - " + APPNAME
    if formulario.validate_on_submit():
        gl_account_id = request.form.get("gl_account_id") or None
        company = request.form.get("company")
        account_kind = request.form.get("account_kind") or "bank"
        default_naming_series_id = request.form.get("default_naming_series_id") or None
        default_external_counter_id = request.form.get("default_external_counter_id") or None
        exige_acceso_compania("cash", company, "crear")
        try:
            _validate_bank_account_references(
                company=company,
                bank_id=request.form.get("bank_id"),
                currency=request.form.get("currency") or None,
                gl_account_id=gl_account_id,
                account_kind=account_kind,
            )
            default_naming_series_id, default_external_counter_id = _validate_bank_account_numbering_defaults(
                company=company,
                naming_series_id=default_naming_series_id,
                external_counter_id=default_external_counter_id,
            )
        except IdentifierConfigurationError as exc:
            flash(_(str(exc)), "danger")
            return render_template(BANCOS_BANCO_CUENTA_NUEVO_HTML, form=formulario, titulo=titulo)
        cuenta = BankAccount(
            bank_id=request.form.get("bank_id") or None,
            company=company,
            account_kind=account_kind,
            account_name=request.form.get("account_name"),
            # Un número vacío es ausencia de número, no una cadena repetible:
            # la restricción única (compañía, account_no) solo debe comparar
            # números realmente informados.
            account_no=_optional_text(request.form.get("account_no")),
            iban=request.form.get("iban"),
            currency=request.form.get("currency") or None,
            gl_account_id=gl_account_id,
            default_naming_series_id=default_naming_series_id,
            default_external_counter_id=default_external_counter_id,
        )
        database.session.add(cuenta)
        try:
            database.session.flush()
            _ensure_bank_account_counter_mapping(cuenta)
            _ensure_bank_account_numbering_config(cuenta)
            database.session.commit()
        except IntegrityError:
            database.session.rollback()
            flash(_("Ya existe una cuenta bancaria con ese número para la compañía indicada."), "danger")
            return render_template(BANCOS_BANCO_CUENTA_NUEVO_HTML, form=formulario, titulo=titulo)
        return redirect("/cash_management/bank-account/list")
    return render_template(BANCOS_BANCO_CUENTA_NUEVO_HTML, form=formulario, titulo=titulo)


@bancos.route("/bank-account/<account_id>")
@modulo_activo("cash")
@login_required
def bancos_cuenta_bancaria(account_id):
    """Detalle de cuenta bancaria."""
    from flask import abort

    registro = database.session.get(BankAccount, account_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "consultar")
    titulo = registro.account_name + " - " + APPNAME
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

    puede_editar_numeracion = Permisos(
        modulo=obtener_id_modulo_por_nombre("cash"),
        usuario=current_user.id,
    ).editar

    from cacao_accounting.document_identifiers import PAYMENT_TYPE_TO_ENTITY_TYPE as ENTITY_MAP

    PAYMENT_TYPE_LABELS = {
        "pay": _("Pago a Proveedor"),
        "receive": _("Cobro de Cliente"),
        "internal_transfer": _("Transferencia Interna"),
        "debit_note": _("Nota de Debito"),
        "credit_note": _("Nota de Credito"),
    }

    configs = (
        database.session.execute(
            database.select(BankAccountNumberingConfig)
            .filter_by(bank_account_id=account_id)
            .order_by(BankAccountNumberingConfig.payment_type)
        )
        .scalars()
        .all()
    )

    numbering_configs = []
    for payment_type in PAYMENT_TYPES:
        cfg = next((c for c in configs if c.payment_type == payment_type), None)
        entity_type = ENTITY_MAP.get(payment_type, "payment_entry")
        naming_series_name = None
        counter_name = None
        if cfg:
            naming_series_name = _lookup_series_name(cfg.naming_series_id)
            counter_name = _lookup_counter_name(cfg.external_counter_id)
            numbering_configs.append(
                {
                    "payment_type": cfg.payment_type,
                    "label": PAYMENT_TYPE_LABELS.get(payment_type, payment_type),
                    "naming_series_id": cfg.naming_series_id,
                    "naming_series_name": naming_series_name,
                    "use_external_counter": cfg.use_external_counter,
                    "external_counter_id": cfg.external_counter_id,
                    "counter_name": counter_name,
                    "entity_type": entity_type,
                }
            )
        else:
            numbering_configs.append(
                {
                    "payment_type": payment_type,
                    "label": PAYMENT_TYPE_LABELS.get(payment_type, payment_type),
                    "naming_series_id": None,
                    "naming_series_name": None,
                    "use_external_counter": payment_type in ("pay", "receive"),
                    "external_counter_id": None,
                    "counter_name": None,
                    "entity_type": entity_type,
                }
            )

    company = registro.company
    naming_series_options: dict[str, list[dict[str, str]]] = {}
    for payment_type in PAYMENT_TYPES:
        et = ENTITY_MAP.get(payment_type, "payment_entry")
        naming_series_options[payment_type] = [
            {"value": s.id, "label": f"{s.name} ({s.prefix_template})"}
            for s in get_active_naming_series(entity_type=et, company=company)
        ]

    external_counter_options = []
    counters = (
        database.session.execute(
            database.select(ExternalCounter).filter_by(company=company, is_active=True, counter_type="checkbook")
        )
        .scalars()
        .all()
    )
    for c in counters:
        external_counter_options.append({"value": c.id, "label": f"{c.name} ({c.next_suggested_formatted})"})

    return render_template(
        "bancos/banco_cuenta.html",
        registro=registro,
        cuenta_contable=database.session.get(Accounts, registro.gl_account_id) if registro.gl_account_id else None,
        titulo=titulo,
        numbering_configs=numbering_configs,
        naming_series_options=naming_series_options,
        external_counter_options=external_counter_options,
        PAYMENT_TYPES=PAYMENT_TYPES,
        puede_editar_numeracion=puede_editar_numeracion,
    )


@bancos.route("/bank-account/<account_id>/numbering-config", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_cuenta_bancaria_numbering_config(account_id: str) -> ResponseReturnValue:
    """Gestiona la configuracion de numeracion por tipo de transaccion."""
    bank_account = database.session.get(BankAccount, account_id)
    if not bank_account:
        abort(404)
    if request.method == "POST":
        exige_acceso_compania("cash", bank_account.company, "editar")
        try:
            return _save_numbering_configs(bank_account)
        except IdentifierConfigurationError as exc:
            database.session.rollback()
            return {"status": "error", "message": str(exc)}, 400
        except IntegrityError:
            database.session.rollback()
            return {
                "status": "error",
                "message": _("La configuración de numeración cambió en otra sesión. Recargue e intente de nuevo."),
            }, 409

    exige_acceso_compania("cash", bank_account.company, "consultar")
    return _build_numbering_config_response(bank_account)


@bancos.route("/petty-cash/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def caja_chica_lista():
    """Listado de cajas chicas."""
    companies = _cash_company_codes()
    registros: list[PettyCashAccount] = []
    for company in companies:
        registros.extend(petty_cash_accounts(company))
    saldos = {pc.id: petty_cash_ledger_balance_in_fund_currency(pc) for pc in registros}
    vales_abiertos = {pc.id: petty_cash_open_vouchers_total(pc) for pc in registros}
    esperados = {pc.id: (saldos[pc.id] - vales_abiertos[pc.id] if saldos[pc.id] is not None else None) for pc in registros}
    pendientes = {pc.id: petty_cash_pending_replenishment_total(pc) for pc in registros}
    responsables = {}
    for pc in registros:
        custodian = database.session.get(User, pc.custodian_id) if pc.custodian_id else None
        responsables[pc.custodian_id] = (custodian.name or custodian.user) if custodian else None
    titulo = _("Listado de Cajas Chicas") + " - " + APPNAME
    return render_template(
        "bancos/caja_chica_lista.html",
        registros=registros,
        saldos=saldos,
        vales_abiertos=vales_abiertos,
        esperados=esperados,
        pendientes=pendientes,
        responsables=responsables,
        creatable_companies=_cash_creatable_companies(),
        titulo=titulo,
    )


@bancos.route("/petty-cash/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_nuevo():
    """Formulario para crear una nueva caja chica."""
    from cacao_accounting.bancos.forms import FormularioCajaChica
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_monedas

    formulario = FormularioCajaChica()
    formulario.company.choices = [(code, code) for code in _cash_company_codes()]
    formulario.currency.choices = [("", "")] + obtener_lista_monedas()
    usuarios = [
        (str(u.id), u.name or u.user) for u in database.session.execute(database.select(User).filter_by(active=True)).scalars()
    ]
    titulo = _("Nueva Caja Chica") + " - " + APPNAME

    if formulario.validate_on_submit() or request.method == "POST":
        company = request.form.get("company")
        if not company:
            flash(_("Seleccione una compañía."), "danger")
            return render_template(BANCOS_CAJA_CHICA_NUEVO_HTML, form=formulario, usuarios=usuarios, titulo=titulo)
        exige_acceso_compania("cash", company, "crear")
        try:
            create_petty_cash_account(
                company=company,
                account_id=request.form.get("account_id") or "",
                name=request.form.get("name") or "",
                currency=request.form.get("currency") or None,
                custodian_id=request.form.get("custodian_id") or None,
                float_amount=_form_decimal("float_amount", "0"),
                overdraft_limit=_form_decimal("overdraft_limit", "0"),
                is_default=request.form.get("is_default") == "1",
                is_active=request.form.get("is_active") is not None,
                notes=request.form.get("notes") or None,
            )
        except ValueError as exc:
            flash(_(str(exc)), "danger")
            return render_template(BANCOS_CAJA_CHICA_NUEVO_HTML, form=formulario, usuarios=usuarios, titulo=titulo)
        return redirect(url_for("bancos.caja_chica_lista"))

    return render_template(BANCOS_CAJA_CHICA_NUEVO_HTML, form=formulario, usuarios=usuarios, titulo=titulo)


@bancos.route("/petty-cash/<pc_id>")
@modulo_activo("cash")
@login_required
def caja_chica(pc_id):
    """Detalle de una caja chica."""
    registro = database.session.get(PettyCashAccount, pc_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "consultar")
    titulo = registro.name + " - " + APPNAME
    cuenta = database.session.get(Accounts, registro.account_id) if registro.account_id else None
    responsable = database.session.get(User, registro.custodian_id) if registro.custodian_id else None
    saldo = petty_cash_ledger_balance_in_fund_currency(registro)
    vales_abiertos = petty_cash_open_vouchers_total(registro)
    esperado = saldo - vales_abiertos if saldo is not None else None
    pendiente_reposicion = petty_cash_pending_replenishment_total(registro)
    return render_template(
        "bancos/caja_chica.html",
        registro=registro,
        cuenta=cuenta,
        responsable=responsable,
        saldo=saldo,
        vales_abiertos=vales_abiertos,
        esperado=esperado,
        pendiente_reposicion=pendiente_reposicion,
        can_edit_cash=_cash_can_edit(registro.company),
        titulo=titulo,
    )


@bancos.route("/petty-cash/<pc_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def caja_chica_editar(pc_id):
    """Edita una caja chica."""
    registro = database.session.get(PettyCashAccount, pc_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "editar")
    from cacao_accounting.bancos.forms import FormularioCajaChica
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_monedas

    if request.method == "POST":
        try:
            update_petty_cash_account(
                registro,
                name=request.form.get("name"),
                account_id=request.form.get("account_id") or None,
                currency=request.form.get("currency") or None,
                custodian_id=request.form.get("custodian_id") or None,
                float_amount=_form_decimal("float_amount", "0") if request.form.get("float_amount") else None,
                overdraft_limit=_form_decimal("overdraft_limit", "0") if request.form.get("overdraft_limit") else None,
                notes=request.form.get("notes") or None,
                actor_id=str(current_user.id),
            )
        except ValueError as exc:
            flash(_(str(exc)), "danger")
        return redirect(url_for(BANCOS_CAJA_CHICA_ENDPOINT, pc_id=registro.id))

    formulario = FormularioCajaChica(
        name=registro.name,
        company=registro.company,
        account_id=registro.account_id,
        currency=registro.currency,
        custodian_id=registro.custodian_id,
        float_amount=str(registro.float_amount or 0),
        overdraft_limit=str(registro.overdraft_limit or 0),
        notes=registro.notes,
    )
    formulario.company.choices = [(code, code) for code in _cash_company_codes()]
    formulario.currency.choices = [("", "")] + obtener_lista_monedas()
    usuarios = [
        (str(u.id), u.name or u.user) for u in database.session.execute(database.select(User).filter_by(active=True)).scalars()
    ]
    cuenta = database.session.get(Accounts, registro.account_id) if registro.account_id else None
    responsable = database.session.get(User, registro.custodian_id) if registro.custodian_id else None
    titulo = _("Editar Caja Chica") + " - " + APPNAME
    return render_template(
        BANCOS_CAJA_CHICA_NUEVO_HTML,
        form=formulario,
        registro=registro,
        usuarios=usuarios,
        cuenta=cuenta,
        responsable=responsable,
        titulo=titulo,
    )


@bancos.route("/petty-cash/<pc_id>/default", methods=["POST"])
@modulo_activo("cash")
@login_required
def caja_chica_predeterminada(pc_id):
    """Marca una caja chica como predeterminada de su compania."""
    registro = database.session.get(PettyCashAccount, pc_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "editar")
    set_petty_cash_default(registro)
    flash(_("Caja chica marcada como predeterminada."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_ENDPOINT, pc_id=registro.id))


@bancos.route("/petty-cash/<pc_id>/toggle", methods=["POST"])
@modulo_activo("cash")
@login_required
def caja_chica_alternar(pc_id):
    """Alterna el estado activo/inactivo de una caja chica."""
    registro = database.session.get(PettyCashAccount, pc_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "editar")
    try:
        toggle_petty_cash_active(registro)
    except ValueError as exc:
        database.session.rollback()
        flash(str(exc), "danger")
        return redirect(url_for(BANCOS_CAJA_CHICA_ENDPOINT, pc_id=registro.id))
    flash(_("Estado de la caja chica actualizado."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_ENDPOINT, pc_id=registro.id))


# --------------------------------------------------------------------------------------------- #
# Vale de Caja Chica
# --------------------------------------------------------------------------------------------- #
def _obtener_fondos_compania():
    """Devuelve los fondos de caja chica de la compania del usuario."""
    companies = _cash_company_codes()
    registros = []
    for company in companies:
        registros.extend(petty_cash_accounts(company))
    return registros


def _fondos_moneda_efectiva(fondos) -> dict[str, str]:
    """Mapea cada fondo a la moneda efectiva de su conciliación (#2341)."""
    monedas: dict[str, str] = {}
    for fondo in fondos:
        try:
            monedas[fondo.id] = petty_cash_fund_currency(fondo)
        except ValueError:
            monedas[fondo.id] = ""
    return monedas


def _cash_company_codes() -> list[str]:
    """Devuelve las companias visibles segun permisos del modulo de Caja y Bancos."""
    scope = _cash_accessible_companies()
    query = database.select(Book.entity).distinct()
    if scope is not None:
        query = query.where(Book.entity.in_(scope))
    return [str(code) for code in database.session.execute(query).scalars() if code]


@bancos.route("/petty-cash-voucher/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def caja_chica_vale_lista():
    """Listado de vales de caja chica."""
    companies = _cash_company_codes()
    registros = []
    for company in companies:
        registros.extend(petty_cash_vouchers(company))
    fondos = _petty_cash_fund_labels({registro.petty_cash_id for registro in registros if registro.petty_cash_id})
    titulo = _("Listado de Vales de Caja Chica") + " - " + APPNAME
    return render_template(
        "bancos/caja_chica_vale_lista.html",
        registros=registros,
        fondos=fondos,
        creatable_companies=_cash_creatable_companies(),
        titulo=titulo,
    )


@bancos.route("/petty-cash-voucher/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_vale_nuevo():
    """Formulario para crear un vale de caja chica."""
    from cacao_accounting.bancos.forms import FormularioPettyCashVoucher

    formulario = FormularioPettyCashVoucher()
    companies = [(code, code) for code in _cash_company_codes()]
    formulario.company.choices = companies
    fondos = _obtener_fondos_compania()
    formulario.petty_cash_id.choices = [(f.id, f"{f.company} - {f.name}") for f in fondos]
    titulo = _("Nuevo Vale de Caja Chica") + " - " + APPNAME

    if formulario.validate_on_submit() or request.method == "POST":
        company = request.form.get("company")
        petty_cash_id = request.form.get("petty_cash_id")
        if not company or not petty_cash_id:
            flash(_("Seleccione la compañía y la caja chica."), "danger")
            return render_template(
                BANCOS_CAJA_CHICA_VALE_NUEVO_HTML,
                form=formulario,
                fondos=fondos,
                titulo=titulo,
                vale=_voucher_form_state(fondos),
            )
        exige_acceso_compania("cash", company, "crear")
        try:
            create_petty_cash_voucher(
                company=company,
                petty_cash_id=petty_cash_id,
                posted_date=date.fromisoformat(request.form.get("posting_date") or date.today().isoformat()),
                delivered_to=request.form.get("delivered_to") or None,
                concept=request.form.get("concept") or "",
                amount=_form_decimal("amount", "0"),
                cost_center_code=request.form.get("cost_center_code") or None,
                unit_code=request.form.get("unit_code") or None,
                project_code=request.form.get("project_code") or None,
                comments=request.form.get("comments") or None,
                naming_series_id=request.form.get("naming_series") or None,
            )
        except ValueError as exc:
            flash(_(str(exc)), "danger")
            return render_template(
                BANCOS_CAJA_CHICA_VALE_NUEVO_HTML,
                form=formulario,
                fondos=fondos,
                titulo=titulo,
                vale=_voucher_form_state(fondos),
            )
        flash(_("Vale de caja chica creado."), "success")
        return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))

    # Prellenar dimensiones segun la compania seleccionada (requiere JS/alpine del cliente)
    return render_template(BANCOS_CAJA_CHICA_VALE_NUEVO_HTML, form=formulario, fondos=fondos, titulo=titulo)


def _voucher_model_state(voucher: PettyCashVoucher, fondos: list) -> SimpleNamespace:
    """Construye el estado del formulario a partir de un vale persistido."""
    fondo = next((registro for registro in fondos if registro.id == voucher.petty_cash_id), None)
    return SimpleNamespace(
        version=voucher.version,
        company=voucher.company or "",
        company_label=voucher.company or "",
        naming_series_id=voucher.naming_series_id or "",
        petty_cash_id=voucher.petty_cash_id or "",
        petty_cash_label=f"{fondo.company} - {fondo.name}" if fondo else (voucher.petty_cash_id or ""),
        transaction_currency=voucher.transaction_currency or (fondo.currency if fondo else ""),
        posting_date=voucher.posting_date,
        amount=voucher.amount,
        cost_center_code=voucher.cost_center_code or "",
        unit_code=voucher.unit_code or "",
        project_code=voucher.project_code or "",
    )


def _update_petty_cash_voucher_from_request(voucher: PettyCashVoucher) -> ResponseReturnValue | None:
    """Apply a guarded petty cash voucher edit and return a redirect on completion."""
    if not check_document_version(voucher, request.form.get("version")):
        return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))
    try:
        update_petty_cash_voucher(
            voucher,
            company=request.form.get("company") or voucher.company,
            petty_cash_id=request.form.get("petty_cash_id") or voucher.petty_cash_id,
            posted_date=date.fromisoformat(request.form.get("posting_date") or date.today().isoformat()),
            delivered_to=request.form.get("delivered_to") or None,
            concept=request.form.get("concept") or "",
            amount=_form_decimal("amount", "0"),
            cost_center_code=request.form.get("cost_center_code") or None,
            unit_code=request.form.get("unit_code") or None,
            project_code=request.form.get("project_code") or None,
            comments=request.form.get("comments") or None,
        )
    except StaleDataError:
        reject_stale_document_edit()
        return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return None
    flash(_("Vale de caja chica actualizado."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))


@bancos.route("/petty-cash-voucher/<v_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def caja_chica_vale_editar(v_id):
    """Edita un vale de caja chica mientras permanece en borrador."""
    from cacao_accounting.bancos.forms import FormularioPettyCashVoucher

    voucher = database.session.get(PettyCashVoucher, v_id)
    if not voucher:
        abort(404)
    exige_acceso_compania("cash", voucher.company or "", "editar")
    if (voucher.voucher_status or "borrador") != "borrador":
        flash(_("Solo se pueden editar vales en estado borrador."), "danger")
        return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))

    formulario = FormularioPettyCashVoucher()
    formulario.company.choices = [(code, code) for code in _cash_company_codes()]
    fondos = _obtener_fondos_compania()
    formulario.petty_cash_id.choices = [(f.id, f"{f.company} - {f.name}") for f in fondos]
    titulo = _("Editar Vale de Caja Chica") + " - " + APPNAME

    if request.method == "POST":
        response = _update_petty_cash_voucher_from_request(voucher)
        if response is not None:
            return response

    formulario.delivered_to.data = voucher.delivered_to
    formulario.concept.data = voucher.concept
    formulario.amount.data = f"{voucher.amount or 0:.2f}"
    formulario.comments.data = voucher.comments
    return render_template(
        BANCOS_CAJA_CHICA_VALE_NUEVO_HTML,
        form=formulario,
        fondos=fondos,
        titulo=titulo,
        vale=_voucher_model_state(voucher, fondos),
    )


def _voucher_form_state(fondos: list) -> SimpleNamespace:
    """Rehidrata los selectores del vale con los valores del POST rechazado."""
    petty_cash_id = request.form.get("petty_cash_id") or ""
    fondo = next((registro for registro in fondos if registro.id == petty_cash_id), None)
    return SimpleNamespace(
        company=request.form.get("company") or "",
        company_label=request.form.get("company") or "",
        naming_series_id=request.form.get("naming_series") or "",
        petty_cash_id=petty_cash_id,
        petty_cash_label=f"{fondo.company} - {fondo.name}" if fondo else "",
        transaction_currency=fondo.currency if fondo else "",
        posting_date=None,
        amount=None,
        cost_center_code=request.form.get("cost_center_code") or "",
        unit_code=request.form.get("unit_code") or "",
        project_code=request.form.get("project_code") or "",
    )


@bancos.route("/petty-cash-voucher/<v_id>/status", methods=["POST"])
@modulo_activo("cash")
@login_required
def caja_chica_vale_estado(v_id):
    """Cambia el estado de un vale de caja chica."""
    voucher = database.session.get(PettyCashVoucher, v_id)
    if not voucher:
        abort(404)
    exige_acceso_compania("cash", voucher.company or "", "editar")
    new_status = request.form.get("status") or ""
    try:
        set_petty_cash_voucher_status(voucher, new_status)
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Estado del vale actualizado."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_VALE_LISTA))


@bancos.route("/petty-cash-voucher/<v_id>/liquidate")
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_vale_liquidar(v_id):
    """Abre el formulario para convertir un vale entregado en gasto."""
    voucher = database.session.get(PettyCashVoucher, v_id)
    if not voucher:
        abort(404)
    exige_acceso_compania("cash", voucher.company or "", "crear")
    return redirect(url_for("bancos.caja_chica_vale_rendicion", v_id=voucher.id))


def _rendition_posting_date_from_form() -> date | None:
    """Lee y valida la fecha opcional de la rendición desde el formulario."""
    raw_posting_date = (request.form.get("posting_date") or "").strip()
    if not raw_posting_date:
        return None
    try:
        return date.fromisoformat(raw_posting_date)
    except ValueError as exc:
        raise ValueError(_("La fecha de la rendición no es válida.")) from exc


def _process_rendition_post(voucher: PettyCashVoucher) -> None:
    """Guarda o contabiliza la rendición enviada por el formulario."""
    try:
        lines = _rendition_lines_from_request(request.form)
        confirmed_by = str(current_user.id) if request.form.get("remainder_confirmed") else None
        draft = save_petty_cash_rendition_draft(
            voucher_id=voucher.id,
            lines=lines,
            remainder_confirmed_by=confirmed_by,
            remainder_confirmed_at=date.today() if confirmed_by else None,
            remarks=request.form.get("remarks") or None,
            actor_id=str(current_user.id),
            posting_date=_rendition_posting_date_from_form(),
        )
        if request.form.get("action") == "post":
            post_petty_cash_rendition_draft(draft.expense_id, actor_id=str(current_user.id))
            flash(_("Rendición de vale contabilizada correctamente."), "success")
        else:
            flash(_("Rendición guardada como borrador."), "success")
    except ValueError as exc:
        flash_error(exc)


@bancos.route("/petty-cash-voucher/<v_id>/rendition", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_vale_rendicion(v_id):
    """Registra o retoma la rendición en borrador de un vale entregado."""
    voucher = database.session.get(PettyCashVoucher, v_id)
    if not voucher:
        abort(404)
    exige_acceso_compania("cash", voucher.company or "", "crear")
    draft = get_petty_cash_rendition_draft(voucher.id)
    if request.method == "POST":
        _process_rendition_post(voucher)
        return redirect(url_for("bancos.caja_chica_vale_rendicion", v_id=voucher.id))
    fund = database.session.get(PettyCashAccount, voucher.petty_cash_id) if voucher.petty_cash_id else None
    return render_template(
        "bancos/caja_chica_rendicion.html",
        voucher=voucher,
        draft=draft,
        fund=fund,
        vouchers_currency=petty_cash_fund_currency(fund) if fund else voucher.transaction_currency,
        default_posting_date=(draft.posting_date if draft and draft.posting_date else date.today()).isoformat(),
        titulo=_("Rendición de Vale de Caja Chica") + " - " + APPNAME,
    )


def _rendition_lines_from_request(form_data) -> list[PettyCashExpenseLine]:
    """Lee hasta veinte líneas de rendición del formulario."""
    lines: list[PettyCashExpenseLine] = []
    for index in range(20):
        account = (form_data.get(f"rendition_account_{index}") or "").strip()
        amount_raw = (form_data.get(f"rendition_amount_{index}") or "").strip()
        if not account and not amount_raw:
            continue
        if not account or not amount_raw:
            raise ValueError(_("Cada línea de la rendición requiere cuenta e importe."))
        try:
            amount = Decimal(amount_raw)
        except InvalidOperation as exc:
            raise ValueError(_("El importe de la rendición no es válido.")) from exc
        lines.append(
            PettyCashExpenseLine(
                expense_account_code=account,
                amount=amount,
                cost_center_code=(form_data.get(f"rendition_cost_center_{index}") or "").strip(),
                remarks=(form_data.get(f"rendition_remarks_{index}") or "").strip() or None,
            )
        )
    if not lines:
        raise ValueError(_("La rendición requiere al menos una línea."))
    return lines


# --------------------------------------------------------------------------------------------- #
# Gasto de Caja Chica
# --------------------------------------------------------------------------------------------- #
@bancos.route("/petty-cash-expense/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def caja_chica_gasto_lista():
    """Listado de gastos de caja chica."""
    consulta = _paginate_list(
        PettyCashExpense,
        (
            PettyCashExpense.document_no,
            PettyCashExpense.beneficiary,
            PettyCashExpense.concept,
            PettyCashExpense.expense_account_code,
            PettyCashExpense.company,
        ),
        database.select(PettyCashExpense).order_by(PettyCashExpense.posting_date.desc(), PettyCashExpense.id.desc()),
    )
    fondos = _petty_cash_fund_labels({registro.petty_cash_id for registro in consulta.items if registro.petty_cash_id})
    titulo = _("Listado de Gastos de Caja Chica") + " - " + APPNAME
    return render_template(
        "bancos/caja_chica_gasto_lista.html",
        consulta=consulta,
        fondos=fondos,
        creatable_companies=_cash_creatable_companies(),
        titulo=titulo,
    )


def _currency_input_step(currency_code: str | None) -> str:
    """Devuelve el paso HTML del importe según los decimales de la moneda."""
    decimals = currency_decimals(currency_code)
    if decimals <= 0:
        return "1"
    return "0." + ("0" * (decimals - 1)) + "1"


def _configure_petty_cash_expense_form(formulario) -> list[Any]:
    """Configura las opciones de los selectores del formulario de gasto."""
    formulario.company.choices = [(code, code) for code in _cash_company_codes()]
    fondos = _obtener_fondos_compania()
    formulario.petty_cash_id.choices = [(f.id, f"{f.company} - {f.name}") for f in fondos]
    from cacao_accounting.database import Currency, TaxRule

    formulario.transaction_currency.choices = [("", _("Moneda del fondo"))] + [
        (currency.code, f"{currency.code} - {currency.name}")
        for currency in database.session.execute(
            database.select(Currency).where(Currency.active.is_(True)).order_by(Currency.code)
        ).scalars()
    ]
    formulario.withholding_rule_id.choices = [("", "")] + [
        (str(rule.id), f"{rule.company} - {rule.name}")
        for rule in database.session.execute(
            database.select(TaxRule)
            .where(TaxRule.tax_type == "withholding", TaxRule.is_active.is_(True))
            .order_by(TaxRule.name)
        ).scalars()
    ]
    return fondos


def _expense_form_state(expense: PettyCashExpense | None = None) -> SimpleNamespace:
    """Rehidrata los smart selects del gasto desde el POST o desde el borrador."""
    if request.method == "POST":
        return SimpleNamespace(
            company=request.form.get("company") or "",
            naming_series_id=request.form.get("naming_series") or "",
            petty_cash_id=request.form.get("petty_cash_id") or "",
            expense_account_code=request.form.get("expense_account_code") or "",
            cost_center_code=request.form.get("cost_center_code") or "",
            unit_code=request.form.get("unit_code") or "",
            project_code=request.form.get("project_code") or "",
        )
    if expense is not None:
        return SimpleNamespace(
            company=expense.company or "",
            naming_series_id=expense.naming_series_id or "",
            petty_cash_id=expense.petty_cash_id or "",
            expense_account_code=expense.expense_account_code or "",
            cost_center_code=expense.cost_center_code or "",
            unit_code=expense.unit_code or "",
            project_code=expense.project_code or "",
        )
    return SimpleNamespace(
        company="",
        naming_series_id="",
        petty_cash_id="",
        expense_account_code="",
        cost_center_code="",
        unit_code="",
        project_code="",
    )


def _expense_tax_lines_for_form(expense: PettyCashExpense | None) -> list[dict[str, Any]]:
    """Devuelve las líneas fiscales de un borrador para renderizar su edición."""
    if expense is None:
        return []
    from cacao_accounting.database import PettyCashExpenseTaxLine

    rows = (
        database.session.execute(
            database.select(PettyCashExpenseTaxLine)
            .where(PettyCashExpenseTaxLine.expense_id == expense.id)
            .order_by(PettyCashExpenseTaxLine.created, PettyCashExpenseTaxLine.id)
        )
        .scalars()
        .all()
    )
    result = []
    for row in rows:
        account = database.session.get(Accounts, row.account_id) if row.account_id else None
        result.append(
            {
                "concept": row.concept,
                "base_amount": str(row.base_amount or 0),
                "rate": str(row.rate or 0),
                "account_id": account.code if account is not None else (row.account_id or ""),
                "is_included": bool(row.is_included),
                "is_exempt": bool(row.is_exempt),
            }
        )
    return result


def _render_petty_cash_expense_form(
    formulario,
    funds,
    title,
    selected_fund_id: str | None = None,
    *,
    expense: PettyCashExpense | None = None,
    tax_lines: list[dict[str, Any]] | None = None,
):
    """Renderiza el formulario con el paso de importe de cada fondo."""
    fund_amount_steps = {f.id: _currency_input_step(f.currency) for f in funds}
    amount_step = fund_amount_steps.get(selected_fund_id or "", "0.01")
    return render_template(
        BANCOS_CAJA_CHICA_GASTO_NUEVO_HTML,
        form=formulario,
        fondos=funds,
        fund_amount_steps=fund_amount_steps,
        amount_step=amount_step,
        titulo=title,
        expense=expense,
        form_state=_expense_form_state(expense),
        tax_lines=tax_lines or [],
    )


@bancos.route("/petty-cash-expense/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_gasto_nuevo():
    """Formulario para crear un gasto de caja chica (borrador o posteado)."""
    from cacao_accounting.bancos.forms import FormularioPettyCashExpense

    formulario = FormularioPettyCashExpense()
    fondos = _configure_petty_cash_expense_form(formulario)
    voucher_id = request.args.get("voucher_id") or request.form.get("voucher_id") or ""
    voucher = _voucher_for_expense_form(voucher_id, fondos)
    if voucher and request.method == "GET":
        _prefill_expense_form_from_voucher(formulario, voucher)
    titulo = _("Nuevo Gasto de Caja Chica") + " - " + APPNAME

    if formulario.validate_on_submit() or request.method == "POST":
        return _submit_petty_cash_expense_form(formulario, fondos, titulo)

    selected_fund = next((f for f in fondos if f.id == formulario.petty_cash_id.data), None)
    return _render_petty_cash_expense_form(
        formulario,
        fondos,
        titulo,
        selected_fund.id if selected_fund else None,
    )


@bancos.route("/petty-cash-expense/<e_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def caja_chica_gasto_editar(e_id):
    """Abre, edita o contabiliza un gasto directo en borrador."""
    expense = database.session.get(PettyCashExpense, e_id)
    if not expense:
        abort(404)
    exige_acceso_compania("cash", expense.company or "", "editar")
    if expense.docstatus != 0:
        flash(_("Solo se pueden editar gastos en estado borrador."), "danger")
        return redirect(url_for("bancos.caja_chica_gasto_lista"))
    if expense.voucher_id and (expense.remarks or "").startswith("petty-cash-rendition:"):
        return redirect(url_for("bancos.caja_chica_vale_rendicion", v_id=expense.voucher_id))

    from cacao_accounting.bancos.forms import FormularioPettyCashExpense

    formulario = FormularioPettyCashExpense()
    fondos = _configure_petty_cash_expense_form(formulario)
    titulo = _("Editar Gasto de Caja Chica") + " - " + APPNAME
    if request.method == "POST":
        return _submit_petty_cash_expense_form(formulario, fondos, titulo, expense=expense)
    _prefill_expense_form_from_record(formulario, expense)
    return _render_petty_cash_expense_form(
        formulario,
        fondos,
        titulo,
        expense.petty_cash_id,
        expense=expense,
        tax_lines=_expense_tax_lines_for_form(expense),
    )


@bancos.route("/petty-cash-expense/<e_id>/post", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_gasto_contabilizar(e_id):
    """Contabiliza explícitamente un gasto directo en borrador."""
    expense = database.session.get(PettyCashExpense, e_id)
    if not expense:
        abort(404)
    exige_acceso_compania("cash", expense.company or "", "crear")
    try:
        post_petty_cash_expense_draft(expense.id, actor_id=str(current_user.id))
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Gasto de caja chica registrado y contabilizado."), "success")
    return redirect(url_for("bancos.caja_chica_gasto_lista"))


def _voucher_for_expense_form(voucher_id, funds):
    """Load a voucher only when its company and fund are visible to the user."""
    voucher = database.session.get(PettyCashVoucher, voucher_id) if voucher_id else None
    if voucher is None:
        return None
    exige_acceso_compania("cash", voucher.company or "", "crear")
    if voucher.petty_cash_id not in {fund.id for fund in funds}:
        abort(403)
    return voucher


def _prefill_expense_form_from_voucher(formulario, voucher) -> None:
    """Copy authorized voucher values into the new expense form."""
    formulario.company.data = voucher.company
    formulario.petty_cash_id.data = voucher.petty_cash_id
    formulario.voucher_id.data = voucher.id
    formulario.beneficiary.data = voucher.delivered_to
    formulario.concept.data = voucher.concept
    formulario.amount.data = f"{voucher.amount or 0:.2f}"
    formulario.cost_center_code.data = voucher.cost_center_code
    formulario.unit_code.data = voucher.unit_code
    formulario.project_code.data = voucher.project_code


def _prefill_expense_form_from_record(formulario, expense: PettyCashExpense) -> None:
    """Carga en el formulario los campos de un gasto en borrador persistido."""
    formulario.company.data = expense.company or ""
    formulario.petty_cash_id.data = expense.petty_cash_id or ""
    formulario.naming_series.data = expense.naming_series_id or ""
    formulario.voucher_id.data = expense.voucher_id or ""
    formulario.posting_date.data = expense.posting_date.isoformat() if expense.posting_date else ""
    formulario.beneficiary.data = expense.beneficiary or ""
    formulario.concept.data = expense.concept or ""
    formulario.expense_account_code.data = expense.expense_account_code or ""
    formulario.amount.data = f"{expense.amount or 0:.2f}"
    formulario.transaction_currency.data = expense.transaction_currency or ""
    formulario.exchange_rate.data = str(expense.exchange_rate) if expense.exchange_rate is not None else ""
    formulario.withholding_rule_id.data = expense.withholding_tax_rule_id or ""
    formulario.cost_center_code.data = expense.cost_center_code or ""
    formulario.unit_code.data = expense.unit_code or ""
    formulario.project_code.data = expense.project_code or ""
    formulario.remarks.data = expense.remarks or ""


def _expense_details_from_request() -> PettyCashExpenseDetails:
    """Construye los detalles validados del formulario de gasto."""
    raw_date = (request.form.get("posting_date") or "").strip()
    try:
        posted_date = date.fromisoformat(raw_date) if raw_date else date.today()
    except ValueError as exc:
        raise ValueError(_("La fecha del gasto no es válida.")) from exc
    exchange_raw = request.form.get("exchange_rate")
    return PettyCashExpenseDetails(
        beneficiary=request.form.get("beneficiary") or None,
        unit_code=request.form.get("unit_code") or None,
        project_code=request.form.get("project_code") or None,
        posted_date=posted_date,
        voucher_id=request.form.get("voucher_id") or None,
        remarks=request.form.get("remarks") or None,
        actor_id=str(current_user.id),
        naming_series_id=request.form.get("naming_series") or None,
        overdraft_reason=request.form.get("overdraft_reason") or None,
        withholding_tax_rule_id=request.form.get("withholding_rule_id") or None,
        transaction_currency=request.form.get("transaction_currency") or None,
        exchange_rate=(_form_decimal("exchange_rate", "0") if exchange_raw else None),
        tax_lines=_tax_lines_from_form(),
    )


def _submit_petty_cash_expense_form(formulario, funds, title, *, expense: PettyCashExpense | None = None):
    """Valida compañía y guarda el gasto como borrador o lo contabiliza."""
    company = request.form.get("company") or (expense.company if expense is not None else None)
    petty_cash_id = request.form.get("petty_cash_id") or (expense.petty_cash_id if expense is not None else None)
    if not company or not petty_cash_id:
        flash(_("Seleccione la compañía y la caja chica."), "danger")
        return _render_petty_cash_expense_form(formulario, funds, title, petty_cash_id, expense=expense)
    exige_acceso_compania("cash", company, "editar" if expense is not None else "crear")
    default_action = "draft" if expense is not None else "post"
    action = (request.form.get("action") or default_action).strip().lower()
    save_as_draft = action in {"draft", "save", "save_draft", "borrador"}
    try:
        details = _expense_details_from_request()
        expense_account_code = request.form.get("expense_account_code") or ""
        concept = request.form.get("concept") or ""
        amount = _form_decimal("amount", "0")
        cost_center_code = request.form.get("cost_center_code") or ""
        if save_as_draft:
            save_petty_cash_expense_draft(
                company=company,
                petty_cash_id=petty_cash_id,
                expense_account_code=expense_account_code,
                concept=concept,
                amount=amount,
                cost_center_code=cost_center_code,
                details=details,
                expense_id=expense.id if expense is not None else None,
            )
            flash(_("Gasto de caja chica guardado como borrador."), "success")
            return redirect(url_for("bancos.caja_chica_gasto_lista"))
        if expense is None:
            create_petty_cash_expense(
                company=company,
                petty_cash_id=petty_cash_id,
                expense_account_code=expense_account_code,
                concept=concept,
                amount=amount,
                cost_center_code=cost_center_code,
                details=details,
            )
        else:
            save_petty_cash_expense_draft(
                company=company,
                petty_cash_id=petty_cash_id,
                expense_account_code=expense_account_code,
                concept=concept,
                amount=amount,
                cost_center_code=cost_center_code,
                details=details,
                expense_id=expense.id,
                commit=False,
            )
            post_petty_cash_expense_draft(expense.id, actor_id=str(current_user.id))
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return _render_petty_cash_expense_form(
            formulario,
            funds,
            title,
            petty_cash_id,
            expense=expense,
            tax_lines=_expense_tax_lines_for_form(expense) if request.method == "GET" else None,
        )
    flash(_("Gasto de caja chica registrado y contabilizado."), "success")
    return redirect(url_for("bancos.caja_chica_gasto_lista"))


@bancos.route("/petty-cash-reconciliation/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def caja_chica_conciliacion_lista():
    """Lista las conciliaciones de caja chica visibles para el usuario."""
    query = database.select(PettyCashReconciliation).order_by(PettyCashReconciliation.reconciliation_date.desc())
    scope = _cash_accessible_companies()
    if scope is not None:
        query = query.where(PettyCashReconciliation.company.in_(scope))
    registros = list(database.session.execute(query).scalars())
    fondos = _petty_cash_fund_labels({registro.petty_cash_id for registro in registros})
    return render_template(
        "bancos/caja_chica_conciliacion_lista.html",
        registros=registros,
        fondos=fondos,
        titulo=_("Conciliaciones de Caja Chica") + " - " + APPNAME,
    )


def _tax_lines_from_form() -> tuple[PettyCashExpenseTaxLineInput, ...]:
    """Lee las líneas fiscales opcionales del formulario de gasto."""
    lines: list[PettyCashExpenseTaxLineInput] = []
    for index in range(3):
        base_raw = request.form.get(f"tax_base_{index}")
        account = request.form.get(f"tax_account_{index}") or ""
        if base_raw in (None, "") and not account:
            continue
        try:
            base = Decimal(base_raw or 0)
            rate = Decimal(request.form.get(f"tax_rate_{index}") or 0)
        except InvalidOperation as exc:
            raise ValueError(_("La base o la tasa de la línea fiscal no es válida.")) from exc
        lines.append(
            PettyCashExpenseTaxLineInput(
                concept=request.form.get(f"tax_concept_{index}") or _("Impuesto"),
                base_amount=base,
                rate=rate,
                account_id=account,
                is_included=bool(request.form.get(f"tax_included_{index}")),
                is_exempt=bool(request.form.get(f"tax_exempt_{index}")),
            )
        )
    return tuple(lines)


def _denominations_from_form() -> list[tuple[Decimal, int]]:
    """Lee las filas de denominaciones enviadas por el arqueo."""
    rows: list[tuple[Decimal, int]] = []
    for index in range(20):
        raw_value = request.form.get(f"denomination_value_{index}")
        raw_quantity = request.form.get(f"denomination_qty_{index}")
        if raw_value in (None, "") and raw_quantity in (None, ""):
            continue
        try:
            value = Decimal(raw_value or 0)
            quantity = int(raw_quantity or 0)
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(_("La denominación o su cantidad no es válida.")) from exc
        rows.append((value, quantity))
    return rows


@bancos.route("/petty-cash-reconciliation/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_conciliacion_nueva():
    """Crea una conciliacion de caja chica en borrador."""
    fondos = _obtener_fondos_compania()
    if request.method == "POST":
        company = request.form.get("company") or ""
        exige_acceso_compania("cash", company, "crear")
        try:
            create_petty_cash_reconciliation(
                company=company,
                petty_cash_id=request.form.get("petty_cash_id") or "",
                reconciliation_date=date.fromisoformat(request.form.get("reconciliation_date") or date.today().isoformat()),
                counted_cash=_form_decimal("counted_cash", "0"),
                explanation=request.form.get("explanation") or None,
                denominations=_denominations_from_form(),
            )
        except (PostingError, ValueError) as exc:
            flash(_(str(exc)), "danger")
        else:
            flash(_("Conciliación de caja chica creada."), "success")
            return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))
    return render_template(
        "bancos/caja_chica_conciliacion_nueva.html",
        fondos=fondos,
        fund_currencies=_fondos_moneda_efectiva(fondos),
        today=date.today().isoformat(),
        submitted_data=request.form if request.method == "POST" else {},
        titulo=_("Nueva Conciliación de Caja Chica") + " - " + APPNAME,
    )


@bancos.route("/petty-cash-reconciliation/<r_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def caja_chica_conciliacion_editar(r_id):
    """Edita la fecha, el efectivo contado y la explicacion de un borrador."""
    conciliacion = database.session.get(PettyCashReconciliation, r_id)
    if not conciliacion:
        abort(404)
    exige_acceso_compania("cash", conciliacion.company or "", "editar")
    if conciliacion.status != "borrador":
        abort(400)
    if request.method == "POST":
        if not check_document_version(conciliacion, request.form.get("version")):
            return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))
        try:
            update_petty_cash_reconciliation(
                reconciliation=conciliacion,
                reconciliation_date=date.fromisoformat(request.form.get("reconciliation_date") or date.today().isoformat()),
                counted_cash=_form_decimal("counted_cash", "0"),
                explanation=request.form.get("explanation") or None,
                denominations=_denominations_from_form(),
            )
        except StaleDataError:
            reject_stale_document_edit()
            return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))
        except (PostingError, ValueError, InvalidOperation) as exc:
            flash(_(str(exc)), "danger")
        else:
            flash(_("Conciliación de caja chica actualizada."), "success")
            return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))
    fondo = database.session.get(PettyCashAccount, conciliacion.petty_cash_id)
    try:
        fondo_currency = petty_cash_fund_currency(fondo) if fondo else ""
    except ValueError:
        fondo_currency = ""
    from cacao_accounting.database import PettyCashReconciliationDenomination

    denominations = (
        database.session.execute(
            database.select(PettyCashReconciliationDenomination)
            .filter_by(reconciliation_id=conciliacion.id)
            .order_by(PettyCashReconciliationDenomination.denomination.desc())
        )
        .scalars()
        .all()
    )
    return render_template(
        "bancos/caja_chica_conciliacion_nueva.html",
        fondos=[],
        fondo=fondo,
        denominations=denominations,
        fondo_currency=fondo_currency,
        registro=conciliacion,
        edit=True,
        submitted_data=request.form if request.method == "POST" else {},
        today=conciliacion.reconciliation_date.isoformat() if conciliacion.reconciliation_date else date.today().isoformat(),
        titulo=_("Editar Conciliación de Caja Chica") + " - " + APPNAME,
    )


@bancos.route("/petty-cash-reconciliation/<r_id>/reconcile", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def caja_chica_conciliacion_confirmar(r_id):
    """Confirma una conciliacion de caja chica."""
    conciliacion = database.session.get(PettyCashReconciliation, r_id)
    if not conciliacion:
        abort(404)
    exige_acceso_compania("cash", conciliacion.company or "", "editar")
    try:
        reconcile_petty_cash(conciliacion, actor_id=str(current_user.id))
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Conciliación de caja chica confirmada."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))


@bancos.route("/petty-cash-reconciliation/<r_id>/adjust", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def caja_chica_conciliacion_ajustar(r_id):
    """Registra el ajuste contable solicitado para una diferencia conciliada."""
    conciliacion = database.session.get(PettyCashReconciliation, r_id)
    if not conciliacion:
        abort(404)
    exige_acceso_compania("cash", conciliacion.company or "", "editar")
    try:
        post_petty_cash_reconciliation_adjustment(
            conciliacion,
            adjustment_account_code=request.form.get("adjustment_account_code") or "",
            cost_center_code=request.form.get("cost_center_code") or None,
            actor_id=str(current_user.id),
        )
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Ajuste de diferencia registrado."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_CONCILIACION_LISTA_ENDPOINT))


@bancos.route("/petty-cash-replenishment/list")
@modulo_activo("cash")
@login_required
@verifica_acceso("cash")
def caja_chica_reposicion_lista():
    """Lista solicitudes de reposicion de caja chica."""
    query = database.select(PettyCashReplenishment).order_by(PettyCashReplenishment.request_date.desc())
    scope = _cash_accessible_companies()
    if scope is not None:
        query = query.where(PettyCashReplenishment.company.in_(scope))
    registros = list(database.session.execute(query).scalars())
    fondos = _petty_cash_fund_labels({registro.petty_cash_id for registro in registros})
    bank_accounts: dict[str, list[tuple[str, str]]] = {}
    checkbooks: dict[str, list[tuple[str, str]]] = {}
    company_codes = {registro.company for registro in registros if registro.company}
    if company_codes:
        cuentas = (
            database.session.execute(
                database.select(BankAccount)
                .where(
                    BankAccount.company.in_(company_codes),
                    BankAccount.is_active.is_(True),
                    BankAccount.account_kind == "bank",
                )
                .order_by(BankAccount.account_name)
            )
            .scalars()
            .all()
        )
        for cuenta in cuentas:
            bank_accounts.setdefault(cuenta.company, []).append(
                (cuenta.id, f"{cuenta.account_name} - {cuenta.account_no or ''}".strip())
            )
        contadores = (
            database.session.execute(
                database.select(ExternalCounter)
                .where(
                    ExternalCounter.company.in_(company_codes),
                    ExternalCounter.is_active.is_(True),
                    ExternalCounter.counter_type == "checkbook",
                )
                .order_by(ExternalCounter.name)
            )
            .scalars()
            .all()
        )
        for contador in contadores:
            checkbooks.setdefault(contador.company, []).append(
                (contador.id, f"{contador.name} ({contador.next_suggested_formatted})")
            )
    return render_template(
        "bancos/caja_chica_reposicion_lista.html",
        registros=registros,
        fondos=fondos,
        bank_accounts=bank_accounts,
        checkbooks=checkbooks,
        titulo=_("Movimientos de Caja Chica") + " - " + APPNAME,
    )


def _petty_cash_fund_labels(fund_ids: set[str]) -> dict[str, tuple[str, str, bool]]:
    """Resuelve nombre, compañía y estado de los fondos usados por la lista."""
    if not fund_ids:
        return {}
    filas = database.session.execute(
        database.select(
            PettyCashAccount.id,
            PettyCashAccount.name,
            PettyCashAccount.company,
            PettyCashAccount.is_active,
        ).where(PettyCashAccount.id.in_(fund_ids))
    ).all()
    return {fila[0]: (fila[1], fila[2], bool(fila[3])) for fila in filas}


def _replenishment_fund_context(fondos: list[Any], selected_fund: str | None) -> dict[str, str]:
    """Resuelve etiquetas de compañía/fondo/moneda para la reposición."""
    contexto = {"company": "", "company_label": "", "fund_label": "", "currency": "", "float_amount": "0"}
    if not selected_fund:
        return contexto
    fondo = next((registro for registro in fondos if registro.id == selected_fund), None)
    if not fondo:
        return contexto
    selected_company = fondo.company or ""
    entidad = database.session.execute(database.select(Entity).filter_by(code=selected_company)).scalar_one_or_none()
    contexto.update(
        {
            "company": selected_company,
            "company_label": f"{selected_company} - {entidad.name}" if entidad else selected_company,
            "fund_label": f"{fondo.company} - {fondo.name}",
            "currency": fondo.currency or "",
            "float_amount": str(fondo.float_amount or 0),
        }
    )
    return contexto


def _post_replenishment() -> Any:
    """Procesa el POST de reposición; devuelve la respuesta si tuvo éxito."""
    company = request.form.get("company") or ""
    exige_acceso_compania("cash", company, "crear")
    try:
        create_petty_cash_replenishment(
            company=company,
            petty_cash_id=request.form.get("petty_cash_id") or "",
            expense_ids=request.form.getlist("expense_ids"),
            request_date=date.fromisoformat(request.form.get("request_date") or date.today().isoformat()),
            transaction_type=request.form.get("transaction_type") or "replenishment",
            notes=request.form.get("notes") or None,
            actor_id=str(current_user.id),
            naming_series_id=request.form.get("naming_series") or None,
        )
    except ValueError as exc:
        flash(_(str(exc)), "danger")
        return None
    success_message = {
        "opening": _("Solicitud de apertura creada."),
        "replenishment": _("Solicitud de reposición creada."),
        "closing": _("Solicitud de cierre creada."),
    }.get(request.form.get("transaction_type"), _("Solicitud de reposición creada."))
    flash(success_message, "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_REPOSICION_LISTA_ENDPOINT))


@bancos.route("/petty-cash-replenishment/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "crear")
def caja_chica_reposicion_nueva():
    """Create a petty-cash opening, replenishment, or closing request."""
    fondos = _obtener_fondos_compania()
    selected_fund = request.form.get("petty_cash_id") or request.args.get("petty_cash_id")
    transaction_type = request.form.get("transaction_type") or request.args.get("transaction_type") or "replenishment"
    if transaction_type not in {"opening", "replenishment", "closing"}:
        abort(400)
    # El POST valida la compañía, pero el GET consulta los gastos antes de
    # cualquier autorización. Un fondo fuera del alcance no debe revelar sus
    # gastos ni siquiera con un petty_cash_id conocido.
    if selected_fund and selected_fund not in {fondo.id for fondo in fondos}:
        abort(403)
    gastos = (
        petty_cash_expenses_available_for_replenishment(selected_fund)
        if selected_fund and transaction_type == "replenishment"
        else []
    )
    contexto = _replenishment_fund_context(fondos, selected_fund)
    if request.method == "POST":
        respuesta = _post_replenishment()
        if respuesta is not None:
            return respuesta
    return render_template(
        "bancos/caja_chica_reposicion_nueva.html",
        fondos=fondos,
        gastos=gastos,
        selected_fund=selected_fund,
        selected_company=contexto["company"],
        company_label=contexto["company_label"],
        selected_fund_label=contexto["fund_label"],
        selected_currency=contexto["currency"],
        selected_float_amount=contexto["float_amount"],
        transaction_type=transaction_type,
        default_request_date=date.today().isoformat(),
        titulo={
            "opening": _("Apertura de Caja Chica"),
            "replenishment": _("Reposición de Caja Chica"),
            "closing": _("Cierre de Caja Chica"),
        }[transaction_type]
        + " - "
        + APPNAME,
    )


@bancos.route("/petty-cash-replenishment/<r_id>/status", methods=["POST"])
@modulo_activo("cash")
@login_required
def caja_chica_reposicion_estado(r_id):
    """Solicita, aprueba o anula una reposición según su estado permitido."""
    reposicion = database.session.get(PettyCashReplenishment, r_id)
    if not reposicion:
        abort(404)
    new_status = request.form.get("status") or ""
    action = {"aprobado": "autorizar", "cancelado": "anular"}.get(new_status, "editar")
    exige_acceso_compania("cash", reposicion.company or "", action)
    try:
        set_petty_cash_replenishment_status(reposicion, new_status, actor_id=str(current_user.id))
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Estado del movimiento de caja chica actualizado."), "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_REPOSICION_LISTA_ENDPOINT))


@bancos.route("/petty-cash-replenishment/<r_id>/replenish", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def caja_chica_reponer(r_id):
    """Post the bank movement for an approved petty-cash transaction."""
    reposicion = database.session.get(PettyCashReplenishment, r_id)
    if not reposicion:
        abort(404)
    exige_acceso_compania("cash", reposicion.company or "", "editar")
    try:
        replenish_petty_cash(
            reposicion,
            bank_account_id=request.form.get("bank_account_id") or "",
            actor_id=str(current_user.id),
            disbursement_date=date.today(),
            mode_of_payment=request.form.get("mode_of_payment") or None,
            external_counter_id=request.form.get("external_counter_id") or None,
            external_number=request.form.get("external_number") or None,
            naming_series_id=request.form.get("naming_series_id") or request.form.get("naming_series") or None,
        )
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        success_message = {
            "opening": _("Apertura registrada mediante movimiento bancario."),
            "replenishment": _("Caja chica repuesta mediante Nota de Débito bancaria."),
            "closing": _("Cierre registrado mediante movimiento bancario."),
        }.get(reposicion.transaction_type, _("Caja chica repuesta mediante Nota de Débito bancaria."))
        flash(success_message, "success")
    return redirect(url_for(BANCOS_CAJA_CHICA_REPOSICION_LISTA_ENDPOINT))


@bancos.route("/petty-cash-expense/<e_id>/cancel", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "anular")
def caja_chica_gasto_anular(e_id):
    """Anula un gasto de caja chica, revirtiendo su asiento contable."""
    expense = database.session.get(PettyCashExpense, e_id)
    if not expense:
        abort(404)
    exige_acceso_compania("cash", expense.company or "", "anular")
    try:
        from cacao_accounting.bancos.services import cancel_petty_cash_expense

        cancel_petty_cash_expense(
            expense,
            reason=request.form.get("reason") or None,
            actor_id=str(current_user.id),
            cancellation_date=expense.posting_date,
        )
    except ValueError as exc:
        flash(_(str(exc)), "danger")
    else:
        flash(_("Gasto de caja chica anulado."), "success")
    return redirect(url_for("bancos.caja_chica_gasto_lista"))


def _initial_payment_from_sources(source_rows: list[dict[str, object]]) -> dict[str, object]:
    """Hidrata el estado inicial del formulario de pago desde sus orígenes."""
    from cacao_accounting.document_flow.payment import prepare_payment_append_source_lines

    first_row = source_rows[0]
    first = first_row["document"]
    prepared = prepare_payment_append_source_lines(
        {},
        [
            {
                "source_type": str(row.get("flow_source_type") or row["reference_type"]),
                "source_id": str(row["document"].id),
            }
            for row in source_rows
        ],
        company=getattr(first, "company", None),
    )
    source_context = prepared["header"]
    payment_currency = source_context.get("transaction_currency") or effective_currency(first) or ""
    initial_amount = prepared.get("payment_total")
    conversion_warnings = prepared.get("conversion_warnings", [])
    party_id = source_context.get("party_id") or getattr(first, "supplier_id", None) or getattr(first, "customer_id", None)
    return {
        "company": first.company,
        "flow_locked": True,
        "party_id": party_id,
        "party_name": source_context.get("party_name") or "",
        "party_type": source_context.get("party_type"),
        "payment_type": source_context.get("payment_type"),
        "currency": payment_currency,
        "paid_amount": "" if initial_amount is None else str(initial_amount),
        "conversion_warnings": conversion_warnings,
        "lines": [
            {
                **line,
                "reference_date": line["document_date"],
                "reference_label": line["flow_source_type"],
                "total_amount": line["grand_total"],
                "outstanding_amount": line["pending_amount"],
                "allocated_amount": line["pending_amount"],
            }
            for line in prepared["lines"]
        ],
        "advance_mode": any(row["reference_type"] in ("purchase_order", "sales_order") for row in source_rows),
    }


@bancos.route("/payment/new", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
def bancos_pago_nuevo():
    """Formulario para crear un nuevo pago."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    source_rows = _payment_source_rows_from_request()
    for source_row in source_rows:
        source_document = source_row["document"]
        exige_acceso_compania("cash", getattr(source_document, "company", None), "consultar")

    if request.method == "POST":
        response = _create_payment_from_request()
        if response is not None:
            return response

    companies = obtener_lista_entidades_por_id_razonsocial()
    initial_payment: dict[str, object] = {}
    if request.method == "POST":
        initial_payment = _transfer_draft_payload()
    if source_rows and "lines" not in initial_payment:
        # #2605: sin payload reconstruible (p. ej. un reenvío que llegó vacío)
        # el formulario se rehidrata desde el documento origen. Los campos que
        # sí llegaron mandan sobre la hidratación para no perder lo capturado.
        hydrated = _initial_payment_from_sources(source_rows)
        initial_payment = {**hydrated, **initial_payment}
        initial_payment["company_label"] = dict(companies).get(initial_payment["company"], "")

    return render_template(
        "bancos/pago_nuevo.html",
        titulo=_("Nuevo Pago") + " - " + APPNAME,
        initial_payment=initial_payment,
        transaction_config={},
        companies=companies,
    )


@bancos.route("/payment/<payment_id>")
@modulo_activo("cash")
@login_required
def bancos_pago(payment_id):
    """Detalle de pago."""
    from flask import abort

    registro = database.session.get(PaymentEntry, payment_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "consultar")

    # Entradas contables
    lineas_gl = (
        database.session.execute(database.select(GLEntry).filter_by(voucher_type="payment_entry", voucher_id=payment_id))
        .scalars()
        .all()
    )

    # Referencias (facturas aplicadas)
    referencias = database.session.execute(database.select(PaymentReference).filter_by(payment_id=payment_id)).scalars().all()

    # Nombres para mostrar
    banco = database.session.get(BankAccount, registro.bank_account_id) if registro.bank_account_id else None
    banco_destino = None
    if registro.payment_type == "internal_transfer" and registro.target_bank_account_id:
        banco_destino = database.session.get(BankAccount, registro.target_bank_account_id)

    creador = database.session.get(User, registro.created_by) if registro.created_by else None
    from cacao_accounting.database import WithholdingCertificate

    withholding_certificate = database.session.execute(
        database.select(WithholdingCertificate).filter_by(payment_id=registro.id)
    ).scalar_one_or_none()

    external_reference_versions = list_payment_external_reference_versions(payment_id)
    author_ids = {version.created_by for version in external_reference_versions if version.created_by}
    external_reference_authors = {}
    if author_ids:
        external_reference_authors = {
            user.id: user for user in database.session.execute(database.select(User).where(User.id.in_(author_ids))).scalars()
        }
    cash_permissions = Permisos(modulo=obtener_id_modulo_por_nombre("cash"), usuario=str(current_user.id))
    can_edit_external_reference = cash_permissions.editar and cash_permissions.tiene_acceso_compania(registro.company)
    can_edit_payment = cash_permissions.editar and cash_permissions.tiene_acceso_compania(registro.company)

    titulo = (registro.document_no or payment_id) + " - " + APPNAME
    return render_template(
        "bancos/pago.html",
        registro=registro,
        titulo=titulo,
        lineas_gl=lineas_gl,
        referencias=referencias,
        banco=banco,
        banco_destino=banco_destino,
        naming_series_name=_lookup_series_name(registro.naming_series_id),
        external_counter_name=_lookup_counter_name(registro.external_counter_id),
        creador=creador,
        withholding_certificate=withholding_certificate,
        external_reference=latest_payment_external_reference(payment_id),
        external_reference_versions=external_reference_versions,
        external_reference_authors=external_reference_authors,
        can_edit_external_reference=can_edit_external_reference,
        can_edit_payment=can_edit_payment,
        audit_timeline=format_document_timeline("payment_entry", registro.id),
    )


@bancos.route("/payment/<payment_id>/edit", methods=["GET", "POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def bancos_pago_editar(payment_id: str):
    """Edita un pago en borrador."""
    from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial

    registro = database.session.get(PaymentEntry, payment_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "editar")
    if registro.docstatus != 0:
        flash(_("Solo se puede editar un pago en borrador."), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))

    companies = obtener_lista_entidades_por_id_razonsocial()
    if request.method == "POST":
        response = _edit_payment_from_request(registro)
        if response is not None:
            return response
        initial = _transfer_draft_payload()
    else:
        from cacao_accounting.approval_engine import ApprovalEngine

        try:
            ApprovalEngine.ensure_document_editable(registro)
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
        initial = payment_edit_initial(registro)
    _add_transfer_draft_labels(initial)
    initial["company_label"] = dict(companies).get(str(initial.get("company") or ""), "")

    payment_type = str(registro.payment_type or "pay")
    if payment_type == "internal_transfer":
        return render_template(
            "bancos/transferencia_nueva.html",
            titulo=_("Editar Transferencia Bancaria") + " - " + APPNAME,
            payment_type=payment_type,
            draft_payload=initial,
            edit=True,
            registro=registro,
        )
    if payment_type in {"debit_note", "credit_note"}:
        titulo = _("Editar Nota de Débito Bancario") if payment_type == "debit_note" else _("Editar Nota de Crédito Bancario")
        return render_template(
            "bancos/nota_nueva.html",
            titulo=titulo + " - " + APPNAME,
            payment_type=payment_type,
            draft_payload=initial,
            edit=True,
            registro=registro,
        )
    return render_template(
        "bancos/pago_nuevo.html",
        titulo=_("Editar Pago") + " - " + APPNAME,
        initial_payment=initial,
        transaction_config={},
        companies=companies,
        edit=True,
        registro=registro,
    )


@bancos.route("/payment/<payment_id>/external-reference", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "editar")
def bancos_pago_external_reference(payment_id: str) -> ResponseReturnValue:
    """Append a reference version without changing the approved payment."""
    registro = database.session.get(PaymentEntry, payment_id)
    if registro is None:
        abort(404)
    exige_acceso_compania("cash", registro.company, "editar")
    if registro.docstatus != 1:
        abort(400)
    external_reference = request.form.get("external_reference", "")
    if not external_reference.strip():
        flash(_("La referencia externa es obligatoria."), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
    try:
        add_approved_payment_external_reference(registro, external_reference, str(current_user.id))
        database.session.commit()
    except ValueError as exc:
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
    except SQLAlchemyError:
        database.session.rollback()
        raise
    flash(_("Referencia externa guardada."), "success")
    return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))


@bancos.route("/payment/<payment_id>/submit", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "autorizar")
def bancos_pago_submit(payment_id: str):
    """Aprueba y contabiliza un pago."""
    registro = database.session.get(PaymentEntry, payment_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "autorizar")
    if registro.docstatus != 0:
        abort(400)
    try:
        from cacao_accounting.approval_engine import ApprovalEngine

        if ApprovalEngine.handle_submission(registro, current_user, "Pago"):
            return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))

        # Revalida al contabilizar: una cuenta pudo desactivarse o convertirse
        # en agrupadora después de guardar el borrador.
        _validate_payment_gl_accounts(
            company=registro.company,
            payment_type=registro.payment_type,
            bank_account_id=registro.bank_account_id,
            target_bank_account_id=registro.target_bank_account_id,
            paid_from_account_id=registro.paid_from_account_id,
            paid_to_account_id=registro.paid_to_account_id,
        )
        submit_document(registro)  # type: ignore[misc]
        log_submit(registro)
        database.session.commit()
    except (PostingError, ValueError) as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
    flash(_("Pago aprobado y contabilizado."), "success")
    return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))


@bancos.route("/payment/<payment_id>/cancel", methods=["POST"])
@modulo_activo("cash")
@login_required
@verifica_permiso("cash", "anular")
def bancos_pago_cancel(payment_id: str):
    """Cancela un pago con reverso contable.

    Los ``PaymentReference`` NO se eliminan: es diseño append-only.
    La cancelacion crea entradas GL de reverso pero preserva las
    referencias de pago como historial funcional. Los saldos de los
    documentos referenciados se recalculan via
    ``_refresh_payment_reference_document``.
    """
    registro = database.session.get(PaymentEntry, payment_id)
    if not registro:
        abort(404)
    exige_acceso_compania("cash", registro.company, "anular")
    if registro.docstatus != 1:
        abort(400)
    reason = (request.form.get("reason") or "").strip()
    if not reason:
        flash(_("Debe indicar el motivo de la anulación."), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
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
            return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))

        cancel_document(
            registro,
            reason=reason,
            actor_user_id=str(current_user.id),
            cancellation_date=request.form.get("cancellation_date") or registro.posting_date,
        )  # type: ignore[misc]
        log_cancel(registro)
        database.session.commit()
    except (PostingError, ValueError, SQLAlchemyError) as exc:  # type: ignore[misc]
        database.session.rollback()
        flash(_(str(exc)), "danger")
        return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
    flash(_("Pago cancelado con reverso contable."), "warning")
    return redirect(url_for(BANCOS_BANCOS_PAGO, payment_id=payment_id))
