# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Inicio de sesión de usuarios."""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# --------------------------------------------------------------------------------------
from typing import Any

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from argon2 import PasswordHasher
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    has_request_context,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue
from flask_login import LoginManager, current_user, login_required, login_user, logout_user, user_logged_in
from sqlalchemy.exc import IntegrityError

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
from cacao_accounting.auth import helpers
from cacao_accounting.database import User, database
from cacao_accounting.email_identity import normalize_user_email
from cacao_accounting.i18n import _
from cacao_accounting.limiter import limiter

LOGIN_FORGOT_PASSWORD = "login.forgot_password"

# <---------------------------------------------------------------------------------------------> #
# Logica de inicio de sesión.
# <---------------------------------------------------------------------------------------------> #
login = Blueprint("login", __name__, template_folder="templates")
administrador_sesion = LoginManager()
ph = PasswordHasher()

INICIO_SESION = redirect("/login")

PROFILE_HTML = "profile.html"


def _store_session_auth_version(sender: Any, user: User, **extra: Any) -> None:
    """Bind a Flask session to the user's credential version at login."""
    session["_auth_version"] = user.auth_version


user_logged_in.connect(_store_session_auth_version, weak=False)


@administrador_sesion.user_loader
def cargar_sesion(identidad):  # pragma: no cover
    """Devuelve la entrada correspondiente al usuario que inicio sesión."""
    if identidad is None:
        return None
    user = database.session.execute(database.select(User).filter_by(id=identidad, active=True)).scalar_one_or_none()
    if user is None:
        return None
    if has_request_context() and session.get("_auth_version", 0) != user.auth_version:
        return None
    return user


@administrador_sesion.unauthorized_handler
def no_autorizado():  # pragma: no cover
    """Redirecciona al inicio de sesión usuarios no autorizados."""
    flash(_("Favor iniciar sesión para acceder al sistema."), "warning")
    return INICIO_SESION


def proteger_passwd(clave):
    """Devuelve una contraseña salteada con bcrypt."""
    clave_encriptada = ph.hash(clave.encode())
    return clave_encriptada.encode()


def validar_acceso(usuario, clave) -> bool:
    """Verifica el inicio de sesión del usuario."""
    return helpers.validar_acceso(usuario, clave)


def _session_security_is_enabled() -> bool:
    """Return whether origin protection is persistently enabled."""
    from cacao_accounting.admin.session_security_service import is_session_security_enabled

    return is_session_security_enabled()


def _handle_session_security_login(identidad: User) -> ResponseReturnValue:
    """Authenticate a known device or complete a new device's OTP challenge."""
    from cacao_accounting.auth.device_verification import usuario_tiene_email
    from cacao_accounting.admin.session_security_service import smtp_is_configured, usuario_actual_ip

    if not current_app.config.get("AUTH_TOKEN_KEY_STABLE", False):
        flash(_("La verificación requiere una SECRET_KEY estable configurada por el administrador."), "danger")
        return INICIO_SESION

    device_token = request.cookies.get("__Secure-device-id") or request.cookies.get("device-id")
    from cacao_accounting.auth.device_verification import verificar_cookie_dispositivo

    if device_token and verificar_cookie_dispositivo(identidad.id, device_token):
        helpers.asignar_token_para_usuario(identidad)
        login_user(identidad)
        return helpers.redireccion_despues_de_login()

    if not smtp_is_configured():
        current_app.logger.error("Session security is enabled but SMTP is not configured; OTP login denied")
        flash(
            _("La verificación en dos pasos está activada, pero el correo no está disponible. Contacte al administrador."),
            "danger",
        )
        return INICIO_SESION

    if not usuario_tiene_email(identidad):
        flash(_("Su cuenta no tiene un correo electrónico configurado. Contacte al administrador."), "danger")
        return INICIO_SESION

    from cacao_accounting.auth.device_verification import enviar_otp_por_email, generar_otp

    otp_user_id = identidad.id
    database.session.rollback()
    otp_code = generar_otp(otp_user_id, purpose="device_verification")
    session["otp_user_id"] = otp_user_id
    session["otp_ip"] = usuario_actual_ip()
    session["otp_user_agent"] = (request.user_agent.string or "")[:255]
    if not enviar_otp_por_email(identidad, otp_code):
        database.session.rollback()
        session.pop("otp_user_id", None)
        session.pop("otp_ip", None)
        session.pop("otp_user_agent", None)
        flash(_("No se pudo enviar el código de verificación. Intente más tarde o contacte al administrador."), "danger")
        return INICIO_SESION

    database.session.commit()
    flash(_("Se envió un código de verificación a su correo electrónico."), "info")
    return redirect(url_for("login.verify_otp"))


@login.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def inicio_sesion():  # pragma: no cover
    """Inicio de sesión del usuario."""
    from flask_login import current_user

    from cacao_accounting.auth.account_throttling import (
        esta_bloqueada,
        notificar_intento_fallido,
        registrar_intento_exitoso,
        registrar_intento_fallido,
        tiempo_restante_bloqueo,
    )
    from cacao_accounting.auth.forms import LoginForm

    form = LoginForm()
    if current_user.is_authenticated:
        return redirect("/app")

    if not form.validate_on_submit():
        return render_template("login.html", form=form, titulo=_("Inicio de Sesion - Cacao Accounting"))

    usuario_previo = helpers.obtener_usuario(form.usuario.data)
    if usuario_previo is not None and esta_bloqueada(usuario_previo):
        segundos = tiempo_restante_bloqueo(usuario_previo)
        minutos = (segundos or 0) // 60 + 1
        flash(_("Cuenta bloqueada temporalmente. Intente de nuevo en {} minuto(s).").format(minutos), "danger")
        return INICIO_SESION

    identidad = helpers.autenticar_usuario(form.usuario.data, form.acceso.data)
    if identidad is None:
        if usuario_previo is not None:
            registrar_intento_fallido(usuario_previo)
            notificar_intento_fallido(usuario_previo)
            database.session.commit()
        flash(_("Inicio de Sesion Incorrecto."), "danger")
        return INICIO_SESION

    registrar_intento_exitoso(identidad)
    database.session.commit()

    if not helpers.puede_iniciar_en_escritorio(identidad):
        flash(_("Solo un usuario administrador puede iniciar sesion."), "danger")
        return INICIO_SESION

    if _session_security_is_enabled():
        return _handle_session_security_login(identidad)

    helpers.asignar_token_para_usuario(identidad)
    login_user(identidad)
    return helpers.redireccion_despues_de_login()


@login.route("/auth/verify-otp", methods=["GET", "POST"])
@limiter.limit("5 per minute")
def verify_otp():  # pragma: no cover
    """Verificación de OTP para dispositivos no reconocidos."""
    from cacao_accounting.auth.forms import OtpVerificationForm

    if not current_app.config.get("AUTH_TOKEN_KEY_STABLE", False):
        flash(_("La verificación requiere una SECRET_KEY estable configurada por el administrador."), "danger")
        return INICIO_SESION

    user_id = session.get("otp_user_id")
    if not user_id:
        flash(_("Sesión no válida. Inicie sesión nuevamente."), "danger")
        return INICIO_SESION

    user = database.session.get(User, user_id)
    if user is None or not user.active:
        session.pop("otp_user_id", None)
        flash(_("Sesión no válida. Inicie sesión nuevamente."), "danger")
        return INICIO_SESION

    form = OtpVerificationForm()
    if request.method == "POST" and form.validate_on_submit():
        from cacao_accounting.auth.device_verification import (
            establecer_cookie_dispositivo,
            validar_otp,
        )

        if validar_otp(user.id, form.code.data, purpose="device_verification"):
            token = establecer_cookie_dispositivo(
                user.id,
                user_agent=session.get("otp_user_agent"),
                ip_address=session.get("otp_ip"),
            )
            helpers.asignar_token_para_usuario(user)
            login_user(user)
            session.pop("otp_user_id", None)
            session.pop("otp_ip", None)
            session.pop("otp_user_agent", None)
            database.session.commit()

            response = helpers.redireccion_despues_de_login()
            cookie_name = "__Secure-device-id" if request.is_secure else "device-id"
            response.set_cookie(
                cookie_name,
                token,
                max_age=30 * 24 * 3600,
                httponly=True,
                secure=request.is_secure,
                samesite="Lax",
            )
            return response

        database.session.commit()
        flash(_("Código de verificación incorrecto o expirado."), "danger")

    return render_template(
        "verify_otp.html",
        form=form,
        titulo=_("Verificación de Dispositivo"),
    )


@login.route("/auth/forgot-password", methods=["GET", "POST"])
@limiter.limit("3 per minute")
def forgot_password():  # pragma: no cover
    """Solicitud de recuperación de contraseña."""
    from cacao_accounting.auth.device_verification import (
        enviar_token_recuperacion_email,
        generar_token_recuperacion,
        usuario_tiene_email,
    )
    from cacao_accounting.auth.forms import ForgotPasswordForm

    form = ForgotPasswordForm()
    if request.method == "POST" and form.validate_on_submit():
        email = normalize_user_email(form.email.data)
        matching_user_ids = (
            database.session.execute(database.select(User.id).where(User.email_identity == email).limit(2)).scalars().all()
            if email
            else []
        )
        user = database.session.get(User, matching_user_ids[0]) if len(matching_user_ids) == 1 else None

        if user and user.active and usuario_tiene_email(user):
            if not current_app.config.get("AUTH_TOKEN_KEY_STABLE", False):
                current_app.logger.error("Password recovery requires a stable SECRET_KEY configuration")
            else:
                user_id = user.id
                database.session.rollback()
                token = generar_token_recuperacion(user_id)
                if enviar_token_recuperacion_email(user, token):
                    database.session.commit()
                else:
                    # La entrega falló: no se consume el enlace previo ni queda
                    # activo un token que la persona nunca recibió.
                    database.session.rollback()

        flash(_("Si el correo electrónico está registrado, recibirá un enlace de recuperación."), "info")
        return redirect(url_for(LOGIN_FORGOT_PASSWORD))

    return render_template(
        "forgot_password.html",
        form=form,
        titulo=_("Recuperación de Contraseña"),
    )


@login.route("/auth/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("5 per minute")
def reset_password(token: str):  # pragma: no cover
    """Establecimiento de nueva contraseña con token de recuperación."""
    from cacao_accounting.auth.device_verification import validar_token_recuperacion
    from cacao_accounting.auth.forms import ResetPasswordForm
    from cacao_accounting.auth.helpers import validar_clave_segura

    if not current_app.config.get("AUTH_TOKEN_KEY_STABLE", False):
        current_app.logger.error("Password reset validation requires a stable SECRET_KEY configuration")
        flash(_("La recuperación requiere una SECRET_KEY estable configurada por el administrador."), "danger")
        return redirect(url_for(LOGIN_FORGOT_PASSWORD))

    user = validar_token_recuperacion(token, consumir=False)
    if user is None:
        flash(_("El enlace de recuperación no es válido o ha expirado."), "danger")
        return redirect(url_for(LOGIN_FORGOT_PASSWORD))

    form = ResetPasswordForm()
    if request.method == "POST" and form.validate_on_submit():
        if not validar_clave_segura(form.new_password.data):
            form.new_password.errors.append(
                _("Contraseña muy débil. Use al menos 8 caracteres, mayúsculas, minúsculas, números y símbolos.")
            )
            return render_template(
                "reset_password.html",
                form=form,
                token=token,
                titulo=_("Restablecer Contraseña"),
            )

        user = validar_token_recuperacion(token)
        if user is None:
            flash(_("El enlace de recuperación no es válido o ha expirado."), "danger")
            return redirect(url_for(LOGIN_FORGOT_PASSWORD))

        user.password = proteger_passwd(form.new_password.data)
        user.auth_version = User.auth_version + 1
        user.token = None
        database.session.commit()
        flash(_("Contraseña actualizada correctamente. Puede iniciar sesión."), "success")
        return redirect(url_for("login.inicio_sesion"))

    return render_template(
        "reset_password.html",
        form=form,
        token=token,
        titulo=_("Restablecer Contraseña"),
    )


@login.route("/exit", methods=["POST"])
@login.route("/logout", methods=["POST"])
@login.route("/salir", methods=["POST"])
def cerrar_sesion():  # pragma: no cover
    """Finaliza la sesion actual con una solicitud protegida por CSRF."""
    if current_user and current_user.is_authenticated:
        current_user.token = None
        database.session.commit()
    logout_user()
    session.clear()
    cookie_name = "__Secure-device-id" if request.is_secure else "device-id"
    resp = redirect("/login")
    resp.delete_cookie(cookie_name)
    return resp


def _safe_redirect_target(target: str | None) -> str:
    r"""Devuelve una URL relativa segura o el inicio del dashboard.

    La validación se delega en ``safe_internal_redirect_path``: rechaza rutas
    relativas a la autoridad (``//host``), esquemas, hosts, barras invertidas y
    caracteres de control en el valor recibido y en su forma decodificada. Un
    destino inseguro cae al inicio del dashboard.
    """
    from cacao_accounting.redirects import safe_internal_redirect_path

    return safe_internal_redirect_path(target) or url_for("cacao_app.pagina_inicio")


@login.route("/auth/company", methods=["GET", "POST"])
@login_required
def cambiar_compania():  # pragma: no cover
    """Cambia la compañía activa de la interfaz."""
    from cacao_accounting.company_context import set_active_company

    response = redirect(_safe_redirect_target(request.values.get("next")))
    if not set_active_company(response, request.values.get("company")):
        flash(_("No tiene acceso a la compañía seleccionada."), "warning")
    return response


@login.route("/permisos_usuario")
@login_required
def test_roles():  # pragma: no cover
    """Verifica los permisos del usuario actual."""
    from cacao_accounting.auth.permisos import Permisos
    from cacao_accounting.auth.roles import obtener_roles_por_usuario
    from cacao_accounting.database import Modules

    MODULOS = Modules.query.all()

    return render_template(
        "test_roles.html",
        permisos=Permisos,
        roles=obtener_roles_por_usuario(current_user.user),
        modulos=MODULOS,
    )


@login.route("/auth/profile", methods=["GET", "POST"])
@login_required
def profile():  # pragma: no cover
    """Muestra y actualiza el perfil del usuario."""
    from cacao_accounting.auth.forms import PasswordChangeForm, ProfileForm

    profile_form = ProfileForm(obj=current_user)
    password_form = PasswordChangeForm()

    if request.method == "POST":
        response = _handle_profile_post(profile_form, password_form)
        if response is not None:
            return response

    return _render_profile(profile_form, password_form)


def _handle_profile_post(profile_form: Any, password_form: Any) -> ResponseReturnValue | None:
    """Dispatch a profile POST request to the submitted action."""
    profile_response = _handle_profile_update(profile_form, password_form)
    if profile_response is not None:
        return profile_response
    return _handle_password_change(profile_form, password_form)


def _handle_profile_update(profile_form: Any, password_form: Any) -> ResponseReturnValue | None:
    """Persist personal profile information when its form was submitted."""
    if not profile_form.guardar_perfil.data or not profile_form.validate():
        return None

    email = normalize_user_email(profile_form.e_mail.data)
    current_email = normalize_user_email(current_user.e_mail)
    email_changed = bool(email and email != current_email)
    if email_changed and _profile_email_exists_for_another_user(email):
        flash(_("El correo electrónico ya está en uso por otro usuario."), "danger")
        return _render_profile(profile_form, password_form)

    _apply_profile_form(profile_form, email)
    try:
        database.session.commit()
    except IntegrityError:
        database.session.rollback()
        if not email_changed or not _profile_email_exists_for_another_user(email):
            raise
        flash(_("El correo electrónico ya está en uso por otro usuario."), "danger")
        return _render_profile(profile_form, password_form)
    flash(_("Información de perfil actualizada correctamente."), "success")
    return redirect(url_for("login.profile"))


def _profile_email_exists_for_another_user(email: str | None) -> bool:
    """Return whether another user already owns the email address."""
    normalized_email = normalize_user_email(email)
    if normalized_email is None:
        return False
    return (
        database.session.execute(
            database.select(User.id).where(User.email_identity == normalized_email, User.id != current_user.id).limit(1)
        ).first()
        is not None
    )


def _apply_profile_form(profile_form: Any, email: str | None) -> None:
    """Copy validated profile form values into the current user."""
    current_user.name = profile_form.name.data
    current_user.name2 = profile_form.name2.data
    current_user.last_name = profile_form.last_name.data
    current_user.last_name2 = profile_form.last_name2.data
    if normalize_user_email(current_user.e_mail) != email:
        current_user.e_mail = email
    current_user.phone = profile_form.phone.data
    current_user.language = profile_form.language.data or None


def _handle_password_change(profile_form: Any, password_form: Any) -> ResponseReturnValue | None:
    """Change the current user's password when its form was submitted."""
    if not password_form.cambiar_clave.data:
        return None
    if not password_form.validate():
        _normalize_confirm_password_errors(password_form)
        return _render_profile(profile_form, password_form)
    if not _current_password_is_valid(password_form):
        password_form.current_password.errors.append(_("Contraseña actual incorrecta."))
        return _render_profile(profile_form, password_form)
    if not helpers.validar_clave_segura(password_form.new_password.data):
        password_form.new_password.errors.append(
            _("Contraseña muy débil. Use al menos 8 caracteres, mayúsculas, minúsculas, números y símbolos.")
        )
        return _render_profile(profile_form, password_form)

    current_user.password = proteger_passwd(password_form.new_password.data)
    # Cambiar la contraseña revoca las demás sesiones y credenciales API del
    # usuario; la sesión actual se conserva actualizando su versión.
    nueva_version = int(current_user.auth_version or 0) + 1
    current_user.auth_version = nueva_version
    current_user.token = None
    session["_auth_version"] = nueva_version
    database.session.commit()
    flash(_("Contraseña actualizada correctamente."), "success")
    return redirect(url_for("login.profile"))


def _normalize_confirm_password_errors(password_form: Any) -> None:
    """Normalize password confirmation validation messages."""
    if password_form.confirm_password.errors:
        password_form.confirm_password.errors = [
            _("Las contraseñas no coinciden.") if err == "Las contraseñas deben coincidir" else err
            for err in password_form.confirm_password.errors
        ]


def _current_password_is_valid(password_form: Any) -> bool:
    """Return whether the submitted current password authenticates the user."""
    return helpers.autenticar_usuario(current_user.user, password_form.current_password.data) is not None


def _render_profile(profile_form: Any, password_form: Any) -> str:
    """Render the profile template with profile, password and MCP consent forms."""
    from cacao_accounting.approval_policy import is_admin
    from cacao_accounting.auth.forms import McpConsentForm
    from cacao_accounting.runtime_mode import is_desktop_mode

    consent_form = McpConsentForm(obj=current_user)
    mcp_consent_available = bool(
        getattr(current_user, "is_authenticated", False)
        and getattr(current_user, "active", False)
        and is_admin(current_user)
        and not is_desktop_mode()
    )
    return render_template(
        PROFILE_HTML,
        profile_form=profile_form,
        password_form=password_form,
        consent_form=consent_form,
        mcp_consent_available=mcp_consent_available,
        api_credential_available=not is_desktop_mode(),
        titulo=_("Mi Perfil - Cacao Accounting"),
    )


@login.route("/auth/profile/mcp-consent", methods=["POST"])
@login_required
def mcp_consent():
    """Actualiza únicamente el consentimiento MCP del administrador titular.

    La preferencia solo la puede cambiar el propio usuario administrador desde
    su perfil; no hay edición para otros usuarios ni edición masiva. El campo se
    toma exclusivamente del formulario de autogestión (nunca de un payload MCP)
    y el cambio queda auditado con titular, actor, fecha y valor anterior/nuevo.

    La autoaprobación MCP es una capacidad de Cloud: Desktop opera por diseño
    con un único usuario y no soporta MCP, por lo que el endpoint se deniega en
    ese modo aunque el payload esté bien formado.
    """
    from cacao_accounting.approval_policy import is_admin
    from cacao_accounting.audit_trail_service import log_consent_change
    from cacao_accounting.auth.forms import McpConsentForm
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        abort(403)
    if not getattr(current_user, "active", False) or not is_admin(current_user):
        abort(403)

    # El endpoint actúa solo sobre el titular autenticado; un identificador ajeno
    # manipulado en el payload se rechaza para impedir cambios por otro usuario.
    foreign_target = (request.form.get("user_id") or request.form.get("target_user_id") or "").strip()
    if foreign_target and foreign_target != str(current_user.id):
        abort(403)

    form = McpConsentForm()
    if not form.validate_on_submit():
        flash(_("La solicitud de consentimiento no es válida."), "danger")
        return redirect(url_for("login.profile"))

    new_value = form.mcp_autoapproval_consent.data is True
    previous_value = getattr(current_user, "mcp_autoapproval_consent", False) is True
    if new_value != previous_value:
        current_user.mcp_autoapproval_consent = new_value
        log_consent_change(current_user, previous=previous_value, current=new_value)
        try:
            if not new_value:
                from uuid import uuid4

                from cacao_accounting.setup.repository import set_setup_value

                # A later opt-in must not restore any prior delegation.
                set_setup_value(f"mcp_consent_epoch_{current_user.id}", uuid4().hex)
            database.session.commit()
        except Exception:
            database.session.rollback()
            raise
    flash(_("Preferencia de autoaprobación MCP actualizada."), "success")
    return redirect(url_for("login.profile"))


# <---------------------------------------------------------------------------------------------> #
# Credencial API explícita para integraciones (solo Cloud).
# <---------------------------------------------------------------------------------------------> #
API_CREDENTIAL_ACTIONS = frozenset({"emitir", "rotar", "revocar"})

API_CREDENTIAL_NO_STORE = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _render_api_credential(
    *,
    companies: list[str],
    has_credential: bool,
    credential: str | None = None,
    revoked: bool = False,
) -> Any:
    """Render the credential page without allowing the response to be cached."""
    html = render_template(
        "api_credential.html",
        companies=companies,
        has_credential=has_credential,
        credential=credential,
        revoked=revoked,
        titulo=_("Credencial API - Cacao Accounting"),
    )
    response = make_response(html)
    response.headers.update(API_CREDENTIAL_NO_STORE)
    return response


@login.route("/auth/api-credential", methods=["GET", "POST"])
@login_required
def api_credential():  # pragma: no cover
    """Gestiona la credencial API del usuario autenticado: emitir, rotar o revocar.

    El login del navegador emite un JWT y redirige, por lo que un integrador no
    puede leerlo. Esta acción entrega el secreto una única vez en la respuesta
    y conserva la huella persistida y ``auth_version`` como autoridades de
    validación, incluso si la caché no está disponible.
    """
    from cacao_accounting.company_context import explicit_company_grants
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        abort(404)

    companies = sorted(explicit_company_grants())
    if not companies:
        abort(403)

    if request.method == "GET":
        return _render_api_credential(
            companies=companies,
            has_credential=bool(current_user.api_credential_hash),
        )

    action = request.form.get("accion", "")
    if action not in API_CREDENTIAL_ACTIONS:
        abort(400)

    if action == "revocar":
        # Se elimina solo la huella de integración: la sesión del navegador y
        # su JWT persistido no se tocan.
        helpers.revocar_credencial_api(current_user)
        database.session.commit()
        return _render_api_credential(companies=companies, has_credential=False, revoked=True)

    credential = helpers.asignar_credencial_api(current_user)
    if credential is None:
        current_app.logger.error("No se pudo emitir la credencial API del usuario autenticado")
        abort(503)
    # Emitir o rotar reemplaza la huella anterior: la credencial previa deja de
    # validar de inmediato y la nueva solo se muestra en esta respuesta.
    return _render_api_credential(companies=companies, has_credential=True, credential=credential)
