# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicio para gestión de comprobantes recurrentes."""

from datetime import date
from decimal import Decimal
import json
from typing import Any, Dict, List
from sqlalchemy import select
from cacao_accounting.audit_trail_service import log_create, log_submit
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    database,
    RecurringJournalTemplate,
    RecurringJournalItem,
    RecurringJournalApplication,
    ComprobanteContable,
    ComprobanteContableDetalle,
    Entity,
    Project,
)
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre


from cacao_accounting.i18n import _, _l
from cacao_accounting.database.utc import utcnow


class RecurringJournalError(Exception):
    """Error base para comprobantes recurrentes."""

    _safe_for_display = True


PLANTILLA_NO_ENCONTRADA = "Plantilla no encontrada."


# La frecuencia soportada es mensual (#1493). Una necesidad semanal se
# representa con cuatro plantillas mensuales en fechas distintas; el servicio
# no programa ocurrencias diarias ni semanales.
SUPPORTED_RECURRING_FREQUENCIES = frozenset({"monthly"})

# El mapa conserva etiquetas para filas históricas creadas antes de #1493.
# La UI ya no ofrece estas opciones y `apply_recurring_template` las rechaza.
RECURRING_FREQUENCY_LABELS = {
    "monthly": _l("Mensual"),
    "weekly": _l("Semanal"),
    # `Diario` ya identifica el libro contable y se traduce como `Journal`;
    # la frecuencia usa un msgid propio para no heredar ese significado.
    "daily": _l("Diaria"),
}


def recurring_frequency_label(value: Any) -> str:
    """Devuelve la etiqueta traducida de una frecuencia recurrente válida."""
    key = str(value or "").strip().lower()
    return str(RECURRING_FREQUENCY_LABELS.get(key, value or ""))


def normalize_recurring_frequency(value: Any) -> str:
    """Normaliza y valida la única frecuencia soportada por las plantillas."""
    key = str(value or "monthly").strip().lower()
    if key not in SUPPORTED_RECURRING_FREQUENCIES:
        raise RecurringJournalError(_("Solo se admiten plantillas recurrentes con frecuencia mensual."))
    return key


def create_recurring_template(data: Dict[str, Any], items: List[Dict[str, Any]], user_id: str) -> RecurringJournalTemplate:
    """Crea una nueva plantilla de comprobante recurrente."""
    validate_template_balance(items)
    frequency = normalize_recurring_frequency(data.get("frequency"))
    company = data["company"]
    normalized_items = [{**item, "account_code": _normalize_account_code(company, item.get("account_code"))} for item in items]
    _validate_template_projects(company, normalized_items)
    books = _authorized_template_books(company, data.get("books"), user_id, "crear")
    primary_book = _book_for_reference(company, books[0]) if books else None

    template = RecurringJournalTemplate(
        code=data["code"],
        company=company,
        ledger_id=primary_book.id if primary_book else None,
        naming_series_id=data.get("naming_series_id"),
        book_codes=_serialize_book_codes(books),
        name=data["name"],
        description=data.get("description"),
        start_date=data["start_date"],
        end_date=data["end_date"],
        frequency=frequency,
        currency=data.get("currency"),
        status="draft",
        docstatus=0,
        created_by=user_id,
    )
    database.session.add(template)
    database.session.flush()

    for item in normalized_items:
        line = RecurringJournalItem(
            template_id=template.id,
            account_code=item["account_code"],
            debit=item.get("debit", 0),
            credit=item.get("credit", 0),
            description=item.get("description"),
            cost_center=item.get("cost_center"),
            unit=item.get("unit"),
            project=item.get("project"),
            party_type=item.get("party_type"),
            party_id=item.get("party_id"),
            status="active",
            created_by=user_id,
        )
        database.session.add(line)

    log_create(template)
    database.session.commit()
    return template


def validate_recurring_template_preview(company: str, books: list[str], items: list[dict[str, Any]], user_id: str) -> None:
    """Validate template lines and access without creating accounting evidence."""
    from cacao_accounting.contabilidad.journal_service import (
        JournalValidationError,
        _normalize_line,
        _validate_ar_ap_lines,
        _validate_journal_line,
    )

    validate_template_balance(items)
    _authorized_template_books(company, books, user_id, "crear")
    normalized = [{**item, "account_code": _normalize_account_code(company, item.get("account_code"))} for item in items]
    _validate_template_projects(company, normalized)
    try:
        lines = [
            _normalize_line({**item, "account": item["account_code"], "party": item.get("party_id")}, index)
            for index, item in enumerate(normalized, start=1)
        ]
        account_cache: dict[str, Accounts | None] = {}
        for line in lines:
            _validate_journal_line(company, line, account_cache)
        _validate_ar_ap_lines(company, lines)
    except JournalValidationError as exc:
        raise RecurringJournalError(str(exc)) from exc


def _template_amount(value: Any) -> Any:
    """Convierte un importe de plantilla y traduce errores numéricos a negocio."""
    from decimal import Decimal, InvalidOperation

    try:
        amount = Decimal(str(value if value not in (None, "") else "0"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RecurringJournalError(_("Los importes de la plantilla deben ser números válidos.")) from exc
    if not amount.is_finite():
        raise RecurringJournalError(_("Los importes de la plantilla deben ser números finitos."))
    from cacao_accounting.numbers import coerce_decimal

    try:
        # Las columnas de importe de la plantilla son Numeric(24, 8).
        return coerce_decimal(amount, _("importe"), max_fractional_digits=8)
    except ValueError as exc:
        raise RecurringJournalError(str(exc)) from exc


def validate_template_balance(items: List[Dict[str, Any]]):
    """Valida que cada línea tenga un solo lado positivo y que la plantilla balancee.

    Una línea no puede traer débito y crédito positivos a la vez porque
    ``apply_recurring_template`` representa cada línea con un único ``value``
    y descartaría uno de los lados (#1492).
    """
    for index, item in enumerate(items, start=1):
        if not str(item.get("account_code") or "").strip():
            raise RecurringJournalError(_("Cada línea debe tener una cuenta contable."))
        debit = _template_amount(item.get("debit", 0))
        credit = _template_amount(item.get("credit", 0))
        if debit < 0 or credit < 0:
            raise RecurringJournalError(
                _("La línea %(line)s de la plantilla no puede tener importes negativos.") % {"line": index}
            )
        if debit > 0 and credit > 0:
            raise RecurringJournalError(
                _("La línea %(line)s de la plantilla no puede tener débito y crédito positivos a la vez.") % {"line": index}
            )
        if debit == 0 and credit == 0:
            raise RecurringJournalError(
                _("La línea %(line)s de la plantilla debe tener un débito o un crédito mayor que cero.") % {"line": index}
            )

    total_debit = sum((_template_amount(i.get("debit", 0)) for i in items), _template_amount(0))
    total_credit = sum((_template_amount(i.get("credit", 0)) for i in items), _template_amount(0))

    if total_debit != total_credit:
        raise RecurringJournalError(_("La plantilla debe estar balanceada (Débito != Crédito)."))

    if len(items) < 2:
        raise RecurringJournalError(_("La plantilla debe tener al menos dos líneas."))


def _validate_persisted_template_lines(items: List[RecurringJournalItem]) -> None:
    """Revalida líneas ya persistidas antes de aprobar o aplicar (#1492)."""
    validate_template_balance(
        [{"account_code": item.account_code, "debit": item.debit, "credit": item.credit} for item in items]
    )


def approve_recurring_template(template_id: str, user_id: str):
    """Aprueba una plantilla recurrente."""
    template = database.session.get(RecurringJournalTemplate, template_id, with_for_update=True)
    if not template:
        raise RecurringJournalError(PLANTILLA_NO_ENCONTRADA)

    _validate_template_access(template, user_id, "autorizar")

    if template.status != "draft":
        raise RecurringJournalError(_("Solo se pueden aprobar plantillas en borrador."))

    items = database.session.query(RecurringJournalItem).filter_by(template_id=template.id).all()
    _validate_persisted_template_lines(items)

    template.status = "approved"
    template.docstatus = 1
    template.approved_by = user_id
    template.approved_at = utcnow()
    log_submit(template)
    database.session.commit()


def cancel_recurring_template(template_id: str, reason: str, user_id: str):
    """Cancela una plantilla recurrente."""
    template = database.session.get(RecurringJournalTemplate, template_id)
    if not template:
        raise RecurringJournalError(PLANTILLA_NO_ENCONTRADA)

    _validate_template_access(template, user_id, "anular")

    template.status = "cancelled"
    template.docstatus = 2
    template.cancelled_by = user_id
    template.cancelled_at = utcnow()
    template.cancel_reason = reason
    database.session.commit()


def _resuelve_periodo_aplicacion(company: str, fiscal_year: str, period_name: str) -> AccountingPeriod:
    """Resuelve sin ambigüedad el período de una aplicación recurrente (#1815)."""
    periodos = (
        database.session.execute(
            select(AccountingPeriod).where(
                AccountingPeriod.entity == company,
                AccountingPeriod.fiscal_year_id == fiscal_year,
                AccountingPeriod.name == period_name,
            )
        )
        .scalars()
        .all()
    )
    if not periodos:
        raise RecurringJournalError(_("Periodo no encontrado."))
    if len(periodos) > 1:
        raise RecurringJournalError(
            _("Varios periodos comparten el nombre indicado; resuelva la ambigüedad antes de aplicar la plantilla.")
        )
    return periodos[0]


def _recurring_template_for_application(
    template_id: str,
    user_id: str,
    company: str | None,
) -> RecurringJournalTemplate:
    """Carga y valida la plantilla que se desea aplicar."""
    template = database.session.get(RecurringJournalTemplate, template_id, with_for_update=True)
    if not template:
        raise RecurringJournalError(PLANTILLA_NO_ENCONTRADA)
    _validate_template_access(template, user_id, "autorizar")
    if company is not None and template.company != company:
        raise RecurringJournalError(_("La plantilla recurrente no pertenece a la compañía del cierre."))
    if template.status != "approved":
        raise RecurringJournalError(_("Solo se pueden aplicar plantillas aprobadas."))
    normalize_recurring_frequency(template.frequency)
    return template


def _find_recurring_application(
    template: RecurringJournalTemplate,
    fiscal_year: str,
    periodo: AccountingPeriod,
) -> RecurringJournalApplication | None:
    """Busca la aplicación existente para la identidad del período."""
    return (
        database.session.query(RecurringJournalApplication)
        .filter_by(
            company=template.company,
            ledger_id=template.ledger_id,
            template_id=template.id,
            fiscal_year=fiscal_year,
            accounting_period_id=periodo.id,
        )
        .first()
    )


def _resume_pending_recurring_application(
    existing: RecurringJournalApplication,
    user_id: str,
) -> RecurringJournalApplication:
    """Recupera o finaliza una aplicación pendiente de un intento anterior."""
    from cacao_accounting.contabilidad.journal_service import JournalValidationError, get_journal, submit_journal

    journal = get_journal(existing.journal_id) if existing.journal_id else None
    if journal is None:
        raise RecurringJournalError(
            _("La aplicaci?n recurrente pendiente no tiene comprobante recuperable; requiere revisi?n manual.")
        )
    if journal.status == "draft":
        try:
            submit_journal(journal.id, commit=False, user_id=user_id)
        except JournalValidationError as exc:
            raise RecurringJournalError(str(exc)) from exc
        database.session.commit()
        return existing
    if journal.status == "submitted":
        existing.status = "applied"
        database.session.add(existing)
        database.session.commit()
        return existing
    raise RecurringJournalError(
        _("La aplicaci?n recurrente pendiente tiene un comprobante en estado %(status)s; requiere revisi?n manual.")
        % {"status": journal.status}
    )


def _recurring_application_items(template: RecurringJournalTemplate) -> list[RecurringJournalItem]:
    """Devuelve las líneas persistidas y validables de la plantilla."""
    items = database.session.query(RecurringJournalItem).filter_by(template_id=template.id).all()
    if not items:
        raise RecurringJournalError(_("La plantilla aprobada no tiene líneas contables."))
    _validate_persisted_template_lines(items)
    return items


def _recurring_application_currency(template: RecurringJournalTemplate) -> tuple[str | None, str | None, Book | None]:
    """Resuelve moneda base, moneda de transacción y libro primario de la plantilla."""
    base_currency = database.session.execute(select(Entity.currency).filter_by(code=template.company)).scalar_one_or_none()
    transaction_currency = template.currency or base_currency
    primary_book = _book_for_reference(template.company, template.ledger_id)
    if primary_book is None or primary_book.entity != template.company:
        raise RecurringJournalError(_("La plantilla recurrente referencia un libro inexistente."))
    return base_currency, transaction_currency, primary_book


def _create_recurring_journal(
    template: RecurringJournalTemplate,
    application_date: date,
    user_id: str,
    primary_book: Book,
    base_currency: str | None,
    transaction_currency: str | None,
) -> ComprobanteContable:
    """Crea el comprobante borrador que materializa la plantilla."""
    journal = ComprobanteContable(
        entity=template.company,
        book=primary_book.code,
        book_codes=template.book_codes,
        naming_series_id=template.naming_series_id,
        date=application_date,
        memo=_("Generado automáticamente desde plantilla recurrente: %(template)s") % {"template": template.name},
        status="draft",
        user_id=user_id,
        is_recurrent=True,
        recurrent_template_id=template.id,
        transaction_currency=transaction_currency,
        base_currency=base_currency,
        exchange_rate=Decimal("1") if transaction_currency == base_currency else None,
    )
    database.session.add(journal)
    database.session.flush()

    from cacao_accounting.contabilidad.journal_service import _assign_identifier_if_needed

    _assign_identifier_if_needed(journal, template.naming_series_id)
    log_create(journal)
    return journal


def _add_recurring_journal_lines(
    journal: ComprobanteContable,
    items: list[RecurringJournalItem],
    template: RecurringJournalTemplate,
) -> None:
    """Agrega al comprobante las líneas de la plantilla, en orden estable."""
    for idx, item in enumerate(items, start=1):
        line = ComprobanteContableDetalle(
            entity=template.company,
            account=item.account_code,
            value=item.debit if item.debit > 0 else -item.credit,
            memo=item.description,
            order=idx,
            cost_center=item.cost_center,
            unit=item.unit,
            project=item.project,
            third_type=item.party_type,
            third_code=item.party_id,
            transaction="journal_entry",
            transaction_id=journal.id,
            voucher_type="journal_entry",
        )
        database.session.add(line)


def apply_recurring_template(
    template_id: str,
    fiscal_year: str,
    period_name: str,
    application_date: date,
    user_id: str,
    company: str | None = None,
    submit: bool = False,
) -> RecurringJournalApplication:
    """Aplica una plantilla y opcionalmente contabiliza su comprobante."""
    template = _recurring_template_for_application(template_id, user_id, company)
    if not template.start_date <= application_date <= template.end_date:
        raise RecurringJournalError(_("La fecha de aplicación está fuera de la vigencia de la plantilla."))

    periodo = _resuelve_periodo_aplicacion(template.company, fiscal_year, period_name)

    # La identidad de la aplicación es el id del período, no su nombre editable (#1815).
    existing = _find_recurring_application(template, fiscal_year, periodo)
    if existing and existing.status == "applied":
        return existing
    if existing and existing.status == "pending":
        # #1776: reintento idempotente: recuperar aplicaci?n pendiente.
        return _resume_pending_recurring_application(existing, user_id)
    if existing and existing.status == "reversed":
        raise RecurringJournalError(_("La plantilla ya fue aplicada y revertida en este período; use un contraasiento."))

    items = _recurring_application_items(template)
    base_currency, transaction_currency, primary_book = _recurring_application_currency(template)
    journal = _create_recurring_journal(
        template,
        application_date,
        user_id,
        primary_book,
        base_currency,
        transaction_currency,
    )
    _add_recurring_journal_lines(journal, items, template)

    # Registrar aplicación
    application = RecurringJournalApplication(
        company=template.company,
        ledger_id=template.ledger_id,
        template_id=template.id,
        fiscal_year=fiscal_year,
        accounting_period_id=periodo.id,
        accounting_period=periodo.name,
        application_date=application_date,
        status="pending",
        journal_id=journal.id,
        applied_by=user_id,
    )
    database.session.add(application)
    database.session.flush()
    journal.recurrent_application_id = application.id

    # El asistente de cierre solicita el envío para no aprobar un check con
    # comprobantes aún en borrador; otros callers conservan el flujo pendiente.
    if submit:
        return _resume_pending_recurring_application(application, user_id)
    database.session.commit()
    return application


def _validate_template_projects(company: str, items: List[Dict[str, Any]]) -> None:
    """Rechaza proyectos que no pertenecen a la compañía de la plantilla."""
    for item in items:
        project_code = str(item.get("project") or "").strip()
        if not project_code:
            continue
        exists = database.session.execute(
            database.select(Project.id).filter_by(entity=company, code=project_code)
        ).scalar_one_or_none()
        if exists is None:
            raise RecurringJournalError(
                _("El proyecto %(project)s no pertenece a la compañía de la plantilla.") % {"project": project_code}
            )


def _normalize_account_code(company: str, account_value: Any) -> str:
    """Normaliza una cuenta recibida por id o por código hacia código contable."""
    account_text = str(account_value or "").strip()
    if not account_text:
        raise RecurringJournalError(_("Cada línea debe tener una cuenta contable."))

    account = database.session.get(Accounts, account_text)
    if account is not None:
        if account.entity != company:
            raise RecurringJournalError(_("La cuenta contable no pertenece a la compañía de la plantilla."))
        return str(account.code)

    account = (
        database.session.execute(database.select(Accounts).filter_by(entity=company, code=account_text)).scalars().first()
    )
    if account is None:
        raise RecurringJournalError(_("La cuenta contable indicada no existe para la compañía."))
    return str(account.code)


def _serialize_book_codes(books: Any) -> str | None:
    """Serializa la selección de libros para aplicar la plantilla."""
    if not books:
        return None
    if isinstance(books, str):
        return json.dumps([books])
    if isinstance(books, list):
        normalized = [str(book) for book in books if str(book)]
        return json.dumps(normalized) if normalized else None
    return None


def _authorized_template_books(company: str, requested: Any, user_id: str, action: str) -> list[str] | None:
    """Valida compañía y devuelve los libros activos solicitados por el usuario.

    Si `requested` es None o lista vacía, devuelve todos los libros activos (backwards compatibility).
    Si `requested` tiene valores específicos, devuelve únicamente esos libros (respetando selección del usuario).
    Valida permisos del usuario y que los libros solicitados sean válidos y activos.
    """
    from cacao_accounting.database import User

    if database.session.get(User, user_id) is None:
        raise RecurringJournalError(_("El usuario indicado no existe o no puede autorizar libros contables."))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("accounting"), usuario=user_id)
    permission_name = {"autorizar": "autorizar", "anular": "anular", "consultar": "consultar", "listar": "consultar"}.get(
        action, "crear"
    )
    if not getattr(permissions, permission_name, False) or not permissions.tiene_acceso_compania(company):
        raise RecurringJournalError(_("El usuario no tiene acceso a la compañía seleccionada."))
    active = list(
        database.session.execute(
            database.select(Book)
            .where(Book.entity == company)
            .where(Book.status == "activo")
            .order_by(Book.is_primary.desc(), Book.code)
        ).scalars()
    )
    active_codes = [book.code for book in active]
    if not active_codes:
        raise RecurringJournalError(_("La compañía no tiene libros contables activos."))
    selected = _normalize_requested_books(requested)
    if not selected:
        return active_codes
    invalid = [value for value in selected if value not in active_codes and not any(str(book.id) == value for book in active)]
    if invalid:
        raise RecurringJournalError(_("La selección contiene libros inactivos o ajenos a la compañía."))
    return [book.code for book in active if book.code in selected or str(book.id) in selected]


def _normalize_requested_books(value: Any) -> list[str] | None:
    """Normaliza códigos de libros recibidos desde formularios o servicios."""
    if value is None:
        return None
    if isinstance(value, str):
        return [value] if value else None
    if isinstance(value, (list, tuple, set)):
        values = [str(item) for item in value if str(item)]
        return values or None
    raise RecurringJournalError(_("La selección de libros no tiene un formato válido."))


def _validate_template_access(template: RecurringJournalTemplate, user_id: str, action: str) -> None:
    """Revalida compañía y todos los libros antes de una transición."""
    validate_recurring_template_access(template, user_id, action)


def validate_recurring_template_access(
    template: RecurringJournalTemplate,
    user_id: str,
    action: str = "consultar",
) -> None:
    """Valida todos los libros persistidos, incluido el principal legacy."""
    selected = _deserialize_book_codes(template.book_codes) or []
    if template.ledger_id and template.ledger_id not in selected:
        selected.append(str(template.ledger_id))
    if not selected:
        raise RecurringJournalError(_("La plantilla no tiene una selección canónica de libros contables."))
    _authorized_template_books(template.company, selected, user_id, action)


def accessible_recurring_template_ids(user_id: str) -> list[str]:
    """Retorna plantillas cuyos libros completos son legibles por el usuario."""
    templates = database.session.execute(database.select(RecurringJournalTemplate)).scalars()
    accessible: list[str] = []
    for template in templates:
        try:
            validate_recurring_template_access(template, user_id, "listar")
        except RecurringJournalError:
            continue
        accessible.append(str(template.id))
    return accessible


def _book_for_reference(company: str, value: Any) -> Book | None:
    """Resolve a book by UUID or code within the template company."""
    if not value:
        return None
    return database.session.execute(
        select(Book).where(Book.entity == company).where((Book.id == str(value)) | (Book.code == str(value)))
    ).scalar_one_or_none()


def _deserialize_book_codes(value: str | None) -> list[str] | None:
    """Lee la selección persistida de libros."""
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise RecurringJournalError(_("La selección persistida de libros no es válida.")) from exc
    return _normalize_requested_books(parsed)
