# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes
"""Blueprint de Confirmación de Saldos."""

import hashlib
import hmac
import json
import re
from datetime import date, datetime
from typing import Any, cast

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for, session
from flask_login import current_user, login_required
from sqlalchemy import case, or_, select, update
from sqlalchemy.engine import CursorResult

from cacao_accounting.database import (
    database,
    BalanceConfirmation,
    BalanceConfirmationInvitation,
    CompanyParty,
    Entity,
    Party,
    Contact,
    PartyContact,
)
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.external_urls import external_url
from cacao_accounting.limiter import limiter
from cacao_accounting.decorators import verifica_permiso, modulo_activo, exige_acceso_compania
from cacao_accounting.contabilidad.balance_confirmation import (
    create_balance_confirmation,
    generate_invitation_credentials,
    verify_snapshot_hash,
)
from cacao_accounting.messaging.email import send_email, EmailError
from cacao_accounting.audit_trail_service import (
    log_balance_confirmation_event,
    format_document_timeline,
)
from cacao_accounting.internal_control_service import balance_confirmation_response_transition
from cacao_accounting.contabilidad.auxiliares import obtener_lista_entidades_por_id_razonsocial


from cacao_accounting.i18n import _
from cacao_accounting.database.utc import ensure_utc, utcnow

ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR = "Esta solicitud de confirmación de saldo ha expirado."
LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE = "La invitación no se encuentra disponible."


balance_confirmations_bp = Blueprint("balance_confirmations", __name__)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$")

ENDPOINT_VER_CONFIRMACION = "balance_confirmations.ver_confirmacion"
ENDPOINT_PUBLIC_CONFIRM_BALANCE = "balance_confirmations.public_confirm_balance"
TEMPLATE_NOT_FOUND = "404.html"
TEMPLATE_CONFIRM_BALANCE_STATUS = "public/confirm_balance_status.html"


def _utcnow() -> datetime:
    """Retorna el instante UTC actual desde el reloj común de la aplicación."""
    return utcnow()


def _secure_text_equal(left: str, right: str) -> bool:
    """Compara texto en tiempo constante, incluidos caracteres no ASCII."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _as_utc(value: datetime | None) -> datetime | None:
    """Normaliza un timestamp a UTC aware para comparar instantes."""
    return ensure_utc(value)


def _invitation_unexpired(invitation: BalanceConfirmationInvitation) -> bool:
    """Check the invitation deadline, allowing legacy invitations without one."""
    expires_at = _as_utc(invitation.expires_at)
    return expires_at is None or _utcnow() <= expires_at


def _invitation_unexpired_sql(now: datetime):
    """Build the deadline condition for an atomic invitation transition."""
    return or_(BalanceConfirmationInvitation.expires_at.is_(None), BalanceConfirmationInvitation.expires_at >= now)


def _mark_expired(confirmation: BalanceConfirmation) -> bool:
    """Expire an unanswered confirmation whose deadline has passed.

    A conditional update makes expiration compete atomically with a public
    response, so it cannot replace a terminal response. Active invitations
    are closed in the same transaction as the audit event.
    """
    active_statuses = ("draft", "sent", "viewed")
    if confirmation.status == "expired":
        return True
    if confirmation.status not in active_statuses:
        return False

    expires_at = _as_utc(confirmation.expires_at)
    if expires_at is None or _utcnow() <= expires_at:
        return False

    expired_at = _utcnow()
    result = database.session.execute(
        update(BalanceConfirmation)
        .where(
            BalanceConfirmation.id == confirmation.id,
            BalanceConfirmation.status.in_(active_statuses),
            BalanceConfirmation.expires_at <= expired_at,
        )
        .values(status="expired")
        .execution_options(synchronize_session=False)
    )
    if getattr(result, "rowcount", 0) == 0:
        database.session.rollback()
        database.session.refresh(confirmation)
        return confirmation.status == "expired"

    database.session.refresh(confirmation)
    active_invitations = (
        database.session.execute(
            select(BalanceConfirmationInvitation).where(
                BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id,
                BalanceConfirmationInvitation.status.in_(("pending", "viewed")),
            )
        )
        .scalars()
        .all()
    )
    for invitation in active_invitations:
        invitation.status = "expired"
        invitation.expires_at = expired_at

    log_balance_confirmation_event(
        confirmation,
        "balance_confirmation_expired",
        comment="La solicitud de confirmación de saldo expiró automáticamente.",
    )
    database.session.commit()
    return True


def _claim_confirmation_delivery(confirmation: BalanceConfirmation, allowed_statuses: tuple[str, ...]) -> bool:
    """Lock an active confirmation while its invitation email is in flight.

    The no-op status update is a row lock on PostgreSQL and a write lock on
    SQLite. Public responses and expiration use conditional updates against
    the same row, so only one transition can proceed at a time.
    """
    result = database.session.execute(
        update(BalanceConfirmation)
        .where(
            BalanceConfirmation.id == confirmation.id,
            BalanceConfirmation.status == confirmation.status,
            BalanceConfirmation.status.in_(allowed_statuses),
            BalanceConfirmation.sent_at == confirmation.sent_at,
        )
        .values(status=BalanceConfirmation.status)
        .execution_options(synchronize_session=False)
    )
    if getattr(result, "rowcount", 0) != 1:
        database.session.rollback()
        database.session.refresh(confirmation)
        return False

    database.session.refresh(confirmation)
    expires_at = _as_utc(confirmation.expires_at)
    if expires_at is None or _utcnow() <= expires_at:
        return True

    database.session.rollback()
    database.session.refresh(confirmation)
    return False


def _active_invitation_exists(confirmation_id: str, invitation_id: str, token_hash: str, now: datetime):
    """Return a SQL predicate for the currently active invitation credential."""
    return (
        select(BalanceConfirmationInvitation.id)
        .where(
            BalanceConfirmationInvitation.id == invitation_id,
            BalanceConfirmationInvitation.balance_confirmation_id == confirmation_id,
            BalanceConfirmationInvitation.token_hash == token_hash,
            BalanceConfirmationInvitation.status.in_(("pending", "viewed")),
            _invitation_unexpired_sql(now),
        )
        .exists()
    )


@balance_confirmations_bp.after_request
def prevent_public_cache(response):
    """Evita que proxies retengan páginas públicas con tokens o saldos."""
    if request.endpoint and request.endpoint.startswith("balance_confirmations.public_"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


@balance_confirmations_bp.before_request
def check_desktop_mode():
    """Rechaza cualquier uso de esta funcionalidad en modo Desktop."""
    if is_desktop_mode():
        abort(403)


# --- INTERNAL VIEWS & ENDPOINTS (Require authentication and accounting module) ---


def _confirmation_companies(action: str) -> list[tuple[str, str]]:
    """Return companies where the current user has the requested action."""
    companies = []
    for code, name in obtener_lista_entidades_por_id_razonsocial():
        try:
            exige_acceso_compania("accounting", code, action)
        except Exception:
            continue
        companies.append((code, name))
    return companies


def _party_allowed_companies(party_id: str, companies: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Filtra las compañías del usuario donde el tercero está activo."""
    codes = [code for code, _ in companies]
    if not codes:
        return []
    active_codes = set(
        database.session.execute(
            select(CompanyParty.company).where(
                CompanyParty.party_id == party_id,
                CompanyParty.company.in_(codes),
                CompanyParty.is_active.is_(True),
            )
        ).scalars()
    )
    return [(code, name) for code, name in companies if code in active_codes]


def _party_linked_to_company(party_id: str, company: str) -> bool:
    """Indica si el tercero tiene un vínculo activo con la compañía."""
    return (
        database.session.execute(
            select(CompanyParty.id).where(
                CompanyParty.party_id == party_id,
                CompanyParty.company == company,
                CompanyParty.is_active.is_(True),
            )
        ).first()
        is not None
    )


def _party_suggested_emails(party_id: str, company: str) -> list[str]:
    """Correos de contacto visibles para la compañía autorizada (#1777).

    ``Contact`` sigue siendo global, pero solo se sugiere a través de un
    ``PartyContact`` explícito de esa compañía. No se agrega automáticamente
    ``Party.primary_email``.
    """
    contact_stmt = (
        select(Contact)
        .join(PartyContact, PartyContact.contact_id == Contact.id)
        .where(
            PartyContact.party_id == party_id,
            PartyContact.company == company,
            Contact.is_active.is_(True),
        )
    )
    return [contact.email for contact in database.session.execute(contact_stmt).scalars().all() if contact.email]


def _verified_snapshot_for_detail(confirmation: BalanceConfirmation) -> tuple[dict, bool]:
    """Return snapshot contents only when their stored digest can be verified."""
    try:
        if not verify_snapshot_hash(confirmation):
            raise ValueError("snapshot hash mismatch")
        return json.loads(confirmation.snapshot_json), True
    except (TypeError, ValueError):
        reason = "invalid snapshot JSON or hash"

    current_app.logger.warning(
        "Balance confirmation snapshot rejected (confirmation_id=%s, reason=%s)", confirmation.id, reason
    )
    return {}, False


def _handle_confirmation_creation(party_id: str, party_type: str):
    """Validate the POST form and create a balance confirmation draft."""
    company_id = request.form.get("company_id")
    cutoff_date_str = request.form.get("cutoff_date")
    emails_raw = request.form.getlist("emails") or request.form.get("emails_text", "").split(",")
    if not company_id or not cutoff_date_str:
        flash(_("Debe seleccionar una compañía y fecha de corte."), "danger")
        return redirect(request.url)
    exige_acceso_compania("accounting", company_id, "crear")
    if not _party_linked_to_company(party_id, company_id):
        abort(403)
    try:
        cutoff_date = date.fromisoformat(cutoff_date_str)
    except ValueError:
        flash(_("Fecha de corte no válida."), "danger")
        return redirect(request.url)
    if cutoff_date > date.today():
        flash(_("La fecha de corte no puede ser una fecha futura."), "danger")
        return redirect(request.url)
    emails = []
    for email in emails_raw:
        clean_email = email.strip().lower()
        if clean_email and EMAIL_PATTERN.match(clean_email) and clean_email not in emails:
            emails.append(clean_email)
    if not emails:
        flash(_("Debe indicar al menos una dirección de correo electrónico válida."), "danger")
        return redirect(request.url)
    try:
        confirmation = create_balance_confirmation(
            company_id=company_id,
            party_id=party_id,
            party_type=party_type,
            cutoff_date=cutoff_date,
            emails=emails,
            created_by_user_id=current_user.id,
        )
        database.session.commit()
        flash(_("Borrador de confirmación de saldo creado correctamente."), "success")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation.id))
    except Exception:
        database.session.rollback()
        current_app.logger.exception("No fue posible crear la confirmación de saldo.")
        flash(_("No fue posible crear la confirmación de saldo."), "danger")
        return redirect(request.url)


@balance_confirmations_bp.route("/accounting/balance-confirmations/new", methods=["GET", "POST"])
@login_required
@modulo_activo("accounting")
@verifica_permiso("accounting", "solicitar")
def crear_confirmacion_form():
    """Formulario para solicitar una nueva confirmación de saldo."""
    party_id = request.args.get("party_id")
    party_type = request.args.get("party_type", "customer")  # customer | supplier
    company_id = request.args.get("company_id") or request.form.get("company_id")

    # #1998: GET consulta contactos y POST crea la confirmación. Cada método
    # conserva su permiso independiente antes de cargar tercero o destinatarios.
    action = "consultar" if request.method == "GET" else "crear"
    companies = _confirmation_companies(action)
    if party_id:
        companies = _party_allowed_companies(party_id, companies)
        if not companies:
            abort(403)
        if company_id and company_id not in {code for code, _ in companies}:
            abort(403)
        if company_id and not _party_linked_to_company(party_id, company_id):
            abort(403)
        party = database.session.get(Party, party_id)
    else:
        party = None
    if not party:
        flash(_("Debe seleccionar un cliente o proveedor válido."), "warning")
        if party_type == "customer":
            return redirect(url_for("ventas.ventas_cliente_lista"))
        return redirect(url_for("compras.compras_proveedor_lista"))

    # #1777: los correos solo se cargan después de autorizar compañía y
    # tercero. Sin compañía seleccionada no se expone ningún destinatario.
    suggested_emails = _party_suggested_emails(party_id, company_id) if company_id else []

    if request.method == "POST":
        return _handle_confirmation_creation(party_id, party_type)

    return render_template(
        "admin/balance_confirmation_new.html",
        party=party,
        party_type=party_type,
        companies=companies,
        suggested_emails=suggested_emails,
        company_id=company_id,
        today=date.today().isoformat(),
    )


@balance_confirmations_bp.route("/accounting/balance-confirmations/<confirmation_id>")
@login_required
@modulo_activo("accounting")
def ver_confirmacion(confirmation_id: str):
    """Muestra el detalle interno y snapshot de una confirmación de saldo."""
    confirmation = database.session.get(BalanceConfirmation, confirmation_id)
    if not confirmation:
        abort(404)

    # Validar acceso de lectura de la compañía de la confirmación
    exige_acceso_compania("accounting", confirmation.company, "consultar")

    party = database.session.get(Party, confirmation.party_id)
    company = database.session.execute(select(Entity).where(Entity.code == confirmation.company)).scalar_one_or_none()

    snapshot, snapshot_valid = _verified_snapshot_for_detail(confirmation)
    if not isinstance(snapshot.get("items"), list):
        snapshot["items"] = []
    if not isinstance(snapshot.get("totals"), dict):
        snapshot["totals"] = {}

    invitations = (
        database.session.execute(
            select(BalanceConfirmationInvitation).where(
                BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id
            )
        )
        .scalars()
        .all()
    )

    audit_timeline = format_document_timeline("balance_confirmation", confirmation.id)

    return render_template(
        "admin/balance_confirmation_detail.html",
        confirmation=confirmation,
        party=party,
        company=company,
        snapshot=snapshot,
        snapshot_valid=snapshot_valid,
        invitations=invitations,
        audit_timeline=audit_timeline,
    )


@balance_confirmations_bp.route("/accounting/balance-confirmations/<confirmation_id>/send", methods=["POST"])
@login_required
@modulo_activo("accounting")
def enviar_confirmacion(confirmation_id: str):
    """Envía la solicitud de confirmación de saldo a todos los destinatarios autorizados."""
    confirmation = database.session.get(BalanceConfirmation, confirmation_id)
    if not confirmation:
        abort(404)

    # Validar acceso de autorización para la compañía de la confirmación
    exige_acceso_compania("accounting", confirmation.company, "autorizar")

    if _mark_expired(confirmation):
        flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

    if confirmation.status not in ("draft", "sent"):
        flash(_("La confirmación de saldo no se encuentra en un estado válido para envío."), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))
    if not _claim_confirmation_delivery(confirmation, ("draft", "sent")):
        if _mark_expired(confirmation):
            flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        else:
            flash(_("La confirmación de saldo no se encuentra en un estado válido para envío."), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

    invitations = (
        database.session.execute(
            select(BalanceConfirmationInvitation).where(
                BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id
            )
        )
        .scalars()
        .all()
    )

    snapshot = json.loads(confirmation.snapshot_json) if confirmation.snapshot_json else {}
    company_name = snapshot.get("company_name", confirmation.company)
    party_name = snapshot.get("party_name", "")
    cutoff_date_str = confirmation.cutoff_date.strftime("%d/%m/%Y")

    any_sent = False
    for inv in invitations:
        # Keep current credentials until the recipient's email is accepted.
        raw_token, raw_code, token_hash, code_hash = generate_invitation_credentials()

        try:
            link = external_url(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=raw_token)
        except RuntimeError:
            database.session.rollback()
            current_app.logger.error("No se puede construir la URL pública de confirmación")
            flash(_("Error al enviar el correo."), "danger")
            return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

        body = _("""Estimado cliente/proveedor,

La empresa %(company)s le solicita la confirmación externa del saldo de su cuenta al %(cutoff_date)s.

Relación: %(party)s
Código de verificación: %(code)s

Para ver el detalle de los documentos y responder a esta solicitud, ingrese al siguiente enlace seguro:
%(link)s

Atentamente,
%(company)s
""") % {"company": company_name, "cutoff_date": cutoff_date_str, "party": party_name, "code": raw_code, "link": link}
        try:
            send_email(
                to_email=inv.email,
                subject=_("Solicitud de Confirmación de Saldo - %(company)s") % {"company": company_name},
                body=body,
            )
            inv.token_hash = token_hash
            inv.verification_code_hash = code_hash
            inv.status = "pending"
            inv.sent_at = _utcnow()
            any_sent = True
        except EmailError as exc:
            flash(_("Error al enviar correo a %(email)s: %(error)s") % {"email": inv.email, "error": exc}, "danger")

    if any_sent:
        confirmation.status = "sent"
        confirmation.sent_at = _utcnow()
        log_balance_confirmation_event(
            confirmation,
            "balance_confirmation_sent",
            after=snapshot,
            comment=_("Solicitud de confirmación de saldo enviada por correo electrónico."),
        )
        database.session.commit()
        flash(_("Solicitud de confirmación enviada correctamente."), "success")

    return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))


@balance_confirmations_bp.route("/accounting/balance-confirmations/<confirmation_id>/resend", methods=["POST"])
@login_required
@modulo_activo("accounting")
def reenviar_confirmacion(confirmation_id: str):
    """Invalida códigos anteriores, genera nuevos códigos y reenvía por correo."""
    confirmation = database.session.get(BalanceConfirmation, confirmation_id)
    if not confirmation:
        abort(404)

    # Validar acceso de autorización para la compañía de la confirmación
    exige_acceso_compania("accounting", confirmation.company, "autorizar")

    if _mark_expired(confirmation):
        flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

    if confirmation.status not in ("sent", "viewed"):
        flash(_("Solo se pueden reenviar solicitudes ya enviadas o visualizadas."), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))
    if not _claim_confirmation_delivery(confirmation, ("sent", "viewed")):
        if _mark_expired(confirmation):
            flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        else:
            flash(_("Solo se pueden reenviar solicitudes ya enviadas o visualizadas."), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

    invitations = (
        database.session.execute(
            select(BalanceConfirmationInvitation).where(
                BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id
            )
        )
        .scalars()
        .all()
    )

    snapshot = json.loads(confirmation.snapshot_json) if confirmation.snapshot_json else {}
    company_name = snapshot.get("company_name", confirmation.company)
    party_name = snapshot.get("party_name", "")
    cutoff_date_str = confirmation.cutoff_date.strftime("%d/%m/%Y")

    any_sent = False
    for inv in invitations:
        # Keep current credentials until the recipient's email is accepted.
        raw_token, raw_code, token_hash, code_hash = generate_invitation_credentials()

        try:
            link = external_url(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=raw_token)
        except RuntimeError:
            database.session.rollback()
            current_app.logger.error("No se puede construir la URL pública de confirmación")
            flash(_("Error al enviar el correo."), "danger")
            return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

        body = _("""Estimado cliente/proveedor,

Le reenviamos la solicitud de confirmación de saldo de %(company)s al %(cutoff_date)s.

Relación: %(party)s
Nuevo código de verificación: %(code)s

Para ver el detalle de los documentos y responder a esta solicitud, ingrese al siguiente enlace seguro:
%(link)s

Atentamente,
%(company)s
""") % {"company": company_name, "cutoff_date": cutoff_date_str, "party": party_name, "code": raw_code, "link": link}
        try:
            send_email(
                to_email=inv.email,
                subject=_("Reenvío de Solicitud de Confirmación de Saldo - %(company)s") % {"company": company_name},
                body=body,
            )
            inv.token_hash = token_hash
            inv.verification_code_hash = code_hash
            inv.failed_attempts = 0
            inv.status = "pending"
            inv.sent_at = _utcnow()
            any_sent = True
        except EmailError as exc:
            flash(_("Error al enviar correo a %(email)s: %(error)s") % {"email": inv.email, "error": exc}, "danger")

    if any_sent:
        confirmation.status = "sent"
        confirmation.sent_at = _utcnow()
        log_balance_confirmation_event(
            confirmation,
            "balance_confirmation_resent",
            after=snapshot,
            comment=_("Solicitud de confirmación de saldo reenviada con nuevos tokens y códigos."),
        )
        database.session.commit()
        flash(_("Solicitud de confirmación reenviada correctamente con nuevos códigos de acceso."), "success")

    return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))


@balance_confirmations_bp.route("/accounting/balance-confirmations/<confirmation_id>/cancel", methods=["POST"])
@login_required
@modulo_activo("accounting")
def cancelar_confirmacion(confirmation_id: str):
    """Cancela la solicitud de confirmación de saldo (impide respuestas)."""
    confirmation = database.session.get(BalanceConfirmation, confirmation_id)
    if not confirmation:
        abort(404)

    # Validar acceso de anulación para la compañía de la confirmación
    exige_acceso_compania("accounting", confirmation.company, "anular")

    if confirmation.status in ("confirmed", "disputed", "cancelled", "expired"):
        flash(_("No se puede cancelar una solicitud que ya está cerrada, cancelada o expirada."), "danger")
        return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))

    confirmation.status = "cancelled"
    confirmation.cancelled_at = _utcnow()

    invitations = (
        database.session.execute(
            select(BalanceConfirmationInvitation).where(
                BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id
            )
        )
        .scalars()
        .all()
    )
    for inv in invitations:
        inv.status = "cancelled"

    log_balance_confirmation_event(
        confirmation,
        "balance_confirmation_cancelled",
        comment=_("Solicitud de confirmación de saldo cancelada manualmente por el usuario."),
    )
    database.session.commit()
    flash(_("Solicitud de confirmación cancelada correctamente."), "warning")
    return redirect(url_for(ENDPOINT_VER_CONFIRMACION, confirmation_id=confirmation_id))


# --- PUBLIC VIEWS & ENDPOINTS (No login required, external third-party actions) ---


@balance_confirmations_bp.route("/confirm-balance/<token>", methods=["GET"])
@limiter.limit("60 per minute")
def public_confirm_balance(token: str):
    """Página segura de acceso externo para ver e interactuar con la confirmación."""
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    invitation = database.session.execute(
        select(BalanceConfirmationInvitation).where(BalanceConfirmationInvitation.token_hash == token_hash)
    ).scalar_one_or_none()

    if not invitation:
        return render_template(TEMPLATE_NOT_FOUND), 404

    confirmation = database.session.get(BalanceConfirmation, invitation.balance_confirmation_id)
    if not confirmation:
        return render_template(TEMPLATE_NOT_FOUND), 404

    # Verificar estado de la confirmación
    if confirmation.status == "cancelled":
        return render_template(
            TEMPLATE_CONFIRM_BALANCE_STATUS,
            title=_("Cancelada"),
            message=_("Esta solicitud de confirmación de saldo ha sido cancelada por el solicitante."),
        )

    # Verificar fecha de expiración
    if _mark_expired(confirmation):
        return render_template(
            TEMPLATE_CONFIRM_BALANCE_STATUS,
            title=_("Expirada"),
            message=_("Esta solicitud de confirmación de saldo ha expirado y ya no se permiten respuestas."),
        )

    if confirmation.status in ("confirmed", "disputed"):
        responded_at = _as_utc(confirmation.responded_at)
        responded_label = responded_at.strftime("%d/%m/%Y %H:%M UTC") if responded_at else _("fecha no registrada")
        msg = _(
            "Esta solicitud ya fue respondida el %(responded)s por %(name)s %(last_name)s (%(email)s) "
            "y se encuentra cerrada."
        ) % {
            "responded": responded_label,
            "name": confirmation.respondent_first_name or "",
            "last_name": confirmation.respondent_last_name or "",
            "email": confirmation.respondent_email or "",
        }
        return render_template(
            TEMPLATE_CONFIRM_BALANCE_STATUS,
            title=_("Cerrada"),
            message=msg,
        )

    if invitation.status not in ("pending", "viewed") or not _invitation_unexpired(invitation):
        return render_template(
            TEMPLATE_CONFIRM_BALANCE_STATUS,
            title=_("No disponible"),
            message=_(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE),
        )

    # Verificar si el usuario actual en sesión ya superó el paso de verificación
    session_key = f"verified_confirmation_{confirmation.id}"
    if session.get(session_key) != invitation.id:
        # Mostrar pantalla de verificación
        return render_template(
            "public/confirm_balance_verify.html",
            confirmation=confirmation,
            invitation=invitation,
            token=token,
        )

    # Mostrar partidas y formulario de respuesta
    if not verify_snapshot_hash(confirmation):
        return render_template(
            TEMPLATE_CONFIRM_BALANCE_STATUS,
            title=_("Error interno"),
            message=_(
                "El snapshot de esta solicitud no superó la verificación de integridad. Por favor contacte al solicitante."
            ),
        )
    snapshot = json.loads(confirmation.snapshot_json) if confirmation.snapshot_json else {}
    return render_template(
        "public/confirm_balance_view.html",
        confirmation=confirmation,
        invitation=invitation,
        snapshot=snapshot,
        token=token,
    )


def _claim_verification_attempt(invitation: BalanceConfirmationInvitation, token_hash: str) -> bool:
    """Claim one verification attempt with an atomic, bounded increment (#2186).

    La lectura y el incremento en memoria permitían que solicitudes paralelas
    observaran el mismo contador y probaran más de cinco códigos. La
    actualización condicional solo incrementa mientras el límite no se haya
    alcanzado y decide el turno en una sola operación de base de datos.
    """
    result = cast(
        CursorResult,
        database.session.execute(
            update(BalanceConfirmationInvitation)
            .where(
                BalanceConfirmationInvitation.id == invitation.id,
                BalanceConfirmationInvitation.token_hash == token_hash,
                BalanceConfirmationInvitation.failed_attempts < 5,
                BalanceConfirmationInvitation.status.in_(("pending", "viewed")),
                _invitation_unexpired_sql(_utcnow()),
            )
            .values(failed_attempts=BalanceConfirmationInvitation.failed_attempts + 1)
            .execution_options(synchronize_session=False)
        ),
    )
    claimed = bool(result.rowcount == 1)
    database.session.commit()
    database.session.expire(invitation, ["failed_attempts"])
    return claimed


def _validate_public_identity_form() -> tuple[str, str, str, str] | None:
    """Valida los datos de identidad enviados y devuelve el formulario normalizado."""
    first_name = request.form.get("first_name", "").strip()[:100]
    last_name = request.form.get("last_name", "").strip()[:100]
    email_input = request.form.get("email", "").strip().lower()
    code_input = request.form.get("code", "").strip()
    if not first_name or not last_name or not email_input or not code_input:
        flash(_("Todos los campos de verificación son requeridos."), "danger")
        return None
    if request.form.get("authorized") != "on":
        flash(_("Debe declarar bajo juramento que se encuentra autorizado para continuar."), "danger")
        return None
    return first_name, last_name, email_input, code_input


def _validate_public_credentials(invitation: Any, email_input: str, code_input: str) -> str | None:
    """Valida correo y código; devuelve el mensaje de error o ``None``."""
    if not _secure_text_equal(email_input, invitation.email or ""):
        database.session.commit()
        return _("La dirección de correo electrónico o el código ingresado son incorrectos.")
    hashed_code = hashlib.sha256(code_input.encode("utf-8")).hexdigest()
    if not _secure_text_equal(hashed_code, invitation.verification_code_hash or ""):
        database.session.commit()
        return _("La dirección de correo electrónico o el código ingresado son incorrectos.")
    return None


@balance_confirmations_bp.route("/confirm-balance/<token>/verify", methods=["POST"])
@limiter.limit("20 per minute")
def public_confirm_balance_verify(token: str):
    """Procesa el formulario de verificación de identidad externa."""
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    invitation = database.session.execute(
        select(BalanceConfirmationInvitation).where(BalanceConfirmationInvitation.token_hash == token_hash)
    ).scalar_one_or_none()

    if not invitation:
        return render_template(TEMPLATE_NOT_FOUND), 404

    if invitation.status in ("cancelled", "responded", "expired"):
        flash(_(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    confirmation = database.session.execute(
        select(BalanceConfirmation).where(BalanceConfirmation.id == invitation.balance_confirmation_id).with_for_update()
    ).scalar_one_or_none()
    if not confirmation or confirmation.status not in ("sent", "viewed"):
        flash(_("La confirmación no se encuentra disponible."), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    database.session.refresh(invitation)
    if (
        invitation.token_hash != token_hash
        or invitation.status not in ("pending", "viewed")
        or not _invitation_unexpired(invitation)
    ):
        flash(_(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Verificar fecha de expiración también en la verificación POST
    if _mark_expired(confirmation):
        flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    identity = _validate_public_identity_form()
    if identity is None:
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))
    first_name, last_name, email_input, code_input = identity

    # Rate limiting / failed attempts check
    if invitation.failed_attempts >= 5 or not _claim_verification_attempt(invitation, token_hash):
        database.session.refresh(invitation)
        database.session.commit()
        if (
            invitation.token_hash != token_hash
            or invitation.status not in ("pending", "viewed")
            or not _invitation_unexpired(invitation)
        ):
            msg = _(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE)
        else:
            msg = _("Se ha excedido el número de intentos permitidos para este enlace. Por favor contacte al administrador.")
        flash(msg, "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    credential_error = _validate_public_credentials(invitation, email_input, code_input)
    if credential_error is not None:
        flash(credential_error, "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # El reclamo del intento confirmó su propia transacción. La confirmación
    # pudo cambiar durante ese intervalo, por lo que se reclama de nuevo antes
    # de conceder acceso y se conserva el lock hasta confirmar la verificación.
    verified_at = _utcnow()
    confirmation_result = database.session.execute(
        update(BalanceConfirmation)
        .where(
            BalanceConfirmation.id == confirmation.id,
            BalanceConfirmation.status.in_(("sent", "viewed")),
            BalanceConfirmation.response_type.is_(None),
            BalanceConfirmation.responded_at.is_(None),
            or_(BalanceConfirmation.expires_at.is_(None), BalanceConfirmation.expires_at >= verified_at),
        )
        .values(
            status="viewed",
            viewed_at=case((BalanceConfirmation.status == "sent", verified_at), else_=BalanceConfirmation.viewed_at),
        )
        .execution_options(synchronize_session="fetch")
    )
    if getattr(confirmation_result, "rowcount", 0) != 1:
        database.session.rollback()
        flash(_("La confirmación no se encuentra disponible."), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Verificación exitosa: el plazo de invitación también se comprueba en SQL.
    transition_at = _utcnow()
    result = database.session.execute(
        update(BalanceConfirmationInvitation)
        .where(
            BalanceConfirmationInvitation.id == invitation.id,
            BalanceConfirmationInvitation.token_hash == token_hash,
            BalanceConfirmationInvitation.status.in_(("pending", "viewed")),
            _invitation_unexpired_sql(transition_at),
            select(BalanceConfirmation.id)
            .where(
                BalanceConfirmation.id == invitation.balance_confirmation_id,
                BalanceConfirmation.status == "viewed",
                BalanceConfirmation.response_type.is_(None),
                BalanceConfirmation.responded_at.is_(None),
                or_(BalanceConfirmation.expires_at.is_(None), BalanceConfirmation.expires_at >= transition_at),
            )
            .exists(),
        )
        .values(verified_at=verified_at, last_access_at=verified_at, failed_attempts=0, status="viewed")
        .execution_options(synchronize_session="fetch")
    )
    if getattr(result, "rowcount", 0) != 1:
        database.session.rollback()
        flash(_(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Log audit event
    log_balance_confirmation_event(
        confirmation,
        "balance_confirmation_verified",
        comment=f"Identidad verificada exitosamente para {invitation.email}.",
    )
    log_balance_confirmation_event(
        confirmation,
        "balance_confirmation_viewed",
        comment=f"Partidas abiertas consultadas por el tercero {first_name} {last_name}.",
    )

    database.session.commit()

    # Almacenar en sesión la verificación exitosa
    session[f"verified_confirmation_{confirmation.id}"] = invitation.id
    # También podemos almacenar el nombre/apellido en sesión para el respondiente
    session[f"verified_confirmation_name_{confirmation.id}"] = (first_name, last_name)

    return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))


def _validated_public_response() -> tuple[str, str] | None:
    """Validate response type and required dispute explanation."""
    response_type = request.form.get("response_type")
    response_comment = (request.form.get("response_comment") or request.form.get("response_comment_optional") or "").strip()
    if response_type not in ("confirmed", "disputed"):
        flash(_("Tipo de respuesta no válido."), "danger")
        return None
    if response_type == "disputed" and (not response_comment or len(response_comment) < 10):
        flash(
            _("Debe proporcionar una explicación detallada de las diferencias encontradas (mínimo 10 caracteres)."), "danger"
        )
        return None
    return response_type, response_comment


@balance_confirmations_bp.route("/confirm-balance/<token>/respond", methods=["POST"])
@limiter.limit("20 per minute")
def public_confirm_balance_respond(token: str):
    """Procesa el formulario definitivo de respuesta (convalidación o discrepancia)."""
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    invitation = database.session.execute(
        select(BalanceConfirmationInvitation).where(BalanceConfirmationInvitation.token_hash == token_hash)
    ).scalar_one_or_none()

    if not invitation:
        return render_template(TEMPLATE_NOT_FOUND), 404

    confirmation = database.session.execute(
        select(BalanceConfirmation).where(BalanceConfirmation.id == invitation.balance_confirmation_id).with_for_update()
    ).scalar_one_or_none()
    if not confirmation or confirmation.status not in ("sent", "viewed"):
        flash(_("La confirmación no se encuentra disponible para responder."), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    database.session.refresh(invitation)
    if (
        invitation.token_hash != token_hash
        or invitation.status not in ("pending", "viewed")
        or not _invitation_unexpired(invitation)
    ):
        flash(_(LA_INVITACION_NO_SE_ENCUENTRA_DISPONIBLE), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Verificar fecha de expiración también en la respuesta POST
    if _mark_expired(confirmation):
        flash(_(ESTA_SOLICITUD_DE_CONFIRMACION_DE_SALDO_HA_EXPIR), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Verificar la integridad del snapshot antes de aceptar una respuesta
    if not verify_snapshot_hash(confirmation):
        flash(_("La solicitud presenta una inconsistencia de integridad y no puede responderse."), "danger")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    # Verificar sesión de verificación
    session_key = f"verified_confirmation_{confirmation.id}"
    if session.get(session_key) != invitation.id:
        flash(_("Debe completar el paso de verificación primero."), "warning")
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

    response_data = _validated_public_response()
    if response_data is None:
        return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))
    response_type, response_comment = response_data

    first_name, last_name = session.get(f"verified_confirmation_name_{confirmation.id}", ("", ""))

    # Actualizar el estado de forma atómica: solo gana la primera respuesta.
    # El WHERE por estado evita que dos invitaciones concurrentes queden
    # registradas como "primera respuesta válida".
    response_status = "confirmed" if response_type == "confirmed" else "disputed"
    user_agent = request.headers.get("User-Agent")
    with balance_confirmation_response_transition(str(confirmation.id)):
        response_at = _utcnow()
        result = database.session.execute(
            update(BalanceConfirmation)
            .where(
                BalanceConfirmation.id == confirmation.id,
                BalanceConfirmation.status.in_(("sent", "viewed")),
                BalanceConfirmation.response_type.is_(None),
                BalanceConfirmation.responded_at.is_(None),
                or_(BalanceConfirmation.expires_at.is_(None), BalanceConfirmation.expires_at >= response_at),
                _active_invitation_exists(confirmation.id, invitation.id, token_hash, response_at),
            )
            .values(
                status=response_status,
                responded_at=response_at,
                response_type=response_type,
                response_comment=response_comment,
                respondent_first_name=first_name,
                respondent_last_name=last_name,
                respondent_email=invitation.email,
                respondent_ip=request.remote_addr,
                respondent_user_agent=user_agent[:512] if user_agent else None,
            )
            .execution_options(synchronize_session="fetch")
        )
        if getattr(result, "rowcount", 0) == 0:
            database.session.rollback()
            flash(_("La confirmación ya fue respondida o ya no se encuentra disponible."), "warning")
            return redirect(url_for(ENDPOINT_PUBLIC_CONFIRM_BALANCE, token=token))

        # Cerrar la invitación actual y todas las demás asociadas a la misma confirmación
        invitation.status = "responded"
        other_invitations = (
            database.session.execute(
                select(BalanceConfirmationInvitation).where(
                    BalanceConfirmationInvitation.balance_confirmation_id == confirmation.id,
                    BalanceConfirmationInvitation.id != invitation.id,
                )
            )
            .scalars()
            .all()
        )
        for o_inv in other_invitations:
            o_inv.status = "cancelled"  # closed because another person responded first

        action_event = "balance_confirmation_confirmed" if response_type == "confirmed" else "balance_confirmation_disputed"
        log_balance_confirmation_event(
            confirmation,
            action_event,
            comment=_("Confirmación respondida como %(response_type)s. Comentario: %(comment)s.")
            % {"response_type": response_type.upper(), "comment": response_comment or _("Sin comentario")},
        )

        database.session.commit()

    # Limpiar sesión de verificación
    session.pop(session_key, None)
    session.pop(f"verified_confirmation_name_{confirmation.id}", None)

    return render_template(
        "public/confirm_balance_success.html",
        confirmation=confirmation,
        company_name=(
            json.loads(confirmation.snapshot_json).get("company_name", confirmation.company)
            if confirmation.snapshot_json
            else confirmation.company
        ),
    )
