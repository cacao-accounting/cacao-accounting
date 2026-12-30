# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modulo administrativo."""

from decimal import Decimal

from datetime import date

from flask import abort, flash, g, redirect, request, url_for

from flask_login import current_user


from sqlalchemy import and_, or_
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from cacao_accounting.auth import helpers, proteger_passwd

from cacao_accounting.auth.forms import (
    UserCreateForm,
    UserEditForm,
)


from cacao_accounting.database import (
    ApprovalMatrix,
    ApprovalRequest,
    Entity,
    Modules,
    Party,
    Roles,
    RolesAccess,
    RolesUser,
    UserCompanyAccess,
    User,
    database,
)
from cacao_accounting.email_identity import normalize_user_email

from cacao_accounting.exceptions import flash_error


from cacao_accounting.runtime_mode import is_desktop_mode

from cacao_accounting.i18n import _, _l
from cacao_accounting.internal_control_service import user_company_access_transition
from cacao_accounting.numbers import coerce_decimal

_MISSING = object()

LISTA_MODULOS = "admin.lista_modulos"

CUENTAS_PREDETERMINADAS = "admin.cuentas_predeterminadas"

USUARIO_NO_ENCONTRADO = _l("Usuario no encontrado.")

LISTA_USUARIOS = "admin.lista_usuarios"

LISTA_ROLES = "admin.lista_roles"

ADMIN_LISTA_GRUPOS_TERCEROS = "admin.lista_grupos_terceros"

DESKTOP_SINGLE_ADMIN_MESSAGE = _l("En modo escritorio solo se permite un usuario administrador.")

LAST_ADMIN_REQUIRED_MESSAGE = _l("El sistema debe conservar al menos un administrador activo.")

LISTA_VALUACION_INVENTARIO = "admin.configuracion_valuacion_inventario"

BUDGET_CONTROL_VALID_ACTIONS = ("do_nothing", "notify", "block")

ADMIN_APPROVAL_MATRIX_ENDPOINT = "admin.config_approval_matrix"

ADMIN_CONTROL_PRESUPUESTARIO_ENDPOINT = "admin.config_control_presupuestario"

DEBE_SELECCIONAR_COMPANIA_MSG = "Debe seleccionar una compania."


def _current_read(statement, *, for_update: bool):
    """Aplica lectura actual bajo lock, conservando el refresco del identity map.

    Tras adquirir el lock de compañía hay que releer con ``FOR UPDATE`` para ver
    lo último confirmado y no decidir sobre un estado obsoleto (#2321).
    """
    statement = statement.execution_options(populate_existing=True)
    return statement.with_for_update() if for_update else statement


def _active_system_admin_ids(exclude_user_id: str | None = None) -> list[str]:
    """Devuelve ids de administradores activos del sistema."""
    query = database.select(User.id).where(User.active.is_(True), _active_admin_filter())
    if exclude_user_id:
        query = query.where(User.id != exclude_user_id)
    return list(database.session.execute(query).scalars().all())


def _company_has_recoverable_admin(company_code: str, *, exclude_user_id: str | None = None, for_update: bool = False) -> bool:
    """Indica si la compañía conserva un administrador activo con acceso recuperable.

    Con ``for_update`` la membresía se lee como lectura actual: es la fila de
    ``UserCompanyAccess`` la que cambia en una revocación concurrente y la que
    no puede decidirse desde un snapshot viejo (#2321).
    """
    admin_ids = _active_system_admin_ids(exclude_user_id=exclude_user_id)
    if not admin_ids:
        return False
    query = (
        database.select(UserCompanyAccess.id)
        .where(
            UserCompanyAccess.company_code == company_code,
            UserCompanyAccess.user_id.in_(admin_ids),
        )
        .limit(1)
    )
    return database.session.execute(_current_read(query, for_update=for_update)).first() is not None


def _user_company_assignments(user_id: str, *, for_update: bool = False) -> dict[str, UserCompanyAccess]:
    """Carga las asignaciones de compañía del usuario, opcionalmente bajo lock."""
    query = database.select(UserCompanyAccess).where(UserCompanyAccess.user_id == user_id)
    rows = database.session.execute(_current_read(query, for_update=for_update)).scalars()
    return {assignment.company_code: assignment for assignment in rows}


def replace_user_company_access(user_id: str, company_codes: set[str]) -> None:
    """Replace company scope while auditing each revoked assignment."""
    target = database.session.execute(database.select(User).where(User.id == user_id).with_for_update()).scalar_one()
    existing = _user_company_assignments(user_id)
    removed = [assignment for code, assignment in existing.items() if code not in company_codes]
    added = company_codes.difference(existing)

    # #2321: en Cloud, no dejar una compañía sin admin autorizado para recuperar acceso.
    if removed and _is_admin_state(
        target, active=bool(target.active), classification=target.classification, role_ids=_user_role_ids(target)
    ):
        from cacao_accounting.default_scope import lock_default_scopes

        # #2321: las filas de usuario no serializan revocaciones de admins
        # distintos sobre la misma compañía. Se bloquea en un único lote
        # ordenado el conjunto de compañías que el usuario tenía o recibirá:
        # así dos transacciones no adquieren scopes en orden cruzado.
        scopes = sorted({*existing, *company_codes})
        lock_default_scopes("company_admin_access", [(company_code,) for company_code in scopes])
        # La lectura previa pudo establecer un snapshot obsoleto.
        # Se revalida el estado real del usuario bajo el mismo lock.
        existing = _user_company_assignments(user_id, for_update=True)
        removed = [assignment for code, assignment in existing.items() if code not in company_codes]
        added = company_codes.difference(existing)
        if any(assignment.company_code not in scopes for assignment in removed):
            # El conjunto cambió fuera del bloqueo global; no se adquieren más
            # scopes en un orden potencialmente cruzado.
            raise ValueError(_("El acceso a compañías cambió durante la operación. Intente nuevamente."))
        for assignment in removed:
            if not _company_has_recoverable_admin(assignment.company_code, exclude_user_id=user_id, for_update=True):
                raise ValueError(
                    _(
                        "No se puede revocar el acceso a %(company)s porque dejaría la compañía sin un administrador "
                        "autorizado para recuperar el acceso."
                    )
                    % {"company": assignment.company_code}
                )

    if removed:
        with user_company_access_transition(*removed):
            for assignment in removed:
                database.session.delete(assignment)
            database.session.add_all([UserCompanyAccess(user_id=user_id, company_code=code) for code in added])
            database.session.commit()
        return
    database.session.add_all([UserCompanyAccess(user_id=user_id, company_code=code) for code in added])
    database.session.commit()


def is_system_admin_user() -> bool:
    """Indica si el usuario actual es administrador del sistema.

    Acepta la clasificación histórica ``admin`` o la asignación vigente del
    rol ``admin``; las plantillas usan este resultado para no ofrecer enlaces
    cuyo endpoint exige administración global (#2144).
    """
    if not current_user or not current_user.is_authenticated or getattr(current_user, "active", None) is not True:
        return False
    if getattr(current_user, "classification", None) == "admin":
        return True
    admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
    if not admin_role:
        return False
    assignment = database.session.execute(
        database.select(RolesUser).filter_by(user_id=current_user.id, role_id=admin_role.id).where(RolesUser.active.is_(True))
    ).scalar_one_or_none()
    return assignment is not None


def _require_system_admin() -> None:
    """Restringe configuracion global al administrador del sistema."""
    if not is_system_admin_user():
        abort(403)


def _active_admin_role_id() -> str | None:
    """Devuelve el id del rol administrativo, si existe."""
    admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
    return admin_role.id if admin_role else None


def _user_role_ids(usuario: User) -> set[str]:
    """Devuelve los roles vigentes del usuario."""
    return {
        assignment.role_id
        for assignment in database.session.execute(
            database.select(RolesUser).filter_by(user_id=usuario.id).where(RolesUser.active.is_(True))
        ).scalars()
    }


def _is_admin_state(usuario: User, *, active: bool, classification: str | None, role_ids: set[str] | None) -> bool:
    """Evalúa si el usuario sería administrador con el estado propuesto."""
    if not active:
        return False
    if classification == "admin":
        return True
    admin_role_id = _active_admin_role_id()
    if not admin_role_id:
        return False
    vigentes = _user_role_ids(usuario) if role_ids is None else role_ids
    return admin_role_id in vigentes


def _active_admin_filter():
    """Condición SQL para identificar usuarios con privilegios administrativos."""
    admin_role_id = _active_admin_role_id()
    condiciones = [User.classification == "admin"]
    if admin_role_id:
        condiciones.append(
            User.id.in_(
                database.select(RolesUser.user_id).where(
                    RolesUser.role_id == admin_role_id,
                    RolesUser.active.is_(True),
                )
            )
        )
    return database.or_(*condiciones)


def _ensure_write_intent() -> None:
    """Reserva intención de escritura en SQLite para serializar decisiones críticas."""
    if database.engine.dialect.name != "sqlite":
        return
    connection = database.session.connection()
    raw_connection = getattr(connection.connection, "driver_connection", None)
    if raw_connection is not None and not raw_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _lock_last_admin_users(target_user_id: str | None = None) -> None:
    """Serializa la transición que podría dejar el sistema sin administradores."""
    _ensure_write_intent()
    admin_role_id = _active_admin_role_id()
    if admin_role_id:
        # Se bloquean y releen las asignaciones admin antes de decidir, para no
        # usar un snapshot previo de RolesUser.
        database.session.execute(
            database.select(RolesUser.id)
            .where(RolesUser.role_id == admin_role_id, RolesUser.active.is_(True))
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars().all()
    # Orden determinista: primero todas las filas admin activas por id y luego
    # la fila objetivo. Adquirir la objetivo primero permitía interbloqueos
    # entre dos sesiones que cambian administradores distintos (#1767).
    database.session.execute(
        database.select(User.id)
        .where(User.active.is_(True), _active_admin_filter())
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars().all()
    if target_user_id:
        database.session.execute(
            database.select(User.id)
            .where(User.id == target_user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()


def _acquire_last_admin_lock(target_user_id: str | None = None) -> bool:
    """Adquiere el bloqueo de último administrador tratando un deadlock como rechazo."""
    try:
        _lock_last_admin_users(target_user_id)
    except OperationalError:
        database.session.rollback()
        return False
    return True


def _commit_last_admin_transition() -> bool:
    """Confirma la transición; un deadlock de PostgreSQL no debe responder 500."""
    try:
        database.session.commit()
    except OperationalError:
        database.session.rollback()
        return False
    return True


def _active_admin_count(exclude_user_id: str | None = None) -> int:
    """Cuenta administradores con una lectura actual bajo motores Cloud."""
    admin_role_id = _active_admin_role_id()
    role_user_ids: set[str] = set()
    if admin_role_id:
        role_query = database.select(RolesUser.user_id).where(
            RolesUser.role_id == admin_role_id,
            RolesUser.active.is_(True),
        )
        if database.engine.dialect.name != "sqlite":
            role_query = role_query.with_for_update()
        role_user_ids = set(database.session.execute(role_query.execution_options(populate_existing=True)).scalars().all())
    conditions = [User.classification == "admin"]
    if role_user_ids:
        conditions.append(User.id.in_(role_user_ids))
    consulta = database.select(User.id).where(User.active.is_(True), database.or_(*conditions))
    if exclude_user_id:
        consulta = consulta.where(User.id != exclude_user_id)
    if database.engine.dialect.name != "sqlite":
        consulta = consulta.with_for_update()
    return len(database.session.execute(consulta.execution_options(populate_existing=True)).scalars().all())


def _would_leave_no_admin(
    usuario: User,
    *,
    active: bool,
    classification: str | None,
    role_ids: set[str] | None = None,
) -> bool:
    """Detecta si el cambio propuesto dejaría el sistema sin administradores."""
    if _is_admin_state(usuario, active=active, classification=classification, role_ids=role_ids):
        return False
    otros = _active_admin_count(exclude_user_id=usuario.id)
    return otros == 0 and _active_admin_count() > 0


def _decimal_form(
    name: str,
    default: str = "0",
    *,
    non_negative: bool = False,
    max_fractional_digits: int | None = None,
) -> Decimal:
    """Convierte un campo decimal o lanza un error de validación legible."""
    value = request.form.get(name)
    decimal_text = value if value not in (None, "") else default
    return coerce_decimal(decimal_text, name, non_negative=non_negative, max_fractional_digits=max_fractional_digits)


def _date_form(name: str) -> date | None:
    """Convierte una fecha ISO o lanza un error de validación legible."""
    value = request.form.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(_("El campo %(field)s debe ser una fecha válida.") % {"field": name}) from exc


def _send_email_test():
    """Send the SMTP test message and report its result to the administrator."""
    from cacao_accounting.messaging.email import EmailError, send_email

    test_recipient = request.form.get("test_recipient")
    if not test_recipient:
        flash(_("Debe especificar un correo destinatario para la prueba."), "danger")
        return
    try:
        send_email(
            to_email=test_recipient.strip(),
            subject=_("Correo de prueba de Cacao Accounting"),
            body=_("Este es un correo de prueba para verificar la configuración de SMTP en Cacao Accounting."),
            is_html=False,
        )
        flash(_("Correo de prueba enviado correctamente."), "success")
    except EmailError as exc:
        flash(_(str(exc)), "danger")


def _save_email_settings() -> None:
    """Persist the SMTP settings after validating server-side values."""
    from email_validator import EmailNotValidError, validate_email

    from cacao_accounting.messaging.email import set_smtp_setting

    server = (request.form.get("smtp_server") or "").strip()
    if not server:
        raise ValueError(_("El servidor SMTP es obligatorio."))
    port_text = (request.form.get("smtp_port") or "587").strip()
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError(_("El puerto SMTP debe ser un número entero entre 1 y 65535.")) from exc
    if not 1 <= port <= 65535:
        raise ValueError(_("El puerto SMTP debe ser un número entero entre 1 y 65535."))
    from_email = (request.form.get("smtp_from_email") or "").strip()
    if not from_email:
        raise ValueError(_("El correo remitente SMTP es obligatorio."))
    try:
        from_email = validate_email(from_email, check_deliverability=False).normalized
    except EmailNotValidError as exc:
        raise ValueError(_("El correo remitente SMTP no es válido.")) from exc
    settings = {
        "smtp_server": server,
        "smtp_port": str(port),
        "smtp_user": (request.form.get("smtp_user") or "").strip(),
        "smtp_use_tls": "true" if request.form.get("smtp_use_tls") == "on" else "false",
        "smtp_from_email": from_email,
        "disable_transaction_emails": "true" if request.form.get("disable_transaction_emails") == "on" else "false",
    }
    for key, value in settings.items():
        set_smtp_setting(key, value)
    new_password = request.form.get("smtp_password")
    if new_password:
        set_smtp_setting("smtp_password", new_password.strip())
    database.session.commit()


def _email_settings_values() -> dict[str, str]:
    """Load SMTP settings with the UI defaults applied."""
    from cacao_accounting.messaging.email import get_smtp_setting

    return {
        "smtp_server": get_smtp_setting("smtp_server") or "",
        "smtp_port": get_smtp_setting("smtp_port") or "587",
        "smtp_user": get_smtp_setting("smtp_user") or "",
        "smtp_use_tls": get_smtp_setting("smtp_use_tls") or "true",
        "smtp_from_email": get_smtp_setting("smtp_from_email") or "",
        "disable_transaction_emails": get_smtp_setting("disable_transaction_emails") or "false",
    }


def _obtener_usuario(usuario_id: str) -> User | None:
    """Devuelve un usuario por su identificador."""
    return database.session.get(User, usuario_id)


def _populate_portal_choices(form: UserCreateForm | UserEditForm) -> None:
    """Populate company and party choices used by portal user forms."""
    companies = database.session.execute(database.select(Entity).where(Entity.enabled.is_(True))).scalars().all()
    form.company.choices = [(company.code, company.company_name) for company in companies]
    parties = database.session.execute(database.select(Party).where(Party.is_active.is_(True))).scalars().all()
    form.party_id.choices = [(party.id, party.name) for party in parties]


def _validate_portal_fields(form: UserCreateForm | UserEditForm) -> bool:
    """Validate party, company and party classification for portal identities."""
    if form.classification.data not in {"customer", "supplier"}:
        return True
    valid = True
    if not form.party_id.data:
        form.party_id.errors.append(_("Los usuarios de portal requieren un tercero asociado."))
        valid = False
    if not form.company.data:
        form.company.errors.append(_("Los usuarios de portal requieren una compañía asociada."))
        valid = False
    if not valid:
        return False
    party = database.session.get(Party, form.party_id.data)
    matches_type = party and (
        (form.classification.data == "customer" and party.is_customer)
        or (form.classification.data == "supplier" and party.is_supplier)
    )
    if not matches_type:
        form.party_id.errors.append(_("El tercero no corresponde a la clasificación del portal."))
        return False
    return True


def _user_count() -> int:
    """Return the number of users currently stored."""
    return int(database.session.execute(database.select(database.func.count(User.id))).scalar() or 0)


def _can_create_user() -> bool:
    """Return whether the current runtime allows creating another user."""
    return not (is_desktop_mode() and _user_count() >= 1)


def _obtener_roles_disponibles() -> list[Roles]:
    """Lista los roles disponibles en el sistema."""
    return list(database.session.execute(database.select(Roles).order_by(Roles.name)).scalars().all())


def _obtener_roles_por_usuario(usuario_id: str) -> list[Roles]:
    """Devuelve los roles vigentes asignados a un usuario.

    Las asignaciones con ``RolesUser.active=False`` están revocadas y no
    conceden acceso; tampoco deben presentarse como asignadas.
    """
    return list(
        database.session.execute(
            database.select(Roles)
            .join(RolesUser, Roles.id == RolesUser.role_id)
            .filter(RolesUser.user_id == usuario_id)
            .where(RolesUser.active.is_(True))
        )
        .scalars()
        .all()
    )


def _obtener_rol(role_id: str, *, for_update: bool = False) -> Roles | None:
    """Devuelve un rol y, si se solicita, bloquea la matriz para reemplazar permisos."""
    if for_update:
        if database.engine.dialect.name == "sqlite":
            # SQLite no implementa FOR UPDATE. Reservar el turno de escritura
            # antes de leer RolesAccess evita que dos reemplazos compartan snapshot.
            database.session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            return database.session.execute(
                database.select(Roles).where(Roles.id == role_id).execution_options(populate_existing=True)
            ).scalar_one_or_none()
        statement = (
            database.select(Roles).where(Roles.id == role_id).with_for_update().execution_options(populate_existing=True)
        )
        return database.session.execute(statement).scalar_one_or_none()
    return database.session.get(Roles, role_id)


def _obtener_permisos_por_rol(role_id: str, *, for_update: bool = False) -> list[RolesAccess]:
    """Devuelve permisos asignados a un rol."""
    statement = database.select(RolesAccess).filter_by(rol_id=role_id)
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return list(database.session.execute(statement).scalars().all())


def _obtener_modulos_disponibles() -> list[Modules]:
    """Devuelve los modulos registrados en el sistema."""
    return list(database.session.execute(database.select(Modules).order_by(Modules.module)).scalars().all())


def _crear_usuario_desde_form(form: UserCreateForm) -> User:
    """Construye una instancia de usuario a partir del formulario."""
    return User(
        user=form.usuario.data,
        name=form.name.data or None,
        name2=form.name2.data or None,
        last_name=form.last_name.data or None,
        last_name2=form.last_name2.data or None,
        e_mail=normalize_user_email(form.e_mail.data),
        phone=form.phone.data or None,
        classification=form.classification.data or None,
        party_id=form.party_id.data or None,
        company=form.company.data or None,
        active=bool(form.active.data),
        password=proteger_passwd(form.password.data),
    )


def _user_email_is_taken(email: str | None, exclude_user_id: str | None = None) -> bool:
    """Check canonical email ownership, optionally excluding the edited account."""
    normalized_email = normalize_user_email(email)
    if normalized_email is None:
        return False
    statement = database.select(User.id).where(User.email_identity == normalized_email)
    if exclude_user_id is not None:
        statement = statement.where(User.id != exclude_user_id)
    return database.session.execute(statement.limit(1)).first() is not None


def _validar_creacion_usuario(form: UserCreateForm) -> bool:
    """Valida la creación de un usuario nuevo y registra errores en el formulario."""
    existen_usuario = database.session.execute(database.select(User).filter_by(user=form.usuario.data)).scalar_one_or_none()
    email = normalize_user_email(form.e_mail.data)
    existe_email = _user_email_is_taken(email)

    valid_password = helpers.validar_clave_segura(form.password.data)
    match (existen_usuario, existe_email, valid_password):
        case (usuario, _, _) if usuario is not None:
            form.usuario.errors.append(_("El nombre de usuario ya está en uso."))
        case (_, True, _):
            form.e_mail.errors.append(_("El correo electrónico ya está en uso."))
        case (_, _, False):
            form.password.errors.append(
                _("Contraseña muy débil. Use al menos 8 caracteres, mayúsculas, minúsculas, números y símbolos.")
            )
        case _:
            return True
    return False


def _apply_user_edit(form, usuario) -> bool:
    """Validate uniqueness and apply editable user fields."""
    existe_usuario = database.session.execute(
        database.select(User).filter(User.user == form.usuario.data).filter(User.id != usuario.id)
    ).scalar_one_or_none()
    email = normalize_user_email(form.e_mail.data)
    current_email = normalize_user_email(usuario.e_mail)
    existe_email = email != current_email and _user_email_is_taken(email, exclude_user_id=usuario.id)
    if existe_usuario is not None:
        form.usuario.errors.append(_("El nombre de usuario ya está en uso."))
        return False
    if existe_email:
        form.e_mail.errors.append(_("El correo electrónico ya está en uso."))
        return False

    usuario.user = form.usuario.data
    usuario.name = form.name.data or None
    usuario.name2 = form.name2.data or None
    usuario.last_name = form.last_name.data or None
    usuario.last_name2 = form.last_name2.data or None
    if email != current_email:
        usuario.e_mail = email
    usuario.phone = form.phone.data or None
    new_classification = form.classification.data or None
    if new_classification in {"customer", "supplier"} and not form.party_id.data:
        form.party_id.errors.append(_("Los usuarios de portal requieren un tercero asociado."))
        return False
    if new_classification in {"customer", "supplier"} and not form.company.data:
        form.company.errors.append(_("Los usuarios de portal requieren una compañía asociada."))
        return False
    if (
        new_classification in {"customer", "supplier"}
        and database.session.execute(database.select(RolesUser).filter_by(user_id=usuario.id)).first()
    ):
        form.classification.errors.append(_("Retire los roles antes de convertir el usuario en portal."))
        return False
    if _would_leave_no_admin(usuario, active=bool(form.active.data), classification=new_classification):
        form.classification.errors.append(str(LAST_ADMIN_REQUIRED_MESSAGE))
        return False
    usuario.classification = new_classification
    usuario.party_id = form.party_id.data or None
    usuario.company = form.company.data or None
    _set_user_active(usuario, bool(form.active.data))
    return True


def _set_user_active(usuario: User, active: bool) -> None:
    """Change account availability and invalidate credentials on each transition."""
    if usuario.active is active:
        return
    usuario.active = active
    helpers.revocar_credenciales_usuario(usuario)


def _save_approval_settings(set_setup_value, company: str) -> None:
    """Guarda la política de la compañía e invalida delegaciones anteriores."""
    enabled = request.form.get("enabled") == "on"
    set_setup_value(f"approval_engine_enabled_{company}", "1" if enabled else "0")
    if enabled:
        # Invalidate prior delegations even if no client connects before the next change.
        from uuid import uuid4

        set_setup_value(f"approval_delegation_epoch_{company}", uuid4().hex)
    set_setup_value(
        f"approval_require_different_approver_{company}",
        "1" if request.form.get("require_different_approver") == "on" else "0",
    )


def _handle_approval_matrix_post(set_setup_value, selected_company: str):
    """Procesa las acciones POST de la matriz de aprobaciones."""
    action = request.form.get("action")
    company = request.form.get("company") or selected_company
    if request.method != "POST":
        return None
    if action == "save_global":
        if request.form.get("require_different_approver") == "on" and request.form.get("enabled") != "on":
            flash(_("Debe habilitar las aprobaciones para exigir cuatro ojos."), "danger")
            return redirect(url_for(ADMIN_APPROVAL_MATRIX_ENDPOINT, company=company))
        _save_approval_settings(set_setup_value, company)
        database.session.commit()
        flash(_("Configuración global de aprobación guardada correctamente."), "success")
    elif action == "add_rule":
        try:
            database.session.add(_approval_rule_from_form(company))
            database.session.commit()
        except (ValueError, ArithmeticError) as exc:
            database.session.rollback()
            flash_error(exc)
        else:
            flash(_("Regla de aprobación creada correctamente."), "success")
    elif action == "delete_rule":
        rule = database.session.get(ApprovalMatrix, request.form.get("rule_id"))
        if rule:
            rule.enabled = False
            database.session.commit()
            flash(_("Regla de aprobación eliminada."), "success")
    elif action == "toggle_rule":
        _toggle_approval_rule(request.form.get("rule_id"))
    else:
        return None
    return redirect(url_for(ADMIN_APPROVAL_MATRIX_ENDPOINT, company=company))


def _toggle_approval_rule(rule_id: str | None) -> None:
    """Alterna la vigencia de una regla de aprobación sin borrarla."""
    from cacao_accounting.approval_engine import validate_approval_submit_doctype

    rule = database.session.get(ApprovalMatrix, rule_id)
    if not rule:
        return
    if not rule.enabled:
        try:
            validate_approval_submit_doctype(rule.document_type)
        except ValueError as exc:
            database.session.rollback()
            flash_error(exc)
            return
    rule.enabled = not bool(rule.enabled)
    database.session.commit()
    mensaje = _("Regla de aprobación habilitada.") if rule.enabled else _("Regla de aprobación deshabilitada.")
    flash(mensaje, "success")


def _approval_rule_from_form(company: str) -> ApprovalMatrix:
    """Construye una regla validando compañía, documento y receptor."""
    from cacao_accounting.approval_engine import validate_approval_submit_doctype
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    if database.session.execute(database.select(Entity.id).filter_by(code=company)).scalar_one_or_none() is None:
        raise ValueError(_("La compañía de la regla de aprobación no existe."))
    document_type = (request.form.get("document_type") or "").strip()
    if document_type not in DOCUMENT_TYPES:
        raise ValueError(_("El tipo de documento de la regla de aprobación no es válido."))
    validate_approval_submit_doctype(document_type)
    max_amount = request.form.get("max_amount")
    role_id = request.form.get("role_id") or None
    user_id = request.form.get("user_id") or None
    if role_id and database.session.get(Roles, role_id) is None:
        raise ValueError(_("El rol seleccionado no existe."))
    if user_id and database.session.get(User, user_id) is None:
        raise ValueError(_("El usuario seleccionado no existe."))
    if not role_id and not user_id:
        raise ValueError(_("Seleccione un rol o un usuario para la regla de aprobación."))
    min_value = coerce_decimal(
        request.form.get("min_amount") or "0", "monto mínimo", non_negative=True, max_fractional_digits=4
    )
    max_value = (
        coerce_decimal(max_amount, "monto máximo", non_negative=True, max_fractional_digits=4)
        if max_amount and max_amount.strip()
        else None
    )
    if max_value is not None and max_value < min_value:
        raise ValueError(_("El monto máximo debe ser mayor o igual al monto mínimo."))
    try:
        approval_level = int(request.form.get("approval_level") or "1")
    except (TypeError, ValueError) as exc:
        raise ValueError(_("El nivel de aprobación debe ser un entero mayor o igual a uno.")) from exc
    if approval_level < 1:
        raise ValueError(_("El nivel de aprobación debe ser un entero mayor o igual a uno."))
    return ApprovalMatrix(
        company_id=company,
        document_type=document_type,
        role_id=role_id,
        user_id=user_id,
        min_amount=min_value,
        max_amount=max_value,
        approval_level=approval_level,
        enabled=True,
    )


def _process_approval_action(action, document, comments, approval_request=None):
    """Procesar acción de aprobación o rechazo de una solicitud concreta."""
    from cacao_accounting.approval_engine import ApprovalEngine

    if action == "approve":
        try:
            ApprovalEngine.approve(document, current_user, comments, request=approval_request)
            database.session.commit()
            flash(_("Documento aprobado con éxito."), "success")
        except (SQLAlchemyError, ValueError) as exc:
            database.session.rollback()
            flash_error(exc)
    elif action == "reject":
        try:
            ApprovalEngine.reject(document, current_user, comments, request=approval_request)
            database.session.commit()
            flash(_("Documento rechazado con éxito."), "warning")
        except (SQLAlchemyError, ValueError) as exc:
            database.session.rollback()
            flash_error(exc)


def _process_pending_approval_post(approval_request, get_model_class) -> None:
    """Procesa la acción enviada desde el listado de aprobaciones."""
    req = database.session.get(approval_request, request.form.get("request_id"), with_for_update=True, populate_existing=True)
    if not req:
        flash_error(_("La solicitud de aprobación no está pendiente."))
        return
    from cacao_accounting.control_review_service import REVIEW_TYPES, approve_review, reject_review

    action = request.form.get("action")
    if action not in {"approve", "reject"}:
        flash_error(_("La acción de aprobación no es válida."))
        return

    if req.document_type in REVIEW_TYPES:
        try:
            handler = approve_review if action == "approve" else reject_review
            handler(req, current_user, request.form.get("comments") or None)
            database.session.commit()
        except (SQLAlchemyError, ValueError) as exc:
            database.session.rollback()
            flash_error(exc)
        return
    document = database.session.get(get_model_class(req.document_type), req.document_id)
    if document:
        _process_approval_action(request.form.get("action"), document, request.form.get("comments") or None, req)


def _pending_approval_info(
    req,
    get_model_class,
    approval_engine,
    user_model,
    document_types,
    *,
    documents: dict | None = None,
    requester_names: dict[str, str] | None = None,
    authorization_cache: dict[tuple[str, str, str], bool] | None = None,
    rules_cache: dict[tuple[str, str, str], list] | None = None,
):
    """Construye la información visible de una solicitud aprobable."""
    from cacao_accounting.control_review_service import REVIEW_TYPES, review_pending_info

    requester_name = (requester_names or {}).get(req.requested_by)
    if req.document_type in REVIEW_TYPES:
        return review_pending_info(req, current_user, requester_name=requester_name)
    try:
        document = (documents or {}).get((req.document_type, req.document_id), _MISSING)
        if document is _MISSING:
            document = database.session.get(get_model_class(req.document_type), req.document_id)
        if not document or not approval_engine.can_approve(
            document,
            current_user,
            req=req,
            authorization_cache=authorization_cache,
            rules_cache=rules_cache,
        ):
            return None
        doc_info = document_types.get(req.document_type)
        detail_url = (
            url_for(doc_info.detail_endpoint, **{doc_info.detail_arg: req.document_id})
            if doc_info and doc_info.detail_endpoint
            else "#"
        )
        if requester_name is None:
            requester = database.session.get(user_model, req.requested_by)
            requester_name = (requester.name or requester.user) if requester else req.requested_by
        return {
            "request": req,
            "document": document,
            "label": doc_info.label if doc_info else req.document_type,
            "detail_url": detail_url,
            "requester_name": requester_name,
            "amount": approval_engine.get_document_amount(document),
            "doc_no": getattr(document, "document_no", None) or getattr(document, "id", None) or req.document_id,
        }
    except (SQLAlchemyError, AttributeError, KeyError):
        return None


def _pending_approval_company_codes() -> list[str]:
    """Return the active tenant companies the current user can potentially review."""
    from cacao_accounting.approval_policy import is_admin
    from cacao_accounting.runtime_mode import is_desktop_mode

    # Desktop opera con una sola compañía y el administrador conserva el
    # bypass. En Cloud la clasificación admin no concede compañías por sí sola:
    # la insignia y la bandeja se limitan a UserCompanyAccess (#2059, #1828).
    if is_admin(current_user) and is_desktop_mode():
        return list(database.session.execute(database.select(Entity.code).where(Entity.enabled.is_(True))).scalars().all())
    return list(
        database.session.execute(
            database.select(UserCompanyAccess.company_code)
            .join(Entity, Entity.code == UserCompanyAccess.company_code)
            .where(UserCompanyAccess.user_id == current_user.id, Entity.enabled.is_(True))
        )
        .scalars()
        .all()
    )


def _pending_approval_types_by_company(
    company_codes: list[str], authorization_cache: dict[tuple[str, str, str], bool] | None = None
) -> dict[str, set[str]]:
    """Prefiltra tipos documentales por módulo y compañía autorizados."""
    from cacao_accounting.approval_engine import APPROVAL_SUBMIT_DOCTYPES
    from cacao_accounting.approval_policy import authorized, document_module
    from cacao_accounting.control_review_service import REVIEW_TYPES
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    modules: dict[str, str] = {}
    for doctype in set(DOCUMENT_TYPES) | set(APPROVAL_SUBMIT_DOCTYPES):
        try:
            modules[doctype] = document_module(doctype)
        except ValueError:
            continue

    result: dict[str, set[str]] = {}
    for company in company_codes:
        allowed_modules = {
            module for module in set(modules.values()) if authorized(current_user, company, module, cache=authorization_cache)
        }
        allowed_types = {doctype for doctype, module in modules.items() if module in allowed_modules}
        result[company] = set(REVIEW_TYPES) | allowed_types | {f"cancel_{doctype}" for doctype in allowed_types}
    return result


def _pending_approval_query(types_by_company: dict[str, set[str]]):
    """Construye la consulta acotada por compañía y autorización de módulo."""
    conditions = [
        and_(ApprovalRequest.company_id == company, ApprovalRequest.document_type.in_(document_types))
        for company, document_types in types_by_company.items()
        if document_types
    ]
    query = database.select(ApprovalRequest).filter(ApprovalRequest.status.startswith("Pending"))
    query = query.where(or_(*conditions) if conditions else ApprovalRequest.id.in_([]))
    return query.order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id.desc())


def _load_pending_approval_documents(requests, get_model_class) -> dict:
    """Carga los documentos de la página en una consulta por tipo de modelo."""
    model_by_key: dict[tuple[str, str], type] = {}
    ids_by_model: dict[type, set[str]] = {}
    for req in requests:
        try:
            model = get_model_class(req.document_type)
        except (KeyError, ValueError):
            continue
        key = (req.document_type, req.document_id)
        model_by_key[key] = model
        ids_by_model.setdefault(model, set()).add(req.document_id)

    loaded_by_model = {
        model: {row.id: row for row in database.session.execute(database.select(model).where(model.id.in_(ids))).scalars()}
        for model, ids in ids_by_model.items()
    }
    return {key: loaded_by_model[model].get(key[1]) for key, model in model_by_key.items()}


def _load_pending_requester_names(requests) -> dict[str, str]:
    """Carga los nombres de solicitantes en una sola consulta."""
    user_ids = {req.requested_by for req in requests}
    if not user_ids:
        return {}
    rows = database.session.execute(database.select(User.id, User.name, User.user).where(User.id.in_(user_ids))).all()
    return {user_id: name or username for user_id, name, username in rows}


def _visible_pending_page(
    requests,
    get_model_class,
    approval_engine,
    document_types,
    authorization_cache: dict[tuple[str, str, str], bool],
    rules_cache: dict[tuple[str, str, str], list],
) -> list:
    """Aplica la política final por fila usando documentos y solicitantes precargados."""
    documents = _load_pending_approval_documents(requests, get_model_class)
    requester_names = _load_pending_requester_names(requests)
    return [
        item
        for req in requests
        if (
            item := _pending_approval_info(
                req,
                get_model_class,
                approval_engine,
                User,
                document_types,
                documents=documents,
                requester_names=requester_names,
                authorization_cache=authorization_cache,
                rules_cache=rules_cache,
            )
        )
        is not None
    ]


def visible_pending_approval_items(page: int | None = None, per_page: int = 20):
    """Devuelve la página o la colección completa de aprobaciones visibles.

    La consulta SQL acota compañía y módulo; la política documental, de monto
    y de independencia se reevalúa por fila antes de exponerla. Los documentos
    y solicitantes de cada página se cargan de forma agrupada.
    """
    cache_key = "_ca_visible_pending_approval_items"
    if page is None and hasattr(g, cache_key):
        return getattr(g, cache_key)

    authorization_cache: dict[tuple[str, str, str], bool] = {}
    rules_cache: dict[tuple[str, str, str], list] = {}
    company_codes = _pending_approval_company_codes()
    types_by_company = _pending_approval_types_by_company(company_codes, authorization_cache) if company_codes else {}
    query = _pending_approval_query(types_by_company)

    from cacao_accounting.approval_engine import ApprovalEngine, get_model_class
    from cacao_accounting.document_flow.registry import DOCUMENT_TYPES

    if page is None:
        requests = database.session.execute(query).scalars().all()
        visible = _visible_pending_page(
            requests, get_model_class, ApprovalEngine, DOCUMENT_TYPES, authorization_cache, rules_cache
        )
        setattr(g, cache_key, visible)
        return visible

    current_page = max(page, 1)
    page_size = max(1, min(per_page, 100))
    pagination = database.paginate(query, page=current_page, per_page=page_size, error_out=False)
    pagination.items = _visible_pending_page(
        pagination.items, get_model_class, ApprovalEngine, DOCUMENT_TYPES, authorization_cache, rules_cache
    )
    return pagination
