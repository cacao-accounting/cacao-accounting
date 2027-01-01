# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes


"""Página principal de la aplicación."""

# ---------------------------------------------------------------------------------------
# Libreria estandar
# --------------------------------------------------------------------------------------
from os import environ
from datetime import date

# ---------------------------------------------------------------------------------------
# Librerias de terceros
# ---------------------------------------------------------------------------------------
from os.path import join
from flask import Blueprint, current_app, jsonify, make_response, render_template, send_from_directory
from flask_login import login_required
from sqlalchemy.exc import SQLAlchemyError

# ---------------------------------------------------------------------------------------
# Recursos locales
# ---------------------------------------------------------------------------------------
from cacao_accounting.database import AccountingPeriod, Entity, database
from cacao_accounting.version import VERSION

cacao_app = Blueprint("cacao_app", __name__, template_folder="templates")


@cacao_app.route("/")
@cacao_app.route("/app")
@cacao_app.route("/home")
@cacao_app.route("/index")
@login_required
def pagina_inicio():
    """Esta es la primer pagina mostrada al usuario luego de iniciar sesion."""
    from flask import redirect

    from cacao_accounting.company_context import authorized_company_codes, get_active_company

    from cacao_accounting.portal import portal_home_for_user

    portal_home = portal_home_for_user()
    if portal_home:
        return redirect(portal_home)

    authorized_codes = authorized_company_codes()
    entidades = (
        database.session.query(Entity).filter(Entity.code.in_(authorized_codes)).order_by(Entity.name).all()
        if authorized_codes
        else []
    )
    periodos = (
        database.session.query(AccountingPeriod)
        .filter(AccountingPeriod.entity.in_(authorized_codes))
        .order_by(AccountingPeriod.start.desc())
        .all()
        if authorized_codes
        else []
    )
    dashboard_entities = [
        {"id": entity.id, "code": entity.code, "name": entity.name or entity.company_name} for entity in entidades
    ]
    dashboard_periods = [
        {
            "id": period.id,
            "name": period.name,
            "entity": period.entity,
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "open": bool(period.enabled and not period.is_closed),
        }
        for period in periodos
    ]
    return render_template(
        "app.html",
        entidades=entidades,
        periodos=periodos,
        dashboard_entities=dashboard_entities,
        dashboard_periods=dashboard_periods,
        dashboard_today=date.today().isoformat(),
        active_company=get_active_company(),
    )


def bd_actual():  # pragma: no cover
    """Devuelve el motor de base de datos."""
    uri = str(current_app.config.get("SQLALCHEMY_DATABASE_URI"))
    match uri:
        case _ if uri.startswith("sqlite"):
            return "Sqlite"
        case _ if uri.startswith("postgresql"):
            return "Postgresql"
        case _:
            return None


def dev_info():
    """Funcion auxiliar para obtener información del sistema."""
    info = {
        "app": {
            "version": VERSION,
        }
    }
    return info


@cacao_app.route("/info")
@cacao_app.route("/dev")
@cacao_app.route("/development")
@login_required
def informacion_para_desarrolladores():
    """Pagina con información para desarrolladores o administradores del sistema."""
    import platform
    from flask import abort
    from flask_login import current_user
    from cacao_accounting.auth.roles import tiene_rol
    from cacao_accounting.database.helpers import db_version

    # #1641: la vigencia del vínculo de rol se resuelve con la misma regla que
    # el resto del sistema; una asignación revocada no concede acceso.
    is_admin = getattr(current_user, "classification", None) == "admin" or tiene_rol(current_user.id, "admin")

    if not is_admin:
        abort(403)

    return render_template(
        "development.html",
        info=dev_info(),
        db=bd_actual(),
        os=platform.system(),
        db_version=db_version(),
        test="CACAO_TEST" in environ,
    )


@cacao_app.route("/ping")
@cacao_app.route("/check")
def ping():
    """Valida que la app se esta ejecutando."""
    resp = jsonify(success=True)
    resp.status_code = 200

    return resp


@cacao_app.route("/health")
def health():
    """Endpoint de salud basico."""
    return make_response("ok", 200)


@cacao_app.route("/ready")
def ready():
    """Endpoint de disponibilidad que verifica la base de datos."""
    from sqlalchemy.sql import text
    from cacao_accounting.database import database

    try:
        database.session.execute(text("SELECT 1"))
        return make_response("ready", 200)
    except SQLAlchemyError:
        return make_response("service unavailable", 503)


@cacao_app.route("/sw.js")
def service_worker():
    """Serve the PWA service worker script from the root scope."""
    response = send_from_directory(join(current_app.static_folder, "js"), "sw.js")
    response.headers["Content-Type"] = "application/javascript"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@cacao_app.app_template_global()
def can_discard_draft(kind: str, company: str) -> bool:
    """Controla la visibilidad del descarte independientemente de la aprobación."""
    from cacao_accounting.document_flow.discard import can_discard

    return can_discard(kind, company)


@cacao_app.post("/drafts/<kind>/<identifier>/discard")
@login_required
def discard_document(kind: str, identifier: str):
    """Confirma el descarte de una versión específica desde la ficha del documento."""
    from flask import abort, redirect, request, url_for
    from sqlalchemy.orm.exc import StaleDataError

    from cacao_accounting.document_flow.discard import discard_draft
    from cacao_accounting.document_flow.registry import get_document_type

    if request.form.get("confirm") != identifier:
        abort(400)
    try:
        discard_draft(
            kind,
            request.form.get("company", ""),
            identifier,
            int(request.form.get("version", "")),
            request.form.get("reason", ""),
        )
        spec = get_document_type(kind)
        destination = url_for(spec.detail_endpoint, **{spec.detail_arg: identifier})
        database.session.commit()
    except PermissionError:
        database.session.rollback()
        abort(403)
    except (ValueError, StaleDataError):
        database.session.rollback()
        abort(409)
    return redirect(destination, code=303)
